"""Reading the book before translating it.

Translated as it is read, a book settles its forms of address on the first
page two characters share, and cannot take the choice back when the pages
after show it wrong. With ``novel_read_first`` every chapter is reported on
first, and the forms of address are judged once, on the whole book, before
the first line is translated. Nobody has to look at the result.

What the reading learns must not leak into the translation: a translator
told on page ten who the murderer is lets it show in a pronoun. Asking the
model to be discreet is not enough, so what a chapter reveals is kept in the
record of that chapter, and is handed over only when that chapter is the one
being translated. All that travels backwards is a form of address, one word.
"""
from calibre.utils.localization import _  # type: ignore

from ..exception import TranslationCanceled, TranslationFailed

from .chapters import title_matches
from .context import ANYONE, address_key, ContextManager
from .dialogue import has_speech
from .prompts import (
    DEFAULT_NOVEL_PERIOD_PROMPT, DEFAULT_NOVEL_SETTLE_PROMPT,
    DEFAULT_NOVEL_SPEAKERS_PROMPT)
from .replies import extract_json_object, iter_json_objects
from .text import model_text


load_translations()  # type: ignore


def pair_form(forms, speaker, listener, default=None):
    """The entry of ``forms`` for two people, who may be there by a
    longer or a shorter name ("Colton", "John Colton"). A name that could
    be of two people is of neither."""
    exact = forms.get(address_key(speaker, listener))
    if exact is not None:
        return exact

    def same(one, other):
        one, other = set(one.split()), set(other.split())
        return bool(one and other) and (one <= other or other <= one)
    wanted = address_key(speaker, listener)
    found = [entry for key, entry in forms.items()
             if same(key[0], wanted[0]) and same(key[1], wanted[1])]
    return found[0] if len(found) == 1 else default


class _Memory:
    """Where the context of the reading lives: nowhere."""

    def __init__(self):
        self.info = {}

    def get_info(self, key):
        return self.info.get(key)

    def set_info(self, key, value):
        self.info[key] = value


