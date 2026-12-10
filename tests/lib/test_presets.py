import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from calibre.utils.config import JSONConfig  # type: ignore

from ...engines import builtin_engines
from ...lib import translation
from ...lib.config import Configuration
from ...lib.presets import Preset, Presets, server_id, starting_points
from ...lib.settings import (
    GENERAL_SETTINGS, PRESET_SETTINGS, Setting, changed_values, merged)
from ...lib.upgrade import needs_upgrade, upgrade, upgrade_file


class TestSettings(unittest.TestCase):
    def test_a_key_is_declared_once(self):
        keys = [s.key for s in PRESET_SETTINGS + GENERAL_SETTINGS]
        self.assertEqual(len(keys), len(set(keys)))

    def test_every_default_is_a_value_of_its_setting(self):
        for setting in PRESET_SETTINGS + GENERAL_SETTINGS:
            with self.subTest(setting=setting.key):
                self.assertEqual(
                    setting.default, setting.clean(setting.default))
                self.assertTrue(setting.tooltip)
                if setting.kind == 'int':
                    self.assertTrue(setting.minimum <= setting.default
                                    <= setting.maximum)

    def test_every_engine_has_a_default_for_its_settings(self):
        for engine in builtin_engines:
            for setting in engine.settings:
                with self.subTest(engine=engine.name, setting=setting.key):
                    default = engine.default_for(setting.key, {})
                    self.assertIsNotNone(default)
                    self.assertEqual(
                        default, setting.clean(default, default))

    def test_only_what_differs_is_kept(self):
        settings = (Setting('a', 1, 'int'), Setting('b', True, 'bool'),
                    Setting('c', None, 'line'))
        self.assertEqual({'a': 2}, changed_values(
            settings, {'a': 2, 'b': True, 'c': ' ', 'other': 5}))

    def test_merged_replaces_in_place_and_adds(self):
        first, second = Setting('a', 1, 'int'), Setting('b', 1, 'int')
        other, third = Setting('a', 2, 'int'), Setting('c', 1, 'int')
        self.assertEqual(
            (other, second, third), merged((first, second), third, other))


class TestPresets(unittest.TestCase):
    def setUp(self):
        self.config = Configuration({})
        self.presets = Presets(self.config)

    def custom(self, name, host, model):
        return self.presets.add(Preset(name, 'OpenAI', {
            'provider': 'custom', 'model': model,
            'endpoint': 'http://%s/v1/chat/completions' % host}))

    def test_a_fresh_installation_has_one_on_openrouter(self):
        self.assertEqual(
            ['OpenRouter'], [preset.engine for preset in self.presets])
        self.assertEqual(
            self.presets.current_id, Presets(Configuration({})).current_id)

    def test_they_survive_the_configuration(self):
        preset = self.custom('One', 'host:1', 'm')
        preset.set_settings({'novel_chunk_tokens': 2000,
                             'novel_parallel_chunks': 1})
        self.presets.store()
        again = Presets(Configuration(json.loads(json.dumps(
            self.config.preferences))))
        found = again.get(preset.id)
        self.assertEqual(preset.dump(), found.dump())
        # At its default, not stored.
        self.assertEqual({'novel_chunk_tokens': 2000}, found.settings)

    def test_a_duplicate_is_on_its_own(self):
        first = self.custom('One', 'host:1', 'm')
        second = self.presets.add(first.duplicate('One'))
        self.assertEqual('One (2)', second.name)
        second.set_settings({'novel_chunk_tokens': 2000})
        second.set_model('other')
        self.assertEqual({}, first.settings)
        self.assertEqual('m', first.model)

    def test_two_presets_of_one_engine_do_not_configure_each_other(self):
        first = self.custom('One', 'one:1', 'a')
        second = self.custom('Two', 'two:2', 'b')
        self.presets.set_keys(first.server, ['key-one'])
        engines = [self.presets.engine_class(p)() for p in (first, second)]
        self.assertEqual(['a', 'b'], [engine.model for engine in engines])
        self.assertIn('one:1', engines[0].endpoint)
        self.assertIn('two:2', engines[1].endpoint)
        self.assertEqual('key-one', engines[0].api_key)
        self.assertIsNone(engines[1].api_key)

    def test_the_keys_are_the_server_s(self):
        first = self.custom('One', 'host:1', 'a')
        second = self.custom('Two', 'host:1', 'b')
        self.presets.set_keys(first.server, ['key'])
        self.assertEqual(['key'], self.presets.keys_for(second.server))
        self.assertNotIn('key', json.dumps(first.dump()).split('"'))
        # And go with the last preset on it.
        self.presets.remove(first.id)
        self.assertIn(second.server, self.presets.dump()['servers'])
        self.presets.remove(second.id)
        self.assertEqual({}, self.presets.dump()['servers'])

    def test_the_server_is_the_host(self):
        self.assertEqual(
            server_id('E', 'https://Host:1/a/v1'),
            server_id('E', 'https://host:1/b'))
        self.assertNotEqual(
            server_id('E', 'https://host:1/a'),
            server_id('E', 'https://host:2/a'))

    def test_the_last_one_stays(self):
        only = self.presets.current
        self.assertFalse(self.presets.remove(only.id))
        self.assertEqual(only, self.presets.current)

    def test_another_model_forgets_what_was_known_of_the_first(self):
        preset = Preset('P', 'OpenRouter')
        preset.set_model('a/b', {'max_output_tokens': 9,
                                 'supported_parameters': ['seed']})
        preset.set_model('a/b')
        self.assertEqual(9, preset.engine_config['model_max_output_tokens'])
        preset.set_model('c/d')
        self.assertEqual({'model': 'c/d'}, preset.engine_config)
        preset.set_model('')
        self.assertEqual({}, preset.engine_config)

    def test_every_starting_point_makes_an_engine(self):
        for point in starting_points():
            with self.subTest(point=point.label):
                preset = point.preset()
                translator = self.presets.engine_class(preset)()
                self.assertEqual(preset.engine, translator.name)
                known = {setting.key for setting in PRESET_SETTINGS}
                self.assertEqual(set(), set(point.settings) - known)
                # Nothing in it is a default said twice.
                self.assertEqual(point.settings, changed_values(
                    PRESET_SETTINGS, point.settings))

    def test_a_run_gets_the_settings_of_its_preset(self):
        preset = self.custom('One', 'host:1', 'm')
        preset.set_settings({'novel_chunk_tokens': 2000})
        self.config.update(novel_dialogue_convention='guillemets')
        with patch.object(translation, 'get_config', lambda: self.config):
            values = translation.get_novel_config(preset)
        self.assertEqual(2000, values['novel_chunk_tokens'])
        self.assertEqual(1, values['novel_parallel_chunks'])
        self.assertEqual('guillemets', values['novel_dialogue_convention'])


