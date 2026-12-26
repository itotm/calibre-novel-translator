"""Translating a chunk of a chapter, or several at once."""
import copy
import json
from concurrent.futures import ThreadPoolExecutor, as_completed

from calibre.utils.localization import _  # type: ignore

from .prompts import DEFAULT_NOVEL_FORMAT_RULES, DEFAULT_NOVEL_FORMAT_SOURCE
from .replies import (
    extract_json_object, iter_json_objects, renumber_reply,
    parse_tagged_response, tag_paragraphs)
from .text import model_text


load_translations()  # type: ignore


class ChunkTranslation:
    """Translates the paragraphs of a chunk, as numbered text or as JSON,
    asking again for those that do not come back.
    """

    def _translate_chunk(self, chunk_paragraphs, context_text,
                         chapter_num, chapter_title, chunk_num, total_chunks,
                         overlap_translations=None, source_context=None):
        """Dispatcher: choose between structured (JSON) and text-marker
        translation paths depending on engine capability and user config.

        The two paths implement the same contract:

            (chunk_paragraphs, ...) -> {chunk_local_index: translation}

        The dispatcher swaps them transparently; the caller
        (:meth:`_translate_chapter`) does not need to know which one was
        used. A one-shot log line at the very first invocation records
        the chosen path so the user can verify what is happening.
        """
        with self._confidence_asked(), self._reply_room(chunk_paragraphs):
            if self.plain_active:
                return self._translate_chunk_plain(
                    chunk_paragraphs, chapter_num, chunk_num, total_chunks,
                    overlap_translations=overlap_translations,
                    source_context=source_context)
            if self._structured_active():
                return self._translate_chunk_structured(
                    chunk_paragraphs, context_text,
                    chapter_num, chapter_title, chunk_num, total_chunks,
                    overlap_translations=overlap_translations,
                    source_context=source_context)
            return self._translate_chunk_markers(
                chunk_paragraphs, context_text,
                chapter_num, chapter_title, chunk_num, total_chunks,
                overlap_translations=overlap_translations,
                source_context=source_context)

    def _translate_chunk_markers(self, chunk_paragraphs, context_text,
                                 chapter_num, chapter_title, chunk_num,
                                 total_chunks, overlap_translations=None,
                                 source_context=None):
        """Translate one chunk of paragraphs, returning a dict
        ``{paragraph_index: translation}`` covering all non-ignored
        paragraphs. If the LLM misses some indices, up to 2 alignment
        retries are attempted before giving up (missing translations end
        up as ``None`` and the caller may re-run with a smaller chunk).

        :overlap_translations: optional list of already-translated
            paragraph texts from the immediately preceding chunk. When
            provided, they are shown to the LLM as narrative context
            (do NOT retranslate) so it can preserve pronouns, dialogue
            threads and stylistic continuity across chunk boundaries.
        """
        tagged, indices = tag_paragraphs(chunk_paragraphs)
        if not indices:
            return {}
        speakers = self._speakers_block(chunk_paragraphs, indices)

        # System prompt: role + languages + narrative context (summary +
        # glossary). Static per-chapter -- no formatting rules here.
        system_prompt = self._translation_system_prompt(context_text)

        # Build the user message. Order matters for the provider's prompt
        # cache: what never changes goes first -- the system prompt is
        # the same for every chunk of a chapter -- then the header, the
        # optional overlap block (already translated, for reading only)
        # and last the tagged source paragraphs.
        header = model_text('Chapter {n}: "{title}" (chunk {c}/{t})').format(
            n=chapter_num, title=chapter_title,
            c=chunk_num, t=total_chunks)

        overlap_block = self._context_block(
            overlap_translations, source_context)

        user_text = '%s\n\n%s%s\n\n%s' % (
            self._fill_placeholders(DEFAULT_NOVEL_FORMAT_RULES),
            header, overlap_block + speakers,
            self._fill_placeholders(
                DEFAULT_NOVEL_FORMAT_SOURCE, extra={'{text}': tagged}))

        chunk_label = _('chapter {} chunk {}/{}').format(
            chapter_num, chunk_num, total_chunks)
        self._request_kind = 'translation'
        response = self._translate_with_retry(
            system_prompt, user_text, label=chunk_label)
        parsed = parse_tagged_response(response, indices)
        self._log_reply_coverage(response, chunk_label, indices, parsed)
        doubted = set()
        self._check_reply(
            chunk_paragraphs, parsed, {}, doubted, chunk_label, indices)
        missing = [i for i in indices if i not in parsed]

        # Alignment retries: only ask for the missing paragraphs so the LLM
        # doesn't waste tokens re-translating the ones we already have.
        # The retry request omits the overlap block: the model has already
        # seen the surrounding context in the initial call, and repeating
        # it would just eat into the retry budget.
        for retry in range(2):
            if not missing:
                break
            batches = self._retry_batches(missing)
            self.log(
                _('Alignment retry {}: {} missing markers{}.').format(
                    retry + 1, len(missing), self._batches_note(batches)))
            self._request_kind = 'retry'
            for batch in batches:
                fixup_paras = [chunk_paragraphs[i - 1] for i in batch]
                # Re-tag using the original indices so downstream logic
                # stays consistent.
                fixup_tagged = self._retag(fixup_paras, batch)
                fixup_body = self._fill_placeholders(
                    model_text(
                        'The previous response was incomplete. Translate '
                        'only the numbered paragraphs below, every one of '
                        'them in full, keeping the exact same [N] markers '
                        'with the same numbers as given here -- whether '
                        'or not they start at 1 -- and in the same order. '
                        'Reply with the numbered paragraphs only.\n\n'
                        'Source paragraphs:\n\n{text}'),
                    extra={'{text}': fixup_tagged})
                retry_label = _('{}, alignment retry {}').format(
                    chunk_label, retry + 1)
                response = self._translate_with_retry(
                    system_prompt, fixup_body, label=retry_label)
                fixup_parsed = parse_tagged_response(response, batch)
                self._log_reply_coverage(
                    response, retry_label, batch, fixup_parsed)
                self._check_reply(
                    chunk_paragraphs, fixup_parsed, parsed, doubted,
                    retry_label, batch)
                parsed.update(fixup_parsed)
            missing = [i for i in indices if i not in parsed]

        if missing:
            self.log(
                _('Warning: {} paragraph(s) missing after retries: {}').format(
                    len(missing), missing), True)
        return parsed

    def _retry_batches(self, missing):
        """How a retry asks for ``missing``: all at once, or in two
        halves when there are more than a handful and the setting says
        so (see :attr:`retry_split`)."""
        missing = list(missing)
        if not self.retry_split or len(missing) <= 4:
            return [missing]
        half = (len(missing) + 1) // 2
        return [missing[:half], missing[half:]]

    @staticmethod
    def _batches_note(batches):
        if len(batches) <= 1:
            return ''
        return _(', asked for in {} requests').format(len(batches))

    def _retag(self, paragraphs, indices):
        """Like ``tag_paragraphs`` but forces the marker numbers to be
        exactly ``indices`` (skipping ignored paragraphs). Uses the same
        ``[N]\\ntext`` format as :func:`tag_paragraphs`.
        """
        assert len(paragraphs) == len(indices)
        parts = []
        for p, idx in zip(paragraphs, indices):
            if getattr(p, 'ignored', False):
                continue
            text = (p.original or '').strip()
            parts.append('[%d]\n%s' % (idx, text))
        return '\n\n'.join(parts)

    #: JSON Schema describing the response shape for the structured path.
    #: Kept as a class attribute so it can be reused as a stable reference
    #: across chunks (the value is constant per translation session).
    _STRUCTURED_RESPONSE_SCHEMA = {
        'type': 'object',
        'additionalProperties': False,
        'properties': {
            'paragraphs': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'additionalProperties': False,
                    'properties': {
                        'n': {'type': 'integer'},
                        'translation': {'type': 'string'},
                    },
                    'required': ['n', 'translation'],
                },
            },
        },
        'required': ['paragraphs'],
    }

    def _build_structured_payload(self, chunk_paragraphs, indices):
        """Return the JSON payload with source paragraphs to translate.

        The reply must carry ``n`` and ``translation`` only. Echoing
        ``source`` back doubles the billed output tokens for nothing --
        ``n`` is what aligns a translation with its paragraph -- and on a
        full chapter it is what pushes the answer past the model's output
        limit, truncating the JSON mid-object.
        """
        return {
            'paragraphs': [
                {
                    'n': i,
                    'source': (chunk_paragraphs[i - 1].original or '').strip(),
                }
                for i in indices
            ],
        }

    def _parse_structured_response(self, response, expected_indices):
        """Parse a JSON response and return ``{index: translation}``.

        Robust to the common LLM sloppiness:
          * responses wrapped in prose or Markdown fences (delegated to
            :func:`extract_json_object`);
          * extra fields inside each paragraph object;
          * ``n`` values as strings instead of integers;
          * missing paragraphs (caller handles via alignment retry);
          * hallucinated indices not in ``expected_indices``;
          * a reply cut off at the model's output limit, whose braces
            never balance: the entries that did complete are salvaged
            (see :func:`iter_json_objects`) so only the tail is retried.
        """
        if not response:
            return {}
        obj = extract_json_object(response)
        if obj and isinstance(obj.get('paragraphs'), list):
            items = obj['paragraphs']
            truncated = False
        else:
            # The reply never closed its braces (almost always an answer
            # cut off at the model's output limit). Recover the entries
            # that did complete instead of discarding the whole chunk.
            items = list(iter_json_objects(response))
            truncated = True

        expected = set(expected_indices)
        found = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_n = item.get('n')
            try:
                n = int(raw_n)
            except (TypeError, ValueError):
                continue
            translation = (item.get('translation') or '').strip()
            if translation:
                found[n] = translation
        result = {n: t for n, t in found.items() if n in expected}
        if not result:
            renumbered = renumber_reply(found, list(expected_indices))
            if renumbered:
                self.log(_(
                    'The reply numbered its paragraphs from 1 instead of '
                    'keeping the numbers it was given; matched them by '
                    'order.'))
                result = renumbered

        if truncated:
            missing = sorted(expected - set(result))
            self.log(_(
                'Incomplete JSON reply ({} chars): recovered {}/{} '
                'paragraph(s), missing {}. They are requested again '
                'right away, which costs one small extra call. Only if '
                'whole chapters keep coming back short is the model '
                'hitting its output limit -- lower the '
                'paragraphs-per-chunk cap then.').format(
                    len(response), len(result), len(expected),
                    missing[:10]))
        return result

    def _translate_chunk_structured(self, chunk_paragraphs, context_text,
                                    chapter_num, chapter_title, chunk_num,
                                    total_chunks, overlap_translations=None,
                                    source_context=None):
        """Translate one chunk via the engine's native JSON output.

        Contract identical to :meth:`_translate_chunk_markers` -- returns
        ``{chunk_local_index: translation}`` covering all non-ignored
        paragraphs. Alignment retries call the *marker* path as a safety
        net so we always converge on some usable output even when the
        JSON server rejects our schema.
        """
        indices = [
            i for i, p in enumerate(chunk_paragraphs, start=1)
            if not getattr(p, 'ignored', False)
        ]
        if not indices:
            return {}

        # System prompt: role + languages + narrative context (summary +
        # glossary). Same as the marker path.
        system_prompt = self._translation_system_prompt(context_text)

        # User message: header + optional overlap block + JSON schema
        # instructions + serialized payload.
        header = model_text('Chapter {n}: "{title}" (chunk {c}/{t})').format(
            n=chapter_num, title=chapter_title,
            c=chunk_num, t=total_chunks)

        overlap_block = self._context_block(
            overlap_translations, source_context)

        payload = self._build_structured_payload(chunk_paragraphs, indices)
        payload_json = json.dumps(payload, ensure_ascii=False, indent=2)

        instructions = model_text(
            'You will receive a JSON object listing numbered source '
            'paragraphs. Reply with a JSON object holding one entry per '
            'paragraph, in this exact shape:\n'
            '{"paragraphs": [{"n": 1, "translation": "..."}, '
            '{"n": 2, "translation": "..."}]}\n'
            'Each entry carries exactly two fields: "n", copied verbatim '
            'from the input, and "translation", your translation of that '
            'paragraph\'s "source". Do NOT repeat the "source" text and '
            'do not add any other field: the number is what pairs a '
            'translation with its paragraph, so the "n" of a translation '
            'is always the "n" of the entry it translates, never a count '
            'of your own. Translate every entry in full, however short or '
            'long: never shorten one or stand in for part of it with an '
            'ellipsis such as "[…]". Preserve any inline placeholder like '
            '{id_XXXXX}. Do not add, drop, or renumber paragraphs. Return '
            'ONLY the JSON object, no preamble.')

        # Order matters for the provider's prompt cache: the system
        # prompt is identical for every chunk of a chapter and these
        # instructions are identical for the whole book, so both sit
        # before anything that changes from one request to the next
        # (the chunk number in the header, the overlap, the payload).
        user_text = (
            '%s\n\n%s%s\n\nInput:\n%s'
            % (instructions, header, overlap_block
               + self._speakers_block(chunk_paragraphs, indices),
               payload_json))

        chunk_label = _('chapter {} chunk {}/{}').format(
            chapter_num, chunk_num, total_chunks)
        self._request_kind = 'translation'
        response = self._translate_with_retry_structured(
            system_prompt, user_text,
            schema=self._STRUCTURED_RESPONSE_SCHEMA, label=chunk_label)
        parsed = self._parse_structured_response(response, indices)
        self._log_reply_coverage(response, chunk_label, indices, parsed)
        doubted = set()
        self._check_reply(
            chunk_paragraphs, parsed, {}, doubted, chunk_label, indices)
        missing = [i for i in indices if i not in parsed]

        # Alignment retries (structured): ask only for the missing
        # paragraphs, still in JSON form. If two retries still fail, fall
        # back to the marker path for the remaining ones (belt and
        # suspenders).
        for retry in range(2):
            if not missing:
                break
            batches = self._retry_batches(missing)
            self.log(
                _('Structured retry {}: {} missing entries{}.').format(
                    retry + 1, len(missing), self._batches_note(batches)))
            self._request_kind = 'retry'
            for fixup_indices in batches:
                fixup_payload = self._build_structured_payload(
                    chunk_paragraphs, fixup_indices)
                fixup_json = json.dumps(
                    fixup_payload, ensure_ascii=False, indent=2)
                fixup_body = (
                    model_text(
                        'The previous JSON response was incomplete. Reply '
                        'with a JSON object translating ONLY the '
                        'paragraphs below, every one of them in full. Same '
                        'shape as before: "paragraphs" array of {"n": int, '
                        '"translation": string}, with no "source" field '
                        'and nothing else. Copy each "n" from the input as '
                        'it is, whether or not the numbers start at 1. '
                        'Return JSON only.')
                    + '\n\nInput:\n' + fixup_json)
                retry_label = _('{}, JSON retry {}').format(
                    chunk_label, retry + 1)
                response = self._translate_with_retry_structured(
                    system_prompt, fixup_body,
                    schema=self._STRUCTURED_RESPONSE_SCHEMA,
                    label=retry_label)
                fixup_parsed = self._parse_structured_response(
                    response, fixup_indices)
                self._log_reply_coverage(
                    response, retry_label, fixup_indices, fixup_parsed)
                self._check_reply(
                    chunk_paragraphs, fixup_parsed, parsed, doubted,
                    retry_label, fixup_indices)
                parsed.update(fixup_parsed)
            missing = [i for i in indices if i not in parsed]

        if missing:
            # Last-resort fallback: try the marker path for the leftover
            # paragraphs. This handles the corner case where the server
            # refuses the JSON schema on a specific input (rare).
            self.log(
                _('Structured path could not resolve {} paragraph(s); '
                  'falling back to text markers for those.').format(
                      len(missing)))
            fallback_paras = [
                chunk_paragraphs[i - 1] for i in missing]
            fallback_result = self._translate_chunk_markers(
                fallback_paras, context_text,
                chapter_num, chapter_title, chunk_num, total_chunks,
                overlap_translations=overlap_translations,
                source_context=source_context)
            # Map back to the original chunk-local indices.
            for local_i, i in enumerate(missing, start=1):
                if local_i in fallback_result:
                    parsed[i] = fallback_result[local_i]
            missing = [i for i in indices if i not in parsed]

        if missing:
            self.log(
                _('Warning: {} paragraph(s) missing after all retries: {}')
                .format(len(missing), missing), True)
        return parsed

    def _clone(self):
        """A copy of this translator for one chunk in flight: its own
        engine, because an engine swaps its prompt, its body builder
        and its reply facts per request and cannot serve two at once;
        the totals, the lock and the callbacks shared with the root.
        The engine copy is registered with the root engine so that a
        cancel (``Base.abort``) reaches the request it is reading."""
        clone = copy.copy(self)
        engine = copy.copy(self.translator)
        try:
            engine.inflight = None
            # The list of copies belongs to the root engine alone. A
            # copy made once the list existed shared it, and an abort
            # that asked each copy to abort its copies went round the
            # list without end.
            engine.clones = None
        except Exception:
            pass
        clone.translator = engine
        clone._root = self._root
        clone._request_kind = 'translation'
        root_engine = self._root.translator
        clones = getattr(root_engine, 'clones', None)
        if clones is None:
            try:
                root_engine.clones = clones = []
            except Exception:
                clones = None
        if clones is not None:
            clones.append(engine)
        return clone

    def _translate_chunks_in_flight(self, chapter, chunks, context_text,
                                    position, translations, workers,
                                    source_context):
        """Send the chunks of a chapter with up to ``workers`` requests
        at once, each on a clone (see :meth:`_clone`), and store what
        comes back on this thread as it arrives. A failure or a cancel
        in any chunk ends the chapter: the rest are not started, and
        the ones already reading are cut short through the engine."""
        total_chunks = len(chunks)
        # Anything said once per book is said here, not once per clone.
        self._structured_active()
        self._root._aborting = False
        futures = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            try:
                for c_idx, chunk in enumerate(chunks, start=1):
                    clone = self._clone()
                    futures[pool.submit(
                        clone._translate_chunk, chunk, context_text,
                        chapter.index, chapter.title, c_idx, total_chunks,
                        None, source_context(chunk))] = chunk
                for future in as_completed(futures):
                    chunk = futures[future]
                    chunk_result = future.result()
                    self._store_chunk(
                        chapter, chunk, chunk_result, position,
                        translations)
            except BaseException:
                # The flag first, so a chunk whose request is cut short
                # below reads the error as the stop it is; then the pool
                # is left to wind down, which is what closing it waits
                # for.
                self._root._aborting = True
                for future in futures:
                    future.cancel()
                abort = getattr(self.translator, 'abort', None)
                if callable(abort):
                    abort()
                raise
            finally:
                try:
                    self.translator.clones = []
                except Exception:
                    pass
