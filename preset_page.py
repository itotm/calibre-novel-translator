"""The Presets page of the settings window: the presets, and everything
the one selected says (see ``lib.presets``).

The page edits a copy of the presets. The window that holds it writes
them, with its other pages, when Save is pressed.
"""
from urllib.parse import urlsplit

from qt.core import (  # type: ignore
    Qt, pyqtSignal, pyqtSlot, QObject, QThread, QWidget, QVBoxLayout,
    QHBoxLayout, QFormLayout, QLabel, QPushButton, QComboBox, QMenu,
    QPlainTextEdit, QInputDialog)
from calibre.utils.localization import _  # type: ignore

from .lib.novel import probe_engine
from .lib.presets import Presets, server_id, starting_points
from .lib.settings import PRESET_SECTIONS
from .lib.translation import get_novel_config, get_translator
from .lib.utils import traceback_error
from .components import (
    AlertMessage, EngineTester, ModelPicker, Section, SettingsForm,
    align_labels, no_wheel, secondary, stop_thread, tidy, with_icon)


load_translations()  # type: ignore


class ProbeWorker(QObject):
    """Send a few paragraphs through a configured engine, off the main
    thread, and hand back the report (see ``lib.novel.probe_engine``)."""
    start = pyqtSignal(object, object)
    finished = pyqtSignal(str)

    def __init__(self):
        QObject.__init__(self)
        self.start.connect(self.probe)

    @pyqtSlot(object, object)
    def probe(self, engine, novel_config):
        try:
            report = probe_engine(engine, novel_config)
        except Exception:
            report = _('The probe failed: {}').format(traceback_error())
        self.finished.emit(report)


