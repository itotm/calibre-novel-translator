import json
import os
import shutil
import tempfile
import time
import unittest
import zipfile
from unittest.mock import Mock, patch

from calibre.gui2 import Application  # type: ignore
from qt.core import QWidget  # type: ignore

from .. import novel, preset_page, setting
from ..components import engine as engine_module
from ..engines.openai import ChatgptTranslate
from ..lib.book_translations import find_translations
from ..lib.cache import TranslationCache, get_cache
from ..lib.config import get_config
from ..lib.conversion import convert_item
from ..lib.ebook import Ebook
from ..lib.presets import Presets, starting_points
from .lib.test_novel import (
    _echo_markers, _is_glossary_call, _is_translation_call)


KEPT = {}


def application():
    """One for all the tests: Qt does not survive a second."""
    if 'app' not in KEPT:
        KEPT['app'] = Application([])
    return KEPT['app']


class TestSettingsWindow(unittest.TestCase):
    """The settings window on a configuration of its own, offscreen."""

    CONFIG = {
        'source_lang': 'English', 'target_lang': 'Italian',
        'novel_dialogue_convention': 'guillemets',
        'ignore_rules': ['table'], 'preset': 'a',
        'presets': {
            'a': {'name': 'A', 'engine': 'OpenAI', 'settings': {
                'novel_chunk_tokens': 3400}, 'engine_config': {
                    'provider': 'custom', 'model': 'big',
                    'endpoint': 'http://host:1/v1/chat/completions'}},
            'b': {'name': 'B', 'engine': 'OpenRouter', 'settings': {},
                  'engine_config': {'seed': 7, 'top_k': 5}}},
        'servers': {
            'OpenAI http://host:1': {'api_keys': ['key-one']},
            'OpenRouter https://openrouter.ai': {'api_keys': ['sk-or']}}}

    def setUp(self):
        application()
        config = get_config()
        config.preferences.clear()
        config.save(json.loads(json.dumps(self.CONFIG)))
        # Nothing here asks a server, and nobody is there to answer.
        for item in (
                patch.object(engine_module.ModelPicker, 'fetch'),
                patch.object(setting.AlertMessage, 'pop'),
                patch.object(setting.AlertMessage, 'ask_save',
                             return_value='discard'),
                patch.object(setting.AlertMessage, 'ask',
                             return_value='yes')):
            mock = item.start()
            self.addCleanup(item.stop)
            setattr(self, 'mock_' + item.attribute, mock)
        self.window = setting.TranslationSetting(Mock(), None, None)
        self.page = self.window.preset_page
        self.addCleanup(self.window.done, 0)

    def field(self, key):
        for form in (self.page.server_form, self.page.engine_form,
                     *self.page.sections, *self.window.general_forms):
            if key in form.fields:
                return form.fields[key].widget
        raise KeyError(key)

    def stored(self):
        return dict(get_config().preferences)

    def choose(self, identity):
        self.page.box.setCurrentIndex(self.page.box.findData(identity))
        self.page._selected(self.page.box.currentIndex())

    def test_looking_changes_nothing(self):
        self.assertFalse(self.window.is_changed())
        self.choose('b')
        self.choose('a')
        self.assertFalse(self.window.is_changed())
        self.assertTrue(self.window.save())
        stored = self.stored()
        for key, value in self.CONFIG.items():
            self.assertEqual(value, stored[key])

    def test_an_edit_survives_other_tabs_and_presets(self):
        self.field('novel_chunk_tokens').setValue(2500)
        self.window.tabs.setCurrentIndex(3)
        self.window.tabs.setCurrentIndex(1)
        self.choose('b')
        self.field('novel_chunk_tokens').setValue(9000)
        self.choose('a')
        self.assertEqual(2500, self.field('novel_chunk_tokens').value())
        self.assertTrue(self.window.is_changed())
        self.assertTrue(self.window.save())
        self.assertFalse(self.window.is_changed())
        presets = Presets(get_config())
        self.assertEqual([2500, 9000], [
            preset.settings['novel_chunk_tokens'] for preset in presets])

    def test_one_save_for_every_tab(self):
        self.field('novel_dialogue_rules').setPlainText('A rule.')
        self.window.ignore_rules.setPlainText('table\naside')
        self.field('temperature').setValue(0.7)
        self.assertTrue(self.window.save())
        stored = self.stored()
        self.assertEqual('A rule.', stored['novel_dialogue_rules'])
        self.assertEqual(['table', 'aside'], stored['ignore_rules'])
        self.assertEqual(
            0.7, stored['presets']['a']['engine_config']['temperature'])
        self.assertEqual(
            {'seed': 7, 'top_k': 5}, stored['presets']['b']['engine_config'])

    def test_what_another_window_wrote_meanwhile_stays(self):
        get_config().save(cache_path='/elsewhere')
        self.window.ignore_rules.setPlainText('')
        self.assertTrue(self.window.save())
        self.assertEqual('/elsewhere', self.stored()['cache_path'])
        self.assertNotIn('ignore_rules', self.stored())

    def test_closing_asks_only_for_changes(self):
        self.window.done(0)
        self.mock_ask_save.assert_not_called()
        self.field('novel_chunk_tokens').setValue(2500)
        self.mock_ask_save.return_value = 'cancel'
        with patch.object(self.page, 'stop') as stop:
            self.window.done(0)
            stop.assert_not_called()
        self.mock_ask_save.return_value = 'discard'
        self.window.done(0)
        self.assertEqual(self.CONFIG['presets'], self.stored()['presets'])

    def test_the_keys_stay_with_their_server(self):
        self.assertEqual('key-one', self.page.api_keys.toPlainText())
        self.field('endpoint').setText('http://host:2/v1/chat/completions')
        self.assertTrue(self.window.save())
        self.assertEqual('', self.page.api_keys.toPlainText())
        preset = Presets(get_config()).get('a')
        self.assertEqual('OpenAI http://host:2', preset.server)
        self.assertNotIn('key-one', json.dumps(self.stored()))

    def test_keys_typed_before_the_address_go_with_it(self):
        self.page.api_keys.setPlainText('key-two')
        self.field('endpoint').setText('http://host:2/v1/chat/completions')
        self.assertTrue(self.window.save())
        self.assertEqual(
            ['key-two'],
            self.stored()['servers']['OpenAI http://host:2']['api_keys'])

    def test_what_cannot_be_saved_is_said(self):
        self.field('endpoint').setText('host/v1')
        self.assertFalse(self.window.save())
        self.assertEqual(1, self.window.tabs.currentIndex())
        self.mock_pop.assert_called_once()
        # Nor does another preset take its place.
        self.assertFalse(self.page.select(self.page.presets.get('b')))
        self.assertEqual('a', self.page.box.currentData())

    def test_extra_body_must_be_json(self):
        self.choose('b')
        self.field('extra_body').setPlainText('{"a": ')
        self.assertFalse(self.window.save())
        self.field('extra_body').setPlainText('{"a": 1}')
        self.assertTrue(self.window.save())

    def test_advanced_parameters_show_when_one_is_set(self):
        self.choose('b')
        form = self.page.engine_form
        self.assertTrue(form.show_advanced.isChecked())
        form.fields['top_k'].widget.setValue(0)
        form.fields['seed'].widget.setValue(0)
        self.choose('a')
        self.choose('b')
        self.assertFalse(self.page.engine_form.show_advanced.isChecked())

    def test_create_duplicate_rename_and_delete(self):
        self.page._create(starting_points()[-1])
        created = self.page.preset
        self.assertEqual(
            created.settings['novel_chunk_tokens'],
            self.field('novel_chunk_tokens').value())
        with patch.object(preset_page.QInputDialog, 'getText',
                          return_value=('Mine', True)):
            self.page._rename()
            self.assertEqual('Mine', self.page.box.currentText())
            self.page._duplicate()
        self.assertEqual('Mine (2)', self.page.box.currentText())
        self.assertEqual(created.settings, self.page.preset.settings)
        self.page._delete()
        self.assertTrue(self.window.save())
        self.assertEqual({'A', 'B', 'Mine'}, {
            preset.name for preset in Presets(get_config())})

    def test_every_starting_point_has_its_page(self):
        for point in starting_points():
            with self.subTest(point=point.label):
                self.page._create(point)
                self.assertIsNone(self.page.problem())
                self.assertEqual(
                    point.label, self.page.box.currentText().split(' (2)')[0])


