"""The widgets of a list of settings, built from what ``lib.settings``
says about each."""
import json

from qt.core import (  # type: ignore
    Qt, QWidget, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QCheckBox, QComboBox, QSpinBox, QDoubleSpinBox)

from .style import NEGATIVE


load_translations()  # type: ignore


def no_wheel(widget):
    """Let the wheel scroll the page: over a spin box or a combo box it
    would change a value nobody meant to touch."""
    widget.wheelEvent = lambda event: event.ignore()
    return widget


class Field:
    """One setting and the widget that edits it."""

    def __init__(self, setting, default):
        self.setting = setting
        self.default = default
        self.given = self.shown = None
        self.widget = getattr(self, '_make_%s' % setting.kind)()
        tooltip = '\n\n'.join(filter(None, (
            setting.tooltip, self._default_note())))
        if tooltip:
            self.widget.setToolTip(tooltip)

    def _default_note(self):
        """The default, said where it is not in sight: a preset that
        differs from it looks like one that does not."""
        kind, default = self.setting.kind, self.default
        if kind in ('line', 'text', 'json'):
            return ''
        if kind == 'bool':
            text = _('on') if default else _('off')
        elif kind == 'choice':
            text = dict(self.setting.choices).get(default, default)
        else:
            text = '{:g}'.format(default) if default else '0'
        return _('Default: {}').format(text)

    def _number(self, widget):
        setting = self.setting
        widget.setRange(setting.minimum, setting.maximum)
        widget.setSingleStep(setting.step)
        if setting.row and setting.title:
            widget.setPrefix('%s: ' % setting.title)
        widget.setSuffix(setting.suffix)
        if setting.zero:
            widget.setSpecialValueText(setting.zero)
        return no_wheel(widget)

    def _make_int(self):
        return self._number(QSpinBox())

    def _make_float(self):
        widget = QDoubleSpinBox()
        widget.setDecimals(self.setting.decimals)
        return self._number(widget)

    def _make_bool(self):
        widget = QCheckBox(self.setting.title)
        return widget

    def _make_choice(self):
        widget = QComboBox()
        for value, text in self.setting.choices:
            widget.addItem(text, value)
        return no_wheel(widget)

    def _make_line(self):
        widget = QLineEdit()
        widget.setPlaceholderText(self._placeholder())
        return widget

    def _make_text(self):
        widget = QPlainTextEdit()
        widget.setFixedHeight(self.setting.height)
        widget.setPlaceholderText(self._placeholder())
        return widget

    def _make_json(self):
        widget = self._make_text()
        widget.textChanged.connect(self._mark_json)
        return widget

    def _placeholder(self):
        # What an empty field stands for, when it stands for something.
        placeholder = self.setting.placeholder
        if not placeholder and self.default and not self.setting.blank:
            placeholder = str(self.default)
        return placeholder

    def json_error(self):
        """Whether the text is meant to be a JSON object and is not. The
        engine ignores such a text, so it is said here."""
        if self.setting.kind != 'json':
            return False
        text = self.widget.toPlainText().strip()
        try:
            return bool(text) and not isinstance(json.loads(text), dict)
        except ValueError:
            return True

    def _mark_json(self):
        self.widget.setStyleSheet(
            'border: 1px solid %s;' % NEGATIVE if self.json_error() else '')

    def value(self):
        """The value as it was given when the user left it alone: a
        widget may not be able to show it (a number beyond its range),
        and looking at a setting does not change it."""
        edited = self._read()
        return self.given if edited == self.shown else edited

    def _read(self):
        kind, widget = self.setting.kind, self.widget
        if kind == 'bool':
            return widget.isChecked()
        if kind == 'int':
            return widget.value()
        if kind == 'float':
            return round(widget.value(), self.setting.decimals)
        if kind == 'choice':
            return widget.currentData()
        if kind == 'line':
            return widget.text().strip()
        return widget.toPlainText().strip()

    def set_value(self, value):
        kind, widget = self.setting.kind, self.widget
        value = self.setting.clean(value, self.default)
        self.given = value
        if kind == 'bool':
            widget.setChecked(value)
        elif kind in ('int', 'float'):
            widget.setValue(value or 0)
        elif kind == 'choice':
            widget.setCurrentIndex(max(widget.findData(value), 0))
        else:
            # A default is shown greyed out, not typed in: left empty, the
            # field follows it.
            shown = value if value != self.default or self.setting.blank \
                else ''
            if kind == 'line':
                widget.setText(shown or '')
                widget.setCursorPosition(0)
            else:
                widget.setPlainText(shown or '')
        self.shown = self._read()