class TestUpgrade(unittest.TestCase):
    OLD = {
        'translate_engine': 'OpenAI',
        'log_translation': False,
        'novel_parallel_chunks': 6,
        'novel_overlap_paragraphs': 5,
        'novel_dialogue_convention': 'guillemets',
        'output_path': '/somewhere',
        'engine_preferences': {
            'OpenRouter': {
                'api_keys': ['sk-or'], 'model': 'a/b', 'top_k': 4,
                'model_max_output_tokens': 900, 'request_interval': 1.0},
            'OpenAI': {
                'provider': 'custom', 'api_keys': ['one'], 'model': 'big',
                'endpoint': 'http://host:1/v1/chat/completions',
                'request_timeout': 7200.0, 'target_lang': 'Italian',
                'providers': {
                    'old-one': {
                        'api_keys': ['two'], 'model': 'small',
                        'endpoint': 'http://host:2/v1/chat/completions'},
                    'groq': {'model': 'visited'}}},
            'Papago': {'api_keys': ['gone']}}}

    def test_each_engine_and_provider_set_up_is_a_preset(self):
        self.assertTrue(needs_upgrade(self.OLD))
        presets = Presets(Configuration(upgrade(self.OLD)))
        self.assertEqual(
            ['big', 'OpenRouter', 'small'], [p.name for p in presets])
        big, router, small = presets
        self.assertEqual(big, presets.current)
        for preset in presets:
            self.assertEqual({'novel_parallel_chunks': 6}, preset.settings)
        self.assertEqual('custom', small.provider)
        self.assertEqual('http://host:2/v1/chat/completions', small.endpoint)
        self.assertEqual(7200.0, small.engine_config['request_timeout'])
        self.assertEqual(
            {'model': 'a/b', 'top_k': 4, 'model_max_output_tokens': 900},
            router.engine_config)
        self.assertEqual(
            [['one'], ['sk-or'], ['two']],
            [presets.keys_for(preset.server) for preset in presets])

    def test_a_configuration_never_touched(self):
        self.assertFalse(needs_upgrade({'output_path': '/x'}))
        presets = Presets(Configuration(upgrade({'log_translation': True})))
        self.assertEqual(['OpenRouter'], [p.name for p in presets])

    def test_the_file_is_converted_once_and_kept(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        path = os.path.join(directory, 'plugin.json')
        with open(path, 'w') as file:
            json.dump(self.OLD, file)
        config = JSONConfig('plugin', base_path=directory)
        upgrade_file(config)
        with open(path) as file:
            new = json.load(file)
        self.assertEqual(
            {'novel_dialogue_convention', 'output_path', 'presets', 'preset',
             'servers', 'target_lang'}, set(new))
        with open(os.path.join(
                directory, 'plugin.before-1.4.json')) as file:
            self.assertEqual(self.OLD, json.load(file))
        self.assertFalse(needs_upgrade(new))
