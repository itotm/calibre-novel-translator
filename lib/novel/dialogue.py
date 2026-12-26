"""Dialogue punctuation.

A chapter is translated by a handful of independent requests, and nothing in
them says how direct speech is punctuated. Left to itself a model picks
whatever its target language usually does -- and picks it again, differently,
three chapters later: the same book came back with guillemets in one chapter
and straight quotes in the next.

The source already answers the question, so it is answered once for the whole
book by counting marks over every source paragraph, and the answer is stated
in the system prompt of every single request. It is deliberately not
persisted: the same book yields the same counts, so recomputing on a resumed
run gives the same rule.
"""
import re

from .text import model_text


# Opening mark -> how to describe the pair to the model. Only the opening
# mark is counted: a closing one that is also an apostrophe would count
# every contraction in the book.
DIALOGUE_MARKS = (
    ('«', '«…»', 'guillemets'),
    ('“', '“…”', 'curly double quotation marks'),
    ('„', '„…“', 'low-high double quotation marks'),
    ('"', '"…"', 'straight double quotation marks'),
    ('‘', '‘…’', 'curly single quotation marks'),
    ('‹', '‹…›', 'single guillemets'),
    ('「', '「…」', 'corner brackets'),
    ('『', '『…』', 'white corner brackets'),
)

# Dashes that open a line of dialogue when they open a paragraph. Only
# that position is counted: the same characters in the middle of a
# sentence are parenthetical, not speech.
DIALOGUE_DASHES = ('—', '–', '―', '-')

# The conventions a user can prescribe instead of having the source
# read. Each is what detect_dialogue_style would report for a book that
# follows it: the primary pair, the pair used for a quotation inside a
# line of speech, and whether lines of speech open with a dash. The
# pairs are given outright rather than looked up in DIALOGUE_MARKS,
# which only knows the marks worth counting: a reversed guillemet opens
# speech in German and closes it in French, so it is never counted.
DIALOGUE_CONVENTIONS = {
    'curly_double': {
        'label': '“…”  curly double quotation marks (‘…’ inside)',
        'primary': ('“…”', 'curly double quotation marks'),
        'nested': ('‘…’', 'curly single quotation marks'),
        'dash': False},
    'curly_single': {
        'label': '‘…’  curly single quotation marks (“…” inside)',
        'primary': ('‘…’', 'curly single quotation marks'),
        'nested': ('“…”', 'curly double quotation marks'),
        'dash': False},
    'straight_double': {
        'label': '"…"  straight double quotation marks (\'…\' inside)',
        'primary': ('"…"', 'straight double quotation marks'),
        'nested': ("'…'", 'straight single quotation marks'),
        'dash': False},
    'guillemets': {
        'label': '«…»  guillemets (“…” inside)',
        'primary': ('«…»', 'guillemets'),
        'nested': ('“…”', 'curly double quotation marks'),
        'dash': False},
    'reversed_guillemets': {
        'label': '»…«  reversed guillemets (›…‹ inside)',
        'primary': ('»…«', 'reversed guillemets'),
        'nested': ('›…‹', 'reversed single guillemets'),
        'dash': False},
    'low_high': {
        'label': '„…“  low-high quotation marks (‚…‘ inside)',
        'primary': ('„…“', 'low-high double quotation marks'),
        'nested': ('‚…‘', 'low-high single quotation marks'),
        'dash': False},
    'dash': {
        'label': '—  dash at the start of each line of speech',
        'primary': None,
        'nested': ('“…”', 'curly double quotation marks'),
        'dash': True},
    'corner': {
        'label': '「…」  corner brackets (『…』 inside)',
        'primary': ('「…」', 'corner brackets'),
        'nested': ('『…』', 'white corner brackets'),
        'dash': False},
}

# Below this many occurrences a mark is noise -- a stray quotation in an
# epigraph, a measurement in inches -- rather than the book's convention.
_DIALOGUE_MIN_COUNT = 6

# A second mark is reported as the nested one only when it is common
# enough to be a convention of its own rather than an accident.
_DIALOGUE_NESTED_RATIO = 0.05

# Share of paragraphs that must open with a dash before dash dialogue is
# reported. Real dash dialogue runs through whole conversations.
_DIALOGUE_DASH_RATIO = 0.03


def detect_book_dialogue_style(chapters):
    """Return how the book punctuates direct speech, chapter by chapter.

    :chapters: an iterable of chapters, each an iterable of source
        paragraph strings.

    Every chapter that shows a convention votes for it, and the book
    follows the convention most chapters use; the raw counts then come
    from those chapters alone. A raw count over the whole book let a
    preface or an afterword decide -- an essay quoting at length in
    straight marks outweighed a novel that opens speech with guillemets
    a few times a page -- and a vote is what a preface cannot win.
    The result is that of :func:`detect_dialogue_style`, plus ``votes``
    (chapters that chose the winner) and ``voters`` (chapters that
    showed any convention), both for the log.
    """
    chapters = [list(texts) for texts in chapters]
    votes = {}
    styles = []
    for texts in chapters:
        style = detect_dialogue_style(texts)
        styles.append(style)
        choice = style['primary'] or ('dash' if style['dash'] else None)
        if choice:
            votes[choice] = votes.get(choice, 0) + 1
    if not votes:
        style = detect_dialogue_style(
            text for texts in chapters for text in texts)
        style.update(votes=0, voters=0)
        return style
    winner = max(votes, key=lambda choice: (
        votes[choice],
        sum(s['counts'].get(choice, 0) for s in styles)))
    chosen = [
        texts for texts, style in zip(chapters, styles)
        if (style['primary'] or ('dash' if style['dash'] else None))
        == winner]
    style = detect_dialogue_style(
        text for texts in chosen for text in texts)
    style.update(votes=votes[winner], voters=sum(votes.values()))
    return style


