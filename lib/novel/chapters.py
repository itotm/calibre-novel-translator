"""The chapters of a book: where each begins, and what belongs to none."""
import re

from .text import model_text


class Chapter:
    """A logical chapter of the book.

    A chapter groups one or more page_ids together with the list of already
    extracted Paragraphs that belong to those pages. The ``index`` is 1-based
    and matches the order of the chapter inside the book (spine order).
    """

    def __init__(self, index, title, page_ids, paragraphs):
        self.index = index
        self.title = title or ''
        self.page_ids = list(page_ids)
        self.paragraphs = list(paragraphs)

    @property
    def char_count(self):
        return sum(len(p.original or '') for p in self.paragraphs
                   if not p.ignored)

    def translatable_paragraphs(self):
        return [p for p in self.paragraphs if not p.ignored]

    def __repr__(self):
        return ('Chapter(index=%s, title=%r, page_ids=%s, paragraphs=%d)'
                % (self.index, self.title, self.page_ids,
                   len(self.paragraphs)))


def _href_to_page_id(href, manifest_items):
    """Map an href (as found in TOC nodes) to a manifest item id.

    TOC hrefs often contain a fragment (``chap1.xhtml#section-2``) which must
    be stripped before comparing with the manifest item href.
    """
    if not href:
        return None
    clean = href.split('#', 1)[0]
    # Try exact match first.
    for item in manifest_items:
        if getattr(item, 'href', None) == clean:
            return item.id
    # Fallback: match by basename (some TOCs use relative paths).
    base = clean.rsplit('/', 1)[-1]
    for item in manifest_items:
        item_href = getattr(item, 'href', '') or ''
        if item_href.rsplit('/', 1)[-1] == base:
            return item.id
    return None


