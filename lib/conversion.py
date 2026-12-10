import os
import re
import os.path
from contextlib import contextmanager
from types import MethodType

from calibre import sanitize_file_name  # type: ignore
from calibre.gui2 import Dispatcher  # type: ignore
from calibre.constants import DEBUG, __version__  # type: ignore
from calibre.utils.localization import _  # type: ignore
from calibre.ebooks.conversion.plumber import (  # type: ignore
    Plumber, CompositeProgressReporter)
from calibre.ptempfile import PersistentTemporaryFile  # type: ignore
from calibre.ebooks.metadata.meta import (  # type: ignore
    get_metadata, set_metadata)

from .. import NovelTranslatorPlugin

from .config import get_config
from .utils import log, sep, sorted_mixed_keys
from .exception import ConversionAbort
from .cache import get_cache, cache_exists
from .element import (
    get_element_handler, get_toc_elements, get_page_elements,
    get_metadata_elements)
from .presets import engine_named
from .novel import ChapterBuilder


load_translations()  # type: ignore


# The pages of a book, among everything its manifest lists.
PAGE_PATTERN = re.compile(r'\.(xhtml|html|htm|xml|xht)$')


@contextmanager
def output_stage(plumber, convert):
    """Run ``convert`` in the place of the output stage of ``plumber``.

    calibre has one instance of each output plugin for as long as it
    runs: left there, the replacement would be what the next conversion
    in the same process calls."""
    plugin = plumber.output_plugin
    plugin.convert = MethodType(convert, plugin)
    try:
        yield
    finally:
        del plugin.convert


def read_ebook(input_path, inspect=None):
    """The book as calibre's conversion reads it: its input stage alone,
    stopped before any output is written.

    :inspect: callable(oeb), run inside the conversion, where the parsed
        pages are at hand.
    """
    plumber = Plumber(
        input_path, PersistentTemporaryFile(suffix='.epub').name, log=log)
    holder = {}

    def convert(self, oeb, output_path, input_plugin, opts, log):
        holder['oeb'] = oeb
        if inspect is not None:
            inspect(oeb)
        raise ConversionAbort()

    try:
        with output_stage(plumber, convert):
            plumber.run()
    except ConversionAbort:
        pass
    if holder.get('oeb') is None:
        raise RuntimeError(_('Failed to load ebook: OEB not available.'))
    return holder['oeb']


def ebook_elements(oeb):
    """Everything of the book that is translated or kept: its metadata,
    its table of contents, its pages."""
    return [
        *get_metadata_elements(oeb.metadata),
        *get_toc_elements(oeb.toc.nodes, []),
        *get_page_elements(oeb.manifest.items)]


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


def build_book(
        input_path, output_path, element_handler, cache, debug_info,
        notification) -> None:
    """Build the translated book from the cache: calibre converts the
    book to the output format, and in between the paragraphs get the
    translations the window put in the cache. The model is not asked
    anything."""
    plumber = Plumber(
        input_path, output_path, log=log, report_progress=notification)
    _convert = plumber.output_plugin.convert

    def convert(self, oeb, output_path, input_plugin, opts, log):
        backup_progress = self.report_progress.global_min
        self.report_progress = CompositeProgressReporter(0, 1, notification)
        log.info('Translating ebook content...')
        log.info(debug_info)

        # The DOM handler finds the paragraphs and, at the end, puts the
        # translations in. ``save`` only writes when the cache is fresh.
        cache.save(element_handler.prepare_original(ebook_elements(oeb)))
        paragraphs = cache.all_paragraphs()
        log.info(_(
            'Building from the cache: reusing {} cached paragraph(s).')
            .format(len(paragraphs)))
        element_handler.add_translations(paragraphs)

        log.info(sep())
        log.info(_('Start to convert ebook format...'))
        log.info(sep())

        self.report_progress = CompositeProgressReporter(
            backup_progress, 1, notification)
        self.report_progress(0., _('Outputting ebook file...'))
        _convert(oeb, output_path, input_plugin, opts, log)

    with output_stage(plumber, convert):
        plumber.run()


def convert_item(
        ebook_title, input_path, output_path, source_lang, target_lang,
        encoding, direction, cache_id, notification):
    """The background job: build the translation in the cache
    ``cache_id`` as a book.

    Calibre's ``arbitrary_n`` job runner injects ``notification`` as the
    last positional argument of the callable, so it stays last.
    """
    # Opened, a cache that is not there any more is an empty one, and the
    # book would be built with nothing translated in it.
    if not cache_exists(cache_id):
        raise Exception(_(
            'This translation is no longer in the cache: it was '
            'deleted after the build was started.'))
    cache = get_cache(cache_id)
    cache.set_cache_only(True)
    info = cache.all_info()
    # What the paragraphs are marked with, and the codes of the languages:
    # the same for every preset of the engine.
    engine = engine_named(info.get('engine_name'))
    element_handler = get_element_handler(
        engine.placeholder, engine.separator, direction)
    element_handler.set_translation_lang(
        engine.get_iso639_target_code(target_lang))

    cache.set_info('title', ebook_title)
    cache.set_info('plugin_version', NovelTranslatorPlugin.__version__)
    cache.set_info('calibre_version', __version__)

    facts = (
        ('Calibre Version', __version__),
        ('Plugin Version', NovelTranslatorPlugin.__version__),
        ('Translation Engine', info.get('engine_name') or engine.name),
        ('Model', info.get('model') or '-'),
        ('Source Language', source_lang),
        ('Target Language', target_lang),
        ('Encoding', encoding),
        ('Cache Enabled', cache.is_persistence()),
        ('Input Path', input_path),
        ('Output Path', output_path))
    debug_info = '\n'.join(
        [sep(), '| Diagnosis Information', sep()]
        + ['| %s: %s' % fact for fact in facts])

    build_book(input_path, output_path, element_handler, cache, debug_info,
               notification)
    cache.done()


