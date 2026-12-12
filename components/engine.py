import time
from types import GeneratorType

from qt.core import (  # type: ignore
    Qt, pyqtSignal, pyqtSlot, QDialog, QThread, QGridLayout, QPushButton,
    QPlainTextEdit, QObject, QTextCursor, QLabel, QComboBox, QWidget,
    QCompleter, QSizePolicy)
from calibre.gui2 import error_dialog  # type: ignore

from ..lib.utils import log, traceback_error
from ..lib.presets import remember_listing
from ..lib.translation import get_translator
from ..lib.novel.errors import describe_error
from ..engines.genai import GenAI

from .alert import AlertMessage
from .lang import SourceLang, TargetLang
from .style import secondary, with_icon, tidy


load_translations()  # type: ignore


class ModelWorker(QObject):
    """Fetch the model listing of an engine off the main thread. The
    listing lands on the engine class (``models``, and ``model_details``
    where the provider publishes them) and is kept for the other presets
    on the same server."""
    start = pyqtSignal(object)
    success = pyqtSignal(bool, str)
    finished = pyqtSignal()

    def __init__(self):
        QObject.__init__(self)
        self.log = log
        self.start.connect(self.get_models)

    @pyqtSlot(object)
    def get_models(self, engine_class):
        try:
            engine = get_translator(engine_class)
            if not isinstance(engine, GenAI):
                raise Exception(f'{engine.__class__} is not a GenAI instance.')
            engine_class.models = engine.get_models()
            remember_listing(engine_class)
            self.success.emit(True, '')
        except Exception:
            error = traceback_error()
            self.log.error('Failed to fetch models: %s' % error)
            self.success.emit(False, error)
        self.finished.emit()


