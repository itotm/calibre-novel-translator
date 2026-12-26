"""The settings of a run, read for the pipeline."""
from ..settings import PIPELINE_SETTINGS

from .chapters import FRONT_MATTER_TITLES, UNTRANSLATED_TITLES
from .prompts import (
    DEFAULT_NOVEL_ADDRESS_PROMPT, DEFAULT_NOVEL_AUTHOR_CHECK_PROMPT,
    DEFAULT_NOVEL_AUTHOR_STYLE_PROMPT, DEFAULT_NOVEL_CONTEXT_SOURCE_PROMPT,
    DEFAULT_NOVEL_SUMMARY_PROMPT, DEFAULT_NOVEL_TRANSLATION_PROMPT)


class PipelineOptions:
    """The settings of a run, with what each stands for when it depends on
    the engine or on the book. Their defaults and their values are declared
    in ``lib.settings``.
    """

    def _cfg(self, key):
        """The value of a setting for this run: what the configuration
        of the run says, or the default, in the type and among the
        choices ``lib.settings`` declares."""
        return PIPELINE_SETTINGS[key].clean(self.config.get(key))

    @property
    def chunk_tokens(self):
        return self._cfg('novel_chunk_tokens')

    @property
    def request_format(self):
        return self._cfg(
            'novel_second_format' if self._second_pass
            else 'novel_request_format')

    @property
    def plain_style(self):
        return self._cfg('novel_plain_style')

    @property
    def context_model(self):
        """The model that reads the chapters, '' when it is the one that
        translates."""
        return self._cfg('novel_context_model')

    @property
    def judge_model(self):
        """The model that says who is speaking and judges the
        translated paragraphs, '' when it is the one that translates."""
        return self._cfg('novel_judge_model') or self.context_model

    @property
    def second_model(self):
        """The model asked for a second opinion, '' for none."""
        return self._cfg('novel_second_model')

    @property
    def second_share(self):
        return self._cfg('novel_second_share')

    @property
    def second_pick(self):
        return self._cfg('novel_second_pick')

    @property
    def read_first(self):
        return self._cfg('novel_read_first')

    @property
    def find_speakers(self):
        return self._cfg('novel_find_speakers')

    @property
    def max_paragraphs_per_chunk(self):
        """Maximum number of translatable paragraphs per chunk.

        The chunk is closed as soon as either the token budget or this
        paragraph cap is reached -- whichever comes first. This cap is
        what keeps the *reply* within reach: a chunk is budgeted on the
        tokens it costs to read, but the translation costs about as much
        again to write, and output limits (8k-32k tokens) are an order of
        magnitude below the context windows the token budget targets.
        It also prevents the LLM from losing track of the ``[N]``
        alignment markers when paragraphs are short (dialogue, TOC
        lists, one-line stanzas).

        Set to 0 to disable the cap and use only the token budget.
        """
        return self._cfg('novel_max_paragraphs_per_chunk')

    @property
    def overlap_paragraphs(self):
        """Number of already-translated paragraphs from the previous chunk
        to replay as narrative context for the next chunk.

        Analogous to the sliding-window overlap used in RAG chunking, but
        here the overlap serves a different purpose: it preserves
        dialogue threads, pronoun referents and stylistic continuity
        across chunk boundaries. The overlap is:

          * shown to the LLM as *already-translated* text so it needs no
            further translation (avoids re-cost + preserves consistency);
          * not re-aligned into the DOM (the ``paragraph.translation``
            for those items was already written by the previous chunk);
          * subtracted from the per-chunk token budget so the total
            request size stays within the model window.

        Set to 0 to disable overlap entirely.
        """
        return max(0, self._cfg('novel_overlap_paragraphs'))

    @property
    def structured_output_setting(self):
        """User preference for the structured (JSON) output path.

        Values:
          ``'auto'``  -- use structured output when the current engine
                         advertises support via ``structured_output_mode``.
                         Otherwise fall back to text markers ``[N]``.
                         This is the default and the safest choice.
          ``'off'``   -- always use text markers, even if the engine
                         supports structured output. Useful for debugging
                         or when a specific model produces low-quality
                         translations in JSON mode.
          ``'force'`` -- use structured output regardless of what the
                         engine advertises. Useful for OpenAI-compatible
                         custom endpoints (Ollama exotics, LM Studio,
                         vLLM, ...) that accept ``response_format`` but
                         do not declare the capability in the plugin.
        """
        return self._cfg('novel_structured_output')

    @property
    def context_tokens(self):
        return self._cfg('novel_context_tokens')

    @property
    def summary_tokens(self):
        return self._cfg('novel_summary_tokens')

    @property
    def min_chars_for_context(self):
        """Minimum translated-chapter length below which summary+glossary
        LLM calls are skipped. Guards against wasting time on front/back
        matter (Copyright, Table of Contents, About the Author, ...).
        """
        return self._cfg('novel_min_chars_for_context')

    @property
    def summary_max_chars(self):
        """Length above which a chapter summary is truncated before it is
        stored.

        A summary is written once and then re-read in the prompt of every
        chapter that follows, so a bad one is not a one-off cost: asked
        for 150 to 350 words, a model was measured answering with the
        whole translated chapter, 30960 characters, which alone fills the
        entire context budget and pushes the glossary and the older
        summaries out of it for the rest of the book.

        Derived from ``novel_summary_tokens`` -- twice the target size,
        so an ordinary summary is never touched -- unless
        ``novel_summary_max_chars`` overrides it.
        """
        override = self._cfg('novel_summary_max_chars')
        if override > 0:
            return override
        return max(500, self.summary_tokens * 4 * 2)

    @property
    def context_max_tokens(self):
        """Hard cap on what the summary and the glossary calls may write.

        Both answers are short by nature -- a few hundred words, a list
        of proper nouns -- but nothing in the request said so, and a
        model that starts repeating itself keeps going until its own
        output limit stops it: one glossary call was measured writing
        131072 tokens over eight minutes, re-listing names it had been
        told to skip. The cap costs nothing when the model behaves and
        bounds the damage when it does not. Set to 0 to leave the
        engine's own limit alone.
        """
        return self._cfg('novel_context_max_tokens')

    @property
    def glossary_chapter_max_entries(self):
        """How many new glossary entries one chapter may add: the
        request says so, the JSON schema enforces it where the server
        honours schemas, and the parser cuts a longer list anyway. A
        model told "at most forty" listed ninety-eight on a crowded
        chapter and ran into the reply cap."""
        return max(1, self._cfg('novel_glossary_chapter_max_entries'))

    @property
    def glossary_relevant_only(self):
        """Whether prompts carry only the glossary entries of the chapter
        at hand, rather than the whole glossary.
        """
        return self._cfg('novel_glossary_relevant_only')

    @property
    def glossary_prompt_max_entries(self):
        """Hard cap on the glossary entries any single prompt carries.

        Applied after the relevance filter, keeping the most recently
        learned entries. 0 means no cap.
        """
        return self._cfg('novel_glossary_prompt_max_entries')

    @property
    def context_reasoning(self):
        """Whether the summary and the glossary calls may spend reasoning
        tokens.

        Off by default. Neither task is a reasoning task -- one condenses
        a chapter that has just been translated, the other lists the
        proper nouns in it -- and measured against a real chapter the
        glossary call spent three quarters of its output on deliberation
        before writing a short JSON list.
        """
        return self._cfg('novel_context_reasoning')

    @property
    def translation_prompt(self):
        return self._cfg('novel_translation_prompt') \
            or DEFAULT_NOVEL_TRANSLATION_PROMPT

    # The summary, glossary, combined-context and author-brief prompts
    # are the plugin's own and not settings: they ask for a shape the
    # code parses (a JSON object with given fields, a summary of a given
    # size) and a prompt typed by a user broke that shape more often
    # than it improved the answer. The translation prompt stays a
    # setting, because its output is prose.
    summary_prompt = DEFAULT_NOVEL_SUMMARY_PROMPT

    context_source_prompt = DEFAULT_NOVEL_CONTEXT_SOURCE_PROMPT
    address_prompt = DEFAULT_NOVEL_ADDRESS_PROMPT
    author_style_prompt = DEFAULT_NOVEL_AUTHOR_STYLE_PROMPT
    author_check_prompt = DEFAULT_NOVEL_AUTHOR_CHECK_PROMPT

    @property
    def author_style_setting(self):
        """Whether the book gets a brief on how its author writes.

        Values:
          ``'model'`` -- ask the model once, before the first chapter,
                         what it knows of the author's prose. The
                         default.
          ``'off'``   -- do not ask at all.

        A web search used to be an option; it is gone. The pages a
        search finds are about the plot of the author's other books, and
        a model given them declined to answer or placed the book in the
        wrong century.
        """
        return self._cfg('novel_author_style')

    @property
    def author_check(self):
        """Whether the model is asked, before the brief, if it knows the
        author at all (see ``DEFAULT_NOVEL_AUTHOR_CHECK_PROMPT``). One
        small request; without it a model asked about an invented name
        wrote a confident brief about nobody."""
        return self._cfg('novel_author_check')

    @property
    def author_excerpt_words(self):
        """How many words of the book go with the request for the brief,
        half from its opening and half from its middle (see
        ``book_excerpt``); 0 sends none.

        2000 by default, about 3000 tokens once per book. Without them
        the brief rests on the title: asked about a Paul Doherty novel,
        models placed it in the wrong one of his series, or described
        another writer's detective. With them every model tested named
        the right series and quoted the book's own oaths and titles.
        """
        return max(0, self._cfg('novel_author_excerpt_words'))

    @property
    def dialogue_convention(self):
        """How the system prompt states the punctuation of direct
        speech. ``'auto'`` (the default) reads it off the source text,
        chapter by chapter; a key of ``DIALOGUE_CONVENTIONS`` prescribes
        that convention; ``'off'`` says nothing and lets the model
        choose, which is what produced guillemets in one chapter and
        straight quotes in the next.
        """
        return self._cfg('novel_dialogue_convention')

    def _cache_info(self, key):
        """Read one field of the cache's info table, '' when absent.

        Defensive about the type: the tests hand the translator a mock
        cache, and a mock returns a mock rather than a string.
        """
        try:
            value = self.cache.get_info(key)
        except Exception:
            return ''
        return value if isinstance(value, str) else ''

    @property
    def book_author(self):
        """Who wrote the book, for the author brief.

        Supplied by the caller (the interactive worker reads it from the
        calibre metadata); the cache is the fallback, so a run started
        from the background job still knows.
        """
        value = self.config.get('novel_book_author')
        if not value:
            value = self._cache_info('author')
        return (value or '').strip()

    @property
    def book_title(self):
        value = self.config.get('novel_book_title')
        if not value:
            value = self._cache_info('title')
        return (value or '').strip()

    @property
    def address_forms(self):
        """Whether the report on each chapter also settles how its
        characters address each other (see
        ``DEFAULT_NOVEL_ADDRESS_PROMPT``), and every chunk is told.

        On by default. A target language that addresses everyone alike
        gets an empty list back and nothing in the prompts; one that has
        tu and Lei, du and Sie, or levels of politeness gets one form per
        speaker and listener, kept for the whole book unless the story
        changes it. Without it the chunks of a chapter, translated apart,
        each chose their own.
        """
        return self._cfg('novel_address_forms')

    @property
    def context_narrative_only(self):
        """Whether the summary and the glossary are kept only for the
        chapters that belong to the story.

        On by default. The model that summarises a chapter is asked
        whether the chapter is part of the story at all; a copyright
        page, a list of the author's other books, a preface or a note
        gets no summary and no glossary entries, which would otherwise
        be carried into every later prompt as if they were plot.
        """
        return self._cfg('novel_context_narrative_only')

    @property
    def skip_context_last_chapter(self):
        """Whether the last chapter skips the report on it.

        Off by default. The report is asked before the chapter is
        translated, and what it settles -- the names the chapter
        introduces, the forms of address of the characters who meet in
        it -- is what keeps its chunks agreeing with one another; only
        its summary is never read. Skipping it saves one request per
        book. It used to be on by default, when the report was asked
        after the chapter and served only the chapters that follow.
        """
        return self._cfg('novel_skip_context_last_chapter')

    @property
    def output_aware_chunking(self):
        """Whether the chunk size is capped by what the model can write.

        On by default. ``novel_chunk_tokens`` says how much to send;
        nothing in it says how much the model is able to answer, and the
        two have nothing to do with each other -- context windows are
        measured in hundreds of thousands of tokens while reply limits
        run from 4096 up. A chunk the model cannot finish is cut
        mid-answer, and the paragraphs that were lost are asked for
        again: the request is paid twice and was never going to fit.
        """
        return self._cfg('novel_output_aware_chunking')

    @property
    def reuse_translated_paragraphs(self):
        """Whether paragraphs the cache already holds are kept instead of
        being sent to the model again.

        On by default. Translations are written after every chunk while
        the progress counter only moves once a chapter is finished, so a
        run cancelled at chunk 7 of 9 would otherwise pay for those seven
        chunks a second time. Turn it off to force a fresh translation of
        every paragraph of the chapters that are still pending.
        """
        return self._cfg('novel_reuse_translated_paragraphs')

    @property
    def verify_alignment(self):
        """Whether the translations of a reply are checked against their
        paragraphs before they are kept (see
        :func:`suspicious_translations`); the ones that fail are asked
        for again with the missing ones. On by default: the check costs
        nothing, and without it a reply whose numbers slipped goes into
        the book as it is."""
        return self._cfg('novel_verify_alignment')

    @property
    def log_reply_excerpt(self):
        """How many characters of a reply that covered fewer paragraphs
        than asked are put in the log, so that what the model did
        instead can be seen. 0 logs the count only."""
        return max(0, self._cfg('novel_log_reply_excerpt'))

    @property
    def retry_split(self):
        """Whether a retry asks for the missing paragraphs in two halves
        rather than all at once. A model that could not manage a chunk
        seldom manages the same paragraphs again at the same size; what
        it missed was asked for again three times at that size before
        the chapter-level pass in smaller chunks."""
        return self._cfg('novel_retry_split')

    @property
    def provider_failures_before_exclusion(self):
        """How many unreliable replies -- shifted numbers, a reply
        covering less than half of what was asked -- a provider may
        give before the engine is told not to route to it for the rest
        of the run. 0 never excludes anyone. Only engines that route
        between providers (OpenRouter) act on it."""
        return max(0, self._cfg('novel_provider_failures_before_exclusion'))

    @property
    def realign_shifted_replies(self):
        """Whether a reply whose numbers slipped is read as it was meant
        (see :func:`realign_shifted`) instead of asked for again."""
        return self._cfg('novel_realign_shifted_replies')

    @property
    def front_matter_titles(self):
        """Comma-separated words a chapter title carries when the
        chapter is not part of the story (see ``FRONT_MATTER_TITLES``):
        it is translated, but no summary or glossary is asked for it."""
        return self._cfg('novel_front_matter_titles') or FRONT_MATTER_TITLES

    @property
    def untranslated_titles(self):
        """Comma-separated words a chapter title carries when the
        chapter stays in its original language (see
        ``UNTRANSLATED_TITLES``)."""
        return self._cfg('novel_untranslated_titles') or UNTRANSLATED_TITLES

    @property
    def parallel_chunks(self):
        """How many chunks of one chapter may be in flight at once. 1,
        the default, is the sequential pipeline. More than 1 sends the
        chunks of a chapter together, each on its own copy of the engine,
        and the context around a chunk is then the source text (see
        :attr:`chunk_context`), because the translated overlap needs the
        previous chunk to be done. Chapters stay sequential whatever the
        value: each depends on the summary of the one before."""
        return max(1, min(16, self._cfg('novel_parallel_chunks')))

    @property
    def balanced_chunks(self):
        """Whether chunks in flight together are cut to about the same
        size (see :meth:`TokenBudget.balance`): a chapter then takes as
        long as its longest chunk, and the longest one is as short as
        it can be."""
        return self._cfg('novel_balanced_chunks')

    @property
    def chunk_context(self):
        """What a chunk is shown of its surroundings: 'translated', the
        last paragraphs of the previous chunk as the model rendered them
        (the overlap; sequential only), or 'source', the source text of
        the paragraphs before and after it, which needs nothing to have
        been translated yet and shows what comes next as well."""
        return self._cfg('novel_chunk_context')

    @property
    def source_context_paragraphs(self):
        """How many source paragraphs before and after a chunk are shown
        as context when :attr:`chunk_context` is 'source'."""
        return max(0, self._cfg('novel_source_context_paragraphs'))

    @property
    def reply_max_tokens(self):
        """The most a translation request may ask the model to write,
        in tokens, when the engine leaves the figure to the provider.

        Left out, a provider applies a default of its own -- 4096 on
        many -- and a chunk of seventy-five paragraphs came back cut at
        a third, three times over, before the paragraphs were asked for
        in smaller pieces. Each chunk asks for what it needs, twice its
        own size plus room for the JSON, up to this cap and to what the
        model can write. 0 sends nothing and leaves it to the provider.
        """
        return max(0, self._cfg('novel_reply_max_tokens'))

    @property
    def rate_limit_max_wait(self):
        """How long, in seconds, a rate-limited request may be waited
        out before it counts as a failure. A 429 says "not now", not
        "never": the three attempts used to be spent in a second on a
        provider that asked for one second of patience. 0 treats a rate
        limit like any other error."""
        return max(0, self._cfg('novel_rate_limit_max_wait'))

    @property
    def on_missing_paragraphs(self):
        """What to do with paragraphs the model never returned, once the
        retries inside a chunk and one more pass in smaller chunks have
        all been tried.

        'stop', the default, ends the run with the chapter unfinished:
        its progress is not recorded, so a resume asks for exactly those
        paragraphs again and nothing else. 'continue' logs them and goes
        on to the next chapter; they keep their source text in the
        output, and nothing comes back for them later, because a resume
        starts after the last finished chapter.
        """
        return self._cfg('novel_on_missing_paragraphs')

    @property
    def prompt_cache(self):
        """Whether the engine is asked to cache the prompt prefix.

        Every chunk of a chapter is sent with the same system prompt --
        role, languages, running summary and glossary, a few thousand
        tokens of it -- and providers charge a fraction of the price for
        a prefix they already hold. Engines that cache on their own
        (OpenAI, Gemini, DeepSeek) need nothing from us and ignore this;
        it is the engines with explicit cache breakpoints, Claude today,
        that read it.
        """
        return self._cfg('novel_prompt_cache')
