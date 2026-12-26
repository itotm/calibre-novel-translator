"""What a translation knows about the book so far -- summaries, glossary,
forms of address, author brief, progress -- and the keys it is stored under
in the info table of the cache.
"""
import json
import re

from ..utils import uid

from .text import model_text


# Cache info keys (single source of truth).
INFO_NOVEL_SUMMARIES = 'novel_summaries'
INFO_NOVEL_GLOSSARY = 'novel_glossary'
INFO_NOVEL_PROGRESS = 'novel_progress'
INFO_NOVEL_CHAPTERS = 'novel_chapters_meta'
INFO_NOVEL_STYLE = 'novel_author_style'

# How the characters address each other, settled pair by pair (see
# ``ContextManager.address``).
INFO_NOVEL_ADDRESS = 'novel_address'
# What reading the book ahead found, chapter by chapter (see
# ``lib.novel.reading``). Kept apart from the rest because it knows more
# than the translation may.
INFO_NOVEL_READING = 'novel_reading'

# The name that stands for whoever has no entry of their own in the forms
# of address.
ANYONE = '*'

# Why there is no brief, when there is none: shown in the window where
# the brief would be, instead of an empty tab.
INFO_NOVEL_STYLE_NOTE = 'novel_author_style_note'

# The log of the last runs, kept with the book so the window can show
# it again after being closed: what the author brief answered, why a
# chapter's summary was dropped, where a run stopped.
INFO_NOVEL_LOG = 'novel_log'

# What the runs on the book cost so far -- requests, tokens, money, per
# kind of request and per provider -- and the report drawn from it.
INFO_NOVEL_USAGE = 'novel_usage'
INFO_NOVEL_REPORT = 'novel_report'

# Words of a glossary key that are worth matching on their own. Four
# characters keeps out the particles and articles ("of", "the", "van")
# that would match every chapter ever written.
_KEY_WORD_RE = re.compile(r'\w{4,}', re.UNICODE)


def _mentions(haystack, name):
    """Whether ``name`` (a glossary key) turns up in ``haystack``.

    ``haystack`` must already be casefolded. See
    :meth:`ContextManager.glossary_for` for why a multi-word name also
    matches on its longest word alone.
    """
    folded = name.casefold()
    if folded in haystack:
        return True
    words = _KEY_WORD_RE.findall(folded)
    return len(words) > 1 and max(words, key=len) in haystack


def address_key(speaker, listener):
    """What identifies one direction of a pair in
    :attr:`ContextManager.address`: the two names, whatever their case."""
    return ((speaker or '').strip().casefold(),
            (listener or '').strip().casefold())


def address_since(entry):
    try:
        return int(entry.get('since') or 0)
    except (TypeError, ValueError):
        return 0