class ConversionWorker:
    def __init__(self, gui, icon):
        self.gui = gui
        self.icon = icon
        self.config = get_config()
        self.db = gui.current_db
        self.api = self.db.new_api
        self.working_jobs = self.gui.novel_translator.jobs

    def build_ebook(self, ebook, cache_id, label=None):
        """Launch the background job that builds the translation in the
        cache ``cache_id`` as a book. ``label`` says which translation it
        is in the jobs panel: the model, usually."""
        input_path = ebook.get_input_path()
        if not self.config.get('to_library'):
            filename = sanitize_file_name(ebook.title[:200])
            output_path = self.config.get('output_path')
            if output_path is None or not os.path.isdir(output_path):
                raise Exception(
                    _('Please set a valid output path.'))
            # Named after the translation while it is built: two
            # translations of a book built at once would otherwise write
            # the same file. It gets the book's title when done.
            output_path = os.path.join(output_path, '%s [%s].%s' % (
                filename, cache_id[:8], ebook.output_format))
        else:
            output_path = PersistentTemporaryFile(
                suffix='.' + ebook.output_format).name
        job = self.gui.job_manager.run_job(
            Dispatcher(self.translate_done),
            'arbitrary_n',
            args=(
                'calibre_plugins.novel_translator.lib.conversion',
                'convert_item',
                (ebook.title, input_path, output_path, ebook.source_lang,
                 ebook.target_lang, ebook.encoding, ebook.target_direction,
                 cache_id)),
            description=(_('[{} > {}] Building "{}"').format(
                ebook.source_lang, ebook.target_lang, ebook.title)
                + (' (%s)' % label if label else '')))
        self.working_jobs[job] = (ebook, output_path, label)

    def translate_done(self, job):
        ebook, output_path, label = self.working_jobs.pop(job)

        if job.failed:
            if not DEBUG:
                self.gui.job_exception(
                    job, dialog_title=_('Translation job failed'))
            return

        # TODO: Try to use the calibre generated metadata file.
        ebook_metadata_config = self.config.get('ebook_metadata') or {}
        with open(output_path, 'r+b') as file:
            metadata = get_metadata(file, ebook.output_format)
            ebook_title = metadata.title
            if ebook.custom_title is not None:
                ebook_title = ebook.custom_title
            if ebook_metadata_config.get('lang_mark'):
                ebook_title = '%s [%s]' % (ebook_title, ebook.target_lang)
            metadata.title = ebook_title
            if ebook_metadata_config.get('lang_code'):
                metadata.language = ebook.lang_code
            # Only the subjects the user asked for: the book carries no
            # mention of the plugin that translated it.
            subjects = ebook_metadata_config.get('subjects')
            metadata.tags += subjects or []
            set_metadata(file, metadata, ebook.output_format)

        if self.config.get('to_library'):
            book_id = self.db.create_book_entry(metadata)
            self.api.add_format(
                book_id, ebook.output_format, output_path, run_hooks=False)
            self.gui.library_view.model().books_added(1)
            output_path = self.api.format_abspath(book_id, ebook.output_format)
        else:
            dirname = os.path.dirname(output_path)
            filename = sanitize_file_name(ebook_title[:200])
            # A book built from another translation, or earlier, is not
            # replaced: this one takes the model in its name, then a
            # number.
            candidates = [filename]
            if label:
                candidates.append(sanitize_file_name(
                    '%s (%s)' % (ebook_title[:150], label[:40])))
            candidates += ['%s (%d)' % (candidates[-1], number)
                           for number in range(2, 100)]
            for name in candidates:
                new_output_path = os.path.join(
                    dirname, '%s.%s' % (name, ebook.output_format))
                if not os.path.exists(new_output_path):
                    break
            os.rename(output_path, new_output_path)
            output_path = new_output_path

        self.gui.status_bar.show_message(
            job.description + ' ' + _('completed'), 5000)

        def callback(payload):
            kwargs = {'args': ['ebook-viewer', output_path]}
            payload('ebook-viewer', kwargs=kwargs)

        if self.config.get('show_notification', True):
            self.gui.proceed_question(
                callback,
                self.gui.job_manager.launch_gui_app,
                job.log_path,
                _('Ebook Translation Log'), _('Translation Completed'),
                _('The translation of "{}" was completed. Do you want to '
                  'open the book?').format(ebook_title),
                log_is_file=True, icon=self.icon, auto_hide_after=10)