class BookReading:
    """Reads the chapters ahead, judges the forms of address on all of
    them, and says who is speaking to whom in a chapter.
    """

    # How many pairs one request judges, and how long a form may be: it
    # is a pronoun or the name of a level of politeness, and a sentence in
    # its place would carry something of the story.
    SETTLE_BATCH = 80
    FORM_MAX_CHARS = 40

    # Paragraphs of dialogue in one request on who is speaking.
    SPEAKERS_BATCH = 40

    _PERIOD_SCHEMA = {
        'type': 'object',
        'additionalProperties': False,
        'properties': {
            # Written down first, these two are what the forms are
            # decided from. Asked for the polite form at once, a model
            # gives the one of today whatever the period.
            'period': {'type': 'string'},
            'options': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'additionalProperties': False,
                    'properties': {
                        'form': {'type': 'string'},
                        'suits': {'type': 'string'},
                    },
                    'required': ['form', 'suits'],
                },
            },
            'polite': {'type': 'string'},
            'familiar': {'type': 'string'},
        },
        'required': ['period', 'options', 'polite', 'familiar'],
    }

    _SETTLE_SCHEMA = {
        'type': 'object',
        'additionalProperties': False,
        'properties': {
            'address': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'additionalProperties': False,
                    'properties': {
                        'n': {'type': 'integer'},
                        'form': {'type': 'string'},
                    },
                    'required': ['n', 'form'],
                },
            },
        },
        'required': ['address'],
    }

    _SPEAKERS_SCHEMA = {
        'type': 'object',
        'additionalProperties': False,
        'properties': {
            'speech': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'additionalProperties': False,
                    'properties': {
                        'n': {'type': 'integer'},
                        'speaker': {'type': 'string'},
                        'listener': {'type': 'string'},
                    },
                    'required': ['n', 'speaker', 'listener'],
                },
            },
        },
        'required': ['speech'],
    }

    # -- the whole book ----------------------------------------------------

    def _read_ahead(self, chapters):
        """Report on every one of ``chapters`` that has no record yet and
        settle the forms of address. The records are stored one by one,
        so a run stopped halfway takes up the reading where it was."""
        if not self.read_first:
            return
        reading = self.ctx.get_reading()
        records = reading['chapters']
        todo = [chapter for chapter in chapters
                if str(chapter.index) not in records
                and self._worth_reading(chapter)]
        if not todo and (reading['settled'] or not records):
            return
        self.log(_(
            'Reading the book first: {} chapter(s) to read before the '
            'translation starts.').format(len(todo)))
        # The reading gathers what it learns in a context of its own.
        # The one the translation draws on must not know more than the
        # chapters already translated.
        book, own = self._reading_context(records), self.ctx
        done = 0
        for chapter in todo:
            if self.cancel_request():
                raise TranslationCanceled(_('Translation canceled.'))
            self.progress(0, _('Reading chapter {} ({} of {})...').format(
                chapter.index, done + 1, len(todo)))
            source = self._build_source_chapter_text(chapter.paragraphs)
            self._chapter_is_narrative = True
            self.ctx = book
            try:
                summary, glossary, address = self._generate_context(
                    chapter, source)
            finally:
                self.ctx = own
            done += 1
            if self._chapter_is_narrative and not summary:
                # The request failed: asked again when the chapter is
                # translated.
                continue
            record = {
                'narrative': self._chapter_is_narrative,
                'summary': summary,
                'glossary': glossary,
                'address': address,
            }
            records[str(chapter.index)] = record
            book.append_chapter(
                chapter.index, chapter.title, summary, glossary, address)
            reading['settled'] = False
            own.set_reading(reading)
        if self.address_forms and not reading['settled']:
            self._settle_address(reading)
            own.set_reading(reading)
        self.log(_('The book is read.'))

    def _worth_reading(self, chapter):
        if not chapter.translatable_paragraphs() \
                or title_matches(chapter.title, self.untranslated_titles) \
                or title_matches(chapter.title, self.front_matter_titles):
            return False
        return self._context_wanted(
            chapter, self._build_source_chapter_text(chapter.paragraphs),
            quiet=True)

    def _reading_context(self, records):
        """A context with what the chapters read so far add to the one
        the translation has."""
        book = ContextManager(_Memory(), 0)
        book.glossary = self.ctx.get_glossary()
        book.address = self.ctx.get_address()
        for index in sorted(records, key=int):
            record = records[index]
            book.append_chapter(
                int(index), '', record.get('summary'),
                record.get('glossary'), record.get('address'))
        return book

    def _settle_address(self, reading):
        """Judge the forms of address on the whole book.

        A reading of one chapter notes the form of today, and often the
        same one for everybody. Which forms suit the period is asked
        first, and then which of the two each pair uses, from what the
        readings say the two are to each other. A change the story makes
        is judged like a pair and stays in its chapter. Only the forms
        are read in the answers."""
        # Those the user settled, or the chapters already translated
        # settled, are not up for discussion: they are shown as they are.
        fixed = {address_key(entry.get('speaker'), entry.get('listener')):
                 entry for entry in self.ctx.get_address()}
        entries, met, names = [], set(), set()
        for record in reading['chapters'].values():
            for entry in record.get('address') or ():
                key = address_key(entry['speaker'], entry['listener'])
                if key in fixed:
                    continue
                line = '%s -> %s' % (entry['speaker'], entry['listener'])
                about = entry.get('bond') or entry.get('notes')
                if key in met:
                    line += model_text(', later')
                if about:
                    line += ' (%s)' % about
                met.add(key)
                names.update(key)
                entries.append((entry, line))
        if (ANYONE, ANYONE) in fixed and not entries:
            reading['settled'] = True
            return
        none = model_text('(none)')
        opening = self._opening_summary(reading)
        try:
            answer = self._ask_forms(
                DEFAULT_NOVEL_PERIOD_PROMPT, self._PERIOD_SCHEMA, {
                    '{style}': self.author_style or none,
                    '{opening}': opening,
                    '{fixed}': '\n'.join('- %s -> %s: %s' % (
                        entry.get('speaker'), entry.get('listener'),
                        entry.get('form')) for entry in fixed.values())
                    or none})
            polite = self._form(answer.get('polite'))
            familiar = self._form(answer.get('familiar'))
            if polite and familiar:
                self._settle_pairs(
                    entries, polite, familiar, opening,
                    self._who_they_are(reading, names) or none)
        except TranslationFailed as e:
            self.log(_(
                'The forms of address could not be judged on the whole '
                'book: {}. The ones of each chapter are used.').format(e),
                True)
            return
        if polite and (ANYONE, ANYONE) not in fixed:
            self.ctx.add_address({
                'speaker': ANYONE, 'listener': ANYONE, 'form': polite,
                'since': 0})
        reading['settled'] = True
        self.log(_(
            'Forms of address judged on the whole book: {} pair(s), '
            'polite "{}", familiar "{}".').format(
                len(met), polite or '—', familiar or '—'))

    def _settle_pairs(self, entries, polite, familiar, opening, people):
        """Give each of ``entries``, ``[(entry, line)]``, one of the two
        forms. One the answer leaves out, or gives another form, takes
        the polite one: kept as the reading noted it, it could be a third
        form in the book."""
        forms = {form.casefold(): form for form in (familiar, polite)}
        for start in range(0, len(entries), self.SETTLE_BATCH):
            batch = entries[start:start + self.SETTLE_BATCH]
            answer = self._ask_forms(
                DEFAULT_NOVEL_SETTLE_PROMPT, self._SETTLE_SCHEMA, {
                    '{polite}': polite, '{familiar}': familiar,
                    '{people}': people, '{opening}': opening,
                    '{pairs}': '\n'.join(
                        '%d. %s' % (number, line) for number, (_e, line)
                        in enumerate(batch, start=1))})
            items = answer.get('address')
            given = {}
            for item in items if isinstance(items, list) else ():
                if isinstance(item, dict):
                    given[str(item.get('n'))] = self._form(item.get('form'))
            for number, (entry, _line) in enumerate(batch, start=1):
                entry['form'] = forms.get(
                    given.get(str(number), '').casefold(), polite)

    def _ask_forms(self, prompt, schema, values):
        return extract_json_object(self._translate_context_call(
            model_text('Answer with strict JSON only.'),
            self._compose_prompt(prompt, {
                name: (None, value) for name, value in values.items()}),
            _('forms of address of the whole book'),
            schema=schema)) or {}

    def _who_they_are(self, reading, names):
        """The notes of the glossary on the people in ``names``."""
        people = {}
        for record in reading['chapters'].values():
            for entity in record.get('glossary') or ():
                name, notes = entity.get('source'), entity.get('notes')
                if name and notes and address_key(name, name)[0] in names:
                    people.setdefault(name, notes)
        return '\n'.join('- %s: %s' % item for item in people.items())

    def _form(self, value):
        """A form of address as a model gave it, or '' when it is no
        form but a remark."""
        form = str(value or '').strip().strip('."\'').strip()
        return form if len(form) <= self.FORM_MAX_CHARS else ''

    def _opening_summary(self, reading):
        for index in sorted(reading['chapters'], key=int):
            record = reading['chapters'][index]
            if record.get('narrative') and record.get('summary'):
                return record['summary']
        return model_text('(none)')

    def _record_of(self, chapter):
        """What the reading has on ``chapter``, None when it has nothing."""
        if not self.read_first:
            return None
        return self.ctx.get_reading()['chapters'].get(str(chapter.index))

    # -- who is speaking ---------------------------------------------------

    def _find_speakers(self, chapter):
        """Ask who speaks to whom in the lines of dialogue of ``chapter``.

        Returns ``{paragraph id: (speaker, listener)}``. A paragraph of
        dialogue often names nobody: the model that translates it in a
        chunk of its own has to guess, and guesses the pronoun with it.
        """
        paragraphs = [p for p in chapter.paragraphs
                      if not p.ignored and (p.original or '').strip()]
        spoken = [i for i, p in enumerate(paragraphs, start=1)
                  if has_speech(p.original)]
        found = {}
        for start in range(0, len(spoken), self.SPEAKERS_BATCH):
            wanted = spoken[start:start + self.SPEAKERS_BATCH]
            # From a few paragraphs before the first line asked for: who
            # is in the room is said there.
            first = max(1, wanted[0] - 6)
            text = '\n\n'.join(
                '[%d]\n%s' % (i, (paragraphs[i - 1].original or '').strip())
                for i in range(first, wanted[-1] + 1))
            names = sorted(self.ctx.glossary_for(
                text, glossary=self._story_parts[1]))
            prompt = self._compose_prompt(DEFAULT_NOVEL_SPEAKERS_PROMPT, {
                '{names}': (None, ', '.join(names) or model_text('(none)')),
                '{wanted}': (None, ', '.join(map(str, wanted))),
                '{text}': (None, text),
            })
            try:
                response = self._translate_context_call(
                    model_text('Answer with strict JSON only.'), prompt,
                    _('who speaks in chapter {}').format(chapter.index),
                    schema=self._SPEAKERS_SCHEMA, judgement=True)
            except TranslationFailed as e:
                self.log(_('Who speaks to whom was not found: {}').format(
                    e), True)
                continue
            answer = extract_json_object(response) or {}
            items = answer.get('speech')
            if not isinstance(items, list):
                items = list(iter_json_objects(response))
            for item in items:
                if not isinstance(item, dict):
                    continue
                try:
                    number = int(item.get('n'))
                except (TypeError, ValueError):
                    continue
                speaker = str(item.get('speaker') or '').strip()
                listener = str(item.get('listener') or '').strip()
                if number in wanted and speaker:
                    found[paragraphs[number - 1].id] = (speaker, listener)
        self.log(_(
            'Who speaks to whom: found for {} of {} paragraphs of '
            'dialogue.').format(len(found), len(spoken)))
        return found

    def _forms_read(self):
        """The first form of each pair in the whole reading. Two people
        who speak in a chapter whose report left them out are given it
        from a later one: the pronoun, and nothing else of that chapter."""
        forms = {}
        if self.read_first:
            records = self.ctx.get_reading()['chapters']
            for index in sorted(records, key=int):
                for entry in records[index].get('address') or ():
                    forms.setdefault(address_key(
                        entry['speaker'], entry['listener']), entry['form'])
        return forms

    def _speech_notes(self, numbered):
        """The lines that tell a translator who is speaking, for the
        ``(number, paragraph)`` of a request; '' when nothing is known."""
        speech = self._speech
        if not speech:
            return ''
        address = self._story_parts[2]
        forms = {address_key(entry['speaker'], entry['listener']): (
            entry['form'], previous) for entry, previous in address}
        anyone = forms.get((ANYONE, ANYONE), ('', None))
        later = self._forms_read()
        notes = []
        for number, paragraph in numbered:
            who = speech.get(paragraph.id)
            if not who:
                continue
            speaker, listener = who
            if not listener:
                notes.append('[%d] %s' % (number, speaker))
                continue
            form, previous = pair_form(forms, speaker, listener) or (
                pair_form(later, speaker, listener), None)
            if not form:
                form, previous = anyone
            note = model_text('[{n}] {speaker} to {listener}').format(
                n=number, speaker=speaker, listener=listener)
            # In the chapter where a form changes, which of the two holds
            # depends on the line: the forms of address say when.
            if form and previous is None:
                note += ': %s' % form
            notes.append(note)
        return '; '.join(notes)
