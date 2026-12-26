import json
import re
import unittest

from ...lib.novel.chapters import Chapter
from ...lib.novel.context import address_key, ANYONE, ContextManager
from ...lib.novel.dialogue import has_speech
from ...lib.novel.reading import pair_form
from ...lib.novel.translator import NovelTranslator
from .test_novel import (
    _echo_markers_as_json, make_paragraph, StructuredEngine)


class FakeCache:
    def __init__(self):
        self.info = {}

    def get_info(self, key):
        return self.info.get(key)

    def set_info(self, key, value):
        self.info[key] = value

    def update_paragraphs(self, paragraphs):
        pass


def chapter(index, *texts):
    return Chapter(index, 'Chapter %d' % index, ['p%d' % index], [
        make_paragraph(index * 100 + i, text)
        for i, text in enumerate(texts)])


ADDRESS = {'speaker': 'Anne', 'listener': 'Paul', 'form': 'Lei',
           'change': False, 'notes': 'the abbot of the priory'}


class Model:
    """Answers each kind of request, and keeps what it was asked."""

    def __init__(self, reports, settled=None, speech=()):
        self.reports = reports
        self.settled = settled or {
            'polite': 'voi', 'familiar': 'tu', 'address': [
                {'n': 1, 'form': 'voi'}, {'n': 2, 'form': 'tu'}]}
        self.speech = speech
        self.asked = []

    def __call__(self, text, prompt):
        found = re.search(r'^Chapter (\d+): "', text, re.M)
        if 'Before it is translated, report on it' in text:
            self.asked.append(('report', int(found[1]), text))
            return json.dumps(self.reports[int(found[1])])
        if 'Settle its forms of address' in text:
            self.asked.append(('period', 0, text))
            return json.dumps(self.settled)
        if 'Its forms of address are settled' in text:
            self.asked.append(('settle', 0, text))
            return json.dumps(self.settled)
        if 'say who is speaking' in text:
            self.asked.append(('speech', 0, text))
            return json.dumps({'speech': list(self.speech)})
        self.asked.append(('chunk', 0, prompt + '\n' + text))
        if 'Input:' in text:
            return _echo_markers_as_json(text)
        if '[Source Text]' in text:
            return re.search(
                r'\[Source Text\]\n(.*?)\n\n\[Translation Tasks\]', text,
                re.S)[1]
        return '\n\n'.join(
            '[%s]\n%s (IT)' % (n, t) for n, t in re.findall(
                r'^\[(\d+)\]\n(.+)$', text, re.M))

    def kinds(self):
        return [kind for kind, _index, _text in self.asked]

    def texts(self, wanted):
        return [text for kind, _index, text in self.asked if kind == wanted]


def report(summary, name=None, address=(), notes=''):
    return {
        'narrative': True, 'summary': summary, 'address': list(address),
        'entities': [{'source': name, 'translation': name,
                      'type': 'character', 'notes': notes}] if name else []}


class ReadingCase(unittest.TestCase):
    def setUp(self):
        self.cache = FakeCache()
        self.lines = []
        self.chapters = [
            chapter(1, 'Anne met Paul. ' * 5, '“Good day,” said Anne.'),
            chapter(2, 'Anne spoke to Paul. ' * 5, '“Go,” he said.')]
        self.model = Model({
            1: report('First.', 'Anne', [dict(ADDRESS)]),
            2: report('Paul is the murderer.', 'Paul', [
                dict(ADDRESS, form='tu', change=True, notes='they marry')],
                'unmasked')})

    def translator(self, **config):
        config = {'novel_author_style': 'off', 'novel_read_first': True,
                  'novel_min_chars_for_context': 10,
                  'novel_structured_output': 'off',
                  'novel_skip_context_last_chapter': False, **config}
        self.ctx = ContextManager(self.cache).load()
        translator = NovelTranslator(
            StructuredEngine(self.model), self.chapters, self.ctx, self.cache,
            config=config)
        translator.set_logging(
            lambda text, error=False: self.lines.append(text))
        translator._wait = lambda seconds: None
        return translator


