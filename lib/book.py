"""A book, from its pages to its translation in the cache.

What the translation window and a program without windows both do: find the
paragraphs and the chapters, and run the pipeline of ``lib.novel`` on them.
Where the pages come from is the caller's business. ``oeb`` is a book as
calibre's conversion reads it (:func:`lib.conversion.read_ebook`), or any
object with the same few parts:

* ``manifest.items``: the files, each with ``id``, ``href`` and ``data``, for
  a page the parsed XHTML;
* ``toc.nodes``: the table of contents, each entry with ``title``, ``href``
  and ``nodes``;
* ``metadata``: with ``iterkeys()``, and for each key a list of items with
  ``content``.
"""
import json
import re
import time

from .host import _

from .book_translations import (
    configure_translator, edited_texts, forget_edits, record_preset,
    INFO_MODEL, INFO_PROVIDER, INFO_SERVICE_TIER)
from .config import get_config
from .element import (
    get_element_handler, get_metadata_elements, get_page_elements,
    get_toc_elements)
from .novel import (
    Chapter, ChapterBuilder, ContextManager, NovelTranslator,
    INFO_NOVEL_CHAPTERS, INFO_NOVEL_LOG)
from .translation import get_engine_class, get_novel_config, get_translator
from .utils import dummy, sorted_mixed_keys


load_translations()  # type: ignore


# The pages of a book, among everything its manifest lists.
PAGE_PATTERN = re.compile(r'\.(xhtml|html|htm|xml|xht)$')


def ebook_elements(oeb):
    """Everything of the book that is translated or kept: its metadata,
    its table of contents, its pages."""
    return [
        *get_metadata_elements(oeb.metadata),
        *get_toc_elements(oeb.toc.nodes, []),
        *get_page_elements(oeb.manifest.items)]


def book_handler(engine_class, target_lang, direction=None):
    """What takes the paragraphs out of the elements of a book and puts
    their translations back."""
    handler = get_element_handler(
        engine_class.placeholder, engine_class.separator, direction)
    handler.set_translation_lang(
        engine_class.get_iso639_target_code(target_lang))
    return handler


def build_chapters(oeb, paragraphs):
    """The chapters of the book, as the settings say to find them, and
    the paragraphs that belong to none."""
    config = get_config()
    # In reading order, the same key as ``Extraction.get_sorted_pages``.
    pages = sorted(
        (item for item in oeb.manifest.items
         if PAGE_PATTERN.search(item.href or '')),
        key=lambda item: sorted_mixed_keys(item.href or ''))
    builder = ChapterBuilder(
        [page.id for page in pages], oeb.toc.nodes,
        list(oeb.manifest.items), paragraphs,
        source=config.get('novel_chapter_source'),
        front_matter_min_chars=int(
            config.get('novel_front_matter_min_chars') or 0))
    return builder.build(), builder.auxiliary_paragraphs()


def describe_chapters(chapters):
    """What the info table of a cache says about the chapters: which
    pages and which cached paragraphs each is made of. With these the
    translation worker rebuilds the chapters straight from the cache
    instead of converting the whole ebook a second time, and the Text
    tab can tell them apart."""
    return [{
        'index': chapter.index,
        'title': chapter.title,
        'char_count': chapter.char_count,
        'paragraphs': len(chapter.paragraphs),
        'page_ids': list(chapter.page_ids),
        'paragraph_ids': [p.id for p in chapter.paragraphs],
    } for chapter in chapters]


def stored_chapters(cache):
    """What :func:`describe_chapters` wrote, or an empty list."""
    try:
        return json.loads(cache.get_info(INFO_NOVEL_CHAPTERS) or '[]')
    except (ValueError, TypeError):
        return []


def store_chapters(cache, oeb):
    """Find the chapters of a book whose paragraphs are in ``cache`` and
    write them down there. Returns what was written."""
    chapters, _aux = build_chapters(oeb, cache.all_paragraphs())
    described = describe_chapters(chapters)
    cache.set_info(INFO_NOVEL_CHAPTERS, json.dumps(described))
    return described


def chapters_from_cache(cache):
    """Rebuild the chapters from what the preparation stored.

    Preparation already converted the whole ebook to find the chapter
    boundaries, and wrote down which pages and which cached paragraphs
    every chapter ended up with. Rebuilding from that is one query; the
    alternative, running Plumber again, is a second full conversion of the
    book on every Start or Resume.

    Returns None when the metadata predates those two fields, so the
    caller falls back to reading the ebook.
    """
    chapters_meta = stored_chapters(cache)
    if not chapters_meta:
        return None
    if any('paragraph_ids' not in meta for meta in chapters_meta):
        return None
    by_id = {p.id: p for p in cache.all_paragraphs()}
    chapters = []
    placed = set()
    for meta in chapters_meta:
        chapters.append(Chapter(
            index=meta['index'],
            title=meta.get('title') or '',
            page_ids=meta.get('page_ids') or [],
            paragraphs=[by_id[pid] for pid in meta['paragraph_ids']
                        if pid in by_id]))
        placed.update(meta['paragraph_ids'])
    # Whatever no chapter claimed -- metadata, table of contents, the
    # pages the front-matter filter set aside -- is translated apart from
    # the narrative.
    aux = [p for pid, p in by_id.items() if pid not in placed]
    return chapters, aux


