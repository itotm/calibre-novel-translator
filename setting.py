import copy
import os.path
import re

from qt.core import (  # type: ignore
    Qt, QLabel, QDialog, QWidget, QLineEdit, QPushButton, QPlainTextEdit,
    QTabWidget, QHBoxLayout, QVBoxLayout, QFileDialog, QColor,
    QIntValidator, QScrollArea, QRadioButton, QCheckBox, QButtonGroup,
    QColorDialog, QSpinBox, QFrame, QPalette, QComboBox,
    QRegularExpression, QFormLayout, QRegularExpressionValidator,
    QBoxLayout)
from calibre.utils.localization import _  # type: ignore

from .lib.config import Configuration, get_config
from .lib.settings import GENERAL_SECTIONS, GENERAL_SETTINGS, changed_values
from .lib.utils import css, is_proxy_available, socks_proxy
from .engines import OpenRouterTranslate
from .components import (
    Footer, AlertMessage, TargetLang, SourceLang, InputFormat, OutputFormat,
    SettingsForm, set_shortcut, Section, align_labels, no_wheel, with_icon,
    tidy, SPACING)
from .preset_page import PresetPage


load_translations()  # type: ignore


def scrolling(content):
    """``content`` as the page of a tab, with a scroll bar."""
    page = QWidget()
    layout = QVBoxLayout(page)
    # No frame: the tab page is the frame, and the sections in it have
    # headings instead of frames of their own.
    area = QScrollArea(page)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(content)
    # The page shows through, instead of a box of another grey.
    area.viewport().setAutoFillBackground(False)
    content.setAutoFillBackground(False)
    layout.addWidget(area)
    return page