class ChapterBuilder:
    """Build ``Chapter`` objects from an OEB book and a flat paragraph list.

    Strategy:

    1. Determine the ordered list of "page ids" (the spine order used by the
       existing extraction pipeline: ``manifest.items`` filtered to xhtml
       and sorted by ``sorted_mixed_keys``).
    2. Determine chapter boundaries. Preference order:
         a. Top-level TOC nodes (level 1 only) if the TOC has 2+ nodes.
         b. Otherwise fall back to "one xhtml file == one chapter".
    3. Group paragraphs by (or between) those boundaries. Any paragraphs
       whose ``page`` id does not belong to any chapter range are attached
       to the closest previous chapter (typically front matter appended to
       chapter 1) so nothing is silently dropped.

    Only paragraphs coming from XHTML pages are considered as chapter
    content. Metadata and TOC paragraphs (page_id ``content.opf`` / ``toc.ncx``)
    are collected separately in ``self.aux_paragraphs`` so callers can decide
    what to do with them -- typically translated via the classic pipeline,
    keeping the novel pipeline focused on narrative content.
    """

    AUX_PAGES = {'content.opf', 'toc.ncx'}

    def __init__(self, ordered_page_ids, toc_nodes, manifest_items,
                 paragraphs, source='toc_level_1',
                 front_matter_min_chars=100):
        """
        :ordered_page_ids: list of page ids in spine order (xhtml only).
        :toc_nodes: list of TOC root nodes (each has ``.title`` and
            ``.href`` and ``.nodes``). May be an empty list.
        :manifest_items: iterable of manifest items exposing ``.id`` and
            ``.href``. Used to resolve TOC hrefs to page ids.
        :paragraphs: list of Paragraph rows extracted from the cache.
        :source: 'toc_level_1' | 'toc_level_2' | 'xhtml_file'.
        :front_matter_min_chars: XHTML pages whose total non-ignored text
            is shorter than this threshold are considered front/back matter
            (Cover, Titlepage, decorative pages). Their paragraphs are kept
            out of the chapters and handed back by
            :meth:`auxiliary_paragraphs` instead. Set to 0 to disable.
        """
        self.ordered_page_ids = list(ordered_page_ids)
        self.toc_nodes = list(toc_nodes or [])
        self.manifest_items = list(manifest_items or [])
        self.paragraphs = list(paragraphs)
        self.source = source
        self.front_matter_min_chars = max(0, int(front_matter_min_chars))
        self.aux_paragraphs = [
            p for p in self.paragraphs if p.page in self.AUX_PAGES]
        # Filled by build(): the paragraphs of the pages the front-matter
        # filter set aside.
        self.front_matter_paragraphs = []

        # Pre-compute per-page character counts (non-ignored paragraphs only)
        # used by the front-matter filter.
        self._page_char_count = {}
        for p in self.paragraphs:
            if p.page in self.AUX_PAGES or p.ignored:
                continue
            self._page_char_count[p.page] = (
                self._page_char_count.get(p.page, 0)
                + len(p.original or ''))

    def _is_front_matter(self, page_id):
        """Return True if ``page_id`` looks like a decorative / front-matter
        page that should be excluded from chapter content.

        Detection strategy:

        1. If ``front_matter_min_chars`` is 0, the filter is disabled.
        2. Pages with fewer non-ignored characters than the threshold are
           treated as front matter (e.g. a Titlepage that only carries
           ``"THE MAGICIAN'S NEPHEW"`` as a single heading paragraph, or a
           Cover page with nothing but an image).

        This handles the common EPUB pattern where each book inside a
        multi-book anthology has its own Cover.xhtml / Titlepage.xhtml that
        contains only a large-caps styled heading.  Sending those headings
        to the LLM as isolated paragraphs produces hallucinations because
        the model has no narrative context around them.
        """
        if self.front_matter_min_chars <= 0:
            return False
        return self._page_char_count.get(page_id, 0) < self.front_matter_min_chars

    # -- boundary discovery ------------------------------------------------

    def _boundaries_from_toc(self):
        """Return an ordered list of (page_id, title) marking chapter starts.

        Only top-level TOC nodes are considered. Nodes whose href cannot be
        resolved to a manifest item are silently skipped.
        """
        result = []
        seen = set()
        for node in self.toc_nodes:
            href = getattr(node, 'href', None)
            title = getattr(node, 'title', None) or ''
            page_id = _href_to_page_id(href, self.manifest_items)
            if page_id is None or page_id in seen:
                continue
            if page_id not in self.ordered_page_ids:
                continue
            seen.add(page_id)
            result.append((page_id, title.strip()))
        # Sort boundaries by spine order.
        order = {pid: i for i, pid in enumerate(self.ordered_page_ids)}
        result.sort(key=lambda t: order[t[0]])
        return result

    def _boundaries_from_toc_level2(self):
        """Return boundaries from the *second* level of the TOC hierarchy.

        Many multi-book anthologies have a two-level TOC:

          Level 1: Cover.xhtml   (entire book)
            Level 2: Chapter One  -> Chapter_1.xhtml
            Level 2: Chapter Two  -> Chapter_2.xhtml
            ...

        Using level-2 nodes as chapter boundaries maps each narrative chapter
        to its own translation unit, giving the LLM the chapter title in the
        prompt header and preventing front-matter pages (Cover, Titlepage,
        Contents) from polluting the first chunk.

        If the TOC has no level-2 children or fewer than 2 usable entries,
        falls back to level-1 boundaries.
        """
        result = []
        seen = set()
        for top_node in self.toc_nodes:
            children = getattr(top_node, 'nodes', []) or []
            for child in children:
                href = getattr(child, 'href', None)
                title = getattr(child, 'title', None) or ''
                page_id = _href_to_page_id(href, self.manifest_items)
                if page_id is None or page_id in seen:
                    continue
                if page_id not in self.ordered_page_ids:
                    continue
                seen.add(page_id)
                result.append((page_id, title.strip()))
        if len(result) < 2:
            # Not enough level-2 entries -- fall back to level-1.
            return self._boundaries_from_toc()
        order = {pid: i for i, pid in enumerate(self.ordered_page_ids)}
        result.sort(key=lambda t: order[t[0]])
        return result

    def _boundaries_from_files(self):
        """One xhtml file == one chapter. Titles are best-effort:

        we use the first paragraph text from the page (truncated) if a page
        has content, else 'Chapter N'.
        """
        result = []
        by_page = {}
        for p in self.paragraphs:
            if p.page in self.AUX_PAGES:
                continue
            by_page.setdefault(p.page, []).append(p)
        for i, pid in enumerate(self.ordered_page_ids, start=1):
            title = model_text('Chapter {}').format(i)
            content_ps = [p for p in by_page.get(pid, []) if not p.ignored]
            if content_ps:
                first = (content_ps[0].original or '').strip()
                if first:
                    title = first[:80]
            result.append((pid, title))
        return result

    def _resolve_boundaries(self):
        boundaries = []
        if self.source == 'toc_level_1':
            boundaries = self._boundaries_from_toc()
            if len(boundaries) < 2:
                boundaries = self._boundaries_from_files()
        elif self.source == 'toc_level_2':
            boundaries = self._boundaries_from_toc_level2()
            if len(boundaries) < 2:
                boundaries = self._boundaries_from_files()
        else:
            boundaries = self._boundaries_from_files()
        if not boundaries and self.ordered_page_ids:
            # Extreme fallback: single chapter with everything.
            boundaries = [
                (self.ordered_page_ids[0], model_text('Chapter 1'))]
        return boundaries

    # -- assembly ----------------------------------------------------------

    def build(self):
        boundaries = self._resolve_boundaries()
        if not boundaries:
            return []

        # Determine the (start_page_id -> [page_ids...]) mapping.
        order = {pid: i for i, pid in enumerate(self.ordered_page_ids)}
        boundary_positions = [(order[bid], bid, title)
                              for bid, title in boundaries]
        boundary_positions.sort(key=lambda t: t[0])

        # Build page_id -> chapter_index (1-based) mapping.
        page_to_chapter = {}
        chapter_page_ids = {i: [] for i in range(1, len(boundary_positions) + 1)}
        chapter_titles = {}
        for chap_i, (_pos, bid, title) in enumerate(
                boundary_positions, start=1):
            chapter_titles[chap_i] = (
                title or model_text('Chapter {}').format(chap_i))

        for idx, pid in enumerate(self.ordered_page_ids):
            # Find which chapter this page belongs to: the greatest chapter
            # start whose position <= idx.
            chap_i = 0
            for c_i, (pos, _bid, _t) in enumerate(
                    boundary_positions, start=1):
                if pos <= idx:
                    chap_i = c_i
                else:
                    break
            # If a page precedes the first boundary, attach it to chapter 1.
            if chap_i == 0:
                chap_i = 1
            page_to_chapter[pid] = chap_i
            chapter_page_ids[chap_i].append(pid)

        # Group paragraphs by chapter, applying the front-matter filter.
        # Pages identified as front matter (very short text, e.g. Cover,
        # Titlepage) are kept out of the narrative payload: sent to the
        # model as isolated lines inside a chapter they invite
        # hallucination. They are not dropped either -- a dedication or
        # a part divider left in the source language is a hole in the
        # book -- but set aside for ``auxiliary_paragraphs``, which the
        # translator handles apart from the chapters.
        chapter_paragraphs = {i: [] for i in chapter_titles}
        self.front_matter_paragraphs = []
        for p in self.paragraphs:
            if p.page in self.AUX_PAGES:
                continue
            chap_i = page_to_chapter.get(p.page)
            if chap_i is None:
                continue
            if self._is_front_matter(p.page):
                self.front_matter_paragraphs.append(p)
                continue
            chapter_paragraphs[chap_i].append(p)

        chapters = []
        for i in sorted(chapter_titles):
            ch = Chapter(
                index=i,
                title=chapter_titles[i],
                page_ids=chapter_page_ids[i],
                paragraphs=chapter_paragraphs[i],
            )
            chapters.append(ch)
        return chapters

    def auxiliary_paragraphs(self):
        """Everything :meth:`build` left out of the chapters: the metadata
        and table-of-contents entries, and the paragraphs of the pages the
        front-matter filter set aside. The translator sends them apart from
        the narrative, with no running context."""
        return list(self.aux_paragraphs) + list(self.front_matter_paragraphs)


# Titles of the pages around the story, as a table of contents usually
# names them. A chapter whose title carries one of them is translated
# but not summarised, and its names do not go into the glossary: there
# is no story in it to keep track of, and the call that says so costs
# as much as a real summary.
FRONT_MATTER_TITLES = (
    'copyright, also by, other books by, by the same author, books by, '
    'praise for, about the author, dedication, acknowledgements, '
    'acknowledgments, contents, title page, half title, colophon')

# Titles of the pages that stay in the language they are written in: a
# list of the author's other books is a list of titles the reader will
# look for as they were published.
UNTRANSLATED_TITLES = 'also by, other books by, by the same author, books by'


def title_matches(title, patterns):
    """Whether ``title`` carries one of the comma-separated ``patterns``
    as whole words, case-insensitively: "Also by Paul Doherty" matches
    "also by", "Discontents" does not match "contents"."""
    haystack = ' '.join((title or '').split()).casefold()
    if not haystack:
        return False
    for pattern in str(patterns or '').split(','):
        pattern = ' '.join(pattern.split()).casefold()
        if pattern and re.search(
                r'(?<!\w)%s(?!\w)' % re.escape(pattern), haystack):
            return True
    return False
