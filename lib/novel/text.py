"""Small pieces of text: what goes to the model, what goes to the log."""
import re


def model_text(message):
    """Mark text that is sent to the model rather than shown to the user.

    It is a no-op at runtime; what it does is keep the string out of the
    translation catalogs. Prompt scaffolding must stay in one language,
    and it is not the language of the interface: a translator meeting
    these strings in a .po file has no way of telling them apart from
    labels, and translating them would hand the model instructions in
    one language wrapped around a prompt written in another.

    User-facing text -- log lines, progress, errors -- keeps using
    ``_()`` as usual.
    """
    return message


# Two placeholders of the shipped prompt are empty on most books --
# there is no author brief, or the source punctuates nothing -- and a
# literal substitution would leave their blank lines behind.
_BLANK_LINES_RE = re.compile(r'\n{3,}')


def collapse_blank_lines(text):
    return _BLANK_LINES_RE.sub('\n\n', text or '').strip()


def money(value):
    """A cost in dollars for the log: whole cents and below, without
    the noise of floating point."""
    try:
        value = float(value or 0.0)
    except (TypeError, ValueError):
        return '0'
    text = '%.6f' % value
    text = text.rstrip('0').rstrip('.')
    return text or '0'


def ranges(numbers):
    """``[1, 2, 3, 7, 9, 10]`` as ``"1-3, 7, 9-10"``, for the log."""
    parts = []
    start = previous = None
    for number in sorted(numbers):
        if start is None:
            start = previous = number
        elif number == previous + 1:
            previous = number
        else:
            parts.append(
                str(start) if start == previous else '%d-%d' % (
                    start, previous))
            start = previous = number
    if start is not None:
        parts.append(
            str(start) if start == previous else '%d-%d' % (start, previous))
    return ', '.join(parts)