class ModelPicker(QWidget):
    """Choose a model: from the listing of its server, searchable, or
    typed, when the listing does not carry it or was never fetched."""

    changed = pyqtSignal(str)
    fetching = pyqtSignal(bool)

    # Threads still fetching a listing when their window closed, kept
    # here until they end: waiting for them froze calibre for as long as
    # the request took, and a QThread let go while it runs aborts.
    _lingering: list = []

    def __init__(self, engine_class_now, parent=None):
        """
        :engine_class_now: callable() -> the engine class to list the
            models of, configured as the window has it at that moment.
        """
        QWidget.__init__(self, parent)
        self.engine_class_now = engine_class_now
        self.alert = AlertMessage(self)
        self.engine_class = None

        self.box = QComboBox()
        self.box.setEditable(True)
        self.box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.box.setMinimumWidth(320)
        self.box.wheelEvent = lambda event: event.ignore()
        self.box.lineEdit().setPlaceholderText(_('A model name'))
        completer = QCompleter(self.box.model(), self.box)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.box.setCompleter(completer)
        self.box.currentTextChanged.connect(self._model_changed)

        self.fetch_button = with_icon(
            QPushButton(_('Fetch models')), 'view-refresh')
        self.fetch_button.clicked.connect(lambda: self.fetch())
        self.limits = secondary(QLabel())
        self.limits.setToolTip(_(
            'What the provider says about the selected model. The reply '
            'limit is the one that matters most here: a chunk '
            'is answered with a translation about as long as the chunk '
            'itself, so it is what a request can be sized against.\n\n'
            'Shown for engines whose model listing publishes the '
            'figures (OpenRouter today), and only after the list has '
            'been fetched.'))

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.box, 0, 0)
        layout.addWidget(self.fetch_button, 0, 1)
        layout.addWidget(self.limits, 1, 0, 1, 2)
        layout.setColumnStretch(0, 1)
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        self.list_thread = QThread()
        self.worker = ModelWorker()
        self.worker.moveToThread(self.list_thread)
        self.list_thread.finished.connect(self.worker.deleteLater)
        self.list_thread.start()
        self.worker.finished.connect(self._fetched)
        self.worker.success.connect(self._report)

    def model(self):
        return self.box.currentText().strip()

    def set_engine(self, engine_class, model):
        """Show ``model`` and what its server lists."""
        self.engine_class = engine_class
        self._fill(model)

    def _fill(self, model):
        models = list(self.engine_class.models or [])
        self.box.blockSignals(True)
        self.box.clear()
        self.box.addItems(models)
        if model and model not in models:
            self.box.insertItem(0, model)
        self.box.setCurrentText(model or '')
        self.box.lineEdit().setCursorPosition(0)
        self.box.blockSignals(False)
        self.fetch_button.setEnabled(True)
        self.fetch_button.setText(
            _('Refresh') if models else _('Fetch models'))
        self._model_changed(self.box.currentText())

    def can_fetch(self, engine_class=None):
        engine_class = engine_class or self.engine_class
        return bool(engine_class.config.get('api_keys')) or not \
            getattr(engine_class, 'needs_api_key',
                    lambda: engine_class.need_api_key)()

    def fetch(self, asked=True):
        """Ask the server for its models; only if that can work, when it
        was not the user who ``asked``."""
        engine_class = self.engine_class_now()
        if not self.can_fetch(engine_class):
            if asked:
                self.alert.pop(_('You need to provide an API key to proceed.'))
            return
        self.engine_class = engine_class
        self.asked = asked
        self.fetch_button.setEnabled(False)
        self.fetch_button.setText(_('Fetching...'))
        self.fetching.emit(True)
        self.worker.start.emit(engine_class)

    def fetch_once(self):
        """What a window does when it opens: nothing is asked again of a
        server that has answered."""
        if not self.engine_class.models:
            self.fetch(asked=False)

    def _fetched(self):
        self.fetching.emit(False)
        # The preset may have changed while the server was answering: its
        # own listing is what is shown.
        self.engine_class = self.engine_class_now()
        self._fill(self.model())

    def _report(self, success, message):
        if not success and self.asked:
            error_dialog(self, _("Can't fetch model list"), _(
                "Can't fetch model list, please check and try again."),
                message, show=True)

    def listed(self):
        """What the listing says about the model chosen: its limits, an
        empty dict when it does not know the model, None when there are
        no figures to speak from."""
        if not getattr(self.engine_class, 'model_details', None):
            return None
        return self.engine_class.get_model_limits(self.model())

    def _model_changed(self, text):
        self._show_limits()
        self.changed.emit(text.strip())

    def _show_limits(self):
        limits = self.listed()
        self.limits.setVisible(limits is not None and bool(self.model()))
        if not limits:
            self.limits.setText(
                _('The provider says nothing about this model.'))
            return

        def thousands(value):
            return '{:,}'.format(int(value)).replace(',', ' ') \
                if value else _('not stated')
        self.limits.setText(_(
            'Context: {context} tokens \u00b7 longest reply: {output} '
            'tokens \u00b7 JSON schema: {json}').format(
                context=thousands(limits.get('context_length')),
                output=thousands(limits.get('max_output_tokens')),
                json=_('yes') if limits.get('structured_output')
                else _('no')))

    def stop(self):
        """End the thread: the window is closing."""
        try:
            self.worker.finished.disconnect(self._fetched)
            self.worker.success.disconnect(self._report)
        except (TypeError, RuntimeError):
            pass
        stop_thread(self.list_thread, self.worker)


def stop_thread(thread, *workers):
    """End a worker thread without waiting for a request it is in."""
    thread.quit()
    if thread.wait(200):
        return
    lingering = ModelPicker._lingering
    pair = (thread, *workers)
    lingering.append(pair)
    thread.finished.connect(
        lambda: pair in lingering and lingering.remove(pair))


class FlexWorker(QObject):
    """Find out off the main thread whether a model has a flex
    endpoint (see ``OpenRouterTranslate.model_has_flex``)."""
    start = pyqtSignal(object, str)
    checked = pyqtSignal(str, object)   # model, True/False/None

    def __init__(self):
        QObject.__init__(self)
        self.start.connect(self.check)

    @pyqtSlot(object, str)
    def check(self, engine_class, model):
        found = None
        try:
            has_flex = getattr(get_translator(engine_class),
                               'model_has_flex', None)
            if callable(has_flex):
                found = has_flex(model)
        except Exception:
            log.error('Failed to look for a flex endpoint: %s'
                      % traceback_error())
        self.checked.emit(model, found)


