import json
import re
import unittest
from unittest.mock import Mock

from ...engines.openai import ChatgptTranslate
from ...lib.exception import TranslationFailed
from ...lib.novel.chapters import Chapter
from ...lib.novel.context import ContextManager
from ...lib.novel.dialogue import dialogue_convention_style, dialogue_task
from ...lib.novel.plain import (
    consecutive_runs, named_in, split_plain_reply)
from ...lib.novel.replies import drop_stray_quote
from ...lib.novel.translator import NovelTranslator
from .test_novel import FakeEngine, make_paragraph


def source_of(request):
    """The paragraphs a request asks for."""
    return re.search(
        r'\[Source Text\]\n(.*?)\n\n\[Translation Tasks\]', request,
        re.S)[1].split('\n\n')


def translated(paragraphs):
    return '\n\n'.join('IT ' + p for p in paragraphs)


class TestPieces(unittest.TestCase):
    def test_split_by_blank_lines(self):
        self.assertEqual(['A', 'B'], split_plain_reply(
            ' A\n\n \nB\n', ['a', 'b']))

    def test_split_by_lines_when_the_blank_ones_are_missing(self):
        self.assertEqual(['A', 'B'], split_plain_reply('A\nB', ['a', 'b']))
        # A line may be half of a paragraph that has two.
        self.assertIsNone(split_plain_reply('A\nB', ['a\na', 'b']))

    def test_a_wrong_count_is_no_answer(self):
        self.assertIsNone(split_plain_reply('A', ['a', 'b']))
        self.assertIsNone(split_plain_reply('A\n\nB\n\nC', ['a', 'b']))

    def test_a_single_paragraph_is_never_miscounted(self):
        self.assertEqual(['A B'], split_plain_reply('A\n\nB', ['a']))
        self.assertEqual(['A\nB'], split_plain_reply('A\n\nB', ['a\nb']))
        self.assertIsNone(split_plain_reply(' ', ['a']))

    def test_numbers_copied_from_the_request_are_dropped(self):
        for reply in ('[1]\nA\n\n[2]\nB', '[1] A\n\n[2] B',
                      '[1]\n\nA\n\n[2]\n\nB', '[1]\nA\n\nB'):
            self.assertEqual(['A', 'B'], split_plain_reply(reply, ['a', 'b']))
        self.assertEqual(['A'], split_plain_reply('[3]\nA', ['a']))
        # Unless the book has them.
        self.assertEqual(['[1] A', 'B'], split_plain_reply(
            '[1] A\n\nB', ['[1] a', 'b']))

    def test_named_in(self):
        self.assertTrue(named_in('said Thornton.', 'Matthew Thornton'))
        self.assertTrue(named_in("Tom's hat", 'Tom'))
        self.assertFalse(named_in('Tomorrow', 'Tom'))
        self.assertFalse(named_in('of the king', 'Eve of Ely'))

    def test_consecutive_runs(self):
        self.assertEqual([[1, 2], [5], [7, 8]],
                         consecutive_runs([1, 2, 5, 7, 8]))

    def test_dialogue_task(self):
        self.assertEqual(
            'Put direct speech between « and »; a quotation inside it '
            'between “ and ”',
            dialogue_task(dialogue_convention_style('guillemets')))
        self.assertIn('dash', dialogue_task(dialogue_convention_style('dash')))
        self.assertEqual('', dialogue_task(None))


class PlainCase(unittest.TestCase):
    def setUp(self):
        self.cache = Mock()
        self.cache.get_info.return_value = None
        self.ctx = ContextManager(self.cache).load()
        self.lines = []

    def translator(self, reply, chapters=(), engine=None, **config):
        config = {'novel_request_format': 'hy_mt',
                  'novel_author_style': 'off',
                  'novel_dialogue_convention': 'guillemets', **config}
        engine = engine or FakeEngine(reply)
        translator = NovelTranslator(
            engine, list(chapters), self.ctx, self.cache, config=config)
        translator.set_logging(
            lambda text, error=False: self.lines.append(text))
        translator._wait = lambda seconds: None
        return translator

    def chunk(self, translator, texts, **options):
        paragraphs = [make_paragraph(i, t) for i, t in enumerate(texts)]
        return translator._translate_chunk(
            paragraphs, 'unused', 1, 'One', 1, 1, **options)