class PresetPage(QWidget):
    # What belongs to the server more than to the model: shown together
    # with the API keys.
    SERVER_KEYS = ('endpoint', 'request_timeout', 'request_attempt')

    def __init__(self, config, languages, parent=None):
        """
        :languages: callable() -> (source, target), what the model is
            tried with.
        """
        QWidget.__init__(self, parent)
        self.presets = Presets(config)
        self.languages = languages
        self.alert = AlertMessage(self)
        self.preset = None
        self.server = None
        self.server_form = self.engine_form = None

        self.probe_thread = QThread()
        self.probe_worker = ProbeWorker()
        self.probe_worker.moveToThread(self.probe_thread)
        self.probe_thread.finished.connect(self.probe_worker.deleteLater)
        self.probe_worker.finished.connect(self._show_probe)
        self.probe_thread.start()

        layout = QVBoxLayout(self)
        layout.addWidget(self._layout_presets())
        layout.addWidget(self._layout_server())
        layout.addWidget(self._layout_model())
        self.sections = []
        for title, settings in PRESET_SECTIONS:
            section = Section(title)
            section_layout = QVBoxLayout(section)
            form = SettingsForm(settings)
            section_layout.addWidget(form)
            self.sections.append(form)
            layout.addWidget(section)
        layout.addWidget(self._layout_trial())
        layout.addStretch(1)
        self._fill_list()
        self._show(self.presets.current)

    # -- the presets -------------------------------------------------------

    def _layout_presets(self):
        section = Section(_('Preset'))
        layout = QVBoxLayout(section)
        row = QHBoxLayout()
        self.box = no_wheel(QComboBox())
        self.box.setToolTip(_(
            'A preset is everything a translation needs to know about a '
            'model: the server, the model and how a book is cut up for '
            'it. Each is on its own: changing one changes nothing in '
            'the others. A new translation picks one, and follows it: '
            'what is corrected here holds from the next start or '
            'resume.'))
        self.box.activated.connect(self._selected)

        new_button = with_icon(QPushButton(_('New')), 'plus')
        menu = QMenu(new_button)
        group = None
        for point in starting_points():
            if group and point.group != group:
                menu.addSeparator()
            group = point.group
            menu.addAction(point.label).triggered.connect(
                lambda checked=False, point=point: self._create(point))
        new_button.setMenu(menu)
        new_button.setToolTip(_(
            'A preset for an engine, for a provider of the '
            'OpenAI-compatible one, or for a model that needs settings '
            'of its own.'))
        duplicate_button = with_icon(
            QPushButton(_('Duplicate')), 'edit-copy')
        duplicate_button.setToolTip(_(
            'Another preset that starts as this one is: for another '
            'model on the same server, or to try other figures.'))
        duplicate_button.clicked.connect(self._duplicate)
        rename_button = with_icon(QPushButton(_('Rename')), 'edit_input')
        rename_button.clicked.connect(self._rename)
        self.delete_button = with_icon(QPushButton(_('Delete')), 'trash')
        self.delete_button.clicked.connect(self._delete)

        row.addWidget(self.box, 1)
        for button in (new_button, duplicate_button, rename_button,
                       self.delete_button):
            button.setAutoDefault(False)
            row.addWidget(button)
        layout.addLayout(row)
        self.engine_label = secondary(QLabel())
        self.engine_label.setTextFormat(Qt.TextFormat.RichText)
        self.engine_label.setWordWrap(True)
        self.engine_label.setOpenExternalLinks(True)
        layout.addWidget(self.engine_label)
        return section

    def _fill_list(self):
        self.box.clear()
        for preset in self.presets:
            self.box.addItem(preset.name, preset.id)
        self.delete_button.setEnabled(len(self.presets) > 1)

    def _selected(self, index):
        self.select(self.presets.get(self.box.itemData(index)))

    def select(self, preset):
        """Show ``preset``, keeping what was typed into the one shown
        until now. Returns False when that cannot be kept as it is."""
        problem = self.problem()
        if problem:
            self.box.setCurrentIndex(self.box.findData(self.preset.id))
            self.alert.pop(problem, 'warning')
            return False
        self.harvest()
        self._show(preset)
        return True

    def _add(self, preset):
        problem = self.problem()
        if problem:
            self.alert.pop(problem, 'warning')
            return
        self.presets.add(preset)
        self._fill_list()
        self.select(preset)

    def _create(self, point):
        self._add(point.preset())

    def _ask_name(self, title, name):
        name, accepted = QInputDialog.getText(
            self, title, _('Name of the preset:'), text=name)
        return name.strip() if accepted else ''

    def _duplicate(self):
        name = self._ask_name(
            _('Duplicate'), self.presets.unique_name(self.preset.name))
        if name:
            self.harvest()
            self._add(self.preset.duplicate(name))

    def _rename(self):
        name = self._ask_name(_('Rename'), self.preset.name)
        if name and name != self.preset.name:
            self.preset.name = self.presets.unique_name(name)
            self.box.setItemText(self.box.currentIndex(), self.preset.name)

    def _delete(self):
        if self.alert.ask(_(
                'Delete the preset "{}"? The translations that run on it '
                'go on with it as it was at their last run.').format(
                    self.preset.name)) != 'yes':
            return
        if self.presets.remove(self.preset.id):
            self._fill_list()
            self._show(self.presets.current)

    # -- the server --------------------------------------------------------

    def _layout_server(self):
        section = Section(_('Server'))
        self.server_layout = QVBoxLayout(section)
        self.keys_widget = QWidget()
        self.keys_form = layout = QFormLayout(self.keys_widget)
        self.api_keys = QPlainTextEdit()
        self.api_keys.setFixedHeight(60)
        self.api_keys.setToolTip(_(
            'One key per line: when one is refused or out of credit the '
            'next is used. The keys belong to the server, and every '
            'preset on it uses them.'))
        layout.addRow(_('API Keys'), self.api_keys)
        self.server_layout.addWidget(self.keys_widget)
        return section

    def _typed_keys(self):
        return [key.strip() for key
                in self.api_keys.toPlainText().split('\n') if key.strip()]

    def _show_keys(self, keys):
        self.api_keys.setPlainText('\n'.join(keys))

    def _follow_endpoint(self):
        """Keep the API keys with their server when the address changes:
        the keys of one are never sent to another."""
        if 'endpoint' not in self.server_form.fields:
            return
        endpoint = self.server_form.values()['endpoint'] \
            or self._default_for('endpoint')
        server = server_id(self.preset.engine, endpoint)
        if server == self.server:
            return
        stored = self.presets.keys_for(server)
        if stored:
            self._show_keys(stored)
        elif self._typed_keys() == self.presets.keys_for(self.server):
            self._show_keys([])
        self.server = server

    # -- the model ---------------------------------------------------------

    def _layout_model(self):
        section = Section(_('Model'))
        self.model_layout = QVBoxLayout(section)
        model = QWidget()
        self.model_form = layout = QFormLayout(model)
        self.model_picker = ModelPicker(self._engine_class_now)
        self.model_picker.box.setToolTip(_(
            'The model that translates, summarizes and keeps the '
            'glossary. Type to search the listing, or type a model it '
            'does not carry.'))
        layout.addRow(_('Model'), self.model_picker)
        self.model_layout.addWidget(model)
        return section

    def _default_for(self, key):
        return self.preset.base_class.default_for(
            key, self.preset.engine_config)

    def _engine_class_now(self):
        """The engine of the preset as the page shows it."""
        self.harvest()
        return self.presets.engine_class(self.preset)

    def _show(self, preset):
        """Fill the page with ``preset``."""
        self.preset = preset
        self.presets.current_id = preset.id
        self.box.setCurrentIndex(self.box.findData(preset.id))
        engine = preset.base_class
        label = preset.engine_label
        if label != engine.alias:
            label = '%s, %s' % (label, engine.alias)
        self.engine_label.setText(' '.join(filter(None, (
            _('Engine: {}.').format(label), engine.using_tip))))

        # What an engine can be told is the engine's.
        for form in (self.server_form, self.engine_form):
            if form is not None:
                form.setParent(None)
                form.deleteLater()

        def build(settings, layout, index):
            form = SettingsForm(
                settings, lambda setting: self._default_for(setting.key))
            layout.insertWidget(index, form)
            tidy(form)
            form.set_values(preset.engine_config)
            return form
        self.server_form = build(
            [setting for setting in sorted(
                engine.settings, key=lambda item: item.key != 'endpoint')
             if setting.key in self.SERVER_KEYS], self.server_layout, 0)
        self.engine_form = build(
            [setting for setting in engine.settings
             if setting.key not in self.SERVER_KEYS], self.model_layout, 1)
        endpoint = self.server_form.fields.get('endpoint')
        if endpoint is not None:
            endpoint.widget.editingFinished.connect(self._follow_endpoint)

        align_labels([
            self.keys_form, self.model_form,
            *(form.form for form in (
                self.server_form, self.engine_form, *self.sections))])

        needs_key = getattr(engine, 'needs_api_key', None)
        self.keys_widget.setVisible(
            needs_key(preset.engine_config) if needs_key
            else engine.need_api_key)
        key_hint = getattr(engine, 'key_hint', None)
        self.api_keys.setPlaceholderText(
            (key_hint(preset.engine_config) if key_hint
             else engine.api_key_hint) or '')
        self.server = preset.server
        self._show_keys(self.presets.keys_for(self.server))

        for form in self.sections:
            form.set_values(preset.settings)
        self.model_picker.set_engine(
            self.presets.engine_class(preset), preset.model)
        self.probe_output.clear()
        if self.isVisible():
            self.model_picker.fetch_once()

    def showEvent(self, event):
        QWidget.showEvent(self, event)
        # Not before the page is looked at: the window opens on another.
        if not event.spontaneous():
            self.model_picker.fetch_once()

    # -- what is on the page -----------------------------------------------

    def problem(self):
        """Why the preset shown cannot be saved, or None."""
        for form in (self.server_form, self.engine_form, *self.sections):
            error = form.error()
            if error:
                return error
        if 'endpoint' in self.server_form.fields:
            endpoint = self.server_form.values()['endpoint'] or ''
            parts = urlsplit(endpoint)
            if endpoint and not (
                    parts.scheme in ('http', 'https') and parts.netloc):
                return _(
                    'The endpoint is not an address: it starts with '
                    'http:// or https://.')
        return None

    def harvest(self):
        """Take what the page shows into the preset."""
        self._follow_endpoint()
        self.preset.set_engine_values(
            {**self.server_form.values(), **self.engine_form.values()})
        if not self.keys_widget.isHidden():
            self.presets.set_keys(self.server, self._typed_keys())
        self.preset.set_model(
            self.model_picker.model(), self.model_picker.listed() or None)
        values = {}
        for form in self.sections:
            values.update(form.values())
        self.preset.set_settings(values)

    def state(self):
        """What the user can change here, to tell whether they did. Not
        what a listing said about a model, nor which preset is shown."""
        self.harvest()
        presets = {}
        for preset in self.presets:
            data = presets[preset.id] = preset.dump()
            for fact in preset.base_class.model_facts:
                data['engine_config'].pop(fact, None)
        return {'presets': presets, 'servers': self.presets.dump()['servers']}

    # -- trying it ---------------------------------------------------------

    def _layout_trial(self):
        section = Section(_('Try before a book'))
        layout = QVBoxLayout(section)
        self.probe_button = QPushButton(_('Test the model'))
        self.probe_button.setToolTip(_(
            'Send five short paragraphs through the translation path '
            'with the preset as it is on this page, saved or not, and '
            'show what came back: the provider, why the model stopped, '
            'what it cost, how many paragraphs came back and whether '
            'they are the right ones. A minute and a fraction of a cent, '
            'before a book of a hundred requests finds out the same '
            'thing at chapter eleven.'))
        self.probe_button.clicked.connect(self._probe)
        test_button = QPushButton(_('Translate a sentence'))
        test_button.setToolTip(_(
            'Send the engine a text of your own, without the pipeline '
            'around it.'))
        test_button.clicked.connect(self._test)
        row = QHBoxLayout()
        row.addWidget(self.probe_button)
        row.addWidget(test_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.probe_output = QPlainTextEdit()
        self.probe_output.setReadOnly(True)
        self.probe_output.setFixedHeight(220)
        self.probe_output.setPlaceholderText(_(
            'The result of "Test the model" appears here.'))
        layout.addWidget(self.probe_output)
        return section

    def _translator(self):
        """The engine of the preset on the page, ready to translate, or
        None once the user has been told what it lacks."""
        problem = self.problem()
        if problem:
            self.alert.pop(problem, 'warning')
            return None
        engine_class = self._engine_class_now()
        if not self.model_picker.can_fetch(engine_class):
            self.alert.pop(engine_class.api_key_error_message())
            return None
        return get_translator(engine_class)

    def _probe(self):
        try:
            translator = self._translator()
        except Exception:
            self.probe_output.setPlainText(
                _('The probe failed: {}').format(traceback_error()))
            return
        if translator is None:
            return
        source, target = self.languages()
        codes = translator.lang_codes
        translator.set_source_lang(
            source if source in codes['source'] else 'English')
        translator.set_target_lang(
            target if target in codes['target'] else 'Italian')
        self.probe_button.setEnabled(False)
        self.probe_output.setPlainText(_(
            'Sending five paragraphs to the model, please wait...'))
        self.probe_worker.start.emit(
            translator, get_novel_config(self.preset))

    def _show_probe(self, report):
        self.probe_output.setPlainText(report)
        self.probe_button.setEnabled(True)

    def _test(self):
        translator = self._translator()
        if translator is not None:
            EngineTester(self, translator, self.languages()[1])

    def stop(self):
        """End the threads: the window is closing."""
        self.model_picker.stop()
        try:
            self.probe_worker.finished.disconnect(self._show_probe)
        except (TypeError, RuntimeError):
            pass
        stop_thread(self.probe_thread, self.probe_worker)
