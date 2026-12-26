"""Sending a request and judging the reply."""
import time
from contextlib import contextmanager
from types import GeneratorType

from calibre.utils.localization import _  # type: ignore

from ..exception import TranslationCanceled, TranslationFailed

from .budget import TokenBudget
from .errors import (
    describe_error, is_rate_limited, is_routing_dead_end, retry_after)
from .replies import (
    drop_stray_quote, realign_shifted, suspicious_translations,
    VERIFICATION_REASONS)
from .text import ranges


load_translations()  # type: ignore


class ModelCalls:
    """Sends a request until it gets a reply worth keeping: retries, rate
    limits, plain text or JSON, and the checks on what came back.
    """

    def _engine_supports_structured(self):
        """Return True if the current translator declares native support
        for structured output (JSON mode or JSON schema)."""
        return getattr(
            self.translator, 'structured_output_mode', None) in (
                'json', 'schema')

    def _structured_active(self):
        """Combine the user setting and the engine capability to decide
        whether the current chunk should be translated via the structured
        path or the marker path.

        Emits a one-shot log line the first time it is called so the
        user sees which path is active without needing to inspect chunk
        payloads. The choice is stable per translation session (the
        engine and the config do not change mid-run).
        """
        setting = self.structured_output_setting
        supports = self._engine_supports_structured()

        if setting == 'off':
            active = False
        elif setting == 'force':
            active = True
        else:  # 'auto'
            active = supports

        # Verbose one-shot log: informs the user which output format the
        # LLM will be asked to produce.
        if not getattr(self, '_structured_choice_logged', False):
            self._structured_choice_logged = True
            engine_name = getattr(
                self.translator, 'name', self.translator.__class__.__name__)
            capability_desc = getattr(
                self.translator, 'structured_output_mode', None) or 'none'
            if active:
                self.log(_(
                    'Output format: structured JSON '
                    '(engine={eng}, capability={cap}, setting={s}). '
                    'Chunks can safely hold more paragraphs than with '
                    'text markers.').format(
                        eng=engine_name, cap=capability_desc, s=setting))
            else:
                if setting == 'off':
                    reason = _('disabled by user setting')
                elif not supports:
                    reason = _('engine does not advertise support')
                else:
                    reason = _('unknown')
                self.log(_(
                    'Output format: text markers [N] '
                    '(engine={eng}, capability={cap}, setting={s}, '
                    'reason={reason}).').format(
                        eng=engine_name, cap=capability_desc,
                        s=setting, reason=reason))
        return active

    def _stop_requested(self):
        """Whether the request under way must not go on: the user
        cancelled, or a chunk in flight alongside this one failed and
        the chapter is being abandoned (see
        :meth:`_translate_chunks_in_flight`). A request cut short from
        outside comes back as an error, and without this the chunk took
        it for a passing one and asked again -- twice, with the pauses
        in between, for a reply the pipeline was no longer waiting for.
        """
        return bool(self.cancel_request() or self._root._aborting)

    def _run_translation_call(self, user_text):
        """Invoke ``translator.translate`` handling both plain-string and
        generator (streaming) return values.
        """
        result = self.translator.translate(user_text)
        # Streaming: collect the generator.
        if hasattr(result, '__iter__') and not isinstance(result, str):
            try:
                result = ''.join(chunk for chunk in result)
            except TypeError:
                # Not actually a generator (e.g. bytes), let the engine
                # deal with it.
                pass
        return result or ''

    def _estimate_tokens(self, text):
        """Approximate token count, using the chunker's own estimator so
        the sizes in the log are comparable to the caps in the settings.
        """
        if getattr(self, '_token_estimator', None) is None:
            self._token_estimator = TokenBudget()
        return self._token_estimator.estimate(text or '')

    def _translate_with_retry(self, system_prompt, user_text, attempts=None,
                              label=None):
        """Send ``system_prompt`` + ``user_text`` to the LLM with retries.

        Retries here are for total failures of the request (network,
        parsing, ...). Alignment-level retries are handled separately by
        ``_translate_chunk``.

        Every attempt is bracketed by a log line naming ``label`` and the
        size of what is being sent and received, and the answer's line
        carries how long it took. Without them a slow request and a hung
        one look identical from the outside, which is a real risk here: a
        reasoning model whose chain of thought is excluded from the
        stream sends no bytes at all while it thinks, and a single chunk
        has been observed taking a quarter of an hour with nothing at all
        printed in between.
        """
        attempts = attempts or getattr(
            self.translator, 'request_attempt', 3) or 3
        label = label or _('request')
        last_error = None
        attempt = 0
        # Seconds spent waiting out rate limits so far, and how many
        # times in a row; both bound the patience.
        waited = 0.0
        limited = 0
        relaxed = False
        while attempt < attempts:
            if self._stop_requested():
                raise TranslationCanceled(_('Translation canceled.'))
            started = time.time()
            self.log(_(
                '  -> {}: sent {} chars (~{} tokens), waiting for the '
                'model...').format(
                    label, len(user_text),
                    self._estimate_tokens(user_text)))
            try:
                self._apply_prompt(system_prompt)
                result = self._run_translation_call(user_text)
                if self._stop_requested():
                    # The request was cut short from outside (see
                    # ``Base.abort``): whatever came back is not a reply.
                    raise TranslationCanceled(_('Translation canceled.'))
                self._account(user_text, result, time.time() - started)
                self.log(_(
                    '  <- {}: {} chars (~{} tokens) in {}s{}.').format(
                        label, len(result), self._estimate_tokens(result),
                        round(time.time() - started, 1),
                        self._reply_notes()))
                return result
            except TranslationCanceled:
                raise
            except Exception as e:
                if self._stop_requested():
                    raise TranslationCanceled(_('Translation canceled.'))
                last_error = e
                elapsed = round(time.time() - started, 1)
                # A provider list narrowed to one that does not take
                # every parameter leaves OpenRouter nothing to route to.
                # Asking without insisting on the parameters is the way
                # through; done once, and said.
                relax = getattr(self.translator, 'relax_parameters', None)
                if is_routing_dead_end(e) and not relaxed and relax \
                        and relax():
                    relaxed = True
                    self.log(_(
                        '{label}: no provider takes every parameter of '
                        'the request ({error}). Asking again without '
                        'requiring them.').format(
                            label=label, error=describe_error(e)), True)
                    continue
                # A rate limit says "not now", not "never": wait what
                # the provider asks, a little longer each time, and do
                # not spend an attempt on it -- within reason.
                delay = retry_after(e) or 0
                delay = max(delay, min(60, 2.0 * 2 ** limited))
                if is_rate_limited(e) and waited + delay \
                        <= self.rate_limit_max_wait:
                    limited += 1
                    waited += delay
                    self.log(_(
                        '{label}: rate limited ({error}); trying again '
                        'in {delay}s.').format(
                            label=label, error=describe_error(e),
                            delay=int(delay)), True)
                    self._wait(delay)
                    continue
                attempt += 1
                self.log(
                    _('Request failed after {}s '
                      '(attempt {}/{}): {}').format(
                          elapsed, attempt, attempts,
                          describe_error(e)), True)
                if attempt < attempts:
                    self._wait(min(30, 5 * attempt))
            finally:
                self._restore_prompt()
        message = _('Giving up after {} attempts. Last error: {}').format(
            attempts, describe_error(last_error))
        if getattr(self.translator, 'service_tier', None) == 'flex':
            # Flex never falls back to the standard tier: a model or a
            # provider without flex capacity fails every request.
            message += ' ' + _(
                'The requests ask for the flex service tier, which fails '
                'instead of falling back when there is no flex capacity: '
                'try again later, or translate the book with the default '
                'tier.')
        raise TranslationFailed(message)

    def _log_reply_coverage(self, response, label, expected, parsed):
        """Say how much of what was asked a reply covered when it did
        not cover it all, with its first characters: the log otherwise
        shows a small reply and nothing of what the model wrote
        instead."""
        if len(parsed) >= len(expected):
            return
        if len(expected) >= 4 and len(parsed) * 2 < len(expected):
            self._note_provider_failure(_(
                'a reply covering {} of {} paragraphs').format(
                    len(parsed), len(expected)))
        line = _(
            '{label}: the reply covered {found} of {asked} paragraphs '
            '(numbers kept: {numbers}).').format(
                label=label, found=len(parsed), asked=len(expected),
                numbers=ranges(parsed) or _('none'))
        generation = self._reply_fact('last_generation_id')
        if generation:
            # What to look the reply up by in the gateway's own records.
            line += ' ' + _('Generation id: {}.').format(generation)
        excerpt = self.log_reply_excerpt
        if excerpt and response:
            head = ' '.join(str(response).split())
            if len(head) > excerpt:
                head = head[:excerpt] + '…'
            line += ' ' + _('It begins: {}').format(head)
        self.log(line)

    def _check_reply(self, chunk_paragraphs, parsed, accepted, doubted,
                     label, expected=None):
        """Screen a reply (see :meth:`_screen_reply`) and add it to the
        share of the text that gave trouble, ``expected`` being the
        numbers the request asked for."""
        sources = {
            i: (p.original or '')
            for i, p in enumerate(chunk_paragraphs, start=1)}
        moved = self._screen_reply(sources, parsed, accepted, doubted, label)
        if expected is not None:
            self._audit_reply(sources, expected, parsed, moved)
        self._note_confidence(chunk_paragraphs, parsed)
        for number, text in parsed.items():
            parsed[number] = drop_stray_quote(sources.get(number, ''), text)

    def _screen_reply(self, sources, parsed, accepted, doubted, label):
        """Drop from ``parsed`` the translations that cannot be of the
        paragraph they came back under, so that they are asked for again
        with the missing ones. Returns the numbers that received a
        translation moved from another number.

        ``accepted`` holds what earlier replies of the chunk already
        gave; ``doubted`` the numbers set aside for a soft reason so
        far. A reply that is wrong in many places is a shifted one, and
        nothing in it is trusted. A doubt about one paragraph of an
        otherwise sound reply, asked for on its own and answered the
        same way, is the paragraph -- an unusual one -- and not the
        reply, and it is kept the second time.
        """
        moved = set()
        if not self.verify_alignment or not parsed:
            return moved
        flagged = suspicious_translations(sources, parsed, accepted)
        if not flagged:
            return moved
        if self.realign_shifted_replies and len(parsed) >= 4:
            realigned, moves = realign_shifted(sources, parsed)
            if moves:
                moved = {to for _number, to in moves}
                first = min(number for number, _to in moves)
                furthest = max(to - number for number, to in moves)
                left_out = len(parsed) - len(realigned)
                self.log(_(
                    '{label}: the reply numbers slipped from paragraph '
                    '{first} on; {count} translation(s) moved back under '
                    'their paragraph, by up to {furthest} place(s), and '
                    '{left} left out. The model or the provider is not '
                    'reliable at this size.').format(
                        label=label, first=first, count=len(moves),
                        furthest=furthest, left=left_out), True)
                with self._lock:
                    self._root.realigned += len(moves)
                self._note_provider_failure(_('slipped numbers'))
                parsed.clear()
                parsed.update(realigned)
                flagged = suspicious_translations(sources, parsed, accepted)
                if not flagged:
                    return moved
        systemic = len(parsed) >= 4 and len(flagged) * 3 > len(parsed)
        if systemic:
            self._note_provider_failure(_(
                'a reply wrong in {} of {} paragraphs').format(
                    len(flagged), len(parsed)))
        rejected = {}
        for number, (reason, hard) in flagged.items():
            if not hard and number in doubted and not systemic:
                continue
            rejected[number] = reason
            if not hard:
                doubted.add(number)
        # What was set aside, kept for the log: once asked for again,
        # the retry's answer is all the cache will ever show.
        set_aside = {number: parsed[number] for number in rejected}
        for number in rejected:
            del parsed[number]
        if not rejected:
            return moved
        by_reason = {}
        for number, reason in rejected.items():
            by_reason.setdefault(reason, []).append(number)
        self.log(_(
            '{label}: {count} translation(s) set aside, they cannot be of '
            'their paragraph: {details}. They are asked for again.').format(
                label=label, count=len(rejected),
                details='; '.join(
                    '%s (%s)' % (VERIFICATION_REASONS[reason],
                                 ranges(numbers))
                    for reason, numbers in by_reason.items())), True)
        for number in sorted(rejected)[:3]:
            self.log('    [%d] %s\n        -> %s' % (
                number, self._head(sources.get(number, ''), 100),
                self._head(set_aside[number], 100)))
        return moved

    def _wait(self, seconds):
        """Sleep in short steps so a cancel does not wait the whole
        pause out."""
        step = 0.5
        for _step in range(int(seconds / step)):
            if self._stop_requested():
                raise TranslationCanceled(_('Translation canceled.'))
            time.sleep(step)

    @contextmanager
    def _body_builder(self, build):
        """Point the engine's ``get_body`` at ``build`` for the duration
        of one request, and put the original back afterwards.

        ``build`` receives the request text and returns the body. It runs
        with the *plain* builder back in place, because every alternative
        body is built by taking the normal one apart and adding to it --
        ``get_body_for_structured`` on Gemini, say -- and leaving the
        swap in place while it runs makes it call itself until the stack
        ends.

        Swapping rather than threading a flag through
        :meth:`_translate_with_retry` keeps the retry, backoff and cancel
        logic in one place, and leaves the engines with one method to
        write per alternative body.
        """
        translator = self.translator
        original = translator.get_body

        def swapped(text):
            translator.get_body = original
            try:
                return build(text)
            finally:
                translator.get_body = swapped

        translator.get_body = swapped
        try:
            yield
        finally:
            translator.get_body = original

    def _translate_with_retry_structured(self, system_prompt, user_text,
                                         schema=None, attempts=None,
                                         label=None):
        """Same retry loop as :meth:`_translate_with_retry` but the
        request body is built via ``engine.get_body_for_structured`` so
        the server enforces the JSON response.

        The structured body includes ``stream: true`` so that long
        responses (80+ translated paragraphs) are delivered token by
        token without triggering the client-side request timeout.
        Because the engine's ``_parse_stream`` returns a generator, we
        must reassemble all chunks into a single string here before the
        caller tries to parse the JSON.

        Additionally, the engine's ``request_timeout`` is temporarily
        raised to at least 300 seconds as a safety net: with streaming
        the timeout only governs the connection and the first byte, so
        300 s is never reached in practice, but it protects against edge
        cases where the server is slow to start streaming.

        TCP keepalive is also enabled for the duration of the structured
        call (``request_keepalive = True``). This prevents intermediate
        NAT devices / stateful firewalls (typical home routers, corporate
        proxies) from dropping the connection during the time the LLM
        spends generating the first token. Without keepalive we observed
        Ollama's ``srv stop: cancel task`` at exactly the router NAT
        session timeout (~30s).

        The request body is swapped in through :meth:`_body_builder`.
        """

        translator = self.translator
        original_timeout = getattr(translator, 'request_timeout', None)
        original_keepalive = getattr(translator, 'request_keepalive', False)
        original_stream = getattr(translator, 'stream', False)
        # Raise timeout defensively; with streaming this only covers the
        # time until the first token arrives, not the total generation.
        min_structured_timeout = 300.0
        if original_timeout is not None \
                and original_timeout < min_structured_timeout:
            translator.request_timeout = min_structured_timeout
        # Enable TCP keepalive on the underlying socket. The structured
        # path may spend tens of seconds waiting for the first streamed
        # token from the LLM; without keepalive, intermediate NAT devices
        # (routers, corporate firewalls) silently drop the connection
        # after ~30s of idle, causing the Ollama-side "cancel task" we
        # observed in the logs.
        translator.request_keepalive = True
        # The structured body always asks for `stream: true`, so the engine
        # must read the response as a stream too. Without this an engine
        # configured with streaming disabled would try to json.loads() a
        # raw SSE payload.
        translator.stream = True

        def structured_get_body(text):
            return translator.get_body_for_structured(text, schema)

        try:
            with self._body_builder(structured_get_body):
                result = self._translate_with_retry(
                    system_prompt, user_text, attempts=attempts, label=label)
        finally:
            if original_timeout is not None:
                translator.request_timeout = original_timeout
            translator.request_keepalive = original_keepalive
            translator.stream = original_stream

        # If the engine returned a streaming generator (because stream:true
        # is set in the body), collect all chunks now so the JSON parser
        # receives the complete response string.
        if isinstance(result, GeneratorType):
            result = ''.join(chunk for chunk in result)

        return result or ''