def detect_dialogue_style(texts):
    """Return how the source punctuates direct speech.

    :texts: an iterable of source paragraph strings.

    The result is a dict with ``primary`` and ``nested`` (the opening
    mark of the most and second-most frequent pair, or None), ``dash``
    (whether paragraphs open a line of speech with a dash) and ``counts``
    (the raw tally, for the log). Everything is None/False/empty for a
    text that punctuates nothing, which is a normal answer: a book with
    no dialogue at all needs no rule.
    """
    counts = {}
    dash_paragraphs = 0
    paragraphs = 0
    for text in texts:
        if not text:
            continue
        paragraphs += 1
        for mark, _pair, _name in DIALOGUE_MARKS:
            found = text.count(mark)
            if found:
                counts[mark] = counts.get(mark, 0) + found
        head = text.lstrip()
        if len(head) > 1 and head[0] in DIALOGUE_DASHES \
                and head[1] not in DIALOGUE_DASHES:
            dash_paragraphs += 1
    ranked = [mark for mark, total in sorted(
        counts.items(), key=lambda item: (-item[1], item[0]))
        if total >= _DIALOGUE_MIN_COUNT]
    primary = ranked[0] if ranked else None
    nested = None
    if primary and len(ranked) > 1 \
            and counts[ranked[1]] >= counts[primary] * _DIALOGUE_NESTED_RATIO:
        nested = ranked[1]
    dash = bool(paragraphs) and \
        dash_paragraphs >= max(3, paragraphs * _DIALOGUE_DASH_RATIO)
    return {
        'primary': primary,
        'nested': nested,
        'dash': dash,
        'counts': counts,
        'dash_paragraphs': dash_paragraphs,
        'paragraphs': paragraphs,
    }


def _dialogue_pair(mark):
    """The pair and the name of a mark: an opening mark as counted by
    detection, or a ``(pair, name)`` tuple as a convention states it."""
    if isinstance(mark, tuple):
        return mark
    for opening, pair, name in DIALOGUE_MARKS:
        if opening == mark:
            return pair, name
    return mark, mark


def has_speech(text):
    """Whether a source paragraph has direct speech in it: it opens with a
    dash, or holds a pair of marks that is not an apostrophe."""
    head = (text or '').lstrip()
    if len(head) > 1 and head[0] in DIALOGUE_DASHES \
            and head[1] not in DIALOGUE_DASHES:
        return True
    # A straight single quote opens speech when it opens a word.
    return any(mark in head for mark, _pair, _name in DIALOGUE_MARKS) \
        or bool(re.search(r"(?:^|[\s(—–])'\w", head))


def dialogue_convention_style(key):
    """The style dict of a convention in ``DIALOGUE_CONVENTIONS``, in
    the shape :func:`detect_dialogue_style` returns, or None."""
    convention = DIALOGUE_CONVENTIONS.get(key)
    if convention is None:
        return None
    return {
        'primary': convention['primary'],
        'nested': convention['nested'],
        'dash': convention['dash'],
        'counts': {},
    }


def dialogue_instruction(style):
    """Turn :func:`detect_dialogue_style` output -- or a convention's
    style, see :func:`dialogue_convention_style` -- into prompt text.

    Returns '' when there is no convention worth stating, so the
    placeholder simply disappears from the system prompt.
    """
    if not style:
        return ''
    primary = style.get('primary')
    if not (primary or style.get('dash')):
        return ''
    parts = [model_text('Dialogue punctuation.')]
    if primary:
        pair, name = _dialogue_pair(primary)
        parts.append(model_text(
            'The source marks direct speech with {name} ({pair}). Use '
            'exactly those characters in the translation, everywhere, '
            'even where the target language would normally prefer '
            'others.').format(name=name, pair=pair))
    nested = style.get('nested')
    if nested:
        pair, name = _dialogue_pair(nested)
        parts.append(model_text(
            'A quotation inside a line of speech is marked with {name} '
            '({pair}); keep that distinction.').format(
                name=name, pair=pair))
    if style.get('dash'):
        parts.append(model_text(
            'Lines of dialogue that open with a dash in the source open '
            'with the same dash in the translation.'))
    parts.append(model_text(
        'This is the convention of the whole book. Follow it in every '
        'chapter, whatever a particular passage in front of you happens '
        'to use, and never switch to another set of marks partway '
        'through.'))
    return ' '.join(parts)


def dialogue_task(style):
    """The convention of :func:`dialogue_instruction` in one line."""
    if not style:
        return ''
    parts = []
    if style.get('primary'):
        pair, _name = _dialogue_pair(style['primary'])
        parts.append(model_text('Put direct speech between {} and {}').format(
            *pair.split('…')))
    if style.get('nested'):
        pair, _name = _dialogue_pair(style['nested'])
        parts.append(model_text(
            'a quotation inside it between {} and {}').format(
                *pair.split('…')))
    if style.get('dash'):
        parts.append(model_text(
            'a line of dialogue that opens with a dash keeps the dash'))
    return '; '.join(parts)
