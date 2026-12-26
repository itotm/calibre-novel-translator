"""The chapter-aware sequential translation pipeline.

A pipeline for narrative long-form content, which a language model
translates chapter by chapter. Rather than sending paragraphs one by one,
in parallel, it:

  * groups paragraphs by chapter, using the ebook Table of Contents when
    available (fallback: one XHTML file per chapter);
  * translates chapters sequentially, one after the other, without concurrency;
  * chunks each chapter to fit an LLM token budget without ever
    splitting a paragraph in half;
  * maintains a running summary of previously translated chapters, injected
    into each translation prompt so the model preserves narrative continuity;
  * maintains a dynamic glossary of characters, places and other named
    entities, and the forms of address between the characters, each
    settled from a chapter's source before it is translated and kept
    for the rest of the book;
  * persists progress, summaries, glossary and forms of address in the
    existing SQLite cache
    (via the ``info`` key/value table -- no schema change) so an interrupted
    translation can be resumed from the last completed chapter.

The public entry points are:

    ChapterBuilder(page_ids, toc_nodes, manifest_items, paragraphs).build()
        -> list[Chapter], with auxiliary_paragraphs() for what is left out
    TokenBudget(budget).chunk(paragraphs, reserved) -> list[list[Paragraph]]
    ContextManager(cache).load() / append_chapter() / context_text()
    NovelTranslator(translator, chapters, context_manager, cache, config,
                    aux_paragraphs).run()

The translator is one object made of several classes, one to a module, each
with the part of the work its name says:

    translator   the run: chapters in order, what is kept, what is skipped
    options      the settings, as the pipeline reads them
    sizing       how long a reply may be, and the chunk that allows
    prompting    the system prompt of a request
    author       the brief on how the author writes
    story        the summary, the names and the forms of address of a chapter
    reading      the whole book read first, and who speaks to whom
    chunks       a chunk translated, or several at once
    plain        a chunk as plain text, in the request of Hy-MT
    second       the doubtful paragraphs translated by a second model
    calls        a request sent until its reply is worth keeping
    report       what the run costs and how its replies turned out

They share the state ``NovelTranslator.__init__`` sets up. The other modules
(``chapters``, ``budget``, ``context``, ``prompts``, ``dialogue``,
``replies``, ``errors``, ``text``) are plain functions and classes that know
nothing of it. What the rest of the plugin needs is imported here; nothing
in the package depends on Qt, so all of it can be tested without a window.
"""
from .budget import TokenBudget
from .chapters import (
    Chapter, ChapterBuilder, FRONT_MATTER_TITLES, UNTRANSLATED_TITLES)
from .context import (
    ContextManager, INFO_NOVEL_ADDRESS, INFO_NOVEL_CHAPTERS, INFO_NOVEL_LOG,
    INFO_NOVEL_PROGRESS, INFO_NOVEL_REPORT, INFO_NOVEL_STYLE,
    INFO_NOVEL_STYLE_NOTE, novel_cache_id)
from .dialogue import DIALOGUE_CONVENTIONS
from .probe import probe_engine
from .prompts import DEFAULT_NOVEL_TRANSLATION_PROMPT
from .translator import NovelTranslator
