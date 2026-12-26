#!/usr/bin/env python3
"""Translates the EPUBs left in a folder, one at a time, with the code of Novel Translator and without calibre.

A job is a folder of the queue holding ``original.epub`` and ``job.json``, written by the Open WebUI tool (``books.py``) or by
hand. The service writes ``status.json`` and, at the end, ``translated.epub``. A file named ``cancel`` stops the job. Stopped and
started again it goes on from the last chunk: the translations are in the cache of the plugin, in the ``data`` folder.

    service.py [--config FILE] [--once]
"""
import argparse
import importlib.util
import json
import os
import signal
import sys
import threading
import time
import traceback
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STOP = threading.Event()
ATTEMPTS, PAUSE = 3, 600
LANGUAGES = {
    'en': 'English', 'fr': 'French', 'de': 'German', 'es': 'Spanish', 'pt': 'Portuguese', 'it': 'Italian', 'nl': 'Dutch',
    'ru': 'Russian', 'ja': 'Japanese', 'zh': 'Chinese (Simplified)', 'sv': 'Swedish', 'no': 'Norwegian', 'da': 'Danish',
    'pl': 'Polish', 'cs': 'Czech', 'el': 'Greek'}


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as file:
            return json.load(file)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    with open(path + '.new', 'w', encoding='utf-8') as file:
        json.dump(data, file, ensure_ascii=False, indent=1)
    os.replace(path + '.new', path)


def load_plugin(folder):
    """The plugin is a package whatever its folder is called."""
    spec = importlib.util.spec_from_file_location(
        'novel_translator', os.path.join(folder, '__init__.py'), submodule_search_locations=[folder])
    module = importlib.util.module_from_spec(spec)
    sys.modules['novel_translator'] = module
    spec.loader.exec_module(module)


class Service:
    def __init__(self, config):
        self.config = config
        self.queue = os.path.expanduser(config['queue'])
        os.environ['NOVEL_TRANSLATOR_HOME'] = os.path.expanduser(config['data'])
        sys.path.insert(0, HERE)
        load_plugin(os.path.expanduser(config.get('plugin') or os.path.dirname(HERE)))

    @property
    def api_key(self):
        name = self.config.get('api_key_env')
        return (os.environ.get(name) if name else self.config.get('api_key')) or ''

    def notify(self, what):
        """Posts a line to ``notify_url`` (ntfy or anything that takes a POST). The title of the book is not in it."""
        url = os.environ.get(self.config.get('notify_url_env') or '') or self.config.get('notify_url')
        if not url:
            return
        messages = {'done': 'The book is translated.', 'error': 'The translation of the book stopped: an error.'}
        text = self.config.get('notify_' + what) or messages[what]
        try:
            headers = {'Title': self.config.get('notify_title') or 'Book translation'}
            urllib.request.urlopen(urllib.request.Request(url, text.encode(), headers), timeout=20).read()
        except Exception as error:
            print('Notification not sent:', type(error).__name__, flush=True)

    # -- the queue ---------------------------------------------------------

    def pending(self):
        jobs = []
        for name in sorted(os.listdir(self.queue)):
            if name.startswith('.') or not os.path.isfile(os.path.join(self.queue, name, 'job.json')):
                continue
            job = Job(self, name)
            if job.status.get('state') in ('done', 'error', 'cancelled'):
                continue
            if job.cancelled():
                job.report(state='cancelled', phase='', expected_end=None)
            elif job.status.get('retry_at', 0) <= time.time():
                jobs.append(job)
        # The one already begun, then in order of arrival
        return sorted(jobs, key=lambda job: (job.status.get('state') != 'running', job.data.get('created', 0)))

    def work(self, job):
        from novel_translator.lib.exception import TranslationCanceled
        before = job.progress
        try:
            job.translate()
        except TranslationCanceled:
            if job.cancelled():
                job.report(state='cancelled', phase='', expected_end=None)
        except Exception as error:
            print(traceback.format_exc(), flush=True)
            if STOP.is_set():
                return
            # A job that got further than the last time deserves another go
            attempts = 1 if job.progress > before else job.status.get('attempts', 0) + 1
            if attempts < ATTEMPTS and not isinstance(error, ValueError):
                job.report(attempts=attempts, retry_at=int(time.time() + PAUSE), message=str(error)[:300])
                return
            job.report(state='error', message=str(error)[:300], expected_end=None)
            self.notify('error')
        else:
            self.notify('done')

    def alive(self):
        """The tool warns the user when this file is old."""
        while not STOP.is_set():
            write_json(os.path.join(self.queue, '.service.json'), {'alive': int(time.time())})
            STOP.wait(60)

    def run(self, once=False):
        os.makedirs(self.queue, exist_ok=True)
        from novel_translator.lib.config import get_config
        get_config().save(**self.config.get('settings', {}))
        write_json(os.path.join(self.queue, '.qualities.json'), {
            'default': self.config['default_quality'], 'language': self.config['default_language'],
            'qualities': {name: [quality.get('hours_fixed', 0), round(sum(quality['hours_per_1000_words'].values()), 4)]
                          for name, quality in self.config['qualities'].items()}})
        threading.Thread(target=self.alive, daemon=True).start()
        print('Watching', self.queue, flush=True)
        while not STOP.is_set():
            jobs = self.pending()
            if jobs:
                self.work(jobs[0])
            elif once:
                break
            STOP.wait(1 if once else 5)