def make_epub(path, chapters=2, paragraphs=12):
    """A small book whose table of contents names its chapters."""
    names = ['c%d' % number for number in range(1, chapters + 1)]
    page = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title>'
        '</head><body><h1>Chapter {0}</h1>{1}</body></html>')
    with zipfile.ZipFile(path, 'w') as epub:
        epub.writestr('mimetype', 'application/epub+zip')
        epub.writestr('META-INF/container.xml', (
            '<container version="1.0" xmlns="urn:oasis:names:tc:'
            'opendocument:xmlns:container"><rootfiles><rootfile '
            'full-path="book.opf" media-type="application/oebps-package+xml"/>'
            '</rootfiles></container>'))
        epub.writestr('book.opf', (
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" '
            'unique-identifier="i"><metadata xmlns:dc="http://purl.org/dc/'
            'elements/1.1/"><dc:title>The Book</dc:title><dc:language>en'
            '</dc:language><dc:identifier id="i">x</dc:identifier></metadata>'
            '<manifest><item id="ncx" href="toc.ncx" media-type='
            '"application/x-dtbncx+xml"/>%s</manifest><spine toc="ncx">%s'
            '</spine></package>') % (
                ''.join('<item id="%s" href="%s.xhtml" media-type='
                        '"application/xhtml+xml"/>' % (n, n) for n in names),
                ''.join('<itemref idref="%s"/>' % n for n in names)))
        epub.writestr('toc.ncx', (
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version='
            '"2005-1"><head/><docTitle><text>x</text></docTitle><navMap>%s'
            '</navMap></ncx>') % ''.join(
                '<navPoint id="n%s" playOrder="%d"><navLabel><text>Chapter %d'
                '</text></navLabel><content src="%s.xhtml"/></navPoint>' % (
                    n, i, i, n) for i, n in enumerate(names, 1)))
        for i, name in enumerate(names, 1):
            epub.writestr('%s.xhtml' % name, page.format(i, ''.join(
                '<p>Sentence number %d of chapter %d, long enough to be a '
                'paragraph of a story.</p>' % (n, i)
                for n in range(paragraphs))))


