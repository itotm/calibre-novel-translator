"""Translating a chunk as plain text, in the request of a translation model.

A model trained only to translate, such as Tencent's Hy-MT, expects a short
request of its own and answers with the translation and nothing else. Given a
long system prompt and asked for JSON it still translates, but at half the
speed. Here it gets its own request: no system prompt, the paragraphs as they
are, one blank line between them, and the few names and forms of address the
passage needs. The numbers are put back by counting the paragraphs of the
reply; when the count is wrong the passage is asked for again in two halves,
down to a single paragraph, which cannot be miscounted.
"""
import re

from calibre.utils.localization import _  # type: ignore

from .context import ANYONE
from .text import model_text


load_translations()  # type: ignore


_BLANK_LINES = re.compile(r'\n\s*\n')
_NUMBER = re.compile(r'^[ \t]*\[\d+\][ \t]*\n?', re.M)


def split_plain_reply(reply, sources):
    """The paragraphs of ``reply``, one for each of ``sources``, or None
    when they cannot be told apart."""
    reply = (reply or '').strip()
    # The numbers the request tells who is speaking by, copied in front of
    # the paragraphs.
    if not any(_NUMBER.search(source) for source in sources):
        reply = _NUMBER.sub('', reply).strip()
    blocks = [b.strip() for b in _BLANK_LINES.split(reply) if b.strip()]
    if len(sources) == 1:
        joint = '\n' if '\n' in sources[0] else ' '
        return [joint.join(blocks)] if blocks else None
    if len(blocks) == len(sources):
        return blocks
    # One paragraph a line, without the blank line it was asked for. Not
    # to be trusted when a paragraph has line breaks of its own.
    if not any('\n' in source for source in sources):
        lines = [line.strip() for line in reply.split('\n') if line.strip()]
        if len(lines) == len(sources):
            return lines
    return None


def named_in(text, name):
    """Whether ``text`` names the character ``name``: in full, or by any
    word of the name of four letters or more."""
    words = [name] + re.findall(r'\w{4,}', name)
    return any(re.search(r'(?<!\w)%s(?!\w)' % re.escape(word), text, re.I)
               for word in words if word)


def consecutive_runs(numbers):
    """``numbers`` cut where one does not follow the other: paragraphs
    that are not neighbours do not make a passage."""
    runs = []
    for number in numbers:
        if runs and number == runs[-1][-1] + 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    return runs


