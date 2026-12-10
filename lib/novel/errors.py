"""What a failed request says: a rate limit to wait out, a routing dead end
to work around, or something to tell the user.
"""
import json

from ..exception import HTTPRequestError


def _http_error(error):
    """The HTTPRequestError behind ``error``, or None."""
    for candidate in (error, getattr(error, 'cause', None)):
        if isinstance(candidate, HTTPRequestError):
            return candidate
    return None


def _error_payload(http):
    """The ``error`` object of an HTTP error body, or {}."""
    try:
        payload = json.loads(http.body)
    except (TypeError, ValueError):
        return {}
    error = payload.get('error') if isinstance(payload, dict) else None
    return error if isinstance(error, dict) else {}


def describe_error(error):
    """One line saying what went wrong, for the log and the window.

    The exception an engine raises carries a traceback and the whole
    response body; on a rate limit that was a hundred lines to say
    "try again later". The provider's own message is what a reader
    wants: the status and, for OpenRouter, the upstream reason too.
    """
    http = _http_error(error)
    if http is not None:
        payload = _error_payload(http)
        parts = ['HTTP %d' % http.status]
        message = payload.get('message') or http.reason
        if message:
            parts.append(str(message))
        metadata = payload.get('metadata')
        raw = metadata.get('raw') if isinstance(metadata, dict) else None
        if raw:
            parts.append(str(raw))
        return ': '.join(parts)
    text = str(error)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # The last line that is not part of a traceback is the message.
    for line in reversed(lines):
        if line.startswith(('File ', 'Traceback ', '~', '^')):
            continue
        return line[:300]
    return text[:300]


def retry_after(error):
    """How long the provider asked to wait before asking again, in
    seconds, or None."""
    http = _http_error(error)
    if http is None:
        return None
    if http.retry_after:
        return float(http.retry_after)
    metadata = _error_payload(http).get('metadata')
    if isinstance(metadata, dict):
        try:
            value = float(metadata.get('retry_after_seconds') or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return None


def is_rate_limited(error):
    """Whether the request was refused for the moment, not for good."""
    http = _http_error(error)
    if http is not None:
        if http.status == 429:
            return True
        payload = _error_payload(http)
        metadata = payload.get('metadata')
        code = metadata.get('provider_error_code') \
            if isinstance(metadata, dict) else None
        if code in ('capacity', 'rate_limit', 'rate_limited'):
            return True
    text = str(error).lower()
    return 'rate-limit' in text or 'rate limit' in text \
        or 'too many requests' in text


def is_routing_dead_end(error):
    """Whether OpenRouter found no provider taking every parameter."""
    http = _http_error(error)
    if http is None:
        return False
    message = str(_error_payload(http).get('message') or '')
    return http.status == 404 and 'requested parameters' in message