class EngineWorker(QObject):
    clear = pyqtSignal()
    translate = pyqtSignal(str)
    result = pyqtSignal(str)
    complete = pyqtSignal()
    check = pyqtSignal()
    usage = pyqtSignal(object)

    def __init__(self, translator):
        QObject.__init__(self)
        self.translator = translator
        self.translate.connect(self.translate_text)
        self.check.connect(self.check_usage)

    @pyqtSlot(str)
    def translate_text(self, text):
        self.clear.emit()
        self.result.emit(_('Translating...'))
        try:
            translation = self.translator.translate(text)
            if isinstance(translation, GeneratorType):
                clear = True
                for text in translation:
                    if clear:
                        self.clear.emit()
                        clear = False
                    self.result.emit(text)
                    time.sleep(0.05)
            else:
                self.clear.emit()
                self.result.emit(translation)
            self.complete.emit()
        except Exception as e:
            self.clear.emit()
            error_message = traceback_error()
            # What the server said first, the traceback below it.
            self.result.emit(describe_error(e) + '\n\n' + error_message)
            log.error(error_message)

    @pyqtSlot()
    def check_usage(self):
        self.usage.emit(self.translator.get_usage())


class EngineTester(QDialog):
    usage_thread = QThread()
    translation_thread = QThread()

    def __init__(self, parent, translator, target_lang=None):
        QDialog.__init__(self, parent)
        self.preferred_lang = target_lang
        self.translator = translator
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(_('Test Translation Engine'))
        self.setModal(True)
        self.setMinimumWidth(500)
        # self.setMaximumHeight(300)
        self.layout()
        self.show()

    def layout(self):
        layout = QGridLayout(self)

        source = QPlainTextEdit()
        source.setPlainText('Hello World!')
        cursor = source.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        source.setTextCursor(cursor)
        layout.addWidget(source, 0, 0, 1, 3)

        target = QPlainTextEdit()
        layout.addWidget(target, 1, 0, 1, 3)

        source_lang = SourceLang()
        source_lang.set_codes(self.translator.lang_codes.get('source'))
        layout.addWidget(source_lang, 2, 0)

        def change_source_lang(lang):
            self.translator.set_source_lang(lang)
        change_source_lang(source_lang.currentText())
        source_lang.currentTextChanged.connect(change_source_lang)

        target_lang = TargetLang()
        target_lang.set_codes(
            self.translator.lang_codes.get('target'),
            self.preferred_lang)
        layout.addWidget(target_lang, 2, 1)

        def change_target_lang(lang):
            self.translator.set_target_lang(lang)
        change_target_lang(target_lang.currentText())
        target_lang.currentTextChanged.connect(change_target_lang)

        translate = with_icon(QPushButton(_('Translate')), 'forward')
        layout.addWidget(translate, 2, 2)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

        usage = secondary(QLabel(_('Usage: checking...')))
        usage.setVisible(False)
        layout.addWidget(usage, 3, 0, 1, 3)

        self.usage_worker = EngineWorker(self.translator)
        self.usage_worker.moveToThread(self.usage_thread)
        self.usage_thread.finished.connect(self.usage_worker.deleteLater)
        self.usage_thread.start()

        def check_usage(text):
            if text is not None:
                usage.setText(_('Usage: {}').format(text))
                usage.setVisible(True)
            else:
                usage.setVisible(False)
        self.usage_worker.usage.connect(check_usage)
        self.usage_worker.check.emit()

        self.translate_worker = EngineWorker(self.translator)
        self.translate_worker.moveToThread(self.translation_thread)
        self.translation_thread.finished.connect(
            self.translate_worker.deleteLater)
        self.translation_thread.start()

        self.translate_worker.clear.connect(target.clear)
        self.translate_worker.result.connect(target.insertPlainText)
        self.translate_worker.complete.connect(self.usage_worker.check.emit)

        def test_translate():
            self.translate_worker.translate.emit(source.toPlainText())
        translate.clicked.connect(test_translate)
        tidy(self)

    def done(self, result):
        QDialog.done(self, result)
        self.usage_thread.quit()
        self.usage_thread.wait()
        self.translation_thread.quit()
        self.translation_thread.wait()
