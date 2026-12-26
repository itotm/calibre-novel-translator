"""Writing the system prompt of a request."""
from calibre.utils.localization import _  # type: ignore

from .dialogue import (
    detect_book_dialogue_style, dialogue_convention_style,
    DIALOGUE_CONVENTIONS, dialogue_instruction, dialogue_task)
from .text import collapse_blank_lines, model_text


load_translations()  # type: ignore


class PromptWriting:
    """Puts together the prompt of a request: the instructions, the dialogue
    rule, the author brief, the running context, what surrounds a chunk.
    """

    def _apply_prompt(self, prompt_text):
        """Swap the engine's system prompt for the duration of one request.

        Uses ``override_prompt`` if defined by the engine (GenAI helper),
        else falls back to assigning to ``.prompt`` directly.
        """
        # Engines that support explicit prompt-cache breakpoints read this
        # attribute; the others never look at it.
        self.translator.prompt_cache = self.prompt_cache
        if hasattr(self.translator, 'override_prompt'):
            self.translator.override_prompt(prompt_text)
        else:
            self.translator.prompt = prompt_text

    def _restore_prompt(self):
        if hasattr(self.translator, 'restore_prompt'):
            self.translator.restore_prompt()

    def _fill_placeholders(self, template, extra=None):
        source_lang = getattr(self.translator, 'source_lang', '') or ''
        target_lang = getattr(self.translator, 'target_lang', '') or ''
        replacements = {
            '<slang>': source_lang or 'source language',
            '<tlang>': target_lang or 'target language',
        }
        if extra:
            replacements.update(extra)
        for k, v in replacements.items():
            template = template.replace(k, v)
        return template

    def _compose_prompt(self, template, values, required=()):
        """Fill a prompt template without demanding any placeholder.

        Substitution is literal, never through ``str.format``: a prompt
        typed by hand is very likely to contain a stray brace, and
        ``format`` would raise on it instead of translating the chapter.
        Every entry named in ``required`` that the template does not
        mention is appended at the end under its label, so a prompt whose
        author never heard of the placeholders still receives the chapter
        text, the running context and the rest.

        :values: ``{placeholder: (label, value)}``. The label is only used
            when the value has to be appended.
        """
        filled = self._fill_placeholders(template, extra={
            placeholder: value
            for placeholder, (_label, value) in values.items()})
        appended = []
        for placeholder in required:
            label, value = values.get(placeholder, (None, ''))
            if placeholder in template or not value:
                continue
            appended.append('%s\n%s' % (label, value) if label else value)
        if appended:
            filled = '%s\n\n%s' % (filled.rstrip(), '\n\n'.join(appended))
        return filled

    @property
    def dialogue_rules(self):
        """How direct speech is punctuated, stated once for the book.

        Worked out on first use and kept: the source does not change
        between chapters, so neither does the answer.
        """
        if self._dialogue_rules is None:
            self._dialogue_rules = self._build_dialogue_rules()
        return self._dialogue_rules

    @property
    def dialogue_task(self):
        """The same rule in one line, for a request that has no room for
        the whole of it (see ``lib.novel.plain``)."""
        custom = self._cfg('novel_dialogue_rules')
        if custom and self.dialogue_convention != 'off':
            return custom
        # Worked out along with the rule.
        return dialogue_task(self._dialogue_style) \
            if self.dialogue_rules else ''

    def _ensure_dialogue_rules(self):
        """Work the rule out now, so that its log line lands with the
        other book-wide decisions instead of inside the first chunk."""
        return self.dialogue_rules

    def _build_dialogue_rules(self):
        if self.dialogue_convention == 'off':
            return ''
        custom = self._cfg('novel_dialogue_rules')
        if custom:
            self.log(_('Dialogue punctuation: using the rule from the '
                       'settings.'))
            return custom
        convention = self.dialogue_convention
        if convention != 'auto':
            self._dialogue_style = dialogue_convention_style(convention)
            rules = dialogue_instruction(self._dialogue_style)
            self.log(_(
                'Dialogue punctuation as set in the settings: {}. Every '
                'chapter will be asked to use it.').format(
                    DIALOGUE_CONVENTIONS[convention]['label'].strip()))
            return rules
        style = detect_book_dialogue_style(
            [paragraph.original
             for paragraph in chapter.paragraphs
             if not getattr(paragraph, 'ignored', False)]
            for chapter in self.chapters)
        self._dialogue_style = style
        rules = dialogue_instruction(style)
        if not rules:
            self.log(_('Dialogue punctuation: the source shows no '
                       'convention to follow.'))
            return ''
        marks = ' '.join(
            '%s=%d' % (mark, count)
            for mark, count in sorted(
                style['counts'].items(), key=lambda i: -i[1])[:4])
        self.log(_(
            'Dialogue punctuation read off the source: {primary}, the '
            'choice of {votes} of the {voters} chapter(s) that show one '
            '(counts: {counts}; paragraphs opening with a dash: {dash}). '
            'Every chapter will be asked to use it.').format(
                primary=style.get('primary') or '—',
                votes=style.get('votes', 0), voters=style.get('voters', 0),
                counts=marks or _('none'),
                dash=style.get('dash_paragraphs', 0)))
        return rules

    def _translation_system_prompt(self, context_text):
        """Build the system prompt of one translation request.

        Shared by the marker and the structured path. The language
        directive is supplied here when the template omits it, so not
        even ``<slang>``/``<tlang>`` are mandatory in the settings dialog.
        """
        template = self.translation_prompt
        prompt = self._compose_prompt(
            template, {
                '{dialogue}': (None, self.dialogue_rules),
                '{style}': (None, self._style_block()),
                '{context}': (None, context_text),
            },
            # Ordered by how often the value changes, because a template
            # that names none of them gets them appended in this order
            # and the provider's prefix cache reuses everything up to the
            # first byte that differs.
            required=('{dialogue}', '{style}', '{context}'))
        if '<tlang>' not in template and '<slang>' not in template:
            prompt = '%s\n\n%s' % (
                self._fill_placeholders(
                    model_text('Translate from <slang> to <tlang>.')),
                prompt)
        # A book with no author brief, or a source that punctuates
        # nothing, leaves its placeholder empty and its blank lines
        # behind.
        return collapse_blank_lines(prompt)

    def _speakers_block(self, paragraphs, indices):
        """Who speaks in the paragraphs to translate, as a part of the
        request (see ``BookReading._speech_notes``)."""
        notes = self._speech_notes(
            (i, paragraphs[i - 1]) for i in indices)
        if not notes:
            return ''
        return '\n\n%s\n%s' % (self._fill_placeholders(model_text(
            'Who is speaking, by paragraph number, and the form of address '
            'to use in <tlang> (for the translation only: do not write it '
            'down):')), notes)

    def _context_block(self, overlap_translations, source_context):
        """The text around a chunk, for reading only: the source of the
        paragraphs before it, the translation of the previous chunk's
        last paragraphs when there is one, and the source of the
        paragraphs after it. Empty when there is none of that."""
        before, after = source_context or ([], [])
        parts = []
        joined = '\n\n'.join(t.strip() for t in before if t and t.strip())
        if joined:
            parts.append(
                '\n\n'
                + model_text(
                    '--- The paragraphs BEFORE the ones to translate, in '
                    'the source language (context only: do NOT translate '
                    'them, do NOT number them) ---')
                + '\n' + joined + '\n'
                + model_text('--- End of context ---'))
        joined = '\n\n'.join(
            t.strip() for t in (overlap_translations or []) if t and t.strip())
        if joined:
            parts.append(
                '\n\n'
                + model_text(
                    '--- Context from previous paragraphs '
                    '(already translated -- do NOT modify or '
                    'retranslate this section) ---')
                + '\n' + joined + '\n'
                + model_text('--- End of context ---'))
        joined = '\n\n'.join(t.strip() for t in after if t and t.strip())
        if joined:
            parts.append(
                '\n\n'
                + model_text(
                    '--- The paragraphs AFTER the ones to translate, in '
                    'the source language (context only: do NOT translate '
                    'them, do NOT number them) ---')
                + '\n' + joined + '\n'
                + model_text('--- End of context ---'))
        return ''.join(parts)

    def _source_context(self, chapter, chunk, position):
        """The source of the paragraphs before and after ``chunk`` in
        the chapter, up to :attr:`source_context_paragraphs` each way,
        as ``(before, after)`` lists of text; None when there is
        nothing to show."""
        count = self.source_context_paragraphs
        if not count:
            return None
        visible = [p for p in chunk if not getattr(p, 'ignored', False)]
        if not visible:
            return None
        first = position[visible[0].id]
        last = position[visible[-1].id]
        before = [
            (p.original or '').strip() for p in chapter.paragraphs
            if not p.ignored and position[p.id] < first][-count:]
        after = [
            (p.original or '').strip() for p in chapter.paragraphs
            if not p.ignored and position[p.id] > last][:count]
        if not before and not after:
            return None
        return before, after