class Job:
    def __init__(self, service, name):
        self.service, self.name = service, name
        self.folder = os.path.join(service.queue, name)
        self.data = read_json(self.file('job.json')) or {}
        self.status = read_json(self.file('status.json')) or {'state': 'queued'}
        self.written = 0
        self.running = False
        qualities = service.config['qualities']
        self.quality = self.data.get('quality') if self.data.get('quality') in qualities else service.config['default_quality']
        self.figures = qualities[self.quality]

    def file(self, name):
        return os.path.join(self.folder, name)

    @property
    def progress(self):
        return self.status.get('words_done') or 0, self.status.get('chapters_read') or 0

    def cancelled(self):
        return os.path.exists(self.file('cancel'))

    def report(self, at_once=True, **values):
        self.status.update(values)
        if at_once or time.time() - self.written > 10:
            self.written = time.time()
            self.status['updated'] = int(self.written)
            write_json(self.file('status.json'), self.status)

    def translate(self):
        from epub import Book
        from novel_translator.lib.book import book_handler, ebook_elements, store_chapters, stored_chapters, TranslationRun
        from novel_translator.lib.cache import get_cache
        from novel_translator.lib.novel import ContextManager
        from novel_translator.lib.presets import engine_class_for, Preset

        config = self.service.config
        language = self.data.get('language') or config['default_language']
        preset = Preset(self.quality, 'OpenAI', {
            'provider': 'custom', 'endpoint': config['endpoint'], 'request_timeout': 3600.0, **self.figures['engine']},
            self.figures['settings'], 'server-' + self.quality)
        engine = engine_class_for(preset, [self.service.api_key])
        cache = get_cache('book-' + self.name)
        try:
            with Book(self.file('original.epub')) as book:
                if cache.is_fresh() or not stored_chapters(cache):
                    cache.save(book_handler(engine, language).prepare_original(ebook_elements(book)))
                    store_chapters(cache, book)
                title, author = book.title, book.author
                source = LANGUAGES.get(book.language[:2].lower(), 'English')
            chapters = stored_chapters(cache)
            words = {p.id: len(p.original.split()) for p in cache.all_paragraphs() if not p.ignored}
            total = sum(words.get(i, 0) for chapter in chapters for i in chapter['paragraph_ids'])
            if not total:
                raise ValueError('there is no text to translate in the book')
            pace, fixed = self.figures['hours_per_1000_words'], self.figures.get('hours_fixed', 0)
            self.report(
                title=title, author=author, words=total, chapters=len(chapters), state='running', phase='reading', message='',
                started=self.status.get('started') or int(time.time()),
                expected_end=self.status.get('expected_end') or int(time.time() + 3600 * (
                    fixed + (total - (self.status.get('words_done') or 0)) / 1000 * sum(pace.values()))))
            run = TranslationRun(preset, cache, source, language, title=title, author=author, engine_class=engine)
            first = {}

            def on_progress(fraction, message):
                done, now = round(fraction * total), time.time()
                read = len(ContextManager(cache).get_reading()['chapters'])
                reading = self.status['phase'] == 'reading'
                if reading:
                    hours = total / 1000 * (pace['reading'] * (1 - read / max(1, len(chapters))) + pace['translating'])
                    hours += 0 if read else fixed
                else:
                    first.setdefault('time', now)
                    first.setdefault('done', done)
                    fresh = done - first['done']
                    hours = (total - done) / 1000 * pace['translating']
                    if fresh > total * .08:  # enough to trust the pace it really has
                        hours = (total - done) / fresh * (now - first['time']) / 3600
                self.report(at_once=False, words_done=done, chapters_read=read, expected_end=int(now + hours * 3600))

            titles = {chapter['index']: chapter['title'] for chapter in chapters}
            run.on_progress = on_progress
            run.on_chapter_started = lambda number: self.report(
                phase='translating', chapter=number, chapter_title=titles.get(number, ''))
            run.is_canceled = lambda: STOP.is_set() or self.cancelled()
            self.running = True
            threading.Thread(target=self._watch, args=(run,), daemon=True).start()
            try:
                with open(self.file('log.txt'), 'a', encoding='utf-8') as log:
                    run.on_log = lambda text, error=False: print(('ERROR ' if error else '') + text, file=log, flush=True)
                    run.run()
            finally:
                self.running = False
            self.report(phase='writing')
            missing = self._write_book(cache, engine, language)
            self.report(state='done', phase='', finished=int(time.time()), words_done=total, untranslated=missing, expected_end=None)
        finally:
            cache.close()

    def _watch(self, run):
        """Closes the reply being read when the job is stopped: a chunk may take minutes."""
        while self.running:
            if run.is_canceled():
                run.translator.abort()
            time.sleep(2)

    def _write_book(self, cache, engine, language):
        """How many paragraphs are left as they were."""
        from epub import Book
        from novel_translator.lib.book import book_handler, ebook_elements
        paragraphs = cache.all_paragraphs()
        with Book(self.file('original.epub')) as book:
            handler = book_handler(engine, language)
            handler.prepare_original(ebook_elements(book))
            handler.add_translations([p for p in paragraphs if p.translation])
            book.save(self.file('translated.epub.new'), engine.get_iso639_target_code(language) or 'und')
        os.replace(self.file('translated.epub.new'), self.file('translated.epub'))
        return sum(not p.translation for p in paragraphs if not p.ignored)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--config', default=os.path.join(HERE, 'config.json'))
    parser.add_argument('--once', action='store_true', help='stop when the queue is empty')
    arguments = parser.parse_args()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: STOP.set())
    with open(arguments.config, encoding='utf-8') as file:
        config = json.load(file)
    Service(config).run(arguments.once)


if __name__ == '__main__':
    main()
