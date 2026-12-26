import json
import re
import unittest

from ...engines.openai import ChatgptTranslate
from ...lib.novel.context import ContextManager
from ...lib.novel.second import paragraph_confidence
from ...lib.novel.translator import NovelTranslator
from .test_novel import FakeEngine
from .test_reading import chapter, FakeCache


class TwoModels(FakeEngine):
    """An engine that answers as the model it is pointed at."""
    model = 'first'
    temperature = 1.0
    structured_output_mode = None
    gives_confidence = True
    ask_confidence = False
    last_confidence = None

    def __init__(self, unsure=(), doubts=None, best=None, silent=False):
        super().__init__(self.answer)
        self.unsure, self.doubts, self.best = unsure, doubts or {}, best
        self.silent = silent
        self.asked = []

    def answer(self, text, prompt):
        kind = 'choice' if 'say which one is better' in text else \
            'doubt' if 'rate how likely' in text else 'chunk'
        self.asked.append((kind, self.model, self.ask_confidence, text))
        self.last_confidence = []
        if kind == 'choice':
            pairs = re.findall(r'\[(\d+)\]\n.*?\nA: (.*)\nB: (.*)', text)
            return json.dumps({'items': [
                {'n': int(n), 'best': 'A' if a.startswith(self.best) else 'B'}
                for n, a, _b in pairs]})
        if kind == 'doubt':
            return json.dumps({'items': [
                {'n': int(n), 'doubt': self.doubts.get(int(n), 0)}
                for n in re.findall(r'^\[(\d+)\]$', text, re.M)]})
        reply = []
        for n, source in re.findall(r'^\[(\d+)\]\n(.+)$', text, re.M):
            sure = not any(word in source for word in self.unsure)
            reply += [('[%s]\n' % n, 0.0),
                      ('%s ' % self.model, -0.01),
                      (source, -0.01 if sure else -3.0), ('\n\n', 0.0)]
        if self.ask_confidence and not self.silent:
            self.last_confidence = reply
        return ''.join(token for token, _logprob in reply)

    def kinds(self):
        return [(kind, model) for kind, model, _ask, _text in self.asked]


TEXTS = ['The first paragraph of all.', 'A paragraph about an idiom.',
         'The third one is plain.', 'And so is the last one.']


