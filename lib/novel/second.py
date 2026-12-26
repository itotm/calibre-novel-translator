"""A second opinion on the paragraphs a translation is least sure of.

Two models rarely make their mistakes in the same places, and telling the
better of two translations apart is easier than finding what is wrong with
one. So the paragraphs the translator was least sure of are translated again
by another model (``novel_second_model``), and the model that reads the
chapters picks one of the two. The rest of the chapter is left alone: the
second model may be better and too slow for a whole book.
"""
import json
from contextlib import contextmanager

from calibre.utils.localization import _  # type: ignore

from ..exception import TranslationCanceled, TranslationFailed

from .plain import consecutive_runs
from .prompts import DEFAULT_NOVEL_CHOICE_PROMPT, DEFAULT_NOVEL_DOUBT_PROMPT
from .replies import extract_json_object, iter_json_objects
from .text import model_text


load_translations()  # type: ignore


# The words of a paragraph its doubt is judged on: the least certain ones.
# An average drowns one wrong word in a long paragraph of sure ones.
DOUBT_WORDS = 5


def paragraph_confidence(tokens, translations):
    """How unsure a model was of each paragraph of a reply.

    :tokens: the reply as ``[(text, logprob)]``.
    :translations: ``{number: text}``, what was read out of the reply.

    Returns ``{number: doubt}``, higher for less sure; without the
    paragraphs that are not found in the reply as they are.
    """
    text = ''.join(token for token, _logprob in tokens)
    ends, position = [], 0
    for token, _logprob in tokens:
        position += len(token)
        ends.append(position)
    result = {}
    cursor = index = 0
    for number in sorted(translations):
        # In a JSON reply the text is written with its escapes.
        for form in (translations[number], json.dumps(
                translations[number], ensure_ascii=False)[1:-1]):
            start = text.find(form, cursor)
            if start >= 0:
                break
        else:
            continue
        cursor = start + len(form)
        while index < len(ends) and ends[index] <= start:
            index += 1
        values = []
        while index < len(ends) and ends[index] <= cursor:
            values.append(tokens[index][1])
            index += 1
        if values:
            worst = sorted(values)[:DOUBT_WORDS]
            result[number] = -sum(worst) / len(worst)
    return result


