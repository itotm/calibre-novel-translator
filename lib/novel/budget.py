"""Cutting a chapter into chunks that fit a budget of tokens, without ever
splitting a paragraph.
"""
import re

from ..utils import log


_CJK_RE = re.compile(
    r'[\u3000-\u303f\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf'
    r'\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]')


class TokenBudget:
    """Cheap token estimation and dual-cap chunking, char-based.

    We deliberately avoid heavy dependencies (tiktoken and friends): they are
    accurate for GPT/Claude but wrong for Gemma/Mistral/others and would add
    a >1MB payload for marginal gain. We use a simple heuristic:

      * Latin/Cyrillic/etc: ~4 chars per token.
      * CJK: ~2 chars per token (each ideograph is often one token).

    Chunking is driven by **two independent caps**, both enforced
    simultaneously: whichever is reached first closes the current chunk.

      * ``budget``: maximum estimated tokens per chunk. Prevents overflowing
        the model's context window.
      * ``max_paragraphs``: maximum non-ignored paragraphs per chunk.
        This is the cap that stands in for the model's *output* limit,
        which nothing else here measures: the translation of a chunk is
        about as long as the chunk itself, while a model that reads
        200k tokens will only write 8k to 32k of them. A chunk sized
        purely by ``budget`` therefore asks for a reply the model
        cannot finish, and the answer arrives truncated. It also keeps
        the LLM from being overwhelmed by too many alignment markers
        when paragraphs are short (dialogue, TOC lists, one-line
        stanzas); medium-sized local models start losing markers
        reliably above ~60-80 per chunk. Set to 0 to disable this cap
        and fall back to token-only chunking.

    Paragraphs that alone exceed the per-chunk budget are still emitted as
    a single-paragraph chunk (with a warning) rather than being split
    mid-sentence.
    """

    # Reasons why a chunk was closed. Exposed via ``chunk_with_stats``.
    REASON_TOKENS = 'tokens'
    REASON_PARAGRAPHS = 'paragraphs'
    REASON_OVERSIZED = 'oversized'
    REASON_END = 'end'

    def __init__(self, budget=16000, max_paragraphs=100,
                 ratio_latin=4.0, ratio_cjk=2.0, cjk_threshold=0.30):
        if budget < 100:
            budget = 100
        self.budget = int(budget)
        # 0 (or negative) disables the paragraph cap.
        self.max_paragraphs = max(0, int(max_paragraphs or 0))
        self.ratio_latin = float(ratio_latin)
        self.ratio_cjk = float(ratio_cjk)
        self.cjk_threshold = float(cjk_threshold)

    def estimate(self, text):
        if not text:
            return 0
        total = len(text)
        cjk = len(_CJK_RE.findall(text))
        # If more than threshold of the text is CJK, use CJK ratio for the
        # whole string (which slightly overestimates -- desirable, we want
        # a safety margin).
        if total > 0 and (cjk / total) >= self.cjk_threshold:
            return max(1, int(total / self.ratio_cjk))
        # Mixed: apply CJK ratio to CJK chars and Latin ratio to the rest.
        latin = total - cjk
        return max(1, int(cjk / self.ratio_cjk + latin / self.ratio_latin))

    def chunk(self, paragraphs, reserved=0):
        """Split ``paragraphs`` into contiguous chunks respecting both the
        token budget and the paragraph cap.

        :reserved: number of tokens to leave available for the system prompt,
            the running summary, the glossary and the model reply. The
            effective per-chunk budget is ``self.budget - reserved`` with a
            minimum of 200 tokens.

        Returns a list of paragraph-lists. Use ``chunk_with_stats`` to also
        obtain the per-chunk token estimate and the reason why each chunk
        was closed (useful for tuning / logging).
        """
        return [c for c, _tok, _reason
                in self.chunk_with_stats(paragraphs, reserved)]

    def chunk_with_stats(self, paragraphs, reserved=0):
        """Same as :meth:`chunk` but returns list of tuples
        ``(chunk, tokens_estimate, reason)`` where ``reason`` is one of
        ``TokenBudget.REASON_*``. The reason indicates which limit closed
        the chunk (or ``REASON_END`` for the tail chunk).
        """
        available = max(200, self.budget - int(reserved))
        chunks = []
        current = []
        current_tokens = 0
        current_translatable = 0  # non-ignored paragraph count

        for p in paragraphs:
            if getattr(p, 'ignored', False):
                # Ignored paragraphs still travel through the pipeline (they
                # must be re-injected into the DOM) but they consume no
                # tokens for translation and do not count toward the
                # paragraph cap.
                current.append(p)
                continue

            text = p.original or ''
            tokens = self.estimate(text)

            # Oversized single paragraph: emit alone (do not split mid-
            # sentence). If ``current`` is non-empty flush it first so
            # ordering is preserved.
            if tokens >= available:
                if current:
                    # Determine closing reason for the flushed chunk.
                    reason = self.REASON_TOKENS
                    if (self.max_paragraphs
                            and current_translatable >= self.max_paragraphs):
                        reason = self.REASON_PARAGRAPHS
                    chunks.append((current, current_tokens, reason))
                    current = []
                    current_tokens = 0
                    current_translatable = 0
                log.warn(
                    'Paragraph estimated at %d tokens exceeds the '
                    'per-chunk budget %d; sending as-is.'
                    % (tokens, available))
                chunks.append(([p], tokens, self.REASON_OVERSIZED))
                continue

            would_exceed_tokens = current_tokens + tokens > available
            would_exceed_paragraphs = (
                self.max_paragraphs
                and current_translatable >= self.max_paragraphs)

            if (would_exceed_tokens or would_exceed_paragraphs) and current:
                # Which cap fired first? If both, tokens takes precedence
                # (the harder limit for the model).
                if would_exceed_tokens:
                    reason = self.REASON_TOKENS
                else:
                    reason = self.REASON_PARAGRAPHS
                chunks.append((current, current_tokens, reason))
                current = [p]
                current_tokens = tokens
                current_translatable = 1
                continue

            current.append(p)
            current_tokens += tokens
            current_translatable += 1

        if current:
            chunks.append((current, current_tokens, self.REASON_END))
        return chunks

    REASON_BALANCED = 'balanced'

    def balance(self, chunks_with_stats, reserved=0):
        """Redistribute the paragraphs of ``chunks_with_stats`` (as
        :meth:`chunk_with_stats` returns them) over the same number of
        chunks so that each carries about the same tokens.

        Filling every chunk to the cap and leaving the remainder to the
        last one is right when chunks go one after the other: it is the
        fewest requests. When they are in flight together a chapter
        takes as long as its longest chunk, and 3637 + 1945 + 674 tokens
        is a chapter that waits for the first while the third is done
        in a quarter of the time; 2085 + 2085 + 2086 is one that is
        done in two thirds of it. The caps still hold, and a chunk is
        closed at the paragraph that brings its total closest to its
        share.
        """
        if len(chunks_with_stats) < 2:
            return chunks_with_stats
        available = max(200, self.budget - int(reserved))
        paragraphs = [p for chunk, _t, _r in chunks_with_stats for p in chunk]
        weights = [
            0 if getattr(p, 'ignored', False)
            else self.estimate(p.original or '') for p in paragraphs]
        total = sum(weights)
        wanted = len(chunks_with_stats)
        if not total:
            return chunks_with_stats
        share = total / float(wanted)
        chunks = []
        current, current_tokens, current_translatable = [], 0, 0
        for p, tokens in zip(paragraphs, weights):
            if getattr(p, 'ignored', False):
                current.append(p)
                continue
            target = share * (len(chunks) + 1)
            done = sum(t for _c, t, _r in chunks)
            over_cap = (
                current_tokens + tokens > available
                or (self.max_paragraphs
                    and current_translatable >= self.max_paragraphs))
            # Close when adding this paragraph would leave the running
            # total further from the chunk's share than stopping here,
            # as long as there are chunks left to fill.
            past_share = current and len(chunks) < wanted - 1 and abs(
                done + current_tokens + tokens - target) > abs(
                    done + current_tokens - target)
            if current and (over_cap or past_share):
                chunks.append((current, current_tokens, self.REASON_BALANCED))
                current, current_tokens, current_translatable = [], 0, 0
            current.append(p)
            current_tokens += tokens
            current_translatable += 1
        if current:
            chunks.append((current, current_tokens, self.REASON_END))
        return chunks
