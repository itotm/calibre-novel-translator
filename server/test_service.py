#!/usr/bin/env python3
"""The whole service against models that are not there: a book made here, the three qualities of the example, a stop halfway, a
cancel, a job taken up again. Needs the packages of requirements.txt, not calibre: ``python3 server/test_service.py``."""
import asyncio
import http.server
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
PLUGIN = os.environ.get('NOVEL_TRANSLATOR_PLUGIN') or os.path.dirname(HERE)


def make_book(path, chapters=3, paragraphs=30):
    page = ('<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en"><head><title>%s</title>'
            '<link rel="stylesheet" type="text/css" href="s.css"/></head><body class="b"><h1>%s</h1>%s</body></html>')
    text = ''.join('<p class="p" id="p%d">The <i>lamp</i> on the table number %d went out, and nobody in the room said a word.</p>' % (n, n)
                   for n in range(paragraphs))
    pages = range(1, chapters + 1)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('mimetype', 'application/epub+zip', zipfile.ZIP_STORED)
        z.writestr('META-INF/container.xml', '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:'
                   'container"><rootfiles><rootfile full-path="O/c.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr('O/s.css', '.p{text-indent:1em}')
        for n in pages:
            z.writestr('O/c%d.xhtml' % n, page % ('Chapter %d' % n, 'Chapter %d' % n, text))
        z.writestr('O/nav.xhtml', '<?xml version="1.0" encoding="utf-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub='
                   '"http://www.idpf.org/2007/ops"><head><title>Contents</title></head><body><nav epub:type="toc"><ol>'
                   + ''.join('<li><a href="c%d.xhtml">Chapter %d</a></li>' % (n, n) for n in pages) + '</ol></nav></body></html>')
        z.writestr('O/c.opf', '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="i">'
                   '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="i">urn:test:1</dc:identifier><dc:title>The '
                   'Lamp</dc:title><dc:creator>Nobody</dc:creator><dc:language>en</dc:language><meta property="dcterms:modified">2026-01-01'
                   'T00:00:00Z</meta></metadata><manifest><item id="n" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
                   '<item id="s" href="s.css" media-type="text/css"/>'
                   + ''.join('<item id="c%d" href="c%d.xhtml" media-type="application/xhtml+xml"/>' % (n, n) for n in pages)
                   + '</manifest><spine>' + ''.join('<itemref idref="c%d"/>' % n for n in pages) + '</spine></package>')


class Models(http.server.BaseHTTPRequestHandler):
    delay, asked, keys = 0, [], set()

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        model, text, schema = body['model'], body['messages'][-1]['content'], json.dumps(body.get('response_format') or {})
        Models.asked.append(model)
        Models.keys.add(self.headers['Authorization'])
        time.sleep(Models.delay)
        if model.startswith('hy'):
            source = text.split('[Source Text]\n')[1].split('\n\n[Translation Tasks]')[0]
            reply = '\n\n'.join('IT ' + part for part in source.split('\n\n'))
        elif model.startswith('index') and '"translation"' in schema:
            numbers = re.findall(r'"n": ?(\d+)', text)
            reply = json.dumps({'paragraphs': [{'n': int(n), 'translation': 'IT ' + n} for n in numbers]})
        elif 'speech' in schema:
            reply = '{"speech": []}'
        else:
            reply = json.dumps({'narrative': True, 'summary': 'x', 'entities': [], 'address': [], 'period': 'today', 'options': [],
                                'polite': 'Lei', 'familiar': 'tu', 'marks': [], 'choices': []})
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            chunk = {'choices': [{'delta': {'content': reply}, 'finish_reason': 'stop'}]}
            self.wfile.write(('data: %s\n\ndata: [DONE]\n\n' % json.dumps(chunk)).encode())
        except OSError:
            pass  # cut short by the service: it is one of the things tried


class TestService(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Models)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        with open(os.path.join(HERE, 'config.example.json'), encoding='utf-8') as file:
            config = json.load(file)
        self.queue = os.path.join(self.folder.name, 'queue')
        config.update(queue=self.queue, data=os.path.join(self.folder.name, 'data'), plugin=PLUGIN,
                      endpoint='http://127.0.0.1:%d/v1/chat/completions' % self.server.server_port)
        self.config = os.path.join(self.folder.name, 'config.json')
        with open(self.config, 'w', encoding='utf-8') as file:
            json.dump(config, file)
        self.book = os.path.join(self.folder.name, 'lamp.epub')
        make_book(self.book)
        self.run_service().wait(30)  # an empty queue: writes what the tool needs
        import books
        self.tool = books.Tools()
        self.tool.valves.queue = self.queue
        Models.delay, Models.asked = 0, []

    def run_service(self):
        process = subprocess.Popen(
            [sys.executable, '-B', os.path.join(HERE, 'service.py'), '--config', self.config, '--once'],
            env={**os.environ, 'NOVEL_TRANSLATOR_API_KEY': 'secret'}, stdout=subprocess.DEVNULL)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        return process

    def start(self, quality='', language=''):
        return self.tool._start({'id': 'f', 'name': 'lamp.epub', 'path': self.book}, quality, language, 'me')

    def job(self, number=-1):
        return self.tool._jobs('me')[number]

    def wait_for(self, condition, seconds=60):
        end = time.time() + seconds
        while not condition():
            self.assertLess(time.time(), end, 'too long')
            time.sleep(.05)

    def test_every_quality_gives_a_translated_book(self):
        from epub import Book
        for quality in ('fast', 'recommended', 'accurate'):
            with self.subTest(quality=quality):
                self.assertIn('quality ' + quality, self.start(quality))
                self.assertEqual(0, self.run_service().wait(60))
                name, _, status = self.job()
                self.assertEqual(('done', 0), (status['state'], status['untranslated']))
                with Book(os.path.join(self.queue, name, 'translated.epub')) as book:
                    self.assertEqual('it', book.language)
                    self.assertTrue(all(entry.title.startswith('IT') for entry in book.toc.nodes))
                    pages = [''.join(item.data.itertext()) for item in book.manifest.items]
                    self.assertFalse([page for page in pages if 'IT' not in page])
                    self.assertTrue(all(item.data.find('.//{*}link') is not None for item in book.manifest.items))
        self.assertEqual({'Bearer secret'}, Models.keys)

    def test_stopped_halfway_it_goes_on_from_there(self):
        Models.delay = .3
        self.start()
        process = self.run_service()
        self.wait_for(lambda: self.job()[2]['state'] == 'running')
        self.assertIn(' left for the whole book (it ends around ', self.tool._line(*self.job()[1:]))
        self.wait_for(lambda: self.job()[2].get('words_done'))
        process.send_signal(signal.SIGTERM)
        process.wait(20)
        self.assertEqual('running', self.job()[2]['state'])
        self.assertIn('Already started', self.start())
        before, Models.delay = len(Models.asked), 0
        self.run_service().wait(60)
        self.assertEqual('done', self.job()[2]['state'])
        readings = [m for m in Models.asked[before:] if m.startswith('gemma')]
        self.assertLess(len(readings), 5, 'the book was read again')

    def test_a_cancelled_book_can_be_taken_up_again(self):
        Models.delay = .3
        self.start()
        process = self.run_service()
        self.wait_for(lambda: self.job()[2].get('words_done'))
        self.assertIn('Stopped: The Lamp', asyncio.run(self.tool.cancel_book('', {'id': 'me'})))
        self.wait_for(lambda: self.job()[2]['state'] == 'cancelled', 20)
        process.wait(20)
        Models.delay = 0
        self.assertIn('Started again', self.start())
        self.run_service().wait(60)
        self.assertEqual('done', self.job()[2]['state'])
        self.assertEqual(1, len(self.tool._jobs('me')))
        self.assertEqual([], self.tool._jobs('somebody else'))

    def test_what_cannot_be_translated_is_refused(self):
        import books
        self.book = self.config
        with self.assertRaises(books.Refusal):
            self.start()


if __name__ == '__main__':
    unittest.main()