class TestPlainRequest(PlainCase):
    def test_the_request_and_its_reply(self):
        translator = self.translator(
            lambda text, prompt: translated(source_of(text)))
        translator._story_parts = (
            [{'summary': 'Vecchio.'}, {'summary': 'Riassunto.'}],
            {'Fen Lane': {'translation': 'vicolo Fen'},
             'Thornhall': {'translation': 'Thornhall'}},
            [({'speaker': 'Anne', 'listener': 'Brother Paul',
               'form': 'voi'}, None),
             ({'speaker': 'Mark', 'listener': 'Luke', 'form': 'tu'}, None)])
        result = self.chunk(
            translator, ['Anne walked down Fen Lane.', 'It rained.'],
            overlap_translations=['Prima.', 'Poi.'])
        self.assertEqual(
            {1: 'IT Anne walked down Fen Lane.', 2: 'IT It rained.'}, result)
        call, = translator.translator.translate_calls
        # No system prompt: the model was trained without one.
        self.assertEqual('', call['prompt'])
        self.assertEqual(
            '[Background Information]\n'
            'Riassunto.\n\n'
            'The passage just before, already translated:\n'
            'Prima.\n\nPoi.\n\n'
            '[Source Text]\n'
            'Anne walked down Fen Lane.\n\nIt rained.\n\n'
            '[Translation Tasks]\n'
            '1. Use these translations: Fen Lane translates to vicolo Fen\n'
            '2. Forms of address in Italian: Anne to Brother Paul: voi\n'
            '3. Style: the prose of a novel published in Italian: natural, '
            'idiomatic, faithful to the tone of the original\n'
            '4. Put direct speech between « and »; a quotation inside it '
            'between “ and ”\n'
            '5. Keep the paragraphs as they are, separated by one blank '
            'line: same number, same order\n'
            '6. Translate the [Source Text] into Italian. Only output the '
            'translated result without any additional explanation.',
            call['text'])

    def test_the_overlap_is_bounded(self):
        translator = self.translator(
            lambda text, prompt: translated(source_of(text)))
        self.chunk(translator, ['One.'],
                   overlap_translations=['x' * 500 + ' coda'] * 5)
        background = translator.translator.translate_calls[0]['text'].split(
            '[Source Text]')[0]
        self.assertLess(len(background), 1000)

    def test_source_context_is_called_what_it_is(self):
        translator = self.translator(
            lambda text, prompt: translated(source_of(text)))
        self.chunk(translator, ['Two.'], source_context=(['One.'], ['Three.']))
        text = translator.translator.translate_calls[0]['text']
        self.assertIn('in the original:\nOne.', text)
        self.assertNotIn('Three.', text)

    def test_ignored_paragraphs_keep_their_place(self):
        translator = self.translator(
            lambda text, prompt: translated(source_of(text)))
        paragraphs = [make_paragraph(0, 'One.'),
                      make_paragraph(1, 'skip', ignored=True),
                      make_paragraph(2, 'Three.')]
        self.assertEqual({1: 'IT One.', 3: 'IT Three.'},
                         translator._translate_chunk(
                             paragraphs, '', 1, 'One', 1, 1))

    def test_a_lost_paragraph_halves_the_request(self):
        def reply(text, prompt):
            source = source_of(text)
            return translated(source[1:] if len(source) > 2 else source)
        translator = self.translator(reply)
        texts = ['Paragraph number %s.' % n for n in 'abcde']
        result = self.chunk(translator, texts)
        self.assertEqual(
            {i: 'IT ' + t for i, t in enumerate(texts, 1)}, result)
        sizes = [len(source_of(c['text']))
                 for c in translator.translator.translate_calls]
        self.assertEqual([5, 3, 2, 1, 2], sizes)
        # The second half reads the translation of the first.
        self.assertIn('IT Paragraph number b.', translator.translator
                      .translate_calls[-1]['text'].split('[Source Text]')[0])

    def test_a_translation_set_aside_is_asked_for_alone(self):
        seen = []

        def reply(text, prompt):
            source = source_of(text)
            seen.append(source)
            if len(source) == 1:
                return translated(source)
            # The mark of the second paragraph is gone.
            return translated(source).replace('{{id_00001}}', '')
        translator = self.translator(reply)
        texts = ['The first one.', 'The second {{id_00001}} one.',
                 'The third one.']
        result = self.chunk(translator, texts)
        self.assertEqual('IT The second {{id_00001}} one.', result[2])
        self.assertEqual([texts, [texts[1]]], seen)
        self.assertIn('Copy every mark such as {{id_00001}}',
                      translator.translator.translate_calls[0]['text'])

    def test_what_never_comes_back_is_reported_missing(self):
        translator = self.translator(
            lambda text, prompt: '' if 'Two' in text else translated(
                source_of(text)))
        self.assertEqual({1: 'IT One.'}, self.chunk(
            translator, ['One.', 'Two.']))
        self.assertTrue(any('missing after retries' in line
                            for line in self.lines))

    def test_a_request_that_fails_ends_the_chunk(self):
        translator = self.translator(lambda text, prompt: Exception('down'))
        with self.assertRaises(TranslationFailed):
            self.chunk(translator, ['One.'])

    def test_the_default_format_is_untouched(self):
        translator = self.translator(
            lambda text, prompt: '[1]\nUno.', novel_request_format='numbered')
        self.assertEqual({1: 'Uno.'}, self.chunk(translator, ['One.']))
        call, = translator.translator.translate_calls
        self.assertNotIn('[Translation Tasks]', call['text'])
        self.assertTrue(call['prompt'])


