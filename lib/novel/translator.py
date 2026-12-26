"""The run: the chapters of a book one after the other."""
import threading
import time

from calibre.utils.localization import _  # type: ignore

from ..utils import dummy, sep
from ..exception import TranslationCanceled, TranslationFailed

from .author import AuthorBrief
from .budget import TokenBudget
from .calls import ModelCalls
from .chapters import Chapter, title_matches
from .chunks import ChunkTranslation
from .options import PipelineOptions
from .plain import PlainTranslation
from .prompting import PromptWriting
from .reading import BookReading
from .report import RunReport
from .second import SecondOpinion
from .sizing import ReplySizing
from .story import StoryContext
from .text import model_text


load_translations()  # type: ignore


class NovelTranslator(
        PipelineOptions, ReplySizing, PromptWriting, AuthorBrief,
        ModelCalls, ChunkTranslation, PlainTranslation, StoryContext,
        BookReading, SecondOpinion, RunReport):
    """Sequential chapter-by-chapter translator with running context.

    Design constraints (contrasted with ``lib.translation.Translation``):

      * strictly sequential: chapter N+1 depends on the summary of chapter N.
      * per-chunk retry with alignment-aware re-request.
      * writes each translated paragraph into the cache as soon as it is
        available, so an interruption leaves a partial-but-consistent state.
      * bumps ``ContextManager.progress`` only when a full chapter is done.

    The translator engine is expected to expose the same interface as
    ``engines.base.Base.translate(text)`` and, if it is a ``GenAI`` subclass,
    the helper ``override_prompt(prompt)`` -- but we fall back gracefully
    if the helper is not available by assigning to ``translator.prompt``
    directly.
    """

    def __init__(self, translator, chapters, context_manager, cache,
                 config=None, aux_paragraphs=None):
        """
        :aux_paragraphs: the paragraphs that belong to no chapter -- the
            metadata, the table of contents, the pages the front-matter
            filter set aside (see ``ChapterBuilder.auxiliary_paragraphs``).
            Translated before the chapters, apart from the narrative.
        """
        self.translator = translator
        self.chapters = list(chapters)
        self.aux_paragraphs = list(aux_paragraphs or [])
        self.ctx = context_manager
        self.cache = cache
        self.config = dict(config or {})

        # Callbacks (all optional; safe defaults).
        self.progress = dummy       # (fraction: float, message: str)
        self.log = dummy            # (message: str, is_error: bool=False)
        self.chapter_started = dummy   # (chapter: Chapter)
        self.chapter_done = dummy      # (chapter: Chapter, summary: str,
                                       #  glossary_delta: list[dict])
        self.cancel_request = lambda: False

        # Runtime state.
        self.total_chapters = 0
        self.completed_chapters = 0
        # One-shot log flags: set to True after the first call that logs
        # the chosen output format, and the first one that lowers the
        # chunk budget. Reset per instance.
        self._structured_choice_logged = False
        self._chunk_budget_logged = False
        self._reply_room_logged = False
        self._plain_logged = False
        # The summaries, the glossary and the forms of address the chunks
        # being translated may draw on (see ``ContextManager.story_parts``):
        # none outside the chapters.
        self._story_parts = ([], {}, [])
        # Who speaks to whom in the chapter being translated, by paragraph
        # id (see ``BookReading._find_speakers``).
        self._speech = {}
        # How unsure the translator was of a paragraph, by its id, and
        # whether the request under way is for the second opinion (see
        # ``lib.novel.second``).
        self._doubts = {}
        self._second_pass = False
        # Computed once per book, lazily: the dialogue rule read off the
        # source, and the author brief (researched or read back from the
        # context). None means "not worked out yet", '' means "worked
        # out, and there is nothing to say".
        self._dialogue_rules = None
        self._dialogue_style = None
        self._author_style = None
        # Whether the chapter being worked on belongs to the story, as
        # the model reported when asked for its summary.
        self._chapter_is_narrative = True
        # What the request being sent is for -- 'translation', 'retry',
        # 'context', 'author' -- so the totals can tell them apart.
        self._request_kind = 'other'
        # Requests, tokens and cost per kind of request; replies per
        # provider and how many of them were unreliable; how many
        # translations were moved back under their paragraph. Loaded
        # from the cache when the run starts, so they cover the book
        # and not the run, and written back after every chapter.
        self.usage = {}
        self.provider_stats = {}
        self.realigned = 0
        # Source characters sent for translation and, of those, the
        # ones whose translation had to be set aside, moved or asked
        # for again: the share of the text that gave trouble.
        self.text_stats = {'chars': 0, 'bad_chars': 0}
        # Replies per service tier that served them, where the engine
        # says: a priority request can come back served at the standard
        # tier, and billed at its price. (Flex never falls back: without
        # flex capacity the request fails.)
        self.tier_stats = {}
        # Wall-clock seconds of the runs on this book, this one included.
        self.run_seconds = 0.0
        self.report = dummy         # (html: str)
        # When the chunks of a chapter are in flight at once, each runs
        # on a shallow copy of this object with its own engine (see
        # :meth:`_clone`); the copies share the totals above through
        # ``_root`` and take this lock to change them.
        self._root = self
        self._lock = threading.RLock()
        # Set on the root when a chunk in flight failed and the chapter
        # is being abandoned: the other chunks stop instead of asking
        # again for what nobody will keep (see :meth:`_stop_requested`).
        self._aborting = False

    # -- setters (mirroring lib.translation.Translation) -------------------

    def set_report(self, cb):
        """Called with the report text whenever it is rewritten: after
        every chapter and at the end of the run."""
        self.report = cb or dummy

    def set_progress(self, cb):
        self.progress = cb or dummy

    def set_logging(self, cb):
        self.log = cb or dummy

    def set_chapter_started(self, cb):
        self.chapter_started = cb or dummy

    def set_chapter_done(self, cb):
        self.chapter_done = cb or dummy

    def set_cancel_request(self, cb):
        self.cancel_request = cb or (lambda: False)

    def _discard_context(self, chapter, summary):
        """Log that a chapter is not part of the story and that nothing
        of it goes into the running context."""
        self._chapter_is_narrative = False
        what = (summary or '').strip().replace('\n', ' ')
        if len(what) > 120:
            what = what[:117] + '...'
        self.log(_(
            'Chapter {} is not part of the story{}: its summary and '
            'glossary are discarded.').format(
                chapter.index, ' (%s)' % what if what else ''))

    # -- persistence -------------------------------------------------------

    def _translation_identity(self):
        """The (engine name, target language) pair stamped on a paragraph
        when its translation is stored."""
        engine_name = getattr(self.translator, 'name', None)
        target_lang = None
        if hasattr(self.translator, 'get_target_lang'):
            try:
                target_lang = self.translator.get_target_lang()
            except Exception:
                target_lang = None
        target_lang = target_lang or getattr(
            self.translator, 'target_lang', None)
        return engine_name, target_lang

    def _already_translated(self, paragraph, identity):
        """Whether the cache already holds a usable translation of
        ``paragraph``, made by the engine and for the language of this run.

        A paragraph carrying no engine or language at all is accepted:
        older caches predate those columns being filled in.
        """
        if not (paragraph.translation or '').strip():
            return False
        engine_name, target_lang = identity
        if engine_name and paragraph.engine_name \
                and paragraph.engine_name != engine_name:
            return False
        if target_lang and paragraph.target_lang \
                and paragraph.target_lang != target_lang:
            return False
        return True

    def _store_chapter(self, chapter, translations, positions=None):
        """Write chapter translations back to cache paragraphs.

        :positions: chapter positions to write. This runs once per chunk
            while ``translations`` keeps growing, so without it every
            chunk rewrites all the paragraphs the previous ones stored.
            ``None`` writes everything that has a translation.
        """
        engine_name, target_lang = self._translation_identity()
        pending = []
        for i, paragraph in enumerate(chapter.paragraphs, start=1):
            if paragraph.ignored:
                continue
            if positions is not None and i not in positions:
                continue
            translation = translations.get(i)
            if translation is None:
                continue
            paragraph.translation = translation
            paragraph.engine_name = engine_name
            paragraph.target_lang = target_lang
            paragraph.is_cache = False
            pending.append(paragraph)
        self.cache.update_paragraphs(pending)

    # -- main loop ---------------------------------------------------------

    def run(self):
        """Execute the pipeline. Returns the number of chapters translated."""
        self.total_chapters = len(self.chapters)
        self.completed_chapters = 0
        if self.total_chapters == 0 and not self.aux_paragraphs:
            self.log(_('No chapters to translate.'))
            return 0

        self._load_usage()
        self._run_started = time.time()
        self._translate_auxiliary()
        if self.total_chapters == 0:
            self.run_seconds += self._run_elapsed()
            self._run_started = None
            self._publish_report()
            return 0

        start = self.ctx.get_progress()
        if start >= self.total_chapters:
            self.log(
                _('Nothing to do (progress={}, chapters={}).')
                .format(start, self.total_chapters))
            return 0

        self.log(sep())
        self.log(_('Starting.'))
        self.log(_('Total chapters: {}').format(self.total_chapters))
        if self.context_model:
            self.log(_('Model that reads the chapters: {}').format(
                self.context_model))
        if self.judge_model != self.context_model:
            self.log(_('Model that judges: {}').format(self.judge_model))
        if self.model_output_limit:
            self.log(_('Model reply limit: {} tokens.').format(
                self.model_output_limit))
        self._log_sizing()
        self.log(_('Resuming from chapter: {}').format(start + 1))
        # Both are worked out once for the whole book and then repeated
        # in the system prompt of every request: the dialogue rule is
        # free (it is read off the source), the author brief costs one
        # request the first time and nothing on a resume.
        self._ensure_author_style()
        self._ensure_dialogue_rules()
        self.log(sep('┈'))

        start_ts = time.time()
        try:
            self._read_ahead(self.chapters[start:])
            for chapter in self.chapters[start:]:
                if self.cancel_request():
                    raise TranslationCanceled(_('Translation canceled.'))
                self._translate_chapter(chapter)
                self.completed_chapters += 1
        finally:
            # Whatever ended the run, what it cost, how long it took and
            # how the providers behaved is worth keeping.
            self.run_seconds += self._run_elapsed()
            self._run_started = None
            self._publish_report()

        elapsed = round((time.time() - start_ts) / 60, 2)
        self.log(sep())
        self.log(_('Completed {} chapter(s) in {} minutes.')
                 .format(self.completed_chapters, elapsed))
        for line in self.build_report().split('\n'):
            self.log(line)
        self.progress(1.0, _('Translation completed.'))
        return self.completed_chapters

    def _translate_chapter(self, chapter):
        self.chapter_started(chapter)
        self.log(sep())
        self.log(_('Chapter {}/{}: {}').format(
            chapter.index, self.total_chapters, chapter.title))

        total_chars = sum(
            len(p.original or '')
            for p in chapter.paragraphs if not p.ignored)
        self.log(_(
            '  Structure: {} page(s), {} paragraphs, {} chars. '
            'page_ids: {}').format(
                len(chapter.page_ids),
                len(chapter.paragraphs),
                total_chars,
                chapter.page_ids[:5])
            + (' ...' if len(chapter.page_ids) > 5 else ''))

        translatable = chapter.translatable_paragraphs()
        if not translatable:
            self.log(_('Chapter {} has no translatable content, skipping.')
                     .format(chapter.index))
            self.ctx.append_chapter(chapter.index, chapter.title, '', [])
            self.chapter_done(chapter, '', [])
            self._report_progress()
            return
        if title_matches(chapter.title, self.untranslated_titles):
            self._keep_original(chapter, translatable)
            return
        front_matter = title_matches(chapter.title, self.front_matter_titles)
        if front_matter:
            self.log(_(
                'Chapter {} is front matter by its title: translated, but '
                'no summary or glossary is asked for it '
                '(novel_front_matter_titles).').format(chapter.index))

        # Resume inside the chapter. Translations are stored after every
        # chunk but the progress counter only moves once the chapter is
        # over, so a run cancelled at chunk 7 of 9 would otherwise pay
        # for those seven chunks a second time.
        position = {p.id: i
                    for i, p in enumerate(chapter.paragraphs, start=1)}
        translations = {}
        pending = list(translatable)
        if self.reuse_translated_paragraphs:
            identity = self._translation_identity()
            pending = []
            for paragraph in translatable:
                if self._already_translated(paragraph, identity):
                    translations[position[paragraph.id]] = \
                        paragraph.translation
                else:
                    pending.append(paragraph)
            if translations:
                self.log(_(
                    '  {} of {} paragraphs are already translated in the '
                    'cache; asking the model for the remaining {}.').format(
                        len(translations), len(translatable), len(pending)))
            if not pending:
                self.log(_(
                    '  Nothing left to translate in this chapter.'))

        source_text = self._build_source_chapter_text(chapter.paragraphs)
        relevant_to = source_text if self.glossary_relevant_only else None
        context_text = self.ctx.context_text(
            budget_tokens=self.context_tokens,
            relevant_to=relevant_to,
            glossary_limit=self.glossary_prompt_max_entries,
            chapter=chapter.index)

        self._story_parts = self.ctx.story_parts(chapter=chapter.index)

        # The report on the chapter, from its source, before it is
        # translated: the names it introduces and the forms of address
        # it settles are rendered the same way in every chunk of it.
        # A chapter whose paragraphs all came from the cache still gets
        # one: it was cancelled between its last chunk and its end.
        summary = ''
        glossary_delta = []
        address_delta = []
        self._speech = {}
        if not front_matter and self._context_wanted(chapter, source_text):
            record = self._record_of(chapter)
            if record is not None:
                self._chapter_is_narrative = record.get('narrative', True)
                summary = record.get('summary') or ''
                glossary_delta = record.get('glossary') or []
                address_delta = record.get('address') or []
            else:
                self._chapter_is_narrative = True
                summary, glossary_delta, address_delta = \
                    self._generate_context(chapter, source_text)
            if self._chapter_is_narrative:
                self._log_summary(chapter, summary)
                if summary or glossary_delta or address_delta:
                    pending_context = (
                        {'chapter': chapter.index,
                         'title': chapter.title or '',
                         'summary': summary},
                        glossary_delta, address_delta)
                    context_text = self.ctx.context_text(
                        budget_tokens=self.context_tokens,
                        relevant_to=relevant_to,
                        glossary_limit=self.glossary_prompt_max_entries,
                        pending=pending_context, chapter=chapter.index)
                    self._story_parts = self.ctx.story_parts(
                        pending_context, chapter.index)
                if self.find_speakers and pending:
                    self._speech = self._find_speakers(chapter)

        reserved = (self.context_tokens + self.summary_tokens
                    + self.overlap_paragraphs * 80)
        missing = self._translate_pending(
            chapter, pending, context_text, position, translations,
            reserved)
        self._settle_missing(chapter, missing, context_text, position,
                             translations, reserved)
        self._second_opinion(chapter, context_text, position, translations)

        # Persist context (marks chapter as done, bumps progress). The
        # report is written before the window hears that the chapter is
        # done, because that is when it reads the report back.
        self.ctx.append_chapter(
            chapter.index, chapter.title, summary, glossary_delta,
            address_delta)
        self._publish_report()
        self.chapter_done(chapter, summary, glossary_delta)
        self._report_progress()

    def _context_wanted(self, chapter, text, quiet=False):
        """Whether the report is asked for ``chapter``, judged on its
        source ``text``. Trivially short chapters (a copyright page, a
        dedication) are translated but not reported on, and neither is
        the last chapter when the setting says so (see
        :attr:`skip_context_last_chapter`)."""
        length = len((text or '').strip())
        threshold = self.min_chars_for_context
        log = dummy if quiet else self.log
        if length < threshold:
            log(_(
                'Chapter {}: {} chars, below threshold {}. Skipping '
                'summary + glossary extraction.').format(
                    chapter.index, length, threshold))
            return False
        if self._is_last_chapter(chapter) and self.skip_context_last_chapter:
            log(_(
                'Chapter {} is the last one: skipping summary + glossary, '
                'nothing comes after them.').format(chapter.index))
            return False
        return True

    def _keep_original(self, chapter, translatable):
        """Store the source of every paragraph as its translation: the
        chapter stays in the language it is written in (see
        :attr:`untranslated_titles`)."""
        self.log(_(
            'Chapter {} ("{}") stays in the original language '
            '(novel_untranslated_titles).').format(
                chapter.index, chapter.title))
        translations = {
            i: (p.original or '')
            for i, p in enumerate(chapter.paragraphs, start=1)
            if not p.ignored}
        self._store_chapter(chapter, translations)
        self.ctx.append_chapter(chapter.index, chapter.title, '', [])
        self._publish_report()
        self.chapter_done(chapter, '', [])
        self._report_progress()

    def _translate_pending(self, chapter, pending, context_text, position,
                           translations, reserved, ratio=1.0):
        """Send ``pending`` to the model chunk by chunk.

        What comes back is written into ``translations`` (keyed by the
        paragraph's position in ``chapter``, see ``position``) and into
        the cache, one transaction per chunk. Returns the paragraphs that
        still have no translation afterwards.

        :ratio: scales both chunk caps down; the second pass over what
            the first one missed uses 0.5.
        """
        chunk_tokens = self._effective_chunk_tokens(reserved)
        max_paragraphs = self.max_paragraphs_per_chunk
        if ratio != 1.0:
            chunk_tokens = max(200, int(chunk_tokens * ratio))
            if max_paragraphs:
                max_paragraphs = max(1, int(max_paragraphs * ratio))
        budget = TokenBudget(
            budget=chunk_tokens, max_paragraphs=max_paragraphs)
        chunks_with_stats = budget.chunk_with_stats(pending)
        if chapter.index and self.parallel_chunks > 1 \
                and self.balanced_chunks and len(chunks_with_stats) > 1:
            chunks_with_stats = budget.balance(chunks_with_stats)
        chunks = [c for c, _tok, _reason in chunks_with_stats]
        total_chunks = len(chunks)
        cap_paragraphs_display = (
            str(max_paragraphs) if max_paragraphs else _('unlimited'))
        overlap_display = (
            str(self.overlap_paragraphs)
            if self.overlap_paragraphs else _('disabled'))
        self.log(_(
            'Split into {} chunk(s). Caps: {} tokens / {} paragraphs. '
            'Overlap: {} paragraphs.')
            .format(
                total_chunks, chunk_tokens, cap_paragraphs_display,
                overlap_display))
        # Per-chunk diagnostic (helps tune the caps against a real book).
        # ``reason`` is one of TokenBudget.REASON_* and tells which limit
        # closed the chunk.
        for i, (chunk_paras, tok_est, reason) in enumerate(
                chunks_with_stats, start=1):
            visible = sum(
                1 for p in chunk_paras if not getattr(p, 'ignored', False))
            self.log(_(
                '  Chunk {}/{}: {} paragraphs, ~{} tokens '
                '(closed by: {}).').format(
                    i, total_chunks, visible, tok_est, reason))

        # What a chunk is shown of its surroundings. The translated
        # overlap needs the previous chunk to be done, so chunks in
        # flight together read the source text around them instead.
        mode = self.chunk_context
        workers = min(self.parallel_chunks, total_chunks) \
            if chapter.index else 1
        if workers > 1 and mode != 'source':
            mode = 'source'
            self.log(_(
                'Chunks in flight at once: the context around each chunk '
                'is the source text, the translated overlap needs the '
                'previous chunk to be done (novel_chunk_context).'))
        if workers > 1:
            self.log(_('Chunks in flight at once: {}.').format(workers))

        def source_context(chunk):
            if mode != 'source':
                return None
            return self._source_context(chapter, chunk, position)

        if workers > 1:
            self._translate_chunks_in_flight(
                chapter, chunks, context_text, position, translations,
                workers, source_context)
            return [p for p in pending if position[p.id] not in translations]

        # Sequential. A chunk-local index is mapped back to the position
        # of that paragraph inside the chapter through ``position``
        # (keyed by the cache row id), so a chunk list that covers only
        # part of the chapter -- which is what resuming produces -- still
        # lands in the right place.
        #
        # Sliding overlap: after each chunk we capture up to
        # ``self.overlap_paragraphs`` of its just-produced translations
        # and pass them to the next chunk as reading context. The first
        # chunk of a chapter starts with an empty overlap.
        overlap_translations = []

        for c_idx, chunk in enumerate(chunks, start=1):
            if self.cancel_request():
                raise TranslationCanceled(_('Translation canceled.'))
            # Local (per-chunk) indices are what the LLM sees; we later
            # rewrite them back into chapter-level indices.
            chunk_result = self._translate_chunk(
                chunk, context_text, chapter.index, chapter.title,
                c_idx, total_chunks,
                overlap_translations=(
                    overlap_translations or None
                    if mode == 'translated' else None),
                source_context=source_context(chunk))
            new_translations_in_chunk = self._store_chunk(
                chapter, chunk, chunk_result, position, translations)

            # Prepare overlap for the next chunk (last N translated
            # paragraphs of THIS chunk). If this chunk produced fewer
            # translations than the overlap window, the window naturally
            # shrinks to what is available.
            if self.overlap_paragraphs > 0 and new_translations_in_chunk:
                overlap_translations = new_translations_in_chunk[
                    -self.overlap_paragraphs:]
            else:
                overlap_translations = []

        return [p for p in pending if position[p.id] not in translations]

    def _store_chunk(self, chapter, chunk, chunk_result, position,
                     translations):
        """Put what a chunk brought back into ``translations`` and the
        cache, move the progress bar, and return the translations in
        the order the model saw them (for the overlap of the next
        chunk). Always on the thread that owns the cache."""
        new_translations_in_chunk = []
        written = set()
        for local_i, p in enumerate(chunk, start=1):
            if p.ignored:
                continue
            translation = chunk_result.get(local_i)
            if translation is not None:
                chapter_position = position[p.id]
                translations[chapter_position] = translation
                written.add(chapter_position)
                new_translations_in_chunk.append(translation)
        # Persist translations as they arrive -- only the ones this
        # chunk produced, in a single transaction.
        self._store_chapter(chapter, translations, positions=written)
        if chapter.index:
            self._report_progress(current_chars=sum(
                len(p.original or '') for p in chapter.paragraphs
                if not p.ignored and position[p.id] in translations))
        return new_translations_in_chunk

    def _settle_missing(self, chapter, missing, context_text, position,
                        translations, reserved):
        """Deal with the paragraphs a pass over the chapter did not bring
        back: one more pass in smaller chunks, then the configured policy
        (see ``on_missing_paragraphs``)."""
        if not missing:
            return
        # A chunk the model could not finish is the usual reason, and a
        # smaller chunk is the remedy the retries inside a chunk cannot
        # apply: they ask for the missing paragraphs at the same size.
        self.log(_(
            'Chapter {}: {} paragraph(s) still missing; sending them '
            'again in smaller chunks.').format(
                chapter.index, len(missing)), True)
        missing = self._translate_pending(
            chapter, missing, context_text, position, translations,
            reserved, ratio=0.5)
        if not missing:
            return
        message = _(
            'Chapter {}: {} paragraph(s) could not be translated after '
            'every retry (positions {}).').format(
                chapter.index, len(missing),
                ', '.join(str(position[p.id]) for p in missing))
        if self.on_missing_paragraphs == 'stop':
            raise TranslationFailed(message + ' ' + _(
                'The chapter is left unfinished so that a resume asks for '
                'them again; what was translated is in the cache.'))
        self.log(message + ' ' + _(
            'Going on with the next chapter, as configured: these '
            'paragraphs keep their source text.'), True)

    def _translate_auxiliary(self):
        """Translate what sits outside the chapters: the metadata, the
        table of contents and the pages the front-matter filter kept out
        of the narrative (cover, title page, dedication, part dividers).

        They go through the same chunk machinery as a chapter -- one
        request for the lot when they fit -- with no running context and
        no summary afterwards: there is no story in them to keep track
        of. Paragraphs the cache already holds are kept, so a resume
        costs nothing here.
        """
        paragraphs = [p for p in self.aux_paragraphs if not p.ignored]
        if not paragraphs:
            return
        pending = list(paragraphs)
        if self.reuse_translated_paragraphs:
            identity = self._translation_identity()
            pending = [p for p in paragraphs
                       if not self._already_translated(p, identity)]
        if not pending:
            return
        self.log(sep())
        self.log(_(
            'Metadata, contents and front matter: {} of {} paragraphs to '
            'translate.').format(len(pending), len(paragraphs)))
        chapter = Chapter(0, model_text('Front matter'), [], paragraphs)
        position = {p.id: i
                    for i, p in enumerate(chapter.paragraphs, start=1)}
        translations = {}
        reserved = self.overlap_paragraphs * 80
        missing = self._translate_pending(
            chapter, pending, '', position, translations, reserved)
        self._settle_missing(chapter, missing, '', position, translations,
                             reserved)

    def _is_last_chapter(self, chapter):
        return bool(self.chapters) \
            and chapter.index == self.chapters[-1].index

    def _log_summary(self, chapter, summary):
        if summary:
            preview = summary.strip().replace('\n', ' ')
            if len(preview) > 160:
                preview = preview[:157] + '...'
            self.log(_('Summary (chapter {}): {}').format(
                chapter.index, preview))
        else:
            self.log(_(
                'Summary (chapter {}): empty response.').format(
                    chapter.index), True)

    def _report_progress(self, current_chars=0):
        """Move the progress bar by the text translated, not by the
        chapters done: the pages before the story are chapters too, and
        counted as such the bar was at a third before the first real
        chapter. ``current_chars`` is what the chapter being worked on
        has already had translated."""
        done = self.ctx.get_progress()
        total = self.total_chapters or 1
        total_chars = sum(c.char_count for c in self.chapters) or 1
        done_chars = sum(
            c.char_count for c in self.chapters if c.index <= done)
        fraction = min(1.0, (done_chars + current_chars) / float(total_chars))
        self.progress(
            fraction,
            _('Chapter {}/{} done, {}% of the text.').format(
                done, total, int(100 * fraction)))