class ContextManager:
    """Persist and expose the running context for a novel translation.

    Two pieces of context are maintained:

      * ``summaries``: an ordered list of dicts
        ``{"chapter": int, "title": str, "summary": str}``, one per chapter
        that has already been translated.
      * ``style``: a translator's brief on how the book is written,
        researched once before the first chapter (see
        ``NovelTranslator._ensure_author_style``) and reused for every
        chapter afterwards. Empty when the research is off, impossible
        or came back with nothing.
      * ``glossary``: a dict mapping the original name (source language) to
        a dict ``{"translation": str, "type": str, "notes": str}``. The type
        is a free-form label (character/place/object/other/...); the notes
        are optional. An entry written or corrected in the window also
        carries ``"user": true``: the model never changes it and the cap
        never drops it.
      * ``address``: how the characters address each other where the
        target language has more than one way to (tu and Lei, du and
        Sie, levels of politeness), as a list of dicts ``{"speaker":
        str, "listener": str, "form": str, "since": int, "notes": str}``,
        one per direction: A may say "tu" to B and hear "Lei" back. The
        names are the source-language names of the glossary. A pair has
        a second entry, with a later ``since``, only when the story
        changes the form (see ``NovelTranslator._new_address``). An
        entry written in the window carries ``"user": true`` like a
        glossary entry.

    All are serialized as JSON in the SQLite ``info`` key/value table of the
    translation cache. No schema change is required.
    """

    def __init__(self, cache, glossary_max_entries=200):
        """
        :cache: a ``TranslationCache`` instance.
        :glossary_max_entries: hard cap. When new entries would exceed it,
            oldest entries are dropped (FIFO). Set to 0 for no limit.
        """
        self.cache = cache
        self.glossary_max_entries = int(glossary_max_entries or 0)
        self.summaries = []
        self.glossary = {}
        self.address = []
        self.style = ''
        self.progress = 0

    # -- persistence -------------------------------------------------------

    def load(self):
        raw = self.cache.get_info(INFO_NOVEL_SUMMARIES)
        try:
            self.summaries = json.loads(raw) if raw else []
            if not isinstance(self.summaries, list):
                self.summaries = []
        except (ValueError, TypeError):
            self.summaries = []

        raw = self.cache.get_info(INFO_NOVEL_GLOSSARY)
        try:
            self.glossary = json.loads(raw) if raw else {}
            if not isinstance(self.glossary, dict):
                self.glossary = {}
        except (ValueError, TypeError):
            self.glossary = {}

        raw = self.cache.get_info(INFO_NOVEL_ADDRESS)
        try:
            address = json.loads(raw) if raw else []
        except (ValueError, TypeError):
            address = []
        self.address = [
            entry for entry in address if isinstance(entry, dict)] \
            if isinstance(address, list) else []

        raw = self.cache.get_info(INFO_NOVEL_STYLE)
        self.style = raw if isinstance(raw, str) else ''

        raw = self.cache.get_info(INFO_NOVEL_PROGRESS)
        try:
            self.progress = int(raw) if raw else 0
        except (ValueError, TypeError):
            self.progress = 0

        return self

    def _persist(self):
        self.cache.set_info(
            INFO_NOVEL_SUMMARIES, json.dumps(
                self.summaries, ensure_ascii=False))
        self.cache.set_info(
            INFO_NOVEL_GLOSSARY, json.dumps(
                self.glossary, ensure_ascii=False))
        self.cache.set_info(
            INFO_NOVEL_ADDRESS, json.dumps(
                self.address, ensure_ascii=False))
        self.cache.set_info(INFO_NOVEL_STYLE, self.style or '')
        self.cache.set_info(INFO_NOVEL_PROGRESS, str(self.progress))

    # -- getters -----------------------------------------------------------

    def get_progress(self):
        return self.progress

    def get_summaries(self):
        return list(self.summaries)

    def get_glossary(self):
        return dict(self.glossary)

    def get_address(self):
        return [dict(entry) for entry in self.address]

    def get_reading(self):
        """The records of the reading ahead: ``{"chapters": {index:
        record}, "settled": bool}``, a record being what the report on
        the chapter gave."""
        try:
            reading = json.loads(
                self.cache.get_info(INFO_NOVEL_READING) or '{}')
        except (ValueError, TypeError):
            reading = {}
        if not isinstance(reading, dict) \
                or not isinstance(reading.get('chapters'), dict):
            reading = {'chapters': {}}
        reading['settled'] = reading.get('settled') is True
        return reading

    def set_reading(self, reading):
        self.cache.set_info(
            INFO_NOVEL_READING, json.dumps(reading, ensure_ascii=False))

    def add_address(self, entry):
        self.address = self._merged_address([entry])
        self._persist()

    def get_style(self):
        return self.style or ''

    def set_style(self, text):
        """Store the author brief. Persisted like the rest of the context,
        so a resumed run reuses it instead of paying for the research
        again. A brief replaces any note on why there was none."""
        self.style = (text or '').strip()
        self._persist()
        if self.style:
            self.cache.set_info(INFO_NOVEL_STYLE_NOTE, '')
        return self.style

    def set_style_note(self, text):
        """Record why there is no brief, for the window to show."""
        self.cache.set_info(INFO_NOVEL_STYLE_NOTE, (text or '').strip())

    def get_style_note(self):
        raw = self.cache.get_info(INFO_NOVEL_STYLE_NOTE)
        return raw if isinstance(raw, str) else ''

    def glossary_for(self, text=None, limit=0, glossary=None):
        """Return the glossary entries that ``text`` actually mentions.

        The glossary grows with every chapter, while a chapter only needs
        the names it contains. Sending all of them costs input tokens on
        every request, and in the extraction call it does worse than
        that: faced with a list of several hundred names to skip, models
        have been observed copying the whole list back as "new" entries
        until they hit their output limit.

        Matching is a case-insensitive substring test, so inflected and
        possessive forms ("Fidelma's") and scripts that do not separate
        words still find their entry. A name of several words also
        matches on its longest word alone, because that is the form the
        prose actually uses: a chapter that never writes "Bishop
        Gelasius" in full still needs the entry when it says "Gelasius".
        The looser test can let an entry through that the chapter does
        not really name, which costs one line of prompt; the strict one
        would drop a name the chapter does use, which costs a
        mistranslation.

        :text: the chapter text -- source, translation, or both. ``None``
            means no filtering, i.e. the whole glossary.
        :limit: keep at most this many entries, the most recently learned
            ones, since the older an entry is the more chapters the model
            has already seen it in. 0 means no limit.
        """
        entries = self.glossary if glossary is None else glossary
        if text:
            haystack = text.casefold()
            entries = {
                source: entry for source, entry in entries.items()
                if source and _mentions(haystack, source)}
        limit = int(limit or 0)
        if limit and len(entries) > limit:
            entries = {
                key: entries[key] for key in list(entries)[-limit:]}
        return dict(entries)

    def address_for(self, chapter_index, text=None, address=None):
        """The form each speaker uses with each listener in chapter
        ``chapter_index``, as ``[(entry, previous)]``.

        ``entry`` is the one in force: the latest whose ``since`` is not
        past the chapter, or the first one when all are, since a form
        decided later still holds for a chapter translated again before
        it. ``previous`` is the entry it replaced when the change falls
        in this very chapter, ``None`` otherwise: the chunks before the
        moment it happens still use the old form.

        :text: when given, only the pairs whose two names it mentions
            (see :meth:`glossary_for`).
        """
        entries = self.address if address is None else address
        haystack = text.casefold() if text else None
        pairs = {}
        for entry in entries:
            speaker = (entry.get('speaker') or '').strip()
            listener = (entry.get('listener') or '').strip()
            if not speaker or not listener or not entry.get('form'):
                continue
            if haystack is not None and speaker != ANYONE and not (
                    _mentions(haystack, speaker)
                    and _mentions(haystack, listener)):
                continue
            pairs.setdefault(address_key(speaker, listener), []).append(
                entry)
        chapter_index = int(chapter_index or 0)
        result = []
        for history in pairs.values():
            history = sorted(history, key=address_since)
            reached = [e for e in history
                       if address_since(e) <= chapter_index]
            entry = reached[-1] if reached else history[0]
            previous = None
            if reached and len(reached) > 1 \
                    and address_since(entry) == chapter_index:
                previous = reached[-2]
            result.append((entry, previous))
        return result

    # -- mutation ----------------------------------------------------------

    def append_chapter(self, chapter_index, title, summary,
                       glossary_updates=None, address_updates=None):
        """Record that ``chapter_index`` was completed.

        :summary: the summary text (already in the target language).
        :glossary_updates: iterable of dicts with at least ``source`` and
            ``translation`` keys; ``type`` and ``notes`` are optional.
            Duplicates (by ``source``) update the existing entry.
        :address_updates: entries of :attr:`address`, already judged
            against the ones stored (see
            ``NovelTranslator._new_address``).
        """
        summary = (summary or '').strip()
        if summary or title:
            entry = {
                'chapter': int(chapter_index),
                'title': title or '',
                'summary': summary,
            }
            # A chapter translated a second time replaces its own entry:
            # appending would repeat it in every later prompt.
            for i, existing in enumerate(self.summaries):
                if existing.get('chapter') == entry['chapter']:
                    self.summaries[i] = entry
                    break
            else:
                self.summaries.append(entry)
        if glossary_updates:
            self._merge_glossary(glossary_updates)
        if address_updates:
            self.address = self._merged_address(address_updates)
        # Progress advances only forward.
        if chapter_index > self.progress:
            self.progress = int(chapter_index)
        self._persist()

    def _merged_glossary(self, updates):
        """A copy of the glossary with ``updates`` merged in; the stored
        glossary is left alone."""
        glossary = {key: dict(value) for key, value in self.glossary.items()}
        for item in updates:
            if not isinstance(item, dict):
                continue
            source = (item.get('source') or '').strip()
            translation = (item.get('translation') or '').strip()
            if not source or not translation:
                continue
            entry = glossary.get(source, {})
            if entry.get('user'):
                # Written in the window: the user's word stands.
                continue
            entry['translation'] = translation
            if item.get('type'):
                entry['type'] = str(item['type']).strip()
            if item.get('notes'):
                entry['notes'] = str(item['notes']).strip()
            glossary[source] = entry
        return glossary

    def _merged_address(self, updates):
        """A copy of :attr:`address` with ``updates`` in it. An entry
        for a pair and a chapter already there replaces it -- the same
        chapter reported again -- unless the user wrote that one."""
        address = [dict(entry) for entry in self.address]
        for update in updates:
            key = address_key(update['speaker'], update['listener'])
            since = address_since(update)
            for i, entry in enumerate(address):
                if address_key(entry.get('speaker'), entry.get(
                        'listener')) == key \
                        and address_since(entry) == since:
                    if not entry.get('user'):
                        address[i] = dict(update)
                    break
            else:
                address.append(dict(update))
        return address

    def replace_address(self, address):
        """Wholesale replacement: what the Address tab of the window
        saves, between runs."""
        self.address = [
            dict(entry) for entry in address
            if isinstance(entry, dict) and entry.get('speaker')
            and entry.get('listener') and entry.get('form')]
        self._persist()

    def _merge_glossary(self, updates):
        self.glossary = self._merged_glossary(updates)
        # Enforce cap (FIFO on insertion order preserved by dict). The
        # entries the user wrote are not the model's to forget.
        if self.glossary_max_entries and \
                len(self.glossary) > self.glossary_max_entries:
            overflow = len(self.glossary) - self.glossary_max_entries
            learned = [key for key, entry in self.glossary.items()
                       if not entry.get('user')]
            for key in learned[:overflow]:
                del self.glossary[key]

    def replace_glossary(self, new_glossary):
        """Wholesale replacement: what the Glossary tab of the window
        saves, between runs."""
        self.glossary = {
            k: v for k, v in new_glossary.items()
            if isinstance(v, dict) and v.get('translation')}
        self._persist()

    def reset(self):
        self.summaries = []
        self.glossary = {}
        self.address = []
        self.style = ''
        self.progress = 0
        self._persist()
        self.cache.set_info(INFO_NOVEL_STYLE_NOTE, '')
        self.cache.set_info(INFO_NOVEL_READING, '')

    def reset_progress(self):
        """Forget which chapters are done and keep everything learned
        from them, so a book can be translated again with the summaries,
        the glossary and the author brief it already has."""
        self.progress = 0
        self._persist()

    # -- context composition ----------------------------------------------

    def _format_summaries(self, summaries):
        if not summaries:
            return model_text('(none)')
        lines = []
        for s in summaries:
            title = s.get('title') or ''
            head = model_text('Chapter {n}').format(
                n=s.get('chapter', '?'))
            if title:
                head = '%s - %s' % (head, title)
            body = (s.get('summary') or '').strip()
            if body:
                lines.append('- %s: %s' % (head, body))
            else:
                lines.append('- %s' % head)
        return '\n'.join(lines)

    def _format_glossary(self, glossary):
        if not glossary:
            return model_text('(empty)')
        lines = []
        for source, entry in glossary.items():
            translation = entry.get('translation', '')
            gtype = entry.get('type', '')
            notes = entry.get('notes', '')
            extras = []
            if gtype:
                extras.append(gtype)
            if notes:
                extras.append(notes)
            suffix = ' (%s)' % ', '.join(extras) if extras else ''
            lines.append('- %s -> %s%s' % (source, translation, suffix))
        return '\n'.join(lines)

    def format_address(self, pairs):
        lines = []
        for entry, previous in pairs:
            if entry['speaker'] == ANYONE:
                line = model_text('- anyone not listed: {}').format(
                    entry['form'])
            else:
                line = '- %s -> %s: %s' % (
                    entry['speaker'], entry['listener'], entry['form'])
            notes = (entry.get('notes') or '').strip()
            if previous is not None:
                line += model_text(
                    ', from the moment this chapter changes it; {old} '
                    'before that').format(old=previous['form'])
            if notes:
                line += ' (%s)' % notes
            lines.append(line)
        return '\n'.join(lines)

    def story_parts(self, pending=None, chapter=0):
        """``(summaries, glossary, address)`` as ``chapter`` sees them,
        ``address`` being the pairs of :meth:`address_for`. ``pending``
        is that of :meth:`context_text`."""
        summaries, glossary, address = self._with_pending(pending)
        return summaries, glossary, self.address_for(chapter, address=address)

    def _with_pending(self, pending):
        """The three, with what the chapter being translated adds."""
        summaries = list(self.summaries)
        glossary, address = self.glossary, self.address
        if pending:
            entry, updates, address_updates = (tuple(pending) + (None,))[:3]
            if entry and (entry.get('summary') or '').strip():
                summaries.append(entry)
            if updates:
                glossary = self._merged_glossary(updates)
            if address_updates:
                address = self._merged_address(address_updates)
        return summaries, glossary, address

    def context_text(self, budget_tokens=4000, ratio=4.0,
                     relevant_to=None, glossary_limit=0, pending=None,
                     chapter=0):
        """Return a formatted string containing the recent summaries, the
        glossary and the forms of address, truncated to fit
        ``budget_tokens`` (approximate).

        Priority when trimming (from most to least important, i.e. dropped
        last): forms of address > glossary > most recent summaries >
        older summaries. The forms of address are a few short lines and
        are never trimmed: a chunk without them picks its own.

        :relevant_to: when given, only the glossary entries and the pairs
            this text mentions are included (see :meth:`glossary_for`).
            Trimming by budget drops glossary lines from the end, so a
            book long enough to fill the budget would otherwise lose
            exactly the names it learned most recently.
        :glossary_limit: hard cap on the number of glossary entries.
        :pending: ``(summary_entry, glossary_updates, address_updates)``
            of the chapter being translated, worked out from its source
            before its translation started: shown with the rest but not
            stored until the chapter is done.
        :chapter: the index of the chapter being translated, which says
            which form of a pair is in force (see :meth:`address_for`).
        """
        max_chars = max(200, int(budget_tokens * ratio))

        summaries, glossary, address = self._with_pending(pending)

        glossary_text = self._format_glossary(
            self.glossary_for(
                relevant_to, limit=glossary_limit, glossary=glossary))
        address_text = self.format_address(
            self.address_for(chapter, relevant_to, address=address))
        summaries_text = self._format_summaries(summaries)

        def assemble():
            text = (
                model_text('Story so far (previous chapters summary):')
                + '\n' + summaries_text + '\n\n'
                + model_text('Glossary (use these exact translations):')
                + '\n' + glossary_text)
            if address_text:
                text += '\n\n' + model_text(
                    'Forms of address (how each speaker addresses each '
                    'listener; settled for the whole book, follow them in '
                    'every line the two exchange):') + '\n' + address_text
            return text

        combined = assemble()
        if len(combined) <= max_chars:
            return combined

        # Progressively drop oldest summaries.
        while len(summaries) > 1:
            summaries = summaries[1:]
            summaries_text = self._format_summaries(summaries)
            combined = assemble()
            if len(combined) <= max_chars:
                return combined

        # Still too big: truncate glossary lines.
        glossary_lines = glossary_text.split('\n')
        while glossary_lines and len(combined) > max_chars:
            glossary_lines.pop()
            glossary_text = '\n'.join(glossary_lines) \
                or model_text('(truncated)')
            combined = assemble()
        return combined


def novel_cache_id(input_path, engine_name, target_lang, encoding=''):
    """Compute the cache id of a book.

    The upstream cache id mixed in ``merge_length``; this pipeline has no
    merge length, so the tag ``novel_v1`` stands in its place. The tag
    is part of the id of every cache written so far, and stays.
    """
    return uid(
        input_path + engine_name + target_lang + 'novel_v1'
        + (encoding or ''))
