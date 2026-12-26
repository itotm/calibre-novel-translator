"""An EPUB in the shape ``lib/book.py`` reads: manifest, contents, metadata. epublib opens and saves it, and touches only what changes.

The pages follow the reading order of the book (the spine): the plugin sorts them by file name, so here the name of each page begins
with its place. A navigation document (EPUB 3) is not translated as a page: its entries are."""
import html.entities
import re
from types import SimpleNamespace

from epublib import EPUB
from lxml import etree, html as lhtml

XHTML = 'http://www.w3.org/1999/xhtml'
_ENTITY = re.compile(rb'&([A-Za-z][A-Za-z0-9]*);')
_KEPT = {b'amp', b'lt', b'gt', b'quot', b'apos'}


def _character(m):
    if m[1] in _KEPT:
        return m[0]
    c = html.entities.html5.get(m[1].decode() + ';')
    return c.encode('ascii', 'xmlcharrefreplace') if c else b'&amp;' + m[1] + b';'


def read_page(content):
    """The page as an XHTML tree, or None when it is not a page of text."""
    data = _ENTITY.sub(_character, content)
    try:
        root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))
    except etree.XMLSyntaxError:   # badly written HTML: mended
        try:
            root = lhtml.document_fromstring(data)
        except etree.LxmlError:
            return None
        lhtml.html_to_xhtml(root)
    if root.tag == 'html':       # without the namespace the plugin finds nothing
        for e in root.iter():
            if isinstance(e.tag, str) and not e.tag.startswith('{'):
                e.tag = '{%s}%s' % (XHTML, e.tag)
        root = etree.fromstring(etree.tostring(root))
    if root.tag != '{%s}html' % XHTML or root.find('{%s}body' % XHTML) is None:
        return None
    return root


class Entry:
    """An entry of the contents: changing the title changes the file."""

    def __init__(self, entry, places):
        self._entry = entry
        f = getattr(entry, 'filename', None) or ''
        self.href = places.get(str(f), str(f) or None)
        self.nodes = [Entry(v, places) for v in entry.items]

    @property
    def title(self):
        return (self._entry.text or '').strip()

    @title.setter
    def title(self, text):
        self._entry.text = text


class Book:
    def __init__(self, path):
        self.epub = EPUB(path)
        if 'META-INF/encryption.xml' in {str(r.filename) for r in self.epub.resources} and self._protected():
            raise ValueError('the book is protected (DRM)')
        self._pages = {}
        by_name = {str(d.filename): d for d in self.epub.documents}
        names = {i.id: str(i.filename) for i in self.epub.manifest.items}
        try:
            nav = str(self.epub.nav.filename)
        except Exception:
            nav = None
        order = [names[s.idref] for s in self.epub.spine.items if s.idref in names]
        order += [n for n in names.values() if n not in order]
        places = {}
        items = []
        ids = {n: i for i, n in names.items()}
        for place, name in enumerate(order):
            if name not in by_name or name == nav:
                continue
            tree = read_page(by_name[name].content)
            if tree is None:
                continue
            suffix = '' if re.search(r'\.(xhtml|html|htm|xml|xht)$', name) else '.xhtml'
            places[name] = '%05d/%s%s' % (place, name, suffix)
            self._pages[name] = (by_name[name], tree, etree.tostring(tree))
            items.append(SimpleNamespace(id=ids[name], href=places[name], data=tree))
        self.manifest = SimpleNamespace(items=items)
        self.toc = SimpleNamespace(nodes=[])
        self._copies = []
        ncx = self.epub.ncx
        ncx_entries = [Entry(v, places) for v in ncx.nav_map.items] if ncx is not None else []
        if nav is not None:
            self.toc.nodes = [Entry(v, places) for v in self.epub.nav.toc.items]
            self._copies = ncx_entries
        if not self.toc.nodes:
            self.toc.nodes, self._copies = ncx_entries, []
        self._titles = {v: v.title for v in self._walk(self.toc.nodes)}
        self.metadata = SimpleNamespace(iterkeys=lambda: iter(()))

    def _protected(self):
        """Obfuscated fonts are allowed, encrypted pages are not."""
        r = next(r for r in self.epub.resources if str(r.filename) == 'META-INF/encryption.xml')
        names = re.findall(rb'CipherReference[^>]*URI="([^"]+)"', r.content)
        return any(re.search(rb'\.(x?html?|xht|xml|opf|ncx)$', n, re.I) for n in names)

    def _walk(self, names):
        for v in names:
            yield v
            yield from self._walk(v.nodes)

    @property
    def title(self):
        return (self.epub.metadata.title or '').strip()

    @property
    def author(self):
        v = self.epub.metadata.get_value('creator')
        return (v or '').strip()

    @property
    def language(self):
        return (self.epub.metadata.language or '').strip()

    def save(self, path, language):
        """Writes the book with its pages and contents as they are now."""
        for resource, tree, before in self._pages.values():
            if etree.tostring(tree) == before:
                continue
            for a in ('lang', '{http://www.w3.org/XML/1998/namespace}lang'):
                if tree.get(a):
                    tree.set(a, language)
            resource.content = etree.tostring(tree.getroottree(), encoding='utf-8', xml_declaration=True)
        # An EPUB 3 made for old readers too has the same contents twice.
        changed = {old: v.title for v, old in self._titles.items() if v.title != old}
        for v in self._walk(self._copies):
            if v.title in changed:
                v.title = changed[v.title]
        self.epub.metadata.language = language
        self.epub.write(path)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.epub.close()
