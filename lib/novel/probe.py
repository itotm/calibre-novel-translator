"""A few paragraphs through the translation path, to see what a model and
the provider behind it do before a whole book is sent.
"""
import time

from calibre.utils.localization import _  # type: ignore

from ..cache import Paragraph

from .chapters import Chapter
from .context import ContextManager
from .errors import describe_error
from .text import money
from .translator import NovelTranslator


load_translations()  # type: ignore


PROBE_PARAGRAPHS = (
    'Chapter One',
    '\u2018Leave the rest to the gods,\u2019 she said, and closed the '
    'door behind her.',
    'The house was quiet. From the street below came the smell of bread '
    'and the noise of carts; nobody had yet noticed that the lamp in the '
    'upper window had gone out.',
    '\u2018And what does she want with me?\u2019',
    'He did not answer. He put a sandalled foot out as if to move away, '
    'then thought better of it and sat down again on the cold step, '
    'looking at the {{id_00001}} mark on the wall.',
)


class _ProbeCache:
    """Enough of a cache for a probe: it remembers nothing."""

    def get_info(self, key):
        return None

    def set_info(self, key, value):
        pass

    def update_paragraphs(self, paragraphs):
        pass

    def update_paragraph(self, paragraph):
        pass


def probe_engine(engine, config=None, details=False):
    """Send :data:`PROBE_PARAGRAPHS` through the translation path of a
    configured engine and report what came back, the way a run would
    see it: the provider, why the model stopped, what it cost, how many
    paragraphs came back and whether they are the right ones. The
    engine's languages must be set. Returns the report as text, or
    ``(text, reliable)`` with ``details``."""
    lines = []
    cache = _ProbeCache()
    ctx = ContextManager(cache).load()
    paragraphs = [
        Paragraph(i, 'probe-%d' % i, text, text, page='probe')
        for i, text in enumerate(PROBE_PARAGRAPHS)]
    chapter = Chapter(1, 'Probe', ['probe'], paragraphs)
    translator = NovelTranslator(
        engine, [chapter], ctx, cache, config=dict(config or {}))
    translator.set_logging(
        lambda text, error=False: lines.append(
            ('[ERROR] ' if error else '') + str(text)))
    started = time.time()
    error = None
    try:
        result = translator._translate_chunk(
            paragraphs, '', 1, chapter.title, 1, 1)
    except Exception as e:
        result = {}
        error = describe_error(e)
    elapsed = round(time.time() - started, 1)

    report = []
    report.append(_('Engine: {}').format(getattr(engine, 'name', '?')))
    model = getattr(engine, 'model', None)
    if model:
        report.append(_('Model: {}').format(model))
    report.append(_('Languages: {} to {}').format(
        getattr(engine, 'source_lang', '?'),
        getattr(engine, 'target_lang', '?')))
    report.append(_('Output format: {}').format(
        _('plain text (Hy-MT)') if translator.plain_active
        else _('structured JSON') if translator._structured_active()
        else _('text markers')))
    served = getattr(engine, 'last_provider', None)
    if served:
        report.append(_('Provider: {}').format(served))
    tier = getattr(engine, 'last_service_tier', None)
    asked = getattr(engine, 'service_tier', None)
    if tier in NovelTranslator.CHOSEN_TIERS \
            or asked in NovelTranslator.CHOSEN_TIERS:
        report.append(_('Service tier: {} (asked for: {})').format(
            tier or _('not stated'), asked or 'default'))
    reason = getattr(engine, 'last_finish_reason', None)
    if reason:
        report.append(_('Finish reason: {}').format(reason))
    generation = getattr(engine, 'last_generation_id', None)
    if generation:
        report.append(_('Generation id: {}').format(generation))
    usage = getattr(engine, 'last_usage', None) or {}
    if usage.get('prompt_tokens') is not None:
        cost = usage.get('cost')
        report.append(_('Last reply: {} in + {} out tokens{}').format(
            usage.get('prompt_tokens'), usage.get('completion_tokens'),
            ', $' + money(cost) if cost is not None else ''))
    report.append(_('Time: {}s').format(elapsed))
    if error:
        report.append(_('Failed: {}').format(error))
    expected = len(PROBE_PARAGRAPHS)
    report.append(_('Paragraphs back: {} of {}').format(len(result), expected))
    if len(result) == expected:
        report.append(_('Numbers and content: aligned, every check passed.'))
    else:
        report.append(_(
            'Numbers and content: NOT reliable -- {} paragraph(s) never '
            'came back right, even after the retries. Do not send a book '
            'to this model on this provider.').format(expected - len(result)))
    calls = sum(
        entry.get('requests', 0) for entry in translator.usage.values())
    if calls > 1:
        report.append(_('Requests needed: {} (retries were necessary).')
                      .format(calls))
    report.append('')
    report.append(_('Translations:'))
    for i, text in enumerate(PROBE_PARAGRAPHS, start=1):
        report.append('  [%d] %s' % (i, text))
        report.append('      -> %s' % (result.get(i) or _('(missing)')))
    report.append('')
    report.append(_('Log:'))
    report.extend('  ' + line for line in lines)
    text = '\n'.join(report)
    if details:
        return text, len(result) == expected and error is None
    return text