class SettingsForm(QWidget):
    """A form over a list of settings.

    It holds the values while they are edited and writes nothing:
    :meth:`set_values` shows a set of them, :meth:`values` reads them
    back.
    """

    def __init__(self, settings, default_for=None, parent=None):
        """
        :default_for: callable(setting), the default where it is not the
            one the setting declares.
        """
        QWidget.__init__(self, parent)
        self.fields = {}
        self.form = QFormLayout(self)
        self._advanced = []
        # The rows more than one setting shares: {(row, advanced): layout}.
        rows = {}
        for setting in sorted(settings, key=lambda item: item.advanced):
            field = Field(
                setting,
                default_for(setting) if default_for else setting.default)
            self.fields[setting.key] = field
            if not setting.row:
                self.add_row(setting.label, field.widget, setting.advanced)
                continue
            place = (setting.row, setting.advanced)
            if place not in rows:
                container = QWidget()
                rows[place] = QHBoxLayout(container)
                rows[place].setContentsMargins(0, 0, 0, 0)
                self.add_row(setting.row, container, setting.advanced)
            if setting.kind == 'choice' and setting.title:
                rows[place].addWidget(QLabel(setting.title))
            stretch = 1 if setting.kind == 'line' else 0
            rows[place].addWidget(field.widget, stretch)
        for (row, _advanced), layout in rows.items():
            # At their own width, unless one of them is a line of text.
            if not any(setting.kind == 'line' for setting in settings
                       if setting.row == row):
                layout.addStretch(1)
        if self._advanced:
            self.show_advanced = QCheckBox(_('Show'))
            self.show_advanced.setToolTip(_(
                'Parameters a book seldom has a use for. They are shown '
                'on their own in a preset that changes one.'))
            first = self._advanced[0]
            self.form.insertRow(
                first, _('Advanced parameters'), self.show_advanced)
            self._advanced = [index + 1 for index in self._advanced]
            self.show_advanced.toggled.connect(self._toggle_advanced)
            self._toggle_advanced(False)

    def add_row(self, label, widget, advanced=False):
        if advanced:
            self._advanced.append(self.form.rowCount())
        self.form.addRow(QLabel(label) if label else '', widget)

    def _toggle_advanced(self, visible):
        for index in self._advanced:
            self.form.setRowVisible(index, bool(visible))

    def set_values(self, values):
        for key, field in self.fields.items():
            field.set_value(values.get(key))
        if self._advanced:
            self.show_advanced.setChecked(any(
                field.setting.advanced and field.value() != field.default
                for field in self.fields.values()))

    def values(self):
        return {key: field.value() for key, field in self.fields.items()}

    def error(self):
        """What is wrong with the values, or None."""
        for field in self.fields.values():
            if field.json_error():
                return _('"{}" is not a JSON object.').format(
                    field.setting.label)
        return None


def align_labels(layouts):
    """Give the labels of several form layouts one above the other the
    same width, so that the fields of a page line up."""
    labels = []
    for layout in layouts:
        for row in range(layout.rowCount()):
            item = layout.itemAt(row, QFormLayout.ItemRole.LabelRole)
            if item is not None and item.widget() is not None:
                labels.append(item.widget())
    width = max(label.sizeHint().width() for label in labels)
    for label in labels:
        label.setMinimumWidth(width)
        label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
