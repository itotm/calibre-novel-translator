"""What a run costs and how its replies turned out."""
import json
import time
from html import escape

from calibre.utils.localization import _  # type: ignore

from .context import INFO_NOVEL_REPORT, INFO_NOVEL_USAGE
from .errors import describe_error
from .text import money


load_translations()  # type: ignore


class RunReport:
    """Counts requests, tokens, cost and replies that went wrong, per kind
    of request and per provider, and writes the report.
    """

    def _reply_fact(self, name, kind=str):
        """What the engine recorded about its last reply under ``name``
        (``last_provider``, ``last_usage``, ...), or None when it
        recorded nothing of that ``kind``: engines that do not report
        have no such attribute, and nothing else passes for one."""
        value = getattr(self.translator, name, None)
        return value if isinstance(value, kind) and value else None

    def _reply_notes(self):
        """What the engine learnt about the last reply besides its text:
        the provider that served it, when a gateway names one, what it
        cost when the provider says, and why the model stopped when it
        was not because it had finished. A reply cut at the output limit
        and a model that left early look the same from the outside -- a
        short answer -- and only this tells them apart."""
        notes = ''
        served = self._reply_fact('last_provider')
        if served:
            notes += _(' via {}').format(served)
        tier = self._served_tier()
        if tier:
            notes += _(', {} tier').format(tier)
        usage = self._reply_fact('last_usage', dict) or {}
        if usage.get('prompt_tokens') is not None:
            notes += _(', {} in + {} out tokens').format(
                usage.get('prompt_tokens'), usage.get('completion_tokens'))
            if usage.get('cost') is not None:
                notes += ', $%s' % money(usage.get('cost'))
        reason = self._reply_fact('last_finish_reason')
        if reason and reason.lower() not in ('stop', 'end_turn'):
            notes += _(' -- stopped early: {}').format(reason)
        generation = self._reply_fact('last_generation_id')
        if generation:
            # What the gateway's own records list the reply under.
            notes += ' [%s]' % generation
        return notes

    # The tiers that are a choice. The others are names providers give
    # the standard one: 'default', 'standard' (Anthropic), 'on_demand'
    # (Groq), 'auto'.
    CHOSEN_TIERS = ('flex', 'priority')

    def _served_tier(self):
        """The service tier that served the last reply, when it is worth
        a word: flex or priority, or any tier at all when one of those
        was asked for and another served. None otherwise, and on engines
        that do not report it."""
        served = self._reply_fact('last_service_tier')
        if not served:
            return None
        asked = getattr(self.translator, 'service_tier', None)
        if served in self.CHOSEN_TIERS or (
                asked in self.CHOSEN_TIERS and served != asked):
            return served
        return None

    USAGE_KINDS = ('translation', 'retry', 'context', 'author', 'other')

    def _account(self, sent, received, seconds=0.0):
        """Add the reply just received to the running totals, under the
        kind of request it answered and the provider that served it,
        with the time it took. Tokens the provider does not report are
        estimated and counted as such."""
        kind = self._request_kind if self._request_kind in self.USAGE_KINDS \
            else 'other'
        with self._lock:
            self._account_locked(kind, sent, received, seconds)

    def _account_locked(self, kind, sent, received, seconds):
        entry = self.usage.setdefault(kind, {
            'requests': 0, 'prompt_tokens': 0, 'completion_tokens': 0,
            'cost': 0.0, 'estimated': 0, 'seconds': 0.0})
        entry['seconds'] = entry.get('seconds', 0.0) + float(seconds or 0.0)
        usage = self._reply_fact('last_usage', dict) or {}
        try:
            prompt = int(usage.get('prompt_tokens'))
            completion = int(usage.get('completion_tokens') or 0)
        except (TypeError, ValueError):
            prompt = self._estimate_tokens(sent)
            completion = self._estimate_tokens(received)
            entry['estimated'] += 1
        entry['requests'] += 1
        entry['prompt_tokens'] += prompt
        entry['completion_tokens'] += completion
        try:
            entry['cost'] += float(usage.get('cost') or 0.0)
        except (TypeError, ValueError):
            pass
        provider = self._reply_fact('last_provider')
        if provider:
            self._provider(provider)['requests'] += 1
        tier = self._reply_fact('last_service_tier')
        if tier:
            self.tier_stats[tier] = self.tier_stats.get(tier, 0) + 1

    def _provider(self, name):
        stats = self.provider_stats.setdefault(
            name or _('(provider not named)'),
            {'requests': 0, 'failures': 0, 'excluded': False})
        stats.setdefault('chars', 0)
        stats.setdefault('bad_chars', 0)
        return stats

    def _audit_reply(self, sources, expected, parsed, moved):
        """Add a reply to the share of the text that gave trouble: the
        source characters asked for, and among them the ones whose
        translation is missing, was set aside, or had to be moved."""
        if not expected:
            return
        asked = sum(len(sources.get(n, '') or '') for n in expected)
        bad = sum(
            len(sources.get(n, '') or '') for n in expected
            if n not in parsed or n in moved)
        with self._lock:
            self.text_stats['chars'] = \
                self.text_stats.get('chars', 0) + asked
            self.text_stats['bad_chars'] = \
                self.text_stats.get('bad_chars', 0) + bad
            provider = self._reply_fact('last_provider')
            if provider:
                stats = self._provider(provider)
                stats['chars'] += asked
                stats['bad_chars'] += bad

    def _note_provider_failure(self, what):
        """One more unreliable reply from the provider that served the
        last one. Past the configured number, an engine that routes
        between providers is told to leave it out for the rest of the
        run."""
        provider = self._reply_fact('last_provider') or ''
        with self._lock:
            stats = self._provider(provider)
            stats['failures'] += 1
            threshold = self.provider_failures_before_exclusion
            if not provider or not threshold or stats['excluded'] \
                    or stats.get('kept') or stats['failures'] < threshold:
                return
            # Every engine in play: this one, the root one the next
            # chunks are cloned from, and the copies in flight.
            engines = []
            for engine in [self.translator, self._root.translator] + list(
                    getattr(self._root.translator, 'clones', None) or []):
                if not any(engine is known for known in engines):
                    engines.append(engine)
            excluded = False
            for engine in engines:
                exclude = getattr(engine, 'exclude_provider', None)
                if not callable(exclude):
                    continue
                try:
                    excluded = bool(exclude(provider)) or excluded
                except Exception as e:
                    # Said once: the engine refused (the provider is
                    # the only one the settings allow) or could not
                    # (the listing was unreachable), and asking again
                    # at every failure would cost the same call each
                    # time.
                    stats['kept'] = True
                    self.log(_(
                        '{provider} gave {count} unreliable replies (the '
                        'last: {what}), but it is not excluded: '
                        '{reason}.').format(
                            provider=provider, count=stats['failures'],
                            what=what, reason=describe_error(e)), True)
                    return
        if excluded:
            stats['excluded'] = True
            self.log(_(
                '{provider} gave {count} unreliable replies (the last: '
                '{what}): excluded for the rest of this run '
                '(novel_provider_failures_before_exclusion).').format(
                    provider=provider, count=stats['failures'],
                    what=what), True)

    def _load_usage(self):
        """The totals of the earlier runs on this book, if any."""
        try:
            stored = json.loads(self.cache.get_info(INFO_NOVEL_USAGE) or '')
        except (TypeError, ValueError):
            stored = None
        if not isinstance(stored, dict):
            return
        usage = stored.get('usage')
        if isinstance(usage, dict):
            self.usage = {
                kind: dict(entry) for kind, entry in usage.items()
                if isinstance(entry, dict)}
        providers = stored.get('providers')
        if isinstance(providers, dict):
            self.provider_stats = {
                name: dict(entry) for name, entry in providers.items()
                if isinstance(entry, dict)}
            # An exclusion lasts one run: the next one starts afresh.
            for entry in self.provider_stats.values():
                entry['excluded'] = False
        try:
            self.realigned = int(stored.get('realigned') or 0)
        except (TypeError, ValueError):
            self.realigned = 0
        text = stored.get('text')
        if isinstance(text, dict):
            self.text_stats = {
                'chars': int(text.get('chars') or 0),
                'bad_chars': int(text.get('bad_chars') or 0)}
        try:
            self.run_seconds = float(stored.get('run_seconds') or 0.0)
        except (TypeError, ValueError):
            self.run_seconds = 0.0
        tiers = stored.get('tiers')
        if isinstance(tiers, dict):
            self.tier_stats = {
                str(name): int(count) for name, count in tiers.items()
                if isinstance(count, int)}

    def _publish_report(self):
        """Write the totals and the report to the cache, and hand the
        report to whoever asked for it."""
        try:
            self.cache.set_info(INFO_NOVEL_USAGE, json.dumps({
                'usage': self.usage, 'providers': self.provider_stats,
                'realigned': self.realigned, 'text': self.text_stats,
                'tiers': self.tier_stats,
                'run_seconds': self.run_seconds + self._run_elapsed()}))
            html = self.build_report_html()
            self.cache.set_info(INFO_NOVEL_REPORT, html)
        except Exception as e:
            self.log(_('Could not save the report: {}').format(
                describe_error(e)), True)
            return
        self.report(html)

    def _run_elapsed(self):
        """Seconds since this run started, 0 before it did."""
        started = getattr(self, '_run_started', None)
        return time.time() - started if started else 0.0

    # Below this share of the text a provider's trouble is noted, not
    # advised against: one bad reply in a long book happens to anyone.
    ADVICE_BAD_SHARE = 0.05

    @staticmethod
    def _share(part, whole):
        """``part`` over ``whole`` as a percentage string, "0%" when
        there is nothing to measure."""
        if not whole:
            return '0%'
        value = 100.0 * part / whole
        return ('%.1f%%' if value < 10 else '%.0f%%') % value

    @staticmethod
    def _duration(seconds):
        """Seconds as "1h 02m 03s", "4m 05s" or "12s"."""
        seconds = int(round(seconds or 0))
        hours, rest = divmod(seconds, 3600)
        minutes, secs = divmod(rest, 60)
        if hours:
            return '%dh %02dm %02ds' % (hours, minutes, secs)
        if minutes:
            return '%dm %02ds' % (minutes, secs)
        return '%ds' % secs

    def report_data(self):
        """What the report is drawn from: the rows of the usage table
        with their total, the providers and the advice, as plain values.
        The text and the HTML renderings both read this."""
        kinds = {
            'translation': _('translation'),
            'retry': _('retries'),
            'context': _('summaries and glossary'),
            'author': _('author brief'),
            'other': _('other'),
        }
        rows = []
        total = {'requests': 0, 'prompt_tokens': 0, 'completion_tokens': 0,
                 'cost': 0.0, 'estimated': 0, 'seconds': 0.0}
        for kind in self.USAGE_KINDS:
            entry = self.usage.get(kind)
            if not entry or not entry.get('requests'):
                continue
            rows.append((kinds[kind], entry))
            for key in total:
                total[key] += entry.get(key, 0) or 0
        chars = self.text_stats.get('chars', 0)
        providers = []
        advice = []
        for name, stats in sorted(
                self.provider_stats.items(),
                key=lambda item: -item[1].get('requests', 0)):
            failures = stats.get('failures', 0)
            requests = max(1, stats.get('requests', 0))
            bad = stats.get('bad_chars', 0)
            own = stats.get('chars', 0)
            providers.append({
                'name': name,
                'requests': stats.get('requests', 0),
                'failures': failures,
                'share': self._share(bad, own),
                'excluded': bool(stats.get('excluded')),
            })
            if failures and (
                    failures >= 3
                    or (own and bad >= own * self.ADVICE_BAD_SHARE)):
                advice.append(_(
                    '{name} gave {failures} unreliable replies out of '
                    '{requests} with this model, and {share} of the text '
                    'it was sent had to be set aside, moved or asked for '
                    'again. Exclude it in the engine settings '
                    '(OpenRouter: provider ignore) or pick another '
                    'model.').format(
                        name=name, failures=failures, requests=requests,
                        share=self._share(bad, own)))
        if self.realigned:
            advice.append(_(
                '{count} translation(s) came back under the wrong number '
                'and were moved back under their paragraph. The model '
                'loses count at this chunk size: a lower "paragraphs per '
                'chunk" would help, and the log says which provider '
                'served those replies.').format(count=self.realigned))
        return {
            'rows': rows,
            'total': total,
            'run_seconds': self.run_seconds + self._run_elapsed(),
            'chars': chars,
            'bad_chars': self.text_stats.get('bad_chars', 0),
            'providers': providers,
            'advice': advice,
            'tiers': self._tiers_line(),
        }

    def _tiers_line(self):
        """How many replies each service tier served, as one line, or ''
        when the engine never said or every reply came at the default
        tier without another being asked for."""
        stats = self.tier_stats
        asked = getattr(self.translator, 'service_tier', None)
        if not stats or (asked not in self.CHOSEN_TIERS and not any(
                name in self.CHOSEN_TIERS for name in stats)):
            return ''
        return _('Service tier that served the replies: {}.').format(
            ', '.join('%s %d' % (name, count) for name, count in sorted(
                stats.items(), key=lambda item: -item[1])))

    def build_report(self):
        """The report on the book so far as plain text, for the log:
        what the requests cost and took, per kind and in total; how much
        of the text gave trouble; how each provider behaved; what to do
        about it."""
        data = self.report_data()
        lines = [_('Requests and tokens, this book, every run so far')]
        rows = data['rows']
        if not rows:
            lines.append('  ' + _('(no request yet)'))
        else:
            named = rows + [(_('total'), data['total'])]
            width = max(len(name) for name, _entry in named)
            lines.append('  %-*s %10s %12s %12s %11s %10s' % (
                width, '', _('requests'), _('tokens in'), _('tokens out'),
                _('cost'), _('time')))
            for name, entry in named:
                lines.append('  %-*s %10d %12d %12d %11s %10s' % (
                    width, name, entry['requests'], entry['prompt_tokens'],
                    entry['completion_tokens'],
                    '$' + money(entry['cost']) if entry['cost'] else '-',
                    self._duration(entry.get('seconds', 0))))
            if data['total']['estimated']:
                lines.append('  ' + _(
                    'Tokens of {} request(s) are estimated: the provider '
                    'did not report them.').format(
                        data['total']['estimated']))
        lines.append('  ' + _('Total time of the runs: {}').format(
            self._duration(data['run_seconds'])))
        lines.append('  ' + _(
            'Text sent for translation: {chars} characters, of which '
            '{share} had to be set aside, moved or asked for '
            'again.').format(
                chars=data['chars'],
                share=self._share(data['bad_chars'], data['chars'])))
        if data['tiers']:
            lines.append('  ' + data['tiers'])
        lines.append('')
        lines.append(_('Providers'))
        if not data['providers']:
            lines.append('  ' + _('(none named by the engine)'))
        for provider in data['providers']:
            line = _(
                '{name}: {requests} replies, {failures} unreliable, '
                '{share} of its text set aside or moved').format(**provider)
            if provider['excluded']:
                line += ' ' + _('(excluded from the current run)')
            lines.append('  ' + line)
        lines.append('')
        lines.append(_('Advice'))
        if data['advice']:
            lines.extend('  - ' + line for line in data['advice'])
        else:
            lines.append('  ' + _('Nothing to report: every provider '
                                  'answered reliably so far.'))
        return '\n'.join(lines)

    def build_report_html(self):
        """The same report as :meth:`build_report`, as HTML for the
        Report tab: a real table with the numbers right-aligned, which
        a proportional font cannot be trusted to line up."""
        data = self.report_data()
        out = ['<h3>%s</h3>' % escape(
            _('Requests and tokens, this book, every run so far'))]
        rows = data['rows']
        if not rows:
            out.append('<p>%s</p>' % escape(_('(no request yet)')))
        else:
            out.append(
                '<table cellpadding="4" cellspacing="0" border="0">'
                '<tr><th align="left"></th>'
                + ''.join(
                    '<th align="right">%s</th>' % escape(title)
                    for title in (
                        _('requests'), _('tokens in'), _('tokens out'),
                        _('cost'), _('time')))
                + '</tr>')
            named = rows + [(_('total'), data['total'])]
            for i, (name, entry) in enumerate(named):
                bold = i == len(named) - 1
                cells = [
                    str(entry['requests']),
                    '{:,}'.format(entry['prompt_tokens']),
                    '{:,}'.format(entry['completion_tokens']),
                    '$' + money(entry['cost']) if entry['cost'] else '-',
                    self._duration(entry.get('seconds', 0))]
                out.append(
                    '<tr><td align="left">%s</td>' % (
                        '<b>%s</b>' % escape(name) if bold
                        else escape(name))
                    + ''.join(
                        '<td align="right">%s</td>' % (
                            '<b>%s</b>' % escape(cell) if bold
                            else escape(cell))
                        for cell in cells)
                    + '</tr>')
            out.append('</table>')
            if data['total']['estimated']:
                out.append('<p>%s</p>' % escape(_(
                    'Tokens of {} request(s) are estimated: the provider '
                    'did not report them.').format(
                        data['total']['estimated'])))
        out.append('<p>%s<br>%s</p>' % (
            escape(_('Total time of the runs: {}').format(
                self._duration(data['run_seconds']))),
            escape(_(
                'Text sent for translation: {chars} characters, of which '
                '{share} had to be set aside, moved or asked for '
                'again.').format(
                    chars='{:,}'.format(data['chars']),
                    share=self._share(data['bad_chars'], data['chars'])))))
        if data['tiers']:
            out.append('<p>%s</p>' % escape(data['tiers']))
        out.append('<h3>%s</h3>' % escape(_('Providers')))
        if not data['providers']:
            out.append('<p>%s</p>' % escape(_('(none named by the engine)')))
        else:
            out.append(
                '<table cellpadding="4" cellspacing="0" border="0">'
                '<tr><th align="left">%s</th><th align="right">%s</th>'
                '<th align="right">%s</th><th align="right">%s</th>'
                '<th align="left"></th></tr>' % tuple(
                    escape(title) for title in (
                        _('provider'), _('replies'), _('unreliable'),
                        _('text set aside or moved'))))
            for provider in data['providers']:
                out.append(
                    '<tr><td align="left">%s</td><td align="right">%d</td>'
                    '<td align="right">%d</td><td align="right">%s</td>'
                    '<td align="left">%s</td></tr>' % (
                        escape(provider['name']), provider['requests'],
                        provider['failures'], escape(provider['share']),
                        escape(_('excluded from the current run'))
                        if provider['excluded'] else ''))
            out.append('</table>')
        out.append('<h3>%s</h3>' % escape(_('Advice')))
        if data['advice']:
            out.append('<ul>%s</ul>' % ''.join(
                '<li>%s</li>' % escape(line) for line in data['advice']))
        else:
            out.append('<p>%s</p>' % escape(_(
                'Nothing to report: every provider answered reliably so '
                'far.')))
        return '\n'.join(out)