class PlainTranslation:
    """Translates the paragraphs of a chunk with the request of Hy-MT
    (``novel_request_format``): same contract as
    :meth:`ChunkTranslation._translate_chunk_structured`.
    """

    # What a request is shown of the passage before it, and how many
    # forms of address it may carry. The model was made for a window of
    # 8192 tokens, the request and the reply together.
    PLAIN_OVERLAP_CHARS = 900
    PLAIN_ADDRESS_ITEMS = 14

    @property
    def plain_active(self):
        return self.request_format == 'hy_mt'

    def _plain_background(self, before, translated):
        """The summary of the chapter and the passage just before."""
        parts = []
        summaries = self._story_parts[0]
        if summaries:
            parts.append((summaries[-1].get('summary') or '').strip())
        text = '\n\n'.join(t.strip() for t in before if t and t.strip())
        if len(text) > self.PLAIN_OVERLAP_CHARS:
            text = text[-self.PLAIN_OVERLAP_CHARS:].partition(' ')[2]
        if text:
            parts.append('%s\n%s' % (
                model_text('The passage just before, already translated:')
                if translated else
                model_text('The passage just before, in the original:'),
                text))
        return '\n\n'.join(part for part in parts if part)

    def _plain_tasks(self, text, before, speech=''):
        """What the translation has to respect, one line each."""
        _summaries, glossary, address = self._story_parts
        tasks = []
        # Only names written in the passage exactly as the glossary has
        # them. Given the entry "Matthew Thornton" for a passage that
        # says "Thornton", the model wrote the full name every time.
        names = [(source, entry.get('translation'))
                 for source, entry in glossary.items()
                 if source and source in text and entry.get('translation')]
        if self.glossary_prompt_max_entries:
            names = names[-self.glossary_prompt_max_entries:]
        if names:
            tasks.append('%s %s' % (
                model_text('Use these translations:'),
                '; '.join(model_text('{} translates to {}').format(*name)
                          for name in names)))
        around = '%s\n%s' % (text, before)
        forms = []
        for entry, previous in address:
            if entry['speaker'] != ANYONE and not (
                    named_in(around, entry['speaker'])
                    or named_in(around, entry['listener'])):
                continue
            form = entry['form']
            if entry['speaker'] == ANYONE:
                forms.append(model_text('anyone else: {}').format(form))
                continue
            if previous:
                form = model_text('{old}, then {new}').format(
                    old=previous['form'], new=form)
                if entry.get('notes'):
                    form += ' (%s)' % entry['notes']
            forms.append(model_text('{} to {}: {}').format(
                entry['speaker'], entry['listener'], form))
        if forms:
            tasks.append('%s %s' % (
                self._fill_placeholders(
                    model_text('Forms of address in <tlang>:')),
                '; '.join(forms[:self.PLAIN_ADDRESS_ITEMS])))
        if speech:
            tasks.append('%s %s' % (model_text(
                'Who is speaking, by paragraph, counting from 1 (do not '
                'write it down):'), speech))
        style = self.plain_style
        if style:
            tasks.append('%s %s' % (
                model_text('Style:'), self._fill_placeholders(style)))
        dialogue = self.dialogue_task
        if dialogue:
            tasks.append(dialogue)
        tasks.append(model_text(
            'Keep the paragraphs as they are, separated by one blank line: '
            'same number, same order'))
        if '{{id_' in text:
            tasks.append(model_text(
                'Copy every mark such as {{id_00001}} as it is, where it '
                'belongs'))
        tasks.append(self._fill_placeholders(model_text(
            'Translate the [Source Text] into <tlang>. Only output the '
            'translated result without any additional explanation.')))
        return tasks

    def _plain_request(self, sources, before, translated, speech=''):
        text = '\n\n'.join(sources)
        parts = []
        background = self._plain_background(before, translated)
        if background:
            parts.append('[Background Information]\n%s' % background)
        parts.append('[Source Text]\n%s' % text)
        parts.append('[Translation Tasks]\n%s' % '\n'.join(
            '%d. %s' % (number, task) for number, task in enumerate(
                self._plain_tasks(text, '\n'.join(before), speech),
                start=1)))
        return '\n\n'.join(parts)

    def _translate_chunk_plain(self, chunk_paragraphs, chapter_num,
                               chunk_num, total_chunks,
                               overlap_translations=None,
                               source_context=None):
        sources = {
            i: _BLANK_LINES.sub('\n', (p.original or '').strip())
            for i, p in enumerate(chunk_paragraphs, start=1)
            if not getattr(p, 'ignored', False)}
        if not sources:
            return {}
        if not self._root._plain_logged:
            self._root._plain_logged = True
            self.log(_(
                'Request format: Hy-MT, plain text without a system prompt. '
                'The translation prompt and the author brief are not sent '
                'with it.'))
        chunk_label = _('chapter {} chunk {}/{}').format(
            chapter_num, chunk_num, total_chunks)
        # The source text stands in for the translation of what comes
        # before when chunks are in flight together.
        original = (source_context or ([], []))[0]
        parsed = {}
        doubted = set()

        def ask(batch, label):
            done = [parsed[i] for i in sorted(parsed) if i < batch[0]]
            translated = bool(done or overlap_translations or not original)
            before = list(overlap_translations or []) + done \
                if translated else list(original)
            texts = [sources[i] for i in batch]
            response = self._translate_with_retry(
                '', self._plain_request(
                    texts, before[-3:], translated, self._speech_notes(
                        (n, chunk_paragraphs[i - 1])
                        for n, i in enumerate(batch, start=1))),
                label=label)
            found = split_plain_reply(response, texts)
            if found is None:
                self.log(_(
                    '{}: the {} paragraphs asked for cannot be told apart '
                    'in the reply{}.').format(
                        label, len(batch),
                        _('; asking again in two halves')
                        if len(batch) > 1 else ''))
                if len(batch) > 1:
                    half = (len(batch) + 1) // 2
                    self._request_kind = 'retry'
                    ask(batch[:half], label)
                    ask(batch[half:], label)
                return
            found = dict(zip(batch, found))
            self._check_reply(
                chunk_paragraphs, found, parsed, doubted, label, batch)
            parsed.update(found)

        self._request_kind = 'translation'
        ask(sorted(sources), chunk_label)
        for retry in range(2):
            missing = [i for i in sources if i not in parsed]
            if not missing:
                break
            self._request_kind = 'retry'
            for run in consecutive_runs(missing):
                ask(run, _('{}, retry {}').format(chunk_label, retry + 1))
        missing = [i for i in sources if i not in parsed]
        if missing:
            self.log(
                _('Warning: {} paragraph(s) missing after retries: {}').format(
                    len(missing), missing), True)
        return parsed
