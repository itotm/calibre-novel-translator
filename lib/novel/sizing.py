"""How long a reply may be, and how large a chunk that allows."""
from contextlib import contextmanager

from calibre.utils.localization import _  # type: ignore


load_translations()  # type: ignore


class ReplySizing:
    """Sizes the requests against what the model can write back.
    """

    # A chunk is answered with the same text in another language, plus
    # the JSON scaffolding around it: the reply is about as long as what
    # was sent, longer when the target language is wordier than the
    # source. Two thirds of the model's output limit leaves room for
    # both without wasting most of the window.
    # How long a reply is for a chunk of a given size: the translation
    # runs to 1.2-1.5 times the source in most language pairs, and the
    # JSON or the markers around it add a fifth. And what a reply needs
    # over that: the object's own scaffolding, a few entries repeated.
    # One pair of numbers sizes both the chunk (how much source fits
    # under the reply room) and the room asked for a chunk (how much
    # the reply of that source needs), so the two cannot disagree; they
    # used to, and a chunk sized for 11000 source tokens was given room
    # for 16384 of reply, a third short.
    REPLY_RATIO = 2.2

    REPLY_MARGIN = 1500

    # No model writes more than this in one reply; a listing that says
    # so is quoting the context window (OpenRouter has reported 943718
    # for a model with a million-token context), and is not believed.
    MODEL_OUTPUT_LIMIT_CEILING = 262144

    @property
    def model_output_limit(self):
        """The longest reply the configured model will write, in tokens,
        as its provider reported it when the model was chosen in the
        setting dialog. 0 when nobody ever said, or when the figure is
        not a reply limit at all."""
        try:
            limit = max(0, int(getattr(
                self.translator, 'model_max_output_tokens', 0) or 0))
        except (TypeError, ValueError):
            return 0
        return limit if limit <= self.MODEL_OUTPUT_LIMIT_CEILING else 0

    def _effective_chunk_tokens(self, reserved=0):
        """The tokens of source text one chunk may carry.

        Two ceilings, and the lower one wins. The configured budget minus
        ``reserved`` is what the context window leaves once the system
        prompt, the running summary, the glossary and the overlap are in;
        the reply limit of the model, when the provider published one,
        is how much of a translation it can write back. The two are
        unrelated -- the reserve is input, the limit is output -- which
        is why the reserve is subtracted from the budget and never from
        the limit: taken off both, a 4096-token limit left 200 tokens per
        chunk and a chapter went out one paragraph at a time.

        Never raises the configured budget, only lowers it, and says so
        once when the model limit is what lowers it.
        """
        wanted = max(200, self.chunk_tokens - int(reserved or 0))
        room = self.reply_room_limit
        if not (self.output_aware_chunking and room):
            return wanted
        allowed = self.source_for_reply(room)
        if allowed >= wanted:
            return wanted
        if not self._chunk_budget_logged:
            self._chunk_budget_logged = True
            self.log(_(
                'Chunk budget lowered from {} to {} source tokens: a reply '
                'may run to {} tokens ({}), and a translation is about '
                '{} times its source with the JSON around it.').format(
                    wanted, allowed, room, self._reply_room_reason(),
                    self.REPLY_RATIO))
        return allowed

    @property
    def reply_room_limit(self):
        """The most a reply may run to, in tokens: the lower of what the
        model can write and the cap in the settings, 0 when neither is
        known."""
        limits = [n for n in (self.model_output_limit, self.reply_max_tokens)
                  if n]
        return min(limits) if limits else 0

    def _reply_room_reason(self):
        limit, cap = self.model_output_limit, self.reply_max_tokens
        if limit and (not cap or limit <= cap):
            return _('the model\'s limit')
        return _('the cap in the settings')

    def source_for_reply(self, room):
        """How much source fits in a chunk whose reply may run to
        ``room`` tokens."""
        return max(300, int((room - self.REPLY_MARGIN) / self.REPLY_RATIO))

    def reply_for_source(self, source_tokens):
        """How much room the reply of ``source_tokens`` needs."""
        return int(self.REPLY_RATIO * source_tokens) + self.REPLY_MARGIN

    def _log_sizing(self):
        """Say once, at the start, how the requests are sized and why."""
        reserved = (self.context_tokens + self.summary_tokens
                    + self.overlap_paragraphs * 80)
        room = self.reply_room_limit
        source = self._effective_chunk_tokens(reserved)
        parts = [_('Sizing: {} tokens of budget less {} reserved for the '
                   'running context').format(self.chunk_tokens, reserved)]
        if room and self.output_aware_chunking:
            parts.append(_(
                'a reply of at most {} tokens ({}) holds about {} of '
                'source').format(room, self._reply_room_reason(),
                                 self.source_for_reply(room)))
        parts.append(_('so a chunk carries up to {} source tokens').format(
            source))
        if self.max_paragraphs_per_chunk:
            parts.append(_('and {} paragraphs').format(
                self.max_paragraphs_per_chunk))
        self.log('; '.join(parts) + '.')

    @contextmanager
    def _reply_room(self, chunk_paragraphs):
        """Set the engine's reply limit for one chunk, when the engine
        leaves it to the provider, and put it back afterwards."""
        translator = self.translator
        cap = self.reply_max_tokens
        current = 0
        if cap and hasattr(translator, 'max_tokens'):
            try:
                current = int(getattr(translator, 'max_tokens', 0) or 0)
            except (TypeError, ValueError):
                current = 0
        if not cap or current > 0 or not hasattr(translator, 'max_tokens'):
            yield
            return
        source = sum(self._estimate_tokens(p.original or '')
                     for p in chunk_paragraphs
                     if not getattr(p, 'ignored', False))
        wanted = min(cap, self.reply_for_source(source))
        if self.model_output_limit:
            wanted = min(wanted, self.model_output_limit)
        if not self._reply_room_logged:
            self._reply_room_logged = True
            self.log(_(
                'Reply room: each chunk asks the model for {} times its '
                'source plus {} tokens, capped at {} tokens '
                '(novel_reply_max_tokens).').format(
                    self.REPLY_RATIO, self.REPLY_MARGIN, cap))
        translator.max_tokens = wanted
        try:
            yield
        finally:
            translator.max_tokens = 0
