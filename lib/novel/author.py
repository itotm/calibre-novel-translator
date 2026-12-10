"""The brief on how the author writes."""
import re

from calibre.utils.localization import _  # type: ignore

from ..exception import TranslationCanceled

from .errors import describe_error
from .prompts import AUTHOR_EXCERPT_INTRO, NO_AUTHOR_INFORMATION
from .replies import extract_json_object, PLACEHOLDER_RE
from .text import collapse_blank_lines, model_text


load_translations()  # type: ignore


# The shortest paragraph the excerpt takes, in characters: anything
# shorter is a heading, a line of the table of contents, a title page.
AUTHOR_EXCERPT_MIN_CHARS = 150


def book_excerpt(chapters, words):
    """Two stretches of the book's prose, for the author brief.

    The opening, which is where the front matter, the historical note
    and the list of characters are, and a stretch from the middle, which
    is the story itself with its dialogue: about ``words`` words in all,
    half each, whole paragraphs only. Paragraphs shorter than
    ``AUTHOR_EXCERPT_MIN_CHARS`` are skipped, and so are those the
    translation ignores. '' when ``words`` is 0 or the book has no prose.
    """
    words = int(words or 0)
    if words <= 0:
        return ''
    prose = []
    for chapter in chapters or ():
        for paragraph in chapter.paragraphs:
            if getattr(paragraph, 'ignored', False):
                continue
            text = PLACEHOLDER_RE.sub(' ', paragraph.original or '')
            text = re.sub(r'\s+', ' ', text).strip()
            if len(text) >= AUTHOR_EXCERPT_MIN_CHARS:
                prose.append(text)
    half = max(1, words // 2)

    def take(texts):
        taken, count = [], 0
        for text in texts:
            if count >= half:
                break
            taken.append(text)
            count += len(text.split())
        return taken
    opening = take(prose)
    if not opening:
        return ''
    middle = take(prose[max(len(opening), len(prose) // 2):])
    parts = ['%s\n%s' % (model_text('[Opening]'), '\n\n'.join(opening))]
    if middle:
        parts.append('%s\n%s' % (
            model_text('[From the middle]'), '\n\n'.join(middle)))
    return '\n\n'.join(parts)


class AuthorBrief:
    """Asks the model how the author writes, once per book, and keeps the
    answer for the prompt of every chapter.
    """

    @property
    def author_style(self):
        """The brief on how this book is written, '' when there is none.

        Read back from the stored context when the research has not run
        in this session, so a translation resumed in a new process keeps
        the brief it was started with.
        """
        if self._author_style is None:
            self._author_style = self.ctx.get_style()
        return self._author_style

    def _style_block(self):
        style = self.author_style
        if not style:
            return ''
        return '%s\n%s' % (model_text(
            'How this book is written. The brief below describes the '
            'author and this novel. Reproduce the manner it describes, '
            'except where the text in front of you plainly contradicts '
            'it: the text always wins.'), style)

    def _ensure_author_style(self):
        """Research once, before the first chapter, how the book is written.

        The answer is stored with the summaries and the glossary, so it
        is paid for once per book and survives a resume. Every failure
        along the way -- no author in the metadata, a request that
        errors, a model that admits it knows nothing -- ends with an
        empty brief and a translation that proceeds without one: the
        alternative, a brief the model made up, would misdirect every
        paragraph of the book.
        """
        # A brief on file comes first, whatever the settings say: it is
        # either one already paid for or one written in the window, and
        # "Do not ask" is about asking the model, not about using it.
        existing = self.ctx.get_style()
        if existing:
            self._author_style = existing
            self.log(_('Author brief: using the one on file '
                       '({} characters).').format(len(existing)))
            return existing
        if self.author_style_setting == 'off':
            return self._no_author_style(_(
                'The author brief is turned off in the settings ("How '
                'the author writes"). A brief written here is used '
                'all the same.'))
        author = self.book_author
        if not author:
            self.log(_('Author brief: skipped, the book carries no author '
                       'in its metadata.'))
            return self._no_author_style(_(
                'No brief: the book carries no author in its calibre '
                'metadata, so there was nobody to ask about. Set the '
                'author in calibre and use "Reset context" to ask again.'))
        works = ''
        if self.author_check:
            known = self._recognise_author(author)
            if known is not None and not known.get('recognised'):
                self.log(_(
                    'Author brief: the model does not know "{author}" '
                    '(it says: {note}); the translation continues without '
                    'a brief rather than with one made up.').format(
                        author=author, note=known.get('note') or '-'))
                return self._no_author_style(_(
                    'No brief: asked whether it knows {author}, the model '
                    'answered that it cannot name any book by this author '
                    '({note}). A brief from it would be invented, so the '
                    'translation goes on without one. Pick a model that '
                    'knows the author, then use "Reset context" so the '
                    'question is asked again.').format(
                        author=author, note=known.get('note') or 'unknown'))
            if known is not None:
                works = ', '.join(
                    str(w).strip() for w in known.get('works') or []
                    if str(w).strip())
                self.log(_(
                    'Author brief: the model knows "{author}" ({note}){works}'
                    '{shared}.').format(
                        author=author, note=known.get('note') or '-',
                        works=(_('; works it names: {}').format(works)
                               if works else ''),
                        shared=(_('; it warns that more than one writer '
                                  'has this name') if known.get(
                                      'shared_name') else '')))
        excerpt = book_excerpt(self.chapters, self.author_excerpt_words)
        if excerpt:
            self.log(_('Author brief: asking the model how "{author}" '
                       'writes, with {words} words of the book.').format(
                           author=author, words=len(excerpt.split())))
            excerpt = '%s\n\n%s' % (
                model_text(AUTHOR_EXCERPT_INTRO), excerpt)
        else:
            self.log(_('Author brief: asking the model how "{author}" '
                       'writes.').format(author=author))
        user_prompt = self._compose_prompt(
            self.author_style_prompt,
            {'{author}': (model_text('Author:'), author),
             '{works}': (model_text('Known works:'), works),
             '{title}': (model_text('Book:'), self.book_title),
             '{excerpt}': (None, excerpt)},
            required=('{author}', '{title}', '{excerpt}')).rstrip()
        system_prompt = self._fill_placeholders(model_text(
            'You research how books are written and answer in plain '
            'prose, saying only what you can support.'))
        try:
            response = self._author_style_call(system_prompt, user_prompt)
            brief = collapse_blank_lines(response)
        except TranslationCanceled:
            raise
        except Exception as e:
            self.log(_('Author brief: the request failed ({}). The '
                       'translation continues without it.').format(
                           describe_error(e)), True)
            return self._no_author_style(_(
                'No brief: the request for it failed ({}). The translation '
                'went on without one; "Reset context" asks again.')
                .format(describe_error(e)))
        if self._is_no_information(brief):
            self.log(_('Author brief: the model has no reliable information '
                       'about this author and said so; the translation '
                       'continues without a brief.'))
            return self._no_author_style(_(
                'No brief: the model was asked how {author} writes and '
                'answered that it has no reliable information about this '
                'author and this book, which is the honest answer and '
                'better than an invented one. The translation goes on '
                'without a brief.\n\n'
                'To get one, pick a model that knows the author, then '
                'use "Reset context" so the question is asked '
                'again.').format(author=author))
        if len(brief) < 80:
            self.log(_('Author brief: nothing usable came back, the '
                       'translation continues without one.'))
            return self._no_author_style(_(
                'No brief: the model answered with too little to be one '
                '({} characters). The translation goes on without a '
                'brief; "Reset context" asks again.').format(len(brief)))
        self._author_style = self.ctx.set_style(brief)
        self.log(_('Author brief ({} characters):').format(len(brief)))
        self.log(brief)
        return self._author_style

    @staticmethod
    def _is_no_information(brief):
        """Whether a reply is the model declining, however it dressed
        the words up."""
        condensed = re.sub(r'[^A-Z ]', '', (brief or '').upper()).strip()
        return condensed.startswith(NO_AUTHOR_INFORMATION)

    def _no_author_style(self, note):
        """Go on without a brief, leaving ``note`` for the window."""
        self._author_style = ''
        self.ctx.set_style_note(note)
        return ''

    def _recognise_author(self, author):
        """Ask whether the model knows ``author``: the parsed JSON reply
        (``recognised``, ``works``, ``shared_name``, ``note``), or None
        when the request failed or the reply was not readable, in which
        case the brief is asked for anyway: a parsing problem is no
        reason to lose it."""
        user_prompt = self._compose_prompt(
            self.author_check_prompt,
            {'{author}': (model_text('Author:'), author),
             '{title}': (model_text('Book in hand:'), self.book_title)},
            required=('{author}', '{title}'))
        system_prompt = model_text(
            'You answer with strict JSON only, and only from what you '
            'actually know. Never invent a book or an author.')
        self._request_kind = 'author'
        try:
            response = self._translate_context_call(
                system_prompt, user_prompt, _('the author check'),
                schema=self._AUTHOR_CHECK_SCHEMA)
        except TranslationCanceled:
            raise
        except Exception as e:
            self.log(_('Author check: the request failed ({}); asking for '
                       'the brief anyway.').format(describe_error(e)), True)
            return None
        obj = extract_json_object(response)
        if not isinstance(obj, dict) or 'recognised' not in obj:
            self.log(_('Author check: the reply was not readable; asking '
                       'for the brief anyway.'))
            return None
        return {
            'recognised': bool(obj.get('recognised')),
            'works': [w for w in (obj.get('works') or [])
                      if isinstance(w, str)][:5],
            'shared_name': bool(obj.get('shared_name')),
            'note': str(obj.get('note') or '').strip(),
        }

    def _author_style_call(self, system_prompt, user_prompt):
        """Run the request for the brief: one context call, counted
        under its own kind."""
        self._request_kind = 'author'
        return self._translate_context_call(
            system_prompt, user_prompt, _('the author brief'))

    _AUTHOR_CHECK_SCHEMA = {
        'type': 'object',
        'additionalProperties': False,
        'properties': {
            'recognised': {'type': 'boolean'},
            'works': {'type': 'array', 'items': {'type': 'string'}},
            'shared_name': {'type': 'boolean'},
            'note': {'type': 'string'},
        },
        'required': ['recognised', 'works', 'shared_name', 'note'],
    }