class TranslationRun:
    """One run of the translation in a cache, from where it stopped.

    The attributes named ``on_...`` are called as it goes and do nothing
    until they are given something to do.
    """

    def __init__(self, preset, cache, source_lang, target_lang, title='',
                 author='', read_book=None, retranslate=False,
                 engine_class=None):
        """
        :preset: the preset the translation runs on, as it is now.
        :read_book: callable() that reads the book again, for a cache
            whose chapters were written down by an older version.
        :retranslate: send every paragraph to the model again instead of
            keeping the translations the cache holds.
        :engine_class: the engine of the preset, configured and with its
            keys, for a program that does not keep them in the settings.
        """
        self.preset = preset
        self.cache = cache
        self.title = title
        self.author = author
        self.read_book = read_book
        self.retranslate = retranslate
        self.on_log = dummy                # text, error
        self.on_progress = dummy           # fraction, message
        self.on_chapter_started = dummy    # chapter index
        # index, summary, glossary delta, forms of address (all of them)
        self.on_chapter_done = dummy
        self.on_report = dummy             # the report, rewritten
        self.is_canceled = lambda: False

        translator = get_translator(engine_class or get_engine_class(preset))
        translator.set_source_lang(source_lang)
        translator.set_target_lang(target_lang)
        # The model and the tier are the translation's, not the
        # preset's: a book can be translated by several models.
        info = cache.all_info()
        configure_translator(translator, info)
        self.model = getattr(translator, 'model', None)
        # Written before 1.3, which did not record them: from now on the
        # list of translations can say what this one runs on, and it
        # keeps running on it whatever the preset says.
        if self.model and not info.get(INFO_MODEL):
            cache.set_info(INFO_MODEL, self.model)
        self.tier = getattr(translator, 'service_tier', None)
        if self.tier and not info.get(INFO_SERVICE_TIER):
            cache.set_info(INFO_SERVICE_TIER, self.tier)
        if preset.provider and not info.get(INFO_PROVIDER):
            cache.set_info(INFO_PROVIDER, preset.provider)
        record_preset(cache, preset)
        self.translator = translator

    def _chapters(self):
        rebuilt = chapters_from_cache(self.cache)
        if rebuilt is None and self.read_book is not None:
            self.on_log(_(
                'Chapter metadata was written by an older version: '
                'reading the ebook again to rebuild the chapters.'), False)
            rebuilt = build_chapters(
                self.read_book(), self.cache.all_paragraphs())
            # Written down the way preparation writes it now, so the
            # next start does not convert the book again.
            self.cache.set_info(INFO_NOVEL_CHAPTERS, json.dumps(
                describe_chapters(rebuilt[0])))
        return rebuilt or ([], [])

    def run(self):
        """Translate what is left. Raises ``TranslationCanceled`` when it
        is told to stop, and whatever error the pipeline gave up on."""
        cache = self.cache
        # The corrections a new translation of every paragraph replaces
        # are forgotten when it is over, and only those it did replace:
        # a run that stops half way leaves the others marked.
        corrected = edited_texts(cache) if self.retranslate else None
        chapters, aux_paragraphs = self._chapters()

        novel_config = get_novel_config(self.preset)
        ctx = ContextManager(
            cache,
            glossary_max_entries=int(
                novel_config['novel_glossary_max_entries'] or 0),
        ).load()
        # Not part of the settings: these two describe the book being
        # translated, not the way the pipeline works.
        novel_config.update({
            'novel_book_title': self.title,
            'novel_book_author': self.author,
        })
        if self.retranslate:
            novel_config['novel_reuse_translated_paragraphs'] = False

        translator_novel = NovelTranslator(
            self.translator, chapters, ctx, cache, config=novel_config,
            aux_paragraphs=aux_paragraphs)
        # Every line goes to the window and to the cache -- after every
        # chapter and at the end -- so the log of a run survives the
        # window being closed, and most of it survives calibre being
        # killed: the run that froze the window took its log with it,
        # and the cache held the log of the run before.
        lines = [cache.get_info(INFO_NOVEL_LOG) or '', '=' * 38,
                 time.strftime('%Y-%m-%d %H:%M:%S')]

        def logging(text, error=False):
            lines.append(('[ERROR] ' if error else '') + text)
            self.on_log(text, error)

        def store_log():
            # The last 300 KB: enough for the run that matters, not a
            # transcript of every attempt ever made on the book.
            cache.set_info(INFO_NOVEL_LOG, '\n'.join(
                line for line in lines if line)[-300000:])

        def chapter_done(chapter, summary, delta):
            self.on_chapter_done(
                chapter.index, summary, delta or [], ctx.get_address())
            store_log()
        logging(_(
            'Preset: {preset}. Engine: {engine}, model: {model}{tier}.')
            .format(
            preset=self.preset.name, engine=self.preset.engine_label,
            model=self.model or _('(none)'),
            tier=_(', service tier: {}').format(self.tier)
            if self.tier and self.tier != 'default' else ''))
        translator_novel.set_logging(logging)
        translator_novel.set_progress(
            lambda fraction, message: self.on_progress(fraction, message))
        translator_novel.set_cancel_request(lambda: self.is_canceled())
        translator_novel.set_chapter_started(
            lambda chapter: self.on_chapter_started(chapter.index))
        translator_novel.set_chapter_done(chapter_done)
        translator_novel.set_report(lambda text: self.on_report(text))

        try:
            translator_novel.run()
        finally:
            store_log()
            if corrected:
                forget_edits(cache, corrected)
