"""What a chapter adds to the running context."""
import re
from contextlib import contextmanager

from calibre.utils.localization import _  # type: ignore

from ..exception import TranslationFailed

from .context import address_since, address_key
from .prompts import DEFAULT_NOVEL_BOND_PROMPT, NOT_A_STORY_CHAPTER
from .replies import (
    extract_entities_fallback, extract_json_object, extract_json_string,
    iter_json_objects)
from .text import model_text


load_translations()  # type: ignore


class StoryContext:
    """Asks for the summary of a chapter, the names it introduces and the
    forms of address between its characters.
    """

    def _context_schema(self):
        """The schema of the report, with the entity list capped at
        :attr:`glossary_chapter_max_entries` and, when
        :attr:`address_forms` is on, the forms of address before it."""
        schema = dict(self._CONTEXT_RESPONSE_SCHEMA)
        properties = dict(schema['properties'])
        entities = dict(properties.pop('entities'))
        entities['maxItems'] = self.glossary_chapter_max_entries
        required = list(schema['required'])
        if self.address_forms:
            address = dict(self._ADDRESS_SCHEMA)
            address['maxItems'] = self.ADDRESS_MAX_ITEMS
            if self.read_first:
                address['items'] = self._with_bond(address['items'])
            properties['address'] = address
            required.insert(required.index('entities'), 'address')
        properties['entities'] = entities
        schema['properties'] = properties
        schema['required'] = required
        return schema

    @staticmethod
    def _with_bond(items):
        """The schema of a pair with "bond" before "form", what the
        form is judged from."""
        properties = {}
        for name, schema in items['properties'].items():
            if name == 'form':
                properties['bond'] = {'type': 'string'}
            properties[name] = schema
        return dict(items, properties=properties, required=list(properties))

    # How many forms of address one report may add. A chapter with a
    # crowd in it does not need every pair of the crowd settled, and a
    # list that runs on pushes the names out of the reply.
    ADDRESS_MAX_ITEMS = 30

    @contextmanager
    def _context_engine(self, judgement=False):
        """Point the engine at the model that reads the chapters
        (``novel_context_model``) for one request, with its temperature
        and its reasoning. Yields whether the reasoning was chosen for
        it.

        :judgement: the request wants a mark or a choice for each
            paragraph and not a report, and goes to the model that judges
            (``novel_judge_model``) when there is one. Reasoning is for the reports: on
            120 paragraphs it made the choice between two translations
            five times slower and no better.
        """
        model = self.judge_model if judgement else self.context_model
        if not model:
            yield False
            return
        effort = self._cfg('novel_context_effort')
        if judgement and effort != 'default':
            effort = 'none'
        with self._engine_as(
                model, self._cfg('novel_context_temperature'),
                effort) as chosen:
            yield chosen

    @contextmanager
    def _engine_as(self, model, temperature, effort='default'):
        """Point the engine at another model of the same server and put
        the translator back afterwards. Yields whether ``effort`` is one
        the engine can ask for."""
        translator = self.translator
        if not hasattr(translator, 'model'):
            yield False
            return
        limits = {}
        get_limits = getattr(translator, 'get_model_limits', None)
        if callable(get_limits):
            limits = get_limits(model) or {}
        values = {
            'model': model,
            'temperature': temperature,
            # What is known of the translator does not hold for another
            # model; with nothing known, every parameter is sent.
            'model_max_output_tokens': int(
                limits.get('max_output_tokens') or 0),
            'model_supported_parameters': list(
                limits.get('supported_parameters') or []),
        }
        chosen = effort != 'default' and effort in getattr(
            translator, 'reasoning_efforts', ())
        if chosen:
            values['reasoning_effort'] = effort
        saved = {key: getattr(translator, key) for key in values
                 if hasattr(translator, key)}
        try:
            for key in saved:
                setattr(translator, key, values[key])
            yield chosen
        finally:
            for key, value in saved.items():
                setattr(translator, key, value)

    def _translate_context_call(self, system_prompt, user_prompt, label,
                                schema=None, judgement=False):
        """Run one auxiliary request on the model that reads the
        chapters (see :meth:`_context_engine`)."""
        with self._context_engine(judgement) as effort_chosen:
            return self._context_call(
                system_prompt, user_prompt, label, schema, effort_chosen)

    def _context_call(self, system_prompt, user_prompt, label, schema,
                      effort_chosen):
        """Run one auxiliary (summary / glossary) request.

        :schema: when given and the engine supports structured output,
            the reply is constrained to that JSON schema by the server
            instead of being merely asked for in the prompt.

        Unless ``novel_context_reasoning`` says otherwise, the engine's
        chain of thought is turned down for the duration of the call and
        restored afterwards. The adjustment only ever turns reasoning
        *down*: an engine that sends no reasoning field keeps sending
        none, so providers that would reject the parameter are left
        alone.
        """
        translator = self.translator
        saved = {}
        if not self.context_reasoning and not effort_chosen:
            effort = getattr(translator, 'reasoning_effort', None)
            supported = getattr(translator, 'reasoning_efforts', ())
            if effort and effort not in ('default', 'none') \
                    and 'none' in supported:
                saved['reasoning_effort'] = effort
                translator.reasoning_effort = 'none'
            try:
                budget = int(getattr(translator, 'reasoning_max_tokens', 0)
                             or 0)
            except (TypeError, ValueError):
                budget = 0
            if budget > 0:
                saved['reasoning_max_tokens'] = translator.reasoning_max_tokens
                translator.reasoning_max_tokens = 0
            if saved:
                self.log(_(
                    'Reasoning turned off for {} (novel_context_reasoning '
                    'is off).').format(label))
        cap = self.context_max_tokens
        # Asking for more than the model can write is an error on some
        # providers and a silent truncation on others.
        if cap > 0 and self.model_output_limit:
            cap = min(cap, self.model_output_limit)
        if cap > 0 and hasattr(translator, 'max_tokens'):
            try:
                current = int(getattr(translator, 'max_tokens', 0) or 0)
            except (TypeError, ValueError):
                current = 0
            # 0 means "no limit sent"; anything the user set that is
            # already tighter than the cap is left as it is.
            wanted = cap if current <= 0 else min(cap, current)
            if wanted != current:
                saved['max_tokens'] = translator.max_tokens
                translator.max_tokens = wanted
                self.log(_(
                    'Reply for {} capped at {} tokens '
                    '(novel_context_max_tokens).').format(label, wanted))
        if self._request_kind not in ('author',):
            self._request_kind = 'context'
        try:
            if schema is not None and self._structured_active():
                return self._translate_with_retry_structured(
                    system_prompt, user_prompt, schema=schema,
                    attempts=2, label=label)
            return self._translate_with_retry(
                system_prompt, user_prompt, attempts=2, label=label)
        finally:
            for key, value in saved.items():
                setattr(translator, key, value)

    # Same idea as the translation schema, for the entity list of the
    # report: a server that enforces the shape cannot answer with prose,
    # cannot preface the JSON, and cannot drift into re-listing the
    # names it was told to skip until it exhausts its output limit.
    _ENTITIES_SCHEMA = {
        'type': 'array',
        'items': {
            'type': 'object',
            'additionalProperties': False,
            'properties': {
                'source': {'type': 'string'},
                'translation': {'type': 'string'},
                'type': {'type': 'string'},
                'notes': {'type': 'string'},
            },
            'required': ['source', 'translation', 'type', 'notes'],
        },
    }

    _ADDRESS_SCHEMA = {
        'type': 'array',
        'items': {
            'type': 'object',
            'additionalProperties': False,
            'properties': {
                'speaker': {'type': 'string'},
                'listener': {'type': 'string'},
                'form': {'type': 'string'},
                'change': {'type': 'boolean'},
                'notes': {'type': 'string'},
            },
            'required': ['speaker', 'listener', 'form', 'change', 'notes'],
        },
    }

    # The report on a chapter. "summary" is declared first so a model
    # that follows the schema order writes it before the entity list: if
    # the answer is cut short, the field that cannot be salvaged from a
    # broken object is the one already finished. The forms of address go
    # in between (see ``_context_schema``).
    _CONTEXT_RESPONSE_SCHEMA = {
        'type': 'object',
        'additionalProperties': False,
        'properties': {
            'narrative': {'type': 'boolean'},
            'summary': {'type': 'string'},
            'entities': _ENTITIES_SCHEMA,
        },
        'required': ['narrative', 'summary', 'entities'],
    }

    def _build_source_chapter_text(self, paragraphs):
        parts = []
        for p in paragraphs:
            if getattr(p, 'ignored', False):
                continue
            text = (p.original or '').strip()
            if text:
                parts.append(text)
        return '\n\n'.join(parts)

    def _head(self, text, max_chars):
        """Truncate ``text`` to at most ``max_chars``, keeping the head.

        Used for the summary and glossary prompts. The opening paragraphs
        of a chapter reliably introduce its characters, setting and plot
        thread, which is what a useful summary needs.

        If the text already fits within ``max_chars`` it is returned verbatim.
        If ``max_chars`` <= 0, truncation is disabled.
        """
        if max_chars <= 0 or len(text) <= max_chars:
            return text
        return text[:max_chars]

    def _summary_input_budget_chars(self):
        """How much of a chapter the report on it reads, in characters."""
        return self._cfg('novel_summary_input_max_chars')

    def _generate_summary(self, chapter, text):
        """Ask for the summary of ``chapter`` alone: what the report
        falls back on when its reply was cut before the summary."""
        if not text.strip():
            return ''
        max_chars = self._summary_input_budget_chars()
        clipped = self._head(text, max_chars)
        if len(clipped) < len(text):
            self.log(_(
                'Summary input truncated: {} -> {} chars.').format(
                    len(text), len(clipped)))
        system_prompt = self._fill_placeholders(model_text(
            'You are a helpful assistant that produces concise '
            'summaries.'))
        user_prompt = self._compose_prompt(
            self.summary_prompt,
            {
                '{chapter_num}': (None, str(chapter.index)),
                '{chapter_title}': (None, chapter.title or ''),
                '{text}': (model_text('Chapter text:'), clipped),
            },
            required=('{text}',))
        try:
            response = self._translate_context_call(
                system_prompt, user_prompt,
                _('summary of chapter {}').format(chapter.index))
        except TranslationFailed as e:
            self.log(_('Summary generation failed: {}').format(e), True)
            return ''
        summary = response.strip()
        condensed = re.sub(r'[^A-Z ]', '', summary.upper()).strip()
        if condensed.startswith(NOT_A_STORY_CHAPTER) \
                and self.context_narrative_only:
            self._discard_context(chapter, '')
            return ''
        return self._clip_summary(summary, chapter)

    def _clip_summary(self, summary, chapter):
        """Keep a runaway summary out of the stored context.

        See :attr:`summary_max_chars`. The cut is moved back to the last
        sentence end so what is stored still reads as prose.
        """
        limit = self.summary_max_chars
        if not limit or len(summary) <= limit:
            return summary
        clipped = summary[:limit]
        stop = max(clipped.rfind('. '), clipped.rfind('.\n'))
        if stop > limit // 2:
            clipped = clipped[:stop + 1]
        self.log(_(
            'Summary of chapter {} came back {} chars long, well past the '
            '{} it was asked for; stored the first {} chars so it does '
            'not crowd out the context of the chapters that '
            'follow.').format(
                chapter.index, len(summary), limit, len(clipped)), True)
        return clipped.strip()

    def _parse_entities(self, response, obj=None):
        """Return the entities of a reply, deduplicated.

        :obj: the already decoded JSON object, when the caller has one.
            Otherwise the reply is decoded here, and if it never closed
            its braces the entries that did complete are salvaged from
            it rather than the whole answer being thrown away.
        """
        entities = []
        seen = set()

        def collect(items):
            for item in items:
                if not isinstance(item, dict):
                    continue
                src = (item.get('source') or '').strip()
                tgt = (item.get('translation') or '').strip()
                # A model that loops repeats the same entry over and
                # over; the first spelling of each name is enough.
                if not src or not tgt or src in seen:
                    continue
                seen.add(src)
                entities.append({
                    'source': src,
                    'translation': tgt,
                    'type': (item.get('type') or '').strip() or 'other',
                    'notes': (item.get('notes') or '').strip(),
                })

        # Path 1: JSON parsing (preferred).
        if obj is None:
            obj = extract_json_object(response)
        if obj and isinstance(obj.get('entities'), list):
            collect(obj['entities'])
        else:
            # Path 1b: a reply the output cap cut off mid-object never
            # closes its outermost brace, so the whole answer would be
            # thrown away. Keep the entries that did complete.
            salvaged = [
                item for item in iter_json_objects(response)
                if item.get('source') and item.get('translation')]
            if salvaged:
                self.log(_(
                    'Glossary extraction: reply not terminated, recovered '
                    '{} complete entries.').format(len(salvaged)))
                collect(salvaged)

        # Path 2: line-based regex fallback if JSON gave us nothing.
        if not entities:
            fallback = extract_entities_fallback(response)
            if fallback:
                self.log(
                    _('Glossary extraction: JSON not usable, recovered '
                      '{} entries via fallback parser.').format(
                          len(fallback)))
                entities = fallback
            else:
                self.log(
                    _('Glossary extraction: could not parse JSON, '
                      'skipping.'), True)
        return entities

    def _new_entities(self, entities, known, chapter):
        """Drop the entries already in the glossary (LLMs repeat them
        despite being told not to) and report what was dropped."""
        existing = set(known)
        filtered = [e for e in entities if e['source'] not in existing]
        already_known = len(entities) - len(filtered)
        if already_known:
            self.log(_(
                'Glossary: {} of the {} entries returned for chapter {} '
                'were already known and were dropped.').format(
                    already_known, len(entities), chapter.index))
        limit = self.glossary_chapter_max_entries
        if len(filtered) > limit:
            self.log(_(
                'Glossary: the model listed {} new entries for chapter {} '
                'against a limit of {}; the first {} are kept '
                '(novel_glossary_chapter_max_entries).').format(
                    len(filtered), chapter.index, limit, limit))
            filtered = filtered[:limit]
        if filtered:
            self.log(_('Glossary: +{} new entries (chapter {}).').format(
                len(filtered), chapter.index))
        return filtered

    def _glossary_prompt_keys(self, chapter, text):
        """Return the '(skip these)' list for an extraction prompt."""
        known = self.ctx.get_glossary()
        relevant = self.ctx.glossary_for(
            text if self.glossary_relevant_only else None,
            limit=self.glossary_prompt_max_entries)
        if known and len(relevant) < len(known):
            self.log(_(
                'Glossary prompt: listing {} of {} known entries '
                '(the ones chapter {} mentions).').format(
                    len(relevant), len(known), chapter.index))
        return known, ', '.join(sorted(relevant.keys())) \
            or model_text('(none)')

    def _address_blocks(self, chapter, text):
        """The ``{address}`` and ``{address_settled}`` parts of the
        report on ``chapter``: what to ask, and the forms already
        settled between the characters ``text`` names, with the author
        brief the new ones are to agree with. Both empty when
        :attr:`address_forms` is off."""
        if not self.address_forms:
            return '', ''
        ask = self._fill_placeholders(self.address_prompt, extra={
            '{max_address}': str(self.ADDRESS_MAX_ITEMS)})
        if self.read_first:
            ask += self._fill_placeholders(DEFAULT_NOVEL_BOND_PROMPT)
        pairs = self.ctx.address_for(
            chapter.index, text if self.glossary_relevant_only else None)
        settled = self.ctx.format_address(
            [(entry, None) for entry, _previous in pairs]) \
            or model_text('(none)')
        parts = ['%s\n%s' % (model_text('Forms of address already settled:'),
                              settled)]
        style = self.author_style
        if style:
            parts.append('%s\n%s' % (model_text(
                'The brief on how the book is written, which the forms of '
                'address are to agree with:'), style))
        return ask, '\n\n'.join(parts) + '\n\n'

    def _generate_context(self, chapter, source_text):
        """Report on a chapter from its source, before it is translated.

        Returns ``(summary, new_entities, new_address)``: the summary,
        the glossary entries the chapter introduces with the rendering
        each is to have, and the forms of address it settles or changes
        (see :meth:`_new_address`). What it yields is in the prompt of
        every chunk of the chapter.
        """
        max_chars = self._summary_input_budget_chars()
        src_clipped = self._head(source_text, max_chars)
        system_prompt = self._fill_placeholders(model_text(
            'You are a helpful assistant. Answer with strict JSON '
            'only.'))
        known, existing_keys = self._glossary_prompt_keys(
            chapter, src_clipped)
        address_ask, address_settled = self._address_blocks(
            chapter, src_clipped)
        user_prompt = self._compose_prompt(
            self.context_source_prompt,
            {
                '{chapter_num}': (None, str(chapter.index)),
                '{chapter_title}': (None, chapter.title or ''),
                '{existing_keys}': (
                    model_text('Already known (skip these):'),
                    existing_keys),
                '{max_entities}': (
                    None, str(self.glossary_chapter_max_entries)),
                '{address}': (None, address_ask),
                '{address_settled}': (None, address_settled),
                '{source_text}': (model_text('Source:'), src_clipped),
            },
            required=('{existing_keys}', '{source_text}'))
        label = _('summary + glossary of chapter {}, from the '
                  'source').format(chapter.index)
        try:
            response = self._translate_context_call(
                system_prompt, user_prompt, label,
                schema=self._context_schema())
        except TranslationFailed as e:
            self.log(_(
                'Summary + glossary extraction failed: {}').format(e), True)
            return '', [], []

        obj = extract_json_object(response)
        if obj and isinstance(obj.get('summary'), str):
            summary = obj['summary'].strip()
        else:
            # The object never closed: the summary is written before the
            # entity list, so it is usually there in full anyway.
            summary = extract_json_string(response, 'summary')
            obj = None
        # A missing flag is read as "part of the story": a model that
        # ignored the field is not a reason to drop a real summary.
        if obj is not None and obj.get('narrative') is False \
                and self.context_narrative_only:
            self._discard_context(chapter, summary)
            return '', [], []
        entities = self._new_entities(
            self._parse_entities(response, obj=obj), known, chapter)
        address = self._new_address(
            self._parse_address(response, obj=obj), chapter) \
            if self.address_forms else []
        if not summary.strip() and entities:
            # The reply listed the names first and was cut before the
            # summary: a chapter without one is a hole in every later
            # prompt, so the summary is asked for on its own.
            self.log(_(
                'The reply carried the glossary but no summary; asking '
                'for the summary on its own.'))
            summary = self._generate_summary(chapter, source_text)
        return self._clip_summary(summary, chapter), entities, address

    def _parse_address(self, response, obj=None):
        """Return the forms of address of a report, one per direction.

        :obj: the decoded reply, ``None`` when it never closed: then the
            items that did complete are salvaged, as for the entities.
        """
        if obj is not None:
            items = obj.get('address')
            items = items if isinstance(items, list) else []
        else:
            items = [item for item in iter_json_objects(response)
                     if item.get('speaker') and item.get('listener')]
        address = []
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            speaker = str(item.get('speaker') or '').strip()
            listener = str(item.get('listener') or '').strip()
            form = str(item.get('form') or '').strip()
            key = address_key(speaker, listener)
            if not speaker or not listener or not form \
                    or key[0] == key[1] or key in seen:
                continue
            seen.add(key)
            address.append({
                'speaker': speaker,
                'listener': listener,
                'form': form,
                'change': item.get('change') is True,
                'notes': str(item.get('notes') or '').strip(),
                'bond': str(item.get('bond') or '').strip(),
            })
        return address[:self.ADDRESS_MAX_ITEMS]

    def _new_address(self, items, chapter):
        """Judge the forms of address a report gave against the ones
        already settled, and return the entries to store.

        The first form settled for a speaker and a listener holds for
        the whole book. A report may give another one only as a change
        the story makes -- "change": true, and the moment it happens in
        the notes -- and the new form holds from this chapter on. A
        different form without that flag is a second opinion on a
        settled question and is dropped, and so is anything about a
        form the user wrote in the window. Chunks translated apart
        would otherwise each follow whichever answer they were given.
        """
        current = {
            address_key(entry['speaker'], entry['listener']): entry
            for entry, _previous in self.ctx.address_for(chapter.index)}
        added = []
        for item in items:
            entry = current.get(address_key(item['speaker'],
                                            item['listener']))
            record = {
                'speaker': item['speaker'],
                'listener': item['listener'],
                'form': item['form'],
                'since': int(chapter.index),
            }
            if item['notes']:
                record['notes'] = item['notes']
            if self.read_first and item['bond']:
                record['bond'] = item['bond']
            if entry is None:
                added.append(record)
                continue
            if entry['form'].casefold() == item['form'].casefold():
                continue
            if entry.get('user'):
                self.log(_(
                    'Forms of address: the report on chapter {} gives '
                    '"{}" for {} to {}; kept "{}", which you set.').format(
                        chapter.index, item['form'], entry['speaker'],
                        entry['listener'], entry['form']))
                continue
            if not item['change']:
                self.log(_(
                    'Forms of address: the report on chapter {} gives '
                    '"{}" for {} to {}; kept "{}", settled in chapter '
                    '{}.').format(
                        chapter.index, item['form'], entry['speaker'],
                        entry['listener'], entry['form'],
                        address_since(entry)))
                continue
            # A change keeps the names the pair was settled under, so the
            # two entries read as one history in the window.
            record['speaker'] = entry['speaker']
            record['listener'] = entry['listener']
            self.log(_(
                'Forms of address: {} to {} changes from "{}" to "{}" in '
                'chapter {}{}.').format(
                    entry['speaker'], entry['listener'], entry['form'],
                    item['form'], chapter.index,
                    ': %s' % item['notes'] if item['notes'] else ''))
            added.append(record)
        new = sum(1 for record in added
                  if address_key(record['speaker'], record['listener'])
                  not in current)
        if new:
            self.log(_(
                'Forms of address: +{} settled (chapter {}).').format(
                    new, chapter.index))
        return added