class SecondOpinion:
    """Has the doubtful paragraphs of a chapter translated again and keeps
    the better version of each.
    """

    CHOICE_BATCH = 10
    DOUBT_BATCH = 20

    @staticmethod
    def _item_schema(name, value):
        return {
            'type': 'object',
            'additionalProperties': False,
            'properties': {
                'items': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'additionalProperties': False,
                        'properties': {'n': {'type': 'integer'}, name: value},
                        'required': ['n', name],
                    },
                },
            },
            'required': ['items'],
        }

    @property
    def wants_confidence(self):
        """Whether the replies of the translator are to say how sure it
        was of each word."""
        return bool(self.second_model) and self.second_pick == 'confidence' \
            and getattr(self.translator, 'gives_confidence', False)

    @contextmanager
    def _confidence_asked(self):
        """Have the requests of this block ask how sure the model is, when
        that is wanted; the others have no use for it."""
        if not self.wants_confidence or self._second_pass:
            yield
            return
        self.translator.ask_confidence = True
        try:
            yield
        finally:
            self.translator.ask_confidence = False

    def _note_confidence(self, chunk_paragraphs, parsed):
        """Take down how sure the translator was of the paragraphs of the
        reply that just came."""
        if not self.wants_confidence or self._second_pass:
            return
        tokens = getattr(self.translator, 'last_confidence', None)
        if not tokens or not parsed:
            return
        doubts = paragraph_confidence(tokens, parsed)
        with self._lock:
            for number, doubt in doubts.items():
                self._root._doubts[chunk_paragraphs[number - 1].id] = doubt

    def _ask_items(self, prompt, label, name, value):
        """One request to the model that reads the chapters whose reply is
        a list of numbered items; ``{n: item[name]}``."""
        try:
            response = self._translate_context_call(
                model_text('Answer with strict JSON only.'), prompt, label,
                schema=self._item_schema(name, value), judgement=True)
        except TranslationFailed as e:
            self.log(_('{} failed: {}').format(label, e), True)
            return {}
        answer = extract_json_object(response) or {}
        items = answer.get('items')
        if not isinstance(items, list):
            items = list(iter_json_objects(response))
        result = {}
        for item in items:
            try:
                result[int(item['n'])] = item[name]
            except (KeyError, TypeError, ValueError):
                continue
        return result

    def _read_doubts(self, chapter, sources, translations):
        """Have the model that reads the chapters say how likely each
        translation is to be wrong, from 0 to 9."""
        numbers = sorted(translations)
        doubts = {}
        for start in range(0, len(numbers), self.DOUBT_BATCH):
            batch = numbers[start:start + self.DOUBT_BATCH]
            prompt = self._compose_prompt(DEFAULT_NOVEL_DOUBT_PROMPT, {
                '{text}': (None, '\n\n'.join(
                    '[%d]\n<slang>: %s\n<tlang>: %s' % (
                        n, sources[n], translations[n]) for n in batch))})
            found = self._ask_items(
                self._fill_placeholders(prompt),
                _('doubts about chapter {}').format(chapter.index),
                'doubt', {'type': 'integer'})
            for number in batch:
                try:
                    doubts[number] = float(found.get(number, 0))
                except (TypeError, ValueError):
                    continue
        return doubts

    def _doubtful(self, sources, doubts):
        """The numbers to translate again: the most doubtful ones, up to
        :attr:`second_share` percent of the text."""
        room = sum(map(len, sources.values())) * self.second_share / 100.0
        chosen = []
        for number in sorted(doubts, key=lambda n: (-doubts[n], n)):
            if doubts[number] <= 0:
                break
            size = len(sources[number])
            if size <= room:
                chosen.append(number)
                room -= size
        return sorted(chosen)

    def _second_opinion(self, chapter, context_text, position, translations):
        """Translate the doubtful paragraphs of ``chapter`` again and store
        those that come out better."""
        if not self.second_model:
            return
        paragraphs = {
            position[p.id]: p for p in chapter.paragraphs
            if not p.ignored and position[p.id] in translations}
        sources = {n: (p.original or '').strip()
                   for n, p in paragraphs.items()}
        sources = {n: text for n, text in sources.items() if text}
        doubts = {}
        if self.wants_confidence:
            doubts = {n: self._doubts[paragraphs[n].id] for n in sources
                      if paragraphs[n].id in self._doubts}
            if not doubts:
                self.log(_(
                    'Second opinion: the server does not say how sure the '
                    'model was of its words; the model that reads the '
                    'chapters is asked for its doubts instead.'))
        if not doubts:
            doubts = self._read_doubts(
                chapter, sources, {n: translations[n] for n in sources})
        chosen = self._doubtful(sources, doubts)
        if not chosen:
            return
        self.log(_(
            'Second opinion: {} of {} paragraphs go to {}.').format(
                len(chosen), len(sources), self.second_model))
        others = {}
        self._second_pass = True
        try:
            with self._engine_as(
                    self.second_model,
                    self._cfg('novel_second_temperature')):
                for run in self._second_runs(chosen, sources):
                    if self.cancel_request():
                        raise TranslationCanceled(_('Translation canceled.'))
                    before = [translations[n] for n in sorted(translations)
                              if n < run[0]][-max(1, self.overlap_paragraphs):]
                    found = self._translate_chunk(
                        [paragraphs[n] for n in run], context_text,
                        chapter.index, chapter.title, 1, 1,
                        overlap_translations=before)
                    for local, number in enumerate(run, start=1):
                        if found.get(local):
                            others[number] = found[local]
        except TranslationFailed as e:
            # The chapter is translated: a second model that is not there
            # is no reason to stop the book.
            self.log(_('Second opinion failed: {}').format(e), True)
        finally:
            self._second_pass = False
        others = {n: text for n, text in others.items()
                  if text.strip() != translations[n].strip()}
        better = self._choose(chapter, sources, translations, others)
        for number in better:
            translations[number] = others[number]
        self._store_chapter(chapter, translations, positions=set(better))
        self.log(_(
            'Second opinion: {} of {} paragraphs replaced.').format(
                len(better), len(chosen)))

    def _second_runs(self, chosen, sources):
        """``chosen`` as passages of neighbours, none longer than a chunk
        may be."""
        limit = self.max_paragraphs_per_chunk or len(chosen)
        runs = []
        for run in consecutive_runs(chosen):
            runs += [run[i:i + limit] for i in range(0, len(run), limit)]
        return runs

    def _choose(self, chapter, sources, translations, others):
        """The numbers whose second translation is the better one."""
        numbers = sorted(others)
        better = []
        for start in range(0, len(numbers), self.CHOICE_BATCH):
            batch = numbers[start:start + self.CHOICE_BATCH]
            parts = []
            for place, number in enumerate(batch):
                # The two change places from one paragraph to the next: a
                # model inclined to the first one it reads favours neither.
                pair = [translations[number], others[number]]
                if place % 2:
                    pair.reverse()
                parts.append('[%d]\n<slang>: %s\nA: %s\nB: %s' % (
                    number, sources[number], *pair))
            prompt = self._compose_prompt(DEFAULT_NOVEL_CHOICE_PROMPT, {
                '{notes}': (None, self._choice_notes(chapter, batch)),
                '{text}': (None, '\n\n'.join(parts))})
            found = self._ask_items(
                self._fill_placeholders(prompt),
                _('choice in chapter {}').format(chapter.index),
                'best', {'type': 'string', 'enum': ['A', 'B']})
            for place, number in enumerate(batch):
                best = str(found.get(number, '')).strip().upper()[:1]
                if best == ('A' if place % 2 else 'B'):
                    better.append(number)
        return better

    def _choice_notes(self, chapter, numbers):
        """Who speaks in the paragraphs to choose among, and the form of
        address each is to use."""
        notes = self._speech_notes(
            (n, chapter.paragraphs[n - 1]) for n in numbers)
        return '%s\n%s\n\n' % (model_text(
            'Who is speaking, by paragraph number, and the form of address '
            'the translation is to use:'), notes) if notes else ''
