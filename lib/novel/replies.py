"""Reading what the model sends back: which translation goes with which
paragraph, and whether it can be one.
"""
import json
import re

from calibre.utils.localization import _  # type: ignore

from .dialogue import DIALOGUE_DASHES, DIALOGUE_MARKS


load_translations()  # type: ignore


# Paragraph markers
# -----------------
#
# We use bracketed numeric markers ``[N]`` on their own line before each
# paragraph rather than XML-style ``<Pn>...</Pn>`` tags. Empirically, local
# LLMs (Gemma, Mistral, LLaMA-based) follow this format much more reliably:
# XML tags require nested balancing which the models tend to skip when the
# context is long, while numeric markers are the natural way these models
# already structure numbered lists in their training data.
#
# Format sent to the LLM:
#     [1]
#     First paragraph text.
#
#     [2]
#     Second paragraph text.
#
# Expected response:
#     [1]
#     Primo paragrafo tradotto.
#
#     [2]
#     Secondo paragrafo tradotto.

# Matches a marker line ``[N]`` capturing everything up to the next marker
# or end of string.  MULTILINE + DOTALL so ``.`` spans newlines inside a
# paragraph, and ``^\s*\[N\]`` anchors on a line by itself.
# The marker is asked for on a line of its own, and most replies put it
# there; some models write "[1] Text" on one line, or "**[1]**", and a
# reply of theirs used to parse as forty-two missing paragraphs.
_MARKER_RE = re.compile(
    r'^[ \t]*(?:\*\*)?\[(\d+)\](?:\*\*)?[ \t]*:?[ \t]*\n?'
    r'(.*?)'
    r'(?=\n[ \t]*(?:\*\*)?\[\d+\](?:\*\*)?[ \t]*:?[ \t]*(?:\n|\S)|\Z)',
    re.MULTILINE | re.DOTALL)


def renumber_reply(found, expected_indices):
    """Map a reply that numbered its paragraphs from 1 back onto the
    numbers it was asked for.

    A retry asks for the paragraphs that are still missing under their
    original numbers -- 34 to 75, say -- and some models number what
    they are given from 1 regardless. When nothing carries an expected
    number and the reply's numbers are exactly 1..k for the k paragraphs
    asked, the order is the mapping.

    A reply that carries fewer than k is not mapped. Which of the
    paragraphs asked for those few are is anybody's guess, and a wrong
    guess files a translation under another paragraph, where nothing
    shows it is wrong. They are asked for again instead.
    """
    expected = list(expected_indices)
    if not found or not expected or expected[0] == 1:
        return None
    if any(n in expected for n in found):
        return None
    if set(found) != set(range(1, len(expected) + 1)):
        return None
    return {expected[n - 1]: value for n, value in found.items()}


# What a model writes in place of the text it did not care to translate:
# "[…]", "[...]", "(…)", "[. . .]".
_ABBREVIATION_RE = re.compile(r'[\[(]\s*(?:…|\.(?:\s*\.){2,})\s*[\])]')

# The inline placeholders the source carries for images and line breaks
# (see ``Base.placeholder``), with the spaces and single braces a model
# may put around them.
PLACEHOLDER_RE = re.compile(r'\{\{?\s*id\s*_\s*(\d+)\s*\}\}?')

_DIALOGUE_OPENERS = frozenset(
    [opening for opening, _pair, _name in DIALOGUE_MARKS]
    + ['»', '›', '‚', "'"])

# Below this many characters of source the length of a translation says
# nothing: a title, a name, a "Yes." come back any size.
_RATIO_MIN_CHARS = 40

# A translation this short is duplicated legitimately -- two "‘No.’"
# lines in a row -- and its duplicate is a doubt, not a certainty.
_DUPLICATE_MIN_CHARS = 30

VERIFICATION_REASONS = {
    'abbreviated': _('shortened with an ellipsis'),
    'placeholders': _('placeholders unlike the source'),
    'duplicate': _('same text as another paragraph'),
    'dialogue': _('opens as dialogue where the source does not, or '
                  'the reverse'),
    'length': _('length out of proportion with the source'),
}


def _opens_dialogue(text):
    """Whether ``text`` starts the way a line of speech does: with an
    opening quotation mark, or with a dash and then the words."""
    head = (text or '').lstrip()
    if not head:
        return False
    if head[0] in _DIALOGUE_OPENERS:
        return True
    return head[0] in DIALOGUE_DASHES and len(head) > 1 and (
        head[1].isspace() or head[1].isalpha()
        or head[1] in _DIALOGUE_OPENERS)