class TwoModels(FakeEngine):
    """An engine with what a preset sets for its model."""
    model = 'translator'
    temperature = 0.7
    reasoning_effort = 'default'
    reasoning_efforts = ['default', 'none', 'medium']
    model_max_output_tokens = 4096
    model_supported_parameters = ['temperature']

    def translate(self, text):
        self.translate_calls.append({
            'model': self.model, 'temperature': self.temperature,
            'effort': self.reasoning_effort, 'text': text,
            'limit': self.model_max_output_tokens,
            'supported': self.model_supported_parameters})
        if self.model == 'reader':
            return json.dumps({
                'narrative': True, 'summary': 'Anna incontra Paolo.',
                'address': [{'speaker': 'Anne', 'listener': 'Paul',
                             'form': 'voi', 'change': False, 'notes': ''}],
                'entities': [{'source': 'Fen Lane', 'type': 'place',
                              'translation': 'vicolo Fen', 'notes': ''}]})
        return translated(source_of(text))


class TestTwoModels(PlainCase):
    def run_chapter(self, engine, **config):
        texts = ['Anne met Paul in Fen Lane, number %d. ' % n + 'word ' * 40
                 for n in range(20)]
        chapter = Chapter(1, 'One', ['p1'], [
            make_paragraph(i, t) for i, t in enumerate(texts)])
        translator = self.translator(
            None, [chapter], engine=engine,
            novel_max_paragraphs_per_chunk=15, **config)
        translator.run()
        return chapter

    def test_one_reads_and_the_other_translates(self):
        engine = TwoModels()
        chapter = self.run_chapter(
            engine, novel_context_model='reader',
            novel_context_effort='medium', novel_context_temperature=0.3)
        first, *rest = engine.translate_calls
        self.assertEqual(
            ('reader', 0.3, 'medium', 0, []),
            (first['model'], first['temperature'], first['effort'],
             first['limit'], first['supported']))
        self.assertEqual(2, len(rest))
        for call in rest:
            self.assertEqual(
                ('translator', 0.7, 'default', 4096, ['temperature']),
                (call['model'], call['temperature'], call['effort'],
                 call['limit'], call['supported']))
            self.assertIn('Anna incontra Paolo.', call['text'])
            self.assertIn('Fen Lane translates to vicolo Fen', call['text'])
            self.assertIn('Anne to Paul: voi', call['text'])
        self.assertIn('already translated:\n', rest[1]['text'])
        self.assertTrue(all(
            p.translation.startswith('IT Anne') for p in chapter.paragraphs))

    def test_the_translator_is_back_after_a_failure(self):
        engine = TwoModels()
        translator = self.translator(
            None, engine=engine, novel_context_model='reader')
        with self.assertRaises(RuntimeError):
            with translator._context_engine():
                self.assertEqual('reader', engine.model)
                raise RuntimeError
        self.assertEqual('translator', engine.model)
        self.assertEqual(4096, engine.model_max_output_tokens)

    def test_without_a_second_model_nothing_changes(self):
        engine = TwoModels()
        translator = self.translator(
            None, engine=engine, novel_context_effort='medium',
            novel_context_temperature=0.9)
        with translator._context_engine() as chosen:
            self.assertFalse(chosen)
            self.assertEqual(
                ('translator', 0.7, 'default'),
                (engine.model, engine.temperature, engine.reasoning_effort))


class TestNoSystemMessage(unittest.TestCase):
    def test_an_empty_prompt_sends_no_system_message(self):
        engine = ChatgptTranslate()
        engine.set_source_lang('English')
        engine.set_target_lang('Italian')
        self.assertEqual(['system', 'user'], [
            m['role'] for m in json.loads(engine.get_body('x'))['messages']])
        engine.override_prompt('')
        for body in (engine.get_body('x'), engine.get_body_for_structured(
                'x', {'type': 'object'})):
            self.assertEqual([{'role': 'user', 'content': 'x'}],
                             json.loads(body)['messages'])
        engine.restore_prompt()
        self.assertEqual(2, len(json.loads(engine.get_body('x'))['messages']))


class TestStrayQuote(unittest.TestCase):
    def test_a_quotation_nobody_opened_is_not_closed(self):
        self.assertEqual('Uscì. Pioveva.', drop_stray_quote(
            'He left. It rained.', 'Uscì. Pioveva.»'))
        self.assertEqual('«Va’» disse. Uscì.', drop_stray_quote(
            '‘Go,’ he said. He left.', '«Va’» disse. Uscì.»'))

    def test_the_others_stay(self):
        for source, text in (
                ('‘Go,’ he said.', '«Va’», disse.'),
                ('He said: ‘Go.’', 'Disse: «Va’.»'),
                # Speech that began in the paragraph before.
                ('and then he left.’', 'e poi se ne andò.»'),
                ('He left.', 'Uscì.'), ('', '')):
            self.assertEqual(text, drop_stray_quote(source, text))