class TestReadFirst(ReadingCase):
    def test_every_chapter_is_read_before_the_first_is_translated(self):
        self.translator().run()
        self.assertEqual(
            ['report', 'report', 'period', 'settle', 'chunk', 'chunk'],
            self.model.kinds())

    def test_a_chapter_is_told_nothing_of_the_later_ones(self):
        self.translator().run()
        first, second = self.model.texts('chunk')
        self.assertIn('First.', first)
        for secret in ('murderer', 'unmasked', 'they marry'):
            self.assertNotIn(secret, first)
        self.assertIn('murderer', second)

    def test_the_forms_judged_on_the_whole_book_hold_from_the_start(self):
        self.translator().run()
        first, second = self.model.texts('chunk')
        self.assertIn('Anne -> Paul: voi', first)
        self.assertIn('anyone not listed: voi', first)
        self.assertNotIn('Lei', first)
        # The change stays in the chapter where it happens.
        self.assertIn('Anne -> Paul: tu', second)

    def test_a_remark_in_the_place_of_a_form_is_not_taken(self):
        self.model.settled = {
            'polite': 'voi, until the abbot turns out to be the murderer '
            'in the last chapter', 'familiar': 'tu', 'address': []}
        self.translator().run()
        first = self.model.texts('chunk')[0]
        self.assertIn('Anne -> Paul: Lei', first)
        self.assertNotIn('anyone not listed', first)
        self.assertEqual([], self.model.texts('settle'))

    def test_a_pair_never_keeps_a_third_form(self):
        self.model.settled = {
            'polite': 'voi', 'familiar': 'tu', 'address': [
                {'n': 1, 'form': 'Your Grace'}, 'x', {'n': 9, 'form': 'tu'}]}
        self.translator().run()
        self.assertIn('Anne -> Paul: voi', self.model.texts('chunk')[0])

    def test_the_pairs_are_judged_on_what_the_two_are(self):
        self.model.reports[1]['address'][0]['bond'] = 'close friend'
        self.model.settled = {
            'polite': 'voi', 'familiar': 'thou', 'address': [
                {'n': 1, 'form': 'thou'}, {'n': 2, 'form': 'voi'}]}
        self.translator().run()
        self.assertIn('"bond"', self.model.texts('report')[0])
        for asked in self.model.texts('period') + self.model.texts('settle'):
            # Shown the form of the reading, a model repeats it.
            self.assertNotIn('Lei', asked)
        asked = self.model.texts('settle')[0]
        self.assertIn('- Paul: unmasked', asked)
        self.assertTrue(asked.endswith(
            '1. Anne -> Paul (close friend)\n'
            '2. Anne -> Paul, later (they marry)'))
        first, second = self.model.texts('chunk')
        self.assertIn('Anne -> Paul: thou', first)
        self.assertNotIn('friend', first)
        self.assertNotIn('unmasked', first)
        self.assertIn('Anne -> Paul: voi', second)

    def test_what_the_user_wrote_stands(self):
        self.cache.info['novel_address'] = json.dumps([
            {'speaker': 'Anne', 'listener': 'Paul', 'form': 'tu',
             'since': 1, 'user': True},
            {'speaker': ANYONE, 'listener': ANYONE, 'form': 'Lei',
             'since': 0, 'user': True}])
        self.translator().run()
        first = self.model.texts('chunk')[0]
        self.assertIn('Anne -> Paul: tu', first)
        self.assertIn('anyone not listed: Lei', first)

    def test_a_stopped_reading_goes_on_where_it_was(self):
        translator = self.translator()
        translator._read_ahead(self.chapters[:1])
        self.assertEqual(['report', 'period', 'settle'], self.model.kinds())
        self.translator().run()
        self.assertEqual(
            ['report', 'period', 'settle', 'report', 'period', 'settle',
             'chunk', 'chunk'],
            self.model.kinds())
        self.translator()._read_ahead(self.chapters)
        self.assertEqual(8, len(self.model.asked))

    def test_off_nothing_is_read_ahead(self):
        self.translator(novel_read_first=False).run()
        self.assertEqual(
            ['report', 'chunk', 'report', 'chunk'], self.model.kinds())
        self.assertNotIn('novel_reading', self.cache.info)
        self.assertNotIn('"bond"', self.model.texts('report')[0])

    def test_starting_over_forgets_the_reading(self):
        self.translator().run()
        self.ctx.reset()
        self.assertEqual({}, self.ctx.get_reading()['chapters'])