class TestTranslationOfABook(unittest.TestCase):
    """A book from the dialog that starts it to the file it becomes, with
    a model that repeats what it is told."""

    def setUp(self):
        application()
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        for item in (
                patch.object(TranslationCache, 'dir_path', self.directory),
                patch.object(TranslationCache, 'cache_path',
                             os.path.join(self.directory, 'cache')),
                patch.object(engine_module.ModelPicker, 'fetch')):
            item.start()
            self.addCleanup(item.stop)
        config = get_config()
        config.preferences.clear()
        config.save(target_lang='Italian', preset='b', presets={
            'a': {'name': 'A', 'engine': 'OpenAI', 'settings': {
                'novel_structured_output': 'off',
                'novel_author_style': 'off',
                'novel_max_paragraphs_per_chunk': 5},
                'engine_config': {'provider': 'ollama', 'model': 'small'}},
            'b': {'name': 'B', 'engine': 'OpenRouter'}})
        self.path = os.path.join(self.directory, 'book.epub')
        make_epub(self.path)
        self.ebook = Ebook(
            7, 'The Book', {'epub': self.path}, 'epub', 'English', ['Me'])

    def start(self):
        """The cache of a new translation on the preset A."""
        dialog = novel.BookTranslations(None, self.ebook, 'lib')
        started = []
        dialog.open_translation.connect(
            lambda ebook, cache_id: started.append(cache_id))
        self.assertEqual('B', dialog.preset_box.currentText())
        self.assertEqual(3, dialog.tier_box.count())
        dialog.preset_box.setCurrentIndex(dialog.preset_box.findData('a'))
        dialog._preset_chosen(dialog.preset_box.currentIndex())
        self.assertEqual('small', dialog.model_picker.model())
        self.assertEqual(0, dialog.tier_box.count())
        self.assertEqual('Italian', self.ebook.target_lang)
        dialog.model_picker.box.setCurrentText('other')
        dialog._start_new()
        return started[0]

    def run_translation(self, cache_id, retranslate=False):
        """Translate as the window does. Returns the log."""
        cache = get_cache(cache_id)
        preset = novel.preset_for(cache.all_info(), Presets())
        cache.close()
        worker = novel.NovelTranslationWorker(
            preset, self.ebook, cache_id, retranslate)
        lines, results = [], []
        worker.logging.connect(lambda text, error: lines.append(text))
        worker.finished.connect(lambda *result: results.append(result))
        worker.run()
        self.assertTrue(results[0][0], '\n'.join(lines))
        return '\n'.join(lines)

    def check_window(self, cache_id):
        """The window of the translation: what it runs on, and that it
        hands the book over to be built."""
        parent = QWidget()
        parent.current_db = Mock()
        builder = Mock()
        window = novel.NovelTranslation(
            Mock(), parent, builder, self.ebook, cache_id, 'lib')
        deadline = time.monotonic() + 20
        while window.preparing and time.monotonic() < deadline:
            application().processEvents()
        self.assertFalse(window.preparing)
        line = window.info_label.text()
        self.assertIn('Preset: Corrected', line)
        self.assertIn('other', line)
        with patch.object(setting.AlertMessage, 'pop'):
            window._on_build_output()
            window.done(0)
        builder.build_ebook.assert_called_once_with(
            self.ebook, cache_id, label='other')

    def test_from_the_dialog_to_the_book(self):
        replies = []

        def translate(engine, text):
            if _is_translation_call(engine.prompt):
                replies.append((engine.model, text))
                return _echo_markers(text)
            return '{"entities": []}' if _is_glossary_call(engine.prompt) \
                else 'A summary.'
        with patch.object(ChatgptTranslate, 'translate', translate):
            cache_id = self.start()
            self.assertEqual('a', Presets().current_id)

            prepared = []
            worker = novel.NovelPreparationWorker(
                Presets().engine_class(Presets().get('a')), self.ebook,
                cache_id, 'lib')
            worker.finished.connect(
                lambda identity, chapters: prepared.extend(chapters))
            worker.run()
            self.assertEqual(
                ['Chapter 1', 'Chapter 2'],
                [chapter['title'] for chapter in prepared])

            log = self.run_translation(cache_id)
            self.assertIn('Preset: A.', log)
            # The model chosen in the dialog, not the preset's.
            self.assertEqual({'other'}, {model for model, _text in replies})
            small_chunks = len(replies)

            # A correction to the preset holds from the next run.
            config = get_config()
            presets = Presets(config)
            presets.get('a').settings['novel_max_paragraphs_per_chunk'] = 50
            presets.get('a').name = 'Corrected'
            presets.store()
            config.commit()
            cache = get_cache(cache_id)
            novel.ContextManager(cache).load().reset_progress()
            cache.close()
            del replies[:]
            log = self.run_translation(cache_id, retranslate=True)
            self.assertIn('Preset: Corrected.', log)
            self.assertLess(len(replies), small_chunks)

        listed = find_translations(self.ebook, 'lib')
        self.assertEqual([cache_id], [item.cache_id for item in listed])
        self.assertTrue(listed[0].is_done())
        self.assertEqual('Corrected', listed[0].preset_label(Presets()))

        self.check_window(cache_id)

        output = os.path.join(self.directory, 'out.epub')
        convert_item(
            'The Book', self.path, output, 'English', 'Italian', 'utf-8',
            'auto', cache_id, lambda *args: None)
        with zipfile.ZipFile(output) as epub:
            text = ''.join(
                epub.read(name).decode('utf-8') for name in epub.namelist()
                if name.endswith(('html', 'htm')))
        self.assertEqual(24, text.count('of a story. (IT)'))
