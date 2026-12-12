import json


class UnexpectedResult(Exception):
    pass


class HTTPRequestError(Exception):
    """An HTTP error answer, with what the pipeline needs to act on it:
    the status, the body the provider sent and the Retry-After it asked
    for, if any."""

    def __init__(self, status, reason, body='', retry_after=None):
        self.status = int(status or 0)
        self.reason = reason or ''
        self.body = body or ''
        self.retry_after = retry_after
        message = 'HTTP Error %d: %s' % (self.status, self.reason)
        if self.body:
            message += '\n\n' + self.body
        Exception.__init__(self, message)

    def payload(self):
        """The ``error`` object of the body, or {}: OpenAI, OpenRouter,
        Anthropic and Gemini all answer ``{"error": {"message": ...}}``."""
        try:
            payload = json.loads(self.body)
        except (TypeError, ValueError):
            return {}
        error = payload.get('error') if isinstance(payload, dict) else None
        return error if isinstance(error, dict) else {}

    def summary(self):
        """One line: the status and what the server said about it."""
        message = self.payload().get('message') or self.reason
        return 'HTTP %d%s' % (
            self.status, ': %s' % message if message else '')


class ConversionFailed(Exception):
    pass


class ConversionAbort(Exception):
    pass


class TranslationFailed(Exception):
    pass


class TranslationCanceled(Exception):
    pass


class BadApiKeyFormat(TranslationCanceled):
    pass


class NoAvailableApiKey(TranslationCanceled):
    pass