class TestSpeakers(ReadingCase):
    def setUp(self):
        super().setUp()
        self.model.speech = [
            {'n': 2, 'speaker': 'Anne', 'listener': 'Paul'},
            {'n': 1, 'speaker': 'Nobody', 'listener': ''},
            {'n': 'x', 'speaker': 'Anne', 'listener': 'Paul'}]

    def test_the_translator_is_told_who_speaks(self):
        self.translator(novel_find_speakers=True).run()
        first, second = self.model.texts('chunk')
        self.assertIn('[2] Anne to Paul: voi', first)
        self.assertNotIn('Nobody', first)
        # Which of the two forms holds depends on the line, there.
        self.assertIn('[2] Anne to Paul\n', second + '\n')

    def test_the_other_two_requests_carry_it_too(self):
        for config in ({'novel_structured_output': 'force'},
                       {'novel_request_format': 'hy_mt'}):
            translator = self.translator(**config)
            paragraphs = self.chapters[0].paragraphs
            translator._speech = {paragraphs[1].id: ('Anne', 'Paul')}
            translator._story_parts = ([], {}, [
                ({'speaker': ANYONE, 'listener': ANYONE, 'form': 'voi'},
                 None)])
            self.model.asked = []
            translator._translate_chunk(paragraphs, '', 1, 'One', 1, 1)
            self.assertIn('[2] Anne to Paul: voi', self.model.asked[0][2])

    def test_two_who_speak_take_the_form_of_a_later_report(self):
        # Paul never has a form for Anne in the first chapter's report.
        self.model.speech = [{'n': 2, 'speaker': 'Paul', 'listener': 'Anne'}]
        self.model.reports[2]['address'].append({
            'speaker': 'Paul', 'listener': 'Anne', 'form': 'tu',
            'change': False, 'notes': 'married now'})
        self.model.settled = {
            'polite': 'voi', 'familiar': 'tu', 'address': [
                {'n': 1, 'form': 'voi'}, {'n': 2, 'form': 'voi'},
                {'n': 3, 'form': 'tu'}]}
        self.translator(novel_find_speakers=True).run()
        first = self.model.texts('chunk')[0]
        self.assertIn('[2] Paul to Anne: tu', first)
        self.assertNotIn('married', first)

    def test_pair_form(self):
        forms = {address_key(*pair): pair for pair in (
            ('Carter', 'Thornton'), ('Edward Miller', 'Paul'),
            ('Katherine Miller', 'Paul'))}
        self.assertEqual(
            ('Carter', 'Thornton'),
            pair_form(forms, 'John Carter', 'Matthew Thornton'))
        self.assertIsNone(pair_form(forms, 'Miller', 'Paul'))
        self.assertIsNone(pair_form(forms, 'Thornton', 'Carter'))

    def test_has_speech(self):
        for text in ('“Go,” he said.', '— Go.', "'Go,' he said.",
                     "He said 'go'.", '«Go»'):
            self.assertTrue(has_speech(text), text)
        for text in ("Paul's hat didn't fit.", 'It rained - a lot.', '',
                     "The monks' beds."):
            self.assertFalse(has_speech(text), text)