class TestSecondOpinion(unittest.TestCase):
    def run_book(self, engine, texts=TEXTS, **config):
        config = {'novel_author_style': 'off', 'novel_running_context': 'off',
                  'novel_second_model': 'second',
                  'novel_second_pick': 'confidence',
                  'novel_second_share': 30,
                  'novel_structured_output': 'off',
                  'novel_context_model': 'reader',
                  'novel_min_chars_for_context': 100000, **config}
        cache = FakeCache()
        self.lines = []
        book = [chapter(1, *texts)]
        translator = NovelTranslator(
            engine, book, ContextManager(cache).load(), cache, config=config)
        translator.set_logging(
            lambda text, error=False: self.lines.append(text))
        translator._wait = lambda seconds: None
        translator.run()
        self.engine = engine
        return [p.translation for p in book[0].paragraphs]

    def test_the_least_certain_paragraph_is_translated_again(self):
        engine = TwoModels(unsure=['idiom'], best='second')
        result = self.run_book(engine)
        self.assertEqual(
            [('chunk', 'first'), ('chunk', 'second'), ('choice', 'reader')],
            engine.kinds())
        self.assertEqual('second ' + TEXTS[1], result[1])
        self.assertEqual('first ' + TEXTS[0], result[0])
        self.assertEqual(('first', 1.0), (engine.model, engine.temperature))
        # Only the first translation is asked how sure it is.
        self.assertEqual([True, False, False],
                         [ask for _k, _m, ask, _t in engine.asked])

    def test_the_first_version_stays_when_it_is_the_better(self):
        result = self.run_book(TwoModels(unsure=['idiom'], best='first'))
        self.assertEqual(['first ' + text for text in TEXTS], result)

    def test_a_judgement_is_asked_for_without_reasoning(self):
        engine = TwoModels(unsure=['idiom'], best='second')
        engine.reasoning_effort = 'default'
        engine.reasoning_efforts = ['default', 'none', 'medium']
        efforts = []
        answer = engine._translate_side_effect

        def noting(text, prompt):
            efforts.append((engine.model, engine.reasoning_effort))
            return answer(text, prompt)
        engine._translate_side_effect = noting
        self.run_book(engine, novel_context_effort='medium')
        self.assertEqual(('reader', 'none'), efforts[-1])
        self.assertEqual('default', engine.reasoning_effort)

    def test_the_judgements_can_have_a_model_of_their_own(self):
        engine = TwoModels(unsure=['idiom'], best='second')
        result = self.run_book(engine, novel_judge_model='judge')
        self.assertEqual(
            [('chunk', 'first'), ('chunk', 'second'), ('choice', 'judge')],
            engine.kinds())
        self.assertEqual('second ' + TEXTS[1], result[1])
        self.assertEqual('first', engine.model)

    def test_without_a_second_model_nothing_changes(self):
        engine = TwoModels(unsure=['idiom'])
        self.run_book(engine, novel_second_model='')
        self.assertEqual([('chunk', 'first')], engine.kinds())
        self.assertFalse(engine.asked[0][2])

    def test_a_server_that_does_not_tell_has_the_reader_asked(self):
        engine = TwoModels(doubts={3: 8}, best='second', silent=True)
        result = self.run_book(engine)
        self.assertEqual(
            [('chunk', 'first'), ('doubt', 'reader'), ('chunk', 'second'),
             ('choice', 'reader')], engine.kinds())
        self.assertEqual('second ' + TEXTS[2], result[2])

    def test_no_doubt_no_second_model(self):
        engine = TwoModels(doubts={})
        self.run_book(engine, novel_second_pick='reader')
        self.assertEqual(
            [('chunk', 'first'), ('doubt', 'reader')], engine.kinds())

    def test_the_share_bounds_what_is_translated_again(self):
        engine = TwoModels(doubts={1: 2, 2: 9, 3: 5, 4: 7}, best='second')
        result = self.run_book(
            engine, novel_second_pick='reader', novel_second_share=55)
        self.assertEqual(
            ['first', 'second', 'first', 'second'],
            [text.split()[0] for text in result])

    def test_both_versions_come_first_in_turn(self):
        engine = TwoModels(
            doubts={1: 9, 2: 9, 3: 9, 4: 9}, best='second')
        result = self.run_book(
            engine, novel_second_pick='reader', novel_second_share=100)
        text = engine.asked[-1][3]
        self.assertEqual(
            ['first', 'second', 'first', 'second'],
            re.findall(r'^A: (\w+)', text, re.M))
        self.assertTrue(all(t.startswith('second') for t in result))

    def test_a_second_model_that_fails_does_not_stop_the_book(self):
        engine = TwoModels(unsure=['idiom'])
        answer = engine.answer

        def failing(text, prompt):
            if engine.model == 'second':
                raise Exception('no such model')
            return answer(text, prompt)
        engine._translate_side_effect = failing
        result = self.run_book(engine)
        self.assertEqual(['first ' + text for text in TEXTS], result)


class TestConfidence(unittest.TestCase):
    def test_paragraph_confidence(self):
        tokens = [('[1]\n', -9), ('Uno', -1), (' due', -3), ('\n\n[2]\n', -9),
                  ('Tre', -0.5)]
        self.assertEqual({1: 2.0, 2: 0.5}, paragraph_confidence(
            tokens, {1: 'Uno due', 2: 'Tre', 3: 'Quattro'}))
        # Escaped, as in a JSON reply.
        self.assertEqual({1: 1.5}, paragraph_confidence(
            [('"', 0), ('di', -1), ('\\"', -2), ('"', 0)], {1: 'di"'}))

    def test_the_engine_asks_and_reads(self):
        engine = ChatgptTranslate()
        engine.set_source_lang('English')
        engine.set_target_lang('Italian')
        for body in (engine.get_body('A'),
                     engine.get_body_for_structured('A')):
            self.assertNotIn('logprobs', json.loads(body))
        engine.ask_confidence = True
        for body in (engine.get_body('A'),
                     engine.get_body_for_structured('A')):
            self.assertIs(True, json.loads(body)['logprobs'])
        engine.last_confidence = []
        engine._note_reply({}, {'logprobs': {'content': [
            {'token': 'Uno', 'logprob': -0.5}, {'token': 'x'}, None]}})
        engine._note_reply({}, {'logprobs': None})
        self.assertEqual([('Uno', -0.5)], engine.last_confidence)