class TranslationSetting(QDialog):
    """The settings window.

    The pages hold what is typed into them and one button saves them
    all: :meth:`collect` reads the configuration the window describes,
    and :meth:`save` writes what differs from when it opened.
    """

    def __init__(self, plugin, parent, icon):
        QDialog.__init__(self, parent)
        self.plugin = plugin
        self.icon = icon
        self.alert = AlertMessage(self)
        # A copy, which the pages edit as they like: deleting a key from
        # calibre's own object writes the file at once.
        self.config = Configuration(
            copy.deepcopy(dict(get_config().preferences)))

        self.main_layout()
        self.saved = self.collect()
        self.saved_presets = copy.deepcopy(self.preset_page.state())

    def main_layout(self):
        layout = QVBoxLayout(self)

        self.tabs = QTabWidget()
        self.preset_page = PresetPage(
            self.config,
            lambda: (self.source_lang.currentText(),
                     self.target_lang.currentText()))
        for page, title in (
                (self.layout_general(), _('General')),
                (self.preset_page, _('Presets')),
                (self.layout_translation(), _('Translation')),
                (self.layout_content(), _('Content'))):
            self.tabs.addTab(scrolling(page), title)
        layout.addWidget(self.tabs)

        save_button = with_icon(QPushButton(_('&Save')), 'save')
        save_button.setAutoDefault(False)
        save_button.clicked.connect(self._save_pressed)
        set_shortcut(
            save_button, 'save', self._save_pressed, save_button.text())
        bottom = QHBoxLayout()
        bottom.addWidget(Footer(), 1)
        bottom.addWidget(save_button)
        layout.addLayout(bottom)
        tidy(self)

    # -- saving ------------------------------------------------------------

    def collect(self):
        """The configuration as the window has it now, the presets
        apart."""
        self.collect_general()
        self.collect_translation()
        self.collect_content()
        return copy.deepcopy(dict(self.config.preferences))

    def problem(self):
        """The first thing that cannot be saved: ``(tab, message)``."""
        for index, check in enumerate((
                self.general_problem, self.preset_page.problem,
                lambda: None, self.content_problem)):
            message = check()
            if message:
                return index, message
        return None

    def is_changed(self):
        return self.collect() != self.saved \
            or self.preset_page.state() != self.saved_presets

    def save(self):
        """Write what was changed. Returns whether it could be."""
        problem = self.problem()
        if problem:
            self.tabs.setCurrentIndex(problem[0])
            self.alert.pop(problem[1], 'warning')
            return False
        values, presets = self.collect(), self.preset_page.state()
        # Into the configuration as it is now: other windows write to it
        # while this one is open.
        config = get_config()
        for key in {*values, *self.saved}:
            if key not in values:
                config.delete(key)
            elif key not in self.saved or values[key] != self.saved[key]:
                config.update({key: values[key]})
        config.update(self.preset_page.presets.dump())
        config.commit()
        self.saved, self.saved_presets = values, copy.deepcopy(presets)
        return True

    def _save_pressed(self):
        if self.save():
            self.alert.pop(_('The setting has been saved.'))

    def done(self, result):
        if self.is_changed():
            answer = self.alert.ask_save(_(
                'The settings were changed. Save the changes?'))
            if answer == 'cancel' or answer == 'save' and not self.save():
                return
        self.preset_page.stop()
        QDialog.done(self, result)

    # -- the pages ---------------------------------------------------------

    def layout_general(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Output Path
        radio_group = Section(_('Output Path'))
        radio_layout = QHBoxLayout()
        library_radio = QRadioButton(_('Library'))
        self.path_radio = QRadioButton(_('Path'))
        radio_layout.addWidget(library_radio)
        radio_layout.addWidget(self.path_radio)
        self.output_path_entry = QLineEdit()
        self.output_path_entry.setPlaceholderText(
            _('Choose a path to store translated book(s)'))
        self.output_path_entry.setText(self.config.get('output_path'))
        radio_layout.addWidget(self.output_path_entry)
        output_path_button = QPushButton(_('Choose'))

        radio_layout.addWidget(output_path_button)
        radio_group.setLayout(radio_layout)
        layout.addWidget(radio_group)

        def choose_output_type(checked):
            output_path_button.setDisabled(checked)
            self.output_path_entry.setDisabled(checked)
            self.config.update(to_library=checked)
        library_radio.toggled.connect(choose_output_type)

        if self.config.get('to_library'):
            library_radio.setChecked(True)
        else:
            self.path_radio.setChecked(True)
        choose_output_type(library_radio.isChecked())

        def choose_output_path():
            path = QFileDialog.getExistingDirectory()
            self.output_path_entry.setText(path)
        output_path_button.clicked.connect(choose_output_path)

        # preferred Format
        format_group = Section(_('Preferred Format'))
        format_layout = QFormLayout(format_group)
        input_format = InputFormat()
        output_format = OutputFormat()
        format_layout.addRow(_('Input Format'), input_format)
        format_layout.addRow(_('Output Format'), output_format)
        layout.addWidget(format_group)

        self.apply_form_layout_policy(format_layout)

        input_format.setCurrentText(self.config.get('input_format'))
        output_format.setCurrentText(self.config.get('output_format'))

        def change_input_format(format):
            if format == _('Ebook Specific'):
                self.config.delete('input_format')
            else:
                self.config.update(input_format=format)
        input_format.currentTextChanged.connect(change_input_format)
        output_format.currentTextChanged.connect(
            lambda format: self.config.update(output_format=format))

        # Network Proxy
        proxy_group = Section(_('Network Proxy'))
        proxy_layout = QHBoxLayout()

        is_proxy_enabled = self.config.get('proxy_enabled', False)

        self.proxy_enabled = QCheckBox(_('Enable'))
        self.proxy_enabled.setChecked(is_proxy_enabled)
        proxy_layout.addWidget(self.proxy_enabled)

        self.proxy_type = QComboBox()
        self.proxy_type.addItems(['http', 'socks5'])
        self.proxy_type.setStyleSheet('text-transform:uppercase;')
        self.proxy_type.setEnabled(is_proxy_enabled)
        proxy_layout.addWidget(self.proxy_type)

        current_proxy_type = self.config.get('proxy_type')
        if current_proxy_type is not None:
            self.proxy_type.setCurrentText(current_proxy_type)

        self.proxy_host = QLineEdit()
        rule = r'^(http://|)([a-zA-Z\d]+:[a-zA-Z\d]+@|)' \
               r'(([a-zA-Z\d]|-)*[a-zA-Z\d]\.){1,}[a-zA-Z\d]+$'
        self.host_validator = QRegularExpressionValidator(
            QRegularExpression(rule))
        self.proxy_host.setPlaceholderText(
            _('Host') + ' (127.0.0.1, user:pass@127.0.0.1)')
        self.proxy_host.setEnabled(is_proxy_enabled)
        proxy_layout.addWidget(self.proxy_host, 4)

        self.proxy_port = QLineEdit()
        self.proxy_port.setPlaceholderText(_('Port'))
        port_validator = QIntValidator()
        port_validator.setRange(0, 65536)
        self.proxy_port.setValidator(port_validator)
        self.proxy_port.setEnabled(is_proxy_enabled)
        proxy_layout.addWidget(self.proxy_port, 1)

        self.proxy_port.textChanged.connect(
            lambda num: self.proxy_port.setText(
                num if not num or int(num) < port_validator.top()
                else str(port_validator.top())))

        proxy_test = QPushButton(_('Test'))
        proxy_test.clicked.connect(self.test_proxy_connection)
        proxy_layout.addWidget(proxy_test)

        proxy_group.setLayout(proxy_layout)
        layout.addWidget(proxy_group)

        def fill_proxy_setting(proxy_type):
            self.proxy_host.clear()
            self.proxy_port.clear()
            host, port = self.proxy_settings().get(proxy_type) or ['', '']
            self.proxy_host.setText(host)
            self.proxy_port.setText(str(port))
        fill_proxy_setting(self.proxy_type.currentText())
        self.proxy_type.currentTextChanged.connect(fill_proxy_setting)

        def enable_network_proxy(enable):
            self.proxy_type.setEnabled(enable)
            self.proxy_host.setEnabled(enable)
            self.proxy_port.setEnabled(enable)
            self.config.update(proxy_enabled=enable)
        self.proxy_enabled.toggled.connect(enable_network_proxy)

        misc_widget = QWidget()
        misc_layout = QHBoxLayout(misc_widget)
        misc_layout.setContentsMargins(0, 0, 0, 0)

        # Cache
        cache_group = Section(_('Cache'))
        cache_layout = QHBoxLayout(cache_group)
        cache_enabled = QCheckBox(_('Enable'))
        cache_manage = QLabel('<a href="#">%s</a>' % _('Manage'))
        cache_layout.addWidget(cache_enabled)
        cache_layout.addStretch(1)
        cache_layout.addWidget(cache_manage)
        misc_layout.addWidget(cache_group, 1)

        cache_manage.linkActivated.connect(
            lambda link: self.plugin.show_cache())

        cache_enabled.setChecked(self.config.get('cache_enabled'))
        cache_enabled.toggled.connect(
            lambda checked: self.config.update(cache_enabled=checked))

        # Notification
        notice_group = Section(_('Notification'))
        notice_layout = QHBoxLayout(notice_group)
        notice = QCheckBox(_('Enable'))
        notice_layout.addWidget(notice)
        misc_layout.addWidget(notice_group, 1)

        layout.addWidget(misc_widget)

        notice.setChecked(self.config.get('show_notification', True))
        notice.toggled.connect(
            lambda checked: self.config.update(show_notification=checked))

        layout.addStretch(1)

        return widget

    def layout_translation(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # What a new translation starts with. Every engine speaks its own
        # set of languages; the ones of the main engine stand for all.
        language_group = Section(_('Preferred Language'))
        language_layout = QFormLayout(language_group)
        codes = OpenRouterTranslate.lang_codes
        self.source_lang = no_wheel(SourceLang())
        self.source_lang.set_codes(
            codes['source'], self.config.get('source_lang'), True)
        self.target_lang = no_wheel(TargetLang())
        self.target_lang.set_codes(
            codes['target'], self.config.get('target_lang'))
        self.source_lang.activated.connect(
            lambda index: self.config.update(
                source_lang=self.source_lang.currentText() if index else None))
        self.target_lang.activated.connect(
            lambda index: self.config.update(
                target_lang=self.target_lang.currentText()))
        language_layout.addRow(_('Source Language'), self.source_lang)
        language_layout.addRow(_('Target Language'), self.target_lang)
        layout.addWidget(language_group)

        values = {setting.key: self.config.get(setting.key)
                  for setting in GENERAL_SETTINGS}
        self.general_forms = []
        for title, settings in GENERAL_SECTIONS:
            section = Section(title)
            section_layout = QVBoxLayout(section)
            form = SettingsForm(settings)
            form.set_values(values)
            section_layout.addWidget(form)
            self.general_forms.append(form)
            layout.addWidget(section)
        align_labels([
            language_layout, *(form.form for form in self.general_forms)])
        layout.addStretch(1)
        return widget

    def layout_content(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Translation Position
        position_radios = QWidget()
        position_radios_layout = QVBoxLayout(position_radios)
        position_radios_layout.setContentsMargins(0, 0, 0, 0)
        below_original = QRadioButton(_('Below original'))
        above_original = QRadioButton(_('Above original'))
        right_to_original = QRadioButton(
            '%s (%s)' % (_('Right to original'), _('Beta')))
        left_to_original = QRadioButton(
            '%s (%s)' % (_('Left to original'), _('Beta')))
        delete_original = QRadioButton(_('With no original'))
        position_radios_layout.addWidget(below_original)
        position_radios_layout.addWidget(above_original)
        position_radios_layout.addWidget(right_to_original)
        position_radios_layout.addWidget(left_to_original)
        position_radios_layout.addWidget(delete_original)
        position_radios_layout.addStretch(1)

        position_samples = QWidget()
        position_samples_layout = QVBoxLayout(position_samples)
        position_samples_layout.setContentsMargins(0, 0, 0, 0)
        position_samples_layout.setSpacing(SPACING)
        original_sample = QLabel(_('Original'))
        original_sample.setAlignment(Qt.AlignCenter)
        original_sample.setWordWrap(True)
        # In the colours of the palette, so a dark theme shows them too:
        # the original dimmed, the translation in the colour of text.
        sample_style = (
            'border:1px solid rgba(127,127,127,.3);border-radius:4px;'
            'background-color:rgba(127,127,127,.1);padding:%dpx;'
            'color:%s;font-size:%dpt;')
        sample_size = 2 * max(self.font().pointSize(), 9)
        palette = self.palette()

        def css(role):
            # With its alpha: a style may give the placeholder colour as
            # the text colour made translucent, which name() drops.
            return 'rgba(%d,%d,%d,%d)' % palette.color(role).getRgb()
        original_sample.setStyleSheet(sample_style % (
            SPACING, css(QPalette.ColorRole.PlaceholderText), sample_size))
        translation_sample = QLabel(_('Translation'))
        translation_sample.setAlignment(Qt.AlignCenter)
        translation_sample.setWordWrap(True)
        translation_sample.setStyleSheet(sample_style % (
            SPACING, css(QPalette.ColorRole.WindowText), sample_size))
        position_samples_layout.addWidget(original_sample, 1)
        position_samples_layout.addWidget(translation_sample, 1)

        position_setup = QWidget()
        position_setup.setVisible(False)
        position_setup_layout = QHBoxLayout(position_setup)
        position_setup_layout.setContentsMargins(0, 0, 0, 0)
        column_gap_type = no_wheel(QComboBox())
        column_gap_value = no_wheel(QSpinBox())
        column_gap_value.setRange(1, 100)
        position_setup_layout.addWidget(QLabel(_('Column Gap')))
        position_setup_layout.addWidget(column_gap_type)
        position_setup_layout.addWidget(column_gap_value)
        percentage_unit = QLabel('%')
        position_setup_layout.addWidget(percentage_unit)
        position_setup_layout.addStretch(1)

        column_gap_type.addItem(_('Percentage'), 'percentage')
        column_gap_type.addItem(_('Space count'), 'space_count')

        column_gap_config = self.config.get('column_gap') or {}
        column_gap_config = column_gap_config.copy()

        current_type = column_gap_config.get('_type')
        current_index = column_gap_type.findData(current_type)
        percentage_unit.setVisible(current_type == 'percentage')
        column_gap_type.setCurrentIndex(current_index)
        column_gap_value.setValue(column_gap_config.get(current_type))

        def change_column_gap_value(value):
            gap_type = column_gap_type.currentData()
            column_gap_config.update({gap_type: value})
            self.config.update(column_gap=column_gap_config)
        column_gap_value.valueChanged.connect(change_column_gap_value)

        def change_column_gap_type(index):
            gap_type = column_gap_type.itemData(index)
            percentage_unit.setVisible(gap_type == 'percentage')
            column_gap_value.setValue(column_gap_config.get(gap_type))
            column_gap_config.update(_type=gap_type)
            self.config.update(column_gap=column_gap_config)
        column_gap_type.currentIndexChanged.connect(change_column_gap_type)

        position_preview = QWidget()
        position_preview_layout = QVBoxLayout(position_preview)
        position_preview_layout.setSpacing(SPACING)
        position_preview_layout.setContentsMargins(0, 0, 0, 0)
        position_preview_layout.addWidget(position_samples, 1)
        position_preview_layout.addWidget(position_setup)

        position_group = Section(_('Translation Position'))
        position_layout = QHBoxLayout(position_group)
        position_layout.addWidget(position_preview, 1)
        position_layout.addSpacing(SPACING)
        position_layout.addWidget(position_radios)

        layout.addWidget(position_group)

        position_map = dict(enumerate(
            ['below', 'above', 'right', 'left', 'only']))
        position_rmap = dict((v, k) for k, v in position_map.items())
        # Add alias for compatibility with lower versions.
        position_rmap['after'] = 0
        position_rmap['before'] = 1
        position_btn_group = QButtonGroup(position_group)
        position_btn_group.addButton(below_original, 0)
        position_btn_group.addButton(above_original, 1)
        position_btn_group.addButton(right_to_original, 2)
        position_btn_group.addButton(left_to_original, 3)
        position_btn_group.addButton(delete_original, 4)

        map_key = self.config.get('translation_position') or 'only'
        if map_key not in position_rmap.keys():
            map_key = 'only'
        position_btn_group.button(position_rmap.get(map_key)).setChecked(True)

        names = ('TopToBottom', 'BottomToTop', 'LeftToRight', 'RightToLeft')
        directions = [getattr(QBoxLayout.Direction, name) for name in names]

        def choose_option(btn_id):
            original_sample.setVisible(btn_id != 4)
            position_samples.layout().setDirection(
                directions[btn_id] if btn_id != 4 else directions[0])
            position_setup.setVisible(btn_id in [2, 3])
            self.config.update(translation_position=position_map.get(btn_id))
        choose_option(position_btn_group.checkedId())
        position_btn_group.idClicked.connect(choose_option)

        # Color group
        color_group = QWidget()
        color_group_layout = QHBoxLayout(color_group)
        color_group_layout.setContentsMargins(0, 0, 0, 0)

        # Original text color
        original_color_group = Section(_('Original Text Color'))
        original_color_layout = QHBoxLayout(original_color_group)
        self.original_color = QLineEdit()
        self.original_color.setText(self.config.get('original_color'))
        self.original_color.setPlaceholderText(
            '%s %s' % (_('e.g.,'), '#0055ff'))
        original_color_show = QLabel()
        original_color_show.setObjectName('original_color_show')
        original_color_show.setFixedWidth(25)
        self.setStyleSheet(
            '#original_color{margin:1px 0;border:1 solid #eee'
            ';border-radius:2px;}')
        original_color_button = QPushButton(_('Choose'))
        original_color_layout.addWidget(original_color_show)
        original_color_layout.addWidget(self.original_color)
        original_color_layout.addWidget(original_color_button)
        color_group_layout.addWidget(original_color_group)

        # Translation Color
        translation_color_group = Section(_('Translation Text Color'))
        translation_color_layout = QHBoxLayout(translation_color_group)
        self.translation_color = QLineEdit()
        self.translation_color.setPlaceholderText(
            '%s %s' % (_('e.g.,'), '#0055ff'))
        self.translation_color.setText(self.config.get('translation_color'))
        translation_color_show = QLabel()
        translation_color_show.setObjectName('translation_color')
        translation_color_show.setFixedWidth(25)
        self.setStyleSheet(
            '#translation_color{margin:1px 0;border:1 solid #eee;'
            'border-radius:2px;}')
        translation_color_button = QPushButton(_('Choose'))
        translation_color_layout.addWidget(translation_color_show)
        translation_color_layout.addWidget(self.translation_color)
        translation_color_layout.addWidget(translation_color_button)
        color_group_layout.addWidget(translation_color_group)

        layout.addWidget(color_group)

        def show_color(color_show, color):
            valid = QColor(color).isValid()
            color_show.setStyleSheet(
                'background-color:{};border-color:{};'
                .format(valid and color or 'black',
                        valid and color or 'black'))
        show_color(original_color_show, self.original_color.text())
        show_color(translation_color_show, self.translation_color.text())

        self.original_color.textChanged.connect(
            lambda: show_color(
                original_color_show, self.original_color.text()))
        self.translation_color.textChanged.connect(
            lambda: show_color(
                translation_color_show, self.translation_color.text()))

        def create_color_picker(color_widget, color_show):
            color_picker = QColorDialog(self)
            color_picker.setOption(
                QColorDialog.ColorDialogOption.DontUseNativeDialog)
            color_picker.colorSelected.connect(
                lambda color: color_widget.setText(color.name()))
            color_picker.colorSelected.connect(
                lambda color: show_color(color_show, color.name()))
            return color_picker

        original_color_picker = create_color_picker(
            self.original_color, original_color_show)
        original_color_button.clicked.connect(original_color_picker.open)
        translation_color_picker = create_color_picker(
            self.translation_color, translation_color_show)
        translation_color_button.clicked.connect(translation_color_picker.open)

        # Priority element
        priority_group = Section(_('Priority Element'))
        priority_layout = QVBoxLayout(priority_group)
        self.priority_rules = QPlainTextEdit()
        self.priority_rules.setPlaceholderText(
            '%s %s' % (_('e.g.,'), 'section, #content, div.portion'))
        self.priority_rules.setMinimumHeight(100)
        self.priority_rules.insertPlainText(
            '\n'.join(self.config.get('priority_rules') or []))
        priority_layout.addWidget(QLabel(
            _('CSS selectors for priority elements. One rule per line:')))
        priority_layout.addWidget(self.priority_rules)
        priority_layout.addWidget(QLabel('%s%s' % (
            _('Tip: '),
            _('Stop further extraction once elements match these rules.'))))
        layout.addWidget(priority_group)

        # Ignore element
        element_group = Section(_('Ignore Element'))
        element_layout = QVBoxLayout(element_group)
        self.ignore_rules = QPlainTextEdit()
        self.ignore_rules.setPlaceholderText(
            '%s %s' % (_('e.g.,'), 'table, table#report, table.list'))
        self.ignore_rules.setMinimumHeight(100)
        self.ignore_rules.insertPlainText(
            '\n'.join(self.config.get('ignore_rules') or []))
        element_layout.addWidget(QLabel(
            _('CSS selectors to exclude elements. One rule per line:')))
        element_layout.addWidget(self.ignore_rules)
        element_layout.addWidget(QLabel('%s%s' % (
            _('Tip: '),
            _('Do not translate elements that matches these rules.'))))
        layout.addWidget(element_group)

        # Filter Content
        filter_group = Section(_('Ignore Paragraph'))
        filter_layout = QVBoxLayout(filter_group)

        scope_group = QWidget()
        scope_layout = QHBoxLayout(scope_group)
        scope_layout.setContentsMargins(0, 0, 0, 0)
        scope_layout.addWidget(QLabel(_('Scope')))
        scope_text = QRadioButton(_('Text only'))
        scope_text.setChecked(True)
        scope_element = QRadioButton(_('HTML element'))
        scope_layout.addWidget(scope_text)
        scope_layout.addWidget(scope_element, 1)

        mode_group = QWidget()
        mode_layout = QHBoxLayout(mode_group)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.addWidget(QLabel(_('Mode')))
        normal_mode = QRadioButton(_('Normal'))
        normal_mode.setChecked(True)
        inormal_mode = QRadioButton(_('Normal (case-sensitive)'))
        regex_mode = QRadioButton(_('Regular Expression'))
        mode_layout.addWidget(normal_mode)
        mode_layout.addWidget(inormal_mode)
        mode_layout.addWidget(regex_mode)
        mode_layout.addStretch(1)

        tip = QLabel()
        self.filter_rules = QPlainTextEdit()
        self.filter_rules.setMinimumHeight(100)
        self.filter_rules.insertPlainText(
            '\n'.join(self.config.get('filter_rules') or []))

        filter_layout.addWidget(scope_group)
        filter_layout.addWidget(mode_group)
        filter_layout.addWidget(tip)
        filter_layout.addWidget(self.filter_rules)
        filter_layout.addWidget(QLabel('%s%s' % (
            _('Tip: '), _('Do not translate extracted elements that contain '
            'these rules.'))))
        layout.addWidget(filter_group)

        scope_map = dict(enumerate(['text', 'html']))
        scope_rmap = dict((v, k) for k, v in scope_map.items())
        scope_btn_group = QButtonGroup(scope_group)
        scope_btn_group.addButton(scope_text, 0)
        scope_btn_group.addButton(scope_element, 1)

        filter_scope = self.config.get('filter_scope')
        if filter_scope is not None:
            scope_btn_group.button(
                scope_rmap.get(filter_scope)).setChecked(True)

        scope_btn_group.idClicked.connect(
            lambda btn_id: self.config.update(
                filter_scope=scope_map.get(btn_id)))

        mode_map = dict(enumerate(['normal', 'case', 'regex']))
        mode_rmap = dict((v, k) for k, v in mode_map.items())
        mode_btn_group = QButtonGroup(mode_group)
        mode_btn_group.addButton(normal_mode, 0)
        mode_btn_group.addButton(inormal_mode, 1)
        mode_btn_group.addButton(regex_mode, 2)

        tips = (
            _('Exclude paragraph by keyword. One keyword per line:'),
            _('Exclude paragraph by case-sensitive keyword.'
              ' One keyword per line:'),
            _('Exclude paragraph by regular expression pattern.'
              ' One pattern per line:'))

        def choose_filter_mode(btn_id):
            tip.setText(tips[btn_id])
            self.config.update(rule_mode=mode_map.get(btn_id))

        rule_mode = self.config.get('rule_mode')
        if rule_mode is not None:
            mode_btn_group.button(mode_rmap.get(rule_mode)).setChecked(True)
            tip.setText(tips[mode_btn_group.checkedId()])

        mode_btn_group.idClicked.connect(choose_filter_mode)

        # Reserve element
        reserve_group = Section(_('Reserve Element'))
        reserve_layout = QVBoxLayout(reserve_group)
        self.reserve_rules = QPlainTextEdit()
        self.reserve_rules.setPlaceholderText(
            '%s %s' % (_('e.g.,'), 'span.footnote, a#footnote'))
        self.reserve_rules.setMinimumHeight(100)
        self.reserve_rules.insertPlainText(
            '\n'.join(self.config.get('reserve_rules') or []))
        reserve_layout.addWidget(QLabel(
            _('CSS selectors to reserve elements. One rule per line:')))
        reserve_layout.addWidget(self.reserve_rules)
        reserve_layout.addWidget(QLabel('%s%s' % (
            _('Tip: '),
            _('Keep elements that match these rules for extraction.'))))
        layout.addWidget(reserve_group)

        # Ebook Metadata
        metadata_group = Section(_('Ebook Metadata'))
        metadata_layout = QFormLayout(metadata_group)
        self.apply_form_layout_policy(metadata_layout)
        self.metadata_translation = QCheckBox(
            _('Translate all of the metadata information'))
        self.metadata_lang_mark = QCheckBox(
            _('Append target language to title metadata'))
        self.metadata_lang_code = QCheckBox(
            _('Set target language code to language metadata'))
        self.metadata_subject = QPlainTextEdit()
        self.metadata_subject.setPlaceholderText(
            _('Subjects of ebook (one subject per line)'))
        metadata_layout.addRow(
            _('Metadata Translation'), self.metadata_translation)
        metadata_layout.addRow(_('Language Mark'), self.metadata_lang_mark)
        metadata_layout.addRow(_('Language Code'), self.metadata_lang_code)
        metadata_layout.addRow(_('Append Subjects'), self.metadata_subject)
        layout.addWidget(metadata_group)

        self.metadata_translation.setChecked(
            self.config.get('ebook_metadata.metadata_translation', False))
        self.metadata_lang_mark.setChecked(
            self.config.get('ebook_metadata.lang_mark', False))
        self.metadata_lang_code.setChecked(self.config.get(
            'ebook_metadata.lang_code',
            self.config.get('ebook_metadata.language', False)))  # old key
        self.metadata_subject.setPlainText(
            '\n'.join(self.config.get('ebook_metadata.subjects') or []))

        layout.addStretch(1)

        return widget

    def test_proxy_connection(self):
        proxy_type = self.proxy_type.currentText()
        host = self.proxy_host.text()
        port = self.proxy_port.text()
        if not (self.is_valid_data(self.host_validator, host) and port):
            return self.alert.pop(
                _('Proxy host or port is incorrect.'), level='warning')
        if proxy_type == 'http':
            if is_proxy_available(host, port):
                return self.alert.pop(_('The proxy is available.'))
            return self.alert.pop(_('The proxy is not available.'), 'error')
        elif proxy_type == 'socks5':
            try:
                with socks_proxy(host, port) as socket:
                    # Test connection to a known external host
                    test_socket = socket.socket(
                        socket.AF_INET, socket.SOCK_STREAM)
                    test_socket.settimeout(10)
                    test_socket.connect(("www.google.com", 80))
                    test_socket.close()
                    self.alert.pop(_('The proxy is available.'))
            except Exception as e:
                self.alert.pop(
                    _('The proxy is not available.') + f'\nError: {e}',
                    'error')

    def is_valid_data(self, validator, value):
        state = validator.validate(value, 0)[0]
        return state.value == 2

    def proxy_settings(self):
        """The proxies by type, as they are stored."""
        stored = self.config.get('proxy_setting') or {}
        # Compatible with old proxy settings stored as a list.
        if isinstance(stored, list):
            stored = {'http': stored}
        return dict(stored)

    def has_proxy(self):
        return bool(self.config.get('proxy_enabled')
                    or self.proxy_host.text() or self.proxy_port.text())

    def general_problem(self):
        if not self.config.get('to_library') \
                and not os.path.exists(self.output_path_entry.text().strip()):
            return _('The specified path does not exist.')
        if self.has_proxy() and not (
                self.is_valid_data(
                    self.host_validator, self.proxy_host.text())
                and self.proxy_port.text()):
            return _('Proxy host or port is incorrect.')
        return None

    def collect_general(self):
        if not self.config.get('to_library'):
            self.config.update(
                output_path=self.output_path_entry.text().strip())
        proxy_type = self.proxy_type.currentText()
        proxies = self.proxy_settings()
        port = self.proxy_port.text()
        if self.has_proxy():
            proxies[proxy_type] = [
                self.proxy_host.text(), int(port) if port else '']
            self.config.update(proxy_type=proxy_type)
        else:
            proxies.pop(proxy_type, None)
        self.config.update(proxy_setting=proxies)

    def collect_translation(self):
        values = {}
        for form in self.general_forms:
            values.update(form.values())
        changed = changed_values(GENERAL_SETTINGS, values)
        for key in values:
            if key in changed:
                self.config.update({key: changed[key]})
            else:
                self.config.delete(key)

    # The lists typed one item per line: {configuration key: how an item
    # is checked}.
    RULES = {
        'priority_rules': 'css', 'filter_rules': 'regex',
        'ignore_rules': 'css', 'reserve_rules': 'css'}

    def rules(self, key):
        return [rule for rule in getattr(self, key).toPlainText().split('\n')
                if rule.strip()]

    def content_problem(self):
        for field in (self.original_color, self.translation_color):
            if field.text() and not QColor(field.text()).isValid():
                return _('Invalid color value.')
        for key, kind in self.RULES.items():
            for rule in self.rules(key):
                if kind == 'css' and css(rule) is None:
                    return _('{} is not a valid CSS selector.').format(rule)
                if kind == 'regex' \
                        and self.config.get('rule_mode') == 'regex' \
                        and not self.is_valid_regex(rule):
                    return _(
                        '{} is not a valid regular expression.').format(rule)
        return None

    def collect_content(self):
        self.config.update(
            original_color=self.original_color.text() or None,
            translation_color=self.translation_color.text() or None)
        for key in self.RULES:
            rules = self.rules(key)
            if rules:
                self.config.update({key: rules})
            else:
                self.config.delete(key)
        metadata = {
            'metadata_translation': self.metadata_translation.isChecked(),
            'lang_mark': self.metadata_lang_mark.isChecked(),
            'lang_code': self.metadata_lang_code.isChecked()}
        subjects = self.metadata_subject.toPlainText().strip()
        if subjects:
            metadata['subjects'] = [
                subject.strip() for subject in subjects.split('\n')]
        self.config.update(ebook_metadata=metadata)

    def is_valid_regex(self, rule):
        try:
            re.compile(rule)
        except Exception:
            return False
        return True

    def apply_form_layout_policy(self, layout):
        layout.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.setLabelAlignment(Qt.AlignRight)