def _normalized(text):
    return ' '.join((text or '').split()).casefold()


def _length_reference(sources, translations):
    """The proportion between translation and source this reply keeps,
    measured on its long paragraphs: the median of their ratios, or 1.0
    with a wider tolerance when there are too few to measure. It is a
    property of the pair of languages, and a chunk of the book is the
    right place to read it."""
    ratios = []
    for number, text in translations.items():
        source = (sources.get(number, '') or '').strip()
        if len(source) >= _RATIO_MIN_CHARS:
            ratios.append(len(text.strip()) / len(source))
    if len(ratios) >= 3:
        return sorted(ratios)[len(ratios) // 2], 2.5
    return 1.0, 3.0


def _paragraph_flags(source, text, reference=1.0, spread=3.0):
    """The signs, on one paragraph, that ``text`` is not its translation:
    ``[(reason, hard), ...]``, empty when nothing is wrong. The reply-wide
    signs -- the same text under two numbers -- are not here."""
    flags = []
    if _ABBREVIATION_RE.search(text) and not _ABBREVIATION_RE.search(source):
        flags.append(('abbreviated', True))
    if sorted(PLACEHOLDER_RE.findall(text)) \
            != sorted(PLACEHOLDER_RE.findall(source)):
        flags.append(('placeholders', True))
    if _opens_dialogue(source) != _opens_dialogue(text):
        flags.append(('dialogue', False))
    stripped = source.strip()
    if len(stripped) >= _RATIO_MIN_CHARS:
        ratio = len(text.strip()) / len(stripped)
        if ratio > reference * spread or ratio < reference / spread:
            flags.append(('length', False))
    return flags


def realign_shifted(sources, translations, max_shift=3, confirm=3):
    """Read a reply whose numbers slipped.

    A model that skips a paragraph and numbers on from there labels every
    later translation one short: the text under 25 is the translation of
    26, and so on until the next skip. Returns ``(realigned, moves)``:
    the translations under the numbers of the paragraphs they actually
    translate, and one ``(from, to)`` pair for each that moved. What
    fits no paragraph at any offset is left out, to be asked for again.

    The reading is deliberately hard to trigger. A translation is moved
    only when it fails the checks where it stands, passes them ``d``
    places further on, the next ``confirm`` translations pass them at
    the same offset too, and at least one of those also fails where it
    stands: one odd paragraph does not move anything, a run of them
    that all make sense one place further on does. The offset only ever
    grows, because a skip is what a model does; a paragraph translated
    twice is not.
    """
    numbers = sorted(translations)
    reference, spread = _length_reference(sources, translations)

    def fits(number, text):
        source = sources.get(number)
        return source is not None and not _paragraph_flags(
            source, text, reference, spread)

    realigned = {}
    moves = []
    offset = 0
    i = 0
    while i < len(numbers):
        number = numbers[i]
        text = translations[number]
        if fits(number + offset, text):
            realigned[number + offset] = text
            if offset:
                moves.append((number, number + offset))
            i += 1
            continue
        window = numbers[i:i + confirm + 1]
        shifted = None
        if len(window) >= 2:
            for delta in range(offset + 1, offset + max_shift + 1):
                if all(fits(m + delta, translations[m]) for m in window) \
                        and any(not fits(m + offset, translations[m])
                                for m in window[1:]):
                    shifted = delta
                    break
        if shifted is None:
            i += 1
            continue
        offset = shifted
    return realigned, moves


def suspicious_translations(sources, translations, accepted=None):
    """Find the translations of a reply that cannot be of the paragraph
    they are filed under.

    ``sources`` maps every paragraph number of the chunk to its text,
    ``translations`` the numbers of one reply to what came back for
    them, and ``accepted`` the translations already taken from earlier
    replies of the same chunk. Returns ``{number: (reason, hard)}``,
    ``reason`` being a key of ``VERIFICATION_REASONS``.

    The number is the only thing that pairs a translation with its
    paragraph, and a model that skips one paragraph and numbers on from
    there files every translation after it under the wrong number, with
    nothing in the reply to show for it. A retry that receives fewer
    paragraphs than it asked for does the same when the model numbers
    them from 1. Having the model echo the source would show it, at
    twice the output cost; these checks cost nothing and catch the
    shapes that kind of slip takes:

      * the translation stands in for part of its text with an ellipsis
        in brackets (hard);
      * the inline placeholders of the source are not those of the
        translation (hard);
      * two paragraphs with different sources got the same translation
        (hard when the text is long enough to make a coincidence
        unlikely, soft otherwise);
      * one opens as a line of speech and the other does not (soft);
      * the translation is out of proportion with its source, against
        the proportion the rest of the reply keeps (soft).

    A hard sign is a wrong translation whatever the paragraph. A soft
    one is what a shift leaves behind but also what an unusual paragraph
    can look like, so the caller gives it a second chance.
    """
    flagged = {}

    def flag(number, reason, hard):
        current = flagged.get(number)
        if current is None or (hard and not current[1]):
            flagged[number] = (reason, hard)

    by_text = {}
    for number, text in list((accepted or {}).items()) \
            + list(translations.items()):
        by_text.setdefault(_normalized(text), set()).add(number)
    # Length is judged against the proportion this reply keeps between
    # source and translation rather than a figure of our own.
    reference, spread = _length_reference(sources, translations)
    for number, text in translations.items():
        source = sources.get(number, '') or ''
        others = by_text.get(_normalized(text), set()) - {number}
        if any(_normalized(sources.get(other, '')) != _normalized(source)
               for other in others):
            flag(number, 'duplicate',
                 len(text.strip()) >= _DUPLICATE_MIN_CHARS)
        for reason, hard in _paragraph_flags(source, text, reference, spread):
            flag(number, reason, hard)
    return flagged


_CLOSING_MARKS = ('»', '”', '’', '」', '』', '"', "'")


def drop_stray_quote(source, text):
    """``text`` without a closing quotation mark left at its end that
    nothing opened, where ``source`` does not end in one either. Some
    models close a quotation after a paragraph that is all narration."""
    end = text.rstrip()
    if end and source.rstrip()[-1:] not in _CLOSING_MARKS:
        opening = {'»': '«', '”': '“', '」': '「', '』': '『'}.get(end[-1])
        if opening and end.count(end[-1]) > end.count(opening):
            return end[:-1].rstrip()
    return text


def tag_paragraphs(paragraphs):
    """Return the ``[N]\\ntext`` block that will be sent to the LLM plus
    the list of indices used (in order).

    Ignored paragraphs are skipped (they carry no translatable content).
    """
    parts = []
    indices = []
    for i, p in enumerate(paragraphs, start=1):
        if getattr(p, 'ignored', False):
            continue
        text = (p.original or '').strip()
        parts.append('[%d]\n%s' % (i, text))
        indices.append(i)
    # Blank line between paragraphs helps the LLM keep them separated and
    # makes the parser boundary regex simpler / more robust.
    return '\n\n'.join(parts), indices


def parse_tagged_response(response, expected_indices):
    """Parse an LLM response containing ``[N]`` numeric markers.

    Returns a dict ``{index: translation}``. Missing indices are absent
    from the dict; callers can then decide how to handle the mismatch.

    The parser is tolerant of the common LLM habits:
      * leading/trailing prose (e.g. "Here is the translation:")
      * extra whitespace between markers
      * duplicate markers (last one wins)
      * hallucinated marker numbers (filtered by ``expected_indices``)
    """
    if not response:
        return {}
    found = {}
    for m in _MARKER_RE.finditer(response):
        try:
            idx = int(m.group(1))
        except (ValueError, TypeError):
            continue
        body = m.group(2)
        # Trim trailing prose after the last marker: if the body ends
        # with a blank line followed by additional text, that text is
        # commentary (e.g. "End of translation.") and must be dropped.
        # A blank line is ``\n\n`` with optional whitespace.
        blank_break = re.search(r'\n[ \t]*\n', body)
        if blank_break:
            # Everything after the blank line is discarded UNLESS it
            # itself contains a marker — but that case is already
            # handled by the outer finditer, so this cut is safe.
            body = body[:blank_break.start()]
        body = body.strip()
        if not body:
            # A marker with nothing under it is a paragraph the model
            # skipped, not a translation. Left out, it is asked for again
            # by the alignment retry; stored, it blanked the paragraph in
            # the output. The structured path treats an empty
            # "translation" the same way.
            continue
        # Latest occurrence wins if duplicated.
        found[idx] = body
    # Filter to only expected indices to avoid pollution from
    # hallucinated tags.
    result = {i: found[i] for i in expected_indices if i in found}
    return result or renumber_reply(found, expected_indices) or {}


def extract_json_object(text):
    """Best-effort extraction of the first top-level JSON object in ``text``.

    LLMs (especially small ones) sometimes wrap JSON output in prose or a
    Markdown code fence. We scan for the first ``{`` and take the balanced
    substring up to its matching ``}``.
    """
    if not text:
        return None
    # Strip common markdown fences first (```json ... ```).
    fence_stripped = re.sub(
        r'^```(?:json)?\s*\n?|\n?```\s*$', '', text.strip(), flags=re.M)
    for candidate_text in (fence_stripped, text):
        start = candidate_text.find('{')
        if start < 0:
            continue
        depth = 0
        in_string = False
        escape = False
        for i in range(start, len(candidate_text)):
            ch = candidate_text[i]
            if in_string:
                if escape:
                    escape = False
                elif ch == '\\':
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
                continue
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    candidate = candidate_text[start:i + 1]
                    try:
                        return json.loads(candidate)
                    except ValueError:
                        break  # try next candidate_text
    return None


def extract_json_string(text, key):
    """Return the value of the string field ``key`` in a broken reply.

    Used when the answer stopped before its closing braces: the object
    cannot be decoded as a whole, but a field that was written in full
    still decodes on its own.
    """
    if not text:
        return ''
    match = re.search(r'"%s"\s*:\s*"' % re.escape(key), text)
    if not match:
        return ''
    try:
        value, _end = json.JSONDecoder().raw_decode(text, match.end() - 1)
    except ValueError:
        return ''
    return value.strip() if isinstance(value, str) else ''


def iter_json_objects(text):
    """Yield every complete JSON object found anywhere in ``text``.

    Salvage path for a reply the model did not finish: when the answer is
    cut off mid-object the outermost braces never balance, so
    :func:`extract_json_object` returns nothing and a whole chunk is
    thrown away even though most of its paragraphs arrived intact. Here we
    walk the text and let the decoder consume whatever parses from each
    ``{``, so the paragraphs that did complete are kept and only the tail
    has to be asked for again.
    """
    if not text:
        return
    decoder = json.JSONDecoder()
    index = 0
    length = len(text)
    while index < length:
        index = text.find('{', index)
        if index < 0:
            return
        try:
            obj, end = decoder.raw_decode(text, index)
        except ValueError:
            index += 1
            continue
        if isinstance(obj, dict):
            # A wrapper that did close (``{"paragraphs": [...]}`` under
            # an unexpected key, say) is yielded together with the entries
            # it holds, so the caller finds them either way.
            yield obj
            for value in obj.values():
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            yield item
        index = max(end, index + 1)


# Fallback pattern for line-based entity extraction when JSON parsing fails.
# The separator between source and translation is restricted to arrow-like
# symbols (``->``, ``=>``, ``→``) which are unambiguous entity mappings;
# colon and pipe alone would match prose lines like "Here are the
# entities: ...".
_ENTITY_LINE_PATTERNS = [
    re.compile(
        # source: run of non-quote, non-arrow-marker chars.
        r'["\']?(?P<source>[^"\'\n\->=→|(]{1,80}?)["\']?\s*'
        # separator: any arrow form.
        r'(?:->|→|=>)\s*'
        # translation: run stopping before optional (type) or notes.
        r'["\']?(?P<translation>[^"\'\n(]{1,120}?)["\']?\s*'
        # optional (type)
        r'(?:\((?P<type>[^)\n]+)\))?\s*'
        # optional notes prefixed by : or - or |
        r'(?:[:\-\|]\s*(?P<notes>[^\n]{1,200}))?',
        re.MULTILINE),
]


def extract_entities_fallback(text):
    """Extract entities using line-based regex when JSON parsing fails.

    Returns a list of dicts compatible with ``_extract_glossary_updates``.
    Only returns entries that look plausible (both source and translation
    non-empty, source shorter than 80 chars).
    """
    if not text:
        return []
    # Try to find lines that look like key/value entity mappings. We are
    # deliberately conservative: prefer no entries over noisy ones.
    entities = []
    seen_sources = set()
    for pattern in _ENTITY_LINE_PATTERNS:
        for m in pattern.finditer(text):
            source = (m.group('source') or '').strip(' "\',.;')
            translation = (m.group('translation') or '').strip(' "\',.;')
            # Filter obvious noise: skip lines that don't look like entities.
            if not source or not translation:
                continue
            if source == translation and len(source) < 3:
                continue
            if len(source) > 80 or len(translation) > 120:
                continue
            # Skip lines that are clearly prose (contain verbs / long text).
            if source.count(' ') > 5:
                continue
            if source.lower() in seen_sources:
                continue
            seen_sources.add(source.lower())
            entities.append({
                'source': source,
                'translation': translation,
                'type': (m.group('type') or '').strip() or 'other',
                'notes': (m.group('notes') or '').strip(' "\',.;'),
            })
    return entities
