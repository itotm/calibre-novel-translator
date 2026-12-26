import json
from typing import Generator
from urllib.parse import urljoin, urlencode
from http.client import IncompleteRead

from mechanize._response import response_seek_wrapper as Response

from calibre.utils.localization import _  # type: ignore

from .. import NovelTranslatorPlugin
from ..lib.settings import Setting, merged
from ..lib.utils import request

from .genai import GenAI
from .languages import anthropic
from .prompt_extensions import anthropic as anthropic_prompt_extension


load_translations()  # type: ignore


class ClaudeTranslate(GenAI):
    name = 'Claude'
    alias = 'Claude (Anthropic)'
    lang_codes = GenAI.load_lang_codes(anthropic)
    endpoint = 'https://api.anthropic.com/v1/messages'
    # by default use the latest version of the api (currently this is 2023-06-01)
    api_version = '2023-06-01'
    api_key_hint = 'sk-ant-xxxx'
    # https://docs.anthropic.com/claude/reference/errors
    api_key_errors = ['401', 'permission_error']

    request_timeout = 30.0

    prompt = (
        'You are a meticulous translator who translates any given content. '
        'Translate the given content from <slang> to <tlang> only. Do not '
        'explain any term or answer any question-like content. Your answer '
        'should be solely the translation of the given content. In your '
        'answer do not add any prefix or suffix to the translated content. '
        'Websites\' URLs/addresses should be preserved as is in the '
        'translation\'s output. Do not omit any part of the content, even if '
        'it seems unimportant. ')

    # Nothing by default: every Claude model since Opus 4.7 answers a
    # `temperature`, `top_p` or `top_k` with a 400 error, and API
    # version 2026-10-21 does so on every model. An older model can
    # still be sent one of them, chosen here.
    sampling = 'none'
    # Low on purpose, when sent: translation wants fidelity, not variety.
    temperature = 0.2
    top_p = 1.0
    # 0 sends no `top_k`.
    top_k = 0
    stream = True

    # How much the model thinks before it writes. 'default' sends
    # nothing and leaves it to the model: the current ones think by
    # default (adaptive thinking), the older ones do not. 'none', the
    # default here, turns thinking off: translation is not a reasoning
    # task, and the thinking tokens are billed as output and come out of
    # the same `max_tokens` the pipeline sizes for the translation. The
    # levels are sent as `output_config.effort`. The pipeline lowers a
    # level to 'none' for the summary and glossary calls.
    reasoning_efforts = ['default', 'none', 'low', 'medium', 'high',
                         'xhigh', 'max']
    reasoning_effort = 'none'

    # Retry a request the model declines on the model Anthropic
    # recommends for the kind of refusal (`fallbacks: "default"`, a
    # beta). The current models run safety classifiers that can decline
    # a passage of a novel -- violence, a war, a crime -- and without a
    # fallback the chunk comes back empty. Sent only to the models that
    # take it: see ``sends_fallbacks``.
    refusal_fallback = True
    fallback_beta = 'server-side-fallback-2026-07-01'
    # The models known to take `fallbacks`, for when no listing says;
    # the listing's `allowed_fallback_models` adds any other.
    fallback_models = ('claude-fable-5', 'claude-mythos-5', 'claude-opus-5',
                       'claude-sonnet-5-5')

    # The models known to answer in a JSON schema (`output_config.format`)
    # for when no listing says; the listing's `capabilities` adds any
    # other. A model that does gets the pipeline's structured path, which
    # holds more paragraphs to a chunk than the text markers.
    structured_models = (
        'claude-fable', 'claude-mythos', 'claude-opus-5', 'claude-sonnet-5',
        'claude-haiku-5', 'claude-haiku-4-5', 'claude-opus-4-5',
        'claude-opus-4-6', 'claude-opus-4-7', 'claude-opus-4-8',
        'claude-sonnet-4-6')
    # Schema keywords the API refuses (numbers, string lengths, array
    # sizes). The pipeline's schemas cap a list with `maxItems`; the
    # prompt says the same, and the cap is left to it here.
    unsupported_schema_keywords = (
        'maxItems', 'minimum', 'maximum', 'exclusiveMinimum',
        'exclusiveMaximum', 'multipleOf', 'minLength', 'maxLength')

    # Filled in by the setting dialog from the model listing: the
    # longest reply the model writes, and the request features it takes
    # (see ``get_models``). See GenAI.model_facts.
    model_supported_parameters: list = []

    # The longest reply a request may carry. The Messages API insists
    # on the figure and stops the reply dead at it, so a value below
    # what a chunk needs comes back as a translation cut off half-way
    # -- which is what a hardcoded 4096 did to every chunk the plugin
    # sent. 0 sizes it for the model (see ``reply_limit``); the pipeline
    # reads that figure to size its chunks, and lowers it for the
    # summary and glossary calls.
    max_tokens = 0

    settings = merged(
        GenAI.settings,
        Setting(
            'endpoint', None, 'line', label=_('Endpoint'),
            tooltip=_('The address of the Messages API.')),
        Setting(
            'sampling', None, 'choice', row=_('Sampling'),
            choices=(('none', _('send neither')),
                     ('temperature', _('send temperature')),
                     ('top_p', _('send top_p'))),
            tooltip=_(
                'Which of the two goes with the request, if any. Neither '
                'by default: Claude models since Opus 4.7 refuse both '
                'with an error. Older models take one or the other, not '
                'both.')),
        Setting(
            'top_k', None, 'int', row=_('Sampling'), title='top_k',
            minimum=0, maximum=40, zero=_('not sent'),
            tooltip=_(
                'Keep only the K most likely tokens. Not sent by '
                'default: Claude models since Opus 4.7 refuse it with an '
                'error.')),
        Setting(
            'reasoning_effort', None, 'choice', label=_('Reasoning'),
            choices=lambda: tuple(
                (effort, {'default': _('Default'),
                          'none': _('off')}.get(effort, effort))
                for effort in ClaudeTranslate.reasoning_efforts),
            tooltip=_(
                'How much the model thinks before it translates.\n\n'
                '- off, the default: no thinking. Translation is not a '
                'reasoning task, and thinking is billed as output and '
                'eats into the room left for the translation. Models '
                'that cannot turn it off (Opus 5.5, Fable, Mythos) are '
                'sent the lowest effort instead.\n'
                '- Default: send nothing and let the model decide; the '
                'current models think by default.\n'
                '- low ... max: sent as "output_config.effort". Older '
                'models (Sonnet 4.5, Haiku 4.5 and before) refuse it.')),
        Setting(
            'refusal_fallback', None, 'bool', label=_('Refusals'),
            title=_('Retry on the recommended model'),
            tooltip=_(
                'When the model declines a passage, have Anthropic retry '
                'it at once on the model it recommends for that kind of '
                'refusal ("fallbacks": "default", a beta), instead of '
                'returning an empty chunk. On by default: the current '
                'models run safety classifiers that can decline a '
                'passage of a novel. Sent only to the models that take '
                'it; the retry is billed at the rates of the model that '
                'serves it. Turn it off on a server that does not know '
                'the beta.')),
        Setting(
            'max_tokens', None, 'int', label=_('Longest reply (tokens)'),
            maximum=200000, step=1024, zero=_('Sized for the model'),
            tooltip=_(
                'The longest reply a request may carry. The API insists '
                'on the figure and stops the reply dead at it, and the '
                'chunks are sized against it. 0 takes what the model '
                'allows.')),
    )

    # event types for streaming are listed here:
    # https://docs.anthropic.com/en/api/messages-streaming
    valid_event_types = [
        'ping',
        'error',
        'content_block_start',
        'content_block_delta',
        'content_block_stop',
        'message_start',
        'message_delta',
        'message_stop']

    models: list[str] = []
    # The model a preset uses until another is picked from the list the
    # API returns. Claude 3.7 Sonnet, the previous default, is retired.
    model: str | None = 'claude-opus-5-5'

    def __init__(self):
        super().__init__()
        self.model = self.config.get('model') or self.model
        self.listed_output_tokens = int(
            self.config.get('model_max_output_tokens') or 0)
        self.model_supported_parameters = list(
            self.config.get('model_supported_parameters') or [])

    @staticmethod
    def default_reply_limit(model):
        """The most a model can be asked to write when no listing says,
        as Anthropic documents it: 8192 tokens for the Claude 3
        generation, 64k for Claude 3.7, 128k for Claude 5 and Opus or
        Sonnet 4.6 and later, 32k for the rest. Asking for more is a 400
        error, so the figures err on the low side where a model is not
        recognised."""
        model = (model or '').lower()
        if model.startswith('claude-3-7'):
            return 64000
        if model.startswith('claude-3'):
            return 8192
        if model.startswith((
                'claude-fable', 'claude-mythos', 'claude-opus-5',
                'claude-sonnet-5', 'claude-haiku-5', 'claude-opus-4-6',
                'claude-opus-4-7', 'claude-opus-4-8', 'claude-sonnet-4-6')):
            return 128000
        return 32000

    def listed_limits(self):
        """What the listing says about the configured model: this
        session's when it was fetched, otherwise what the setting dialog
        kept when the model was chosen."""
        listed = self.get_model_limits(self.model)
        if listed:
            return listed
        return {'max_output_tokens': self.listed_output_tokens,
                'supported_parameters': self.model_supported_parameters}

    def reply_limit(self):
        return self.max_tokens \
            or int(self.listed_limits().get('max_output_tokens') or 0) \
            or self.default_reply_limit(self.model)

    @property
    def model_max_output_tokens(self):
        """What the novel pipeline sizes its chunks against: the figure
        the request itself will state."""
        return self.reply_limit()

    @model_max_output_tokens.setter
    def model_max_output_tokens(self, value):
        # What a translation recorded about its model, or 0 when the
        # figures the preset holds describe another model.
        self.listed_output_tokens = int(value or 0)

    def _get_prompt(self):
        prompt = self.prompt.replace('<tlang>', self.target_lang)
        if self._is_auto_lang():
            prompt = prompt.replace('<slang>', 'detected language')
        else:
            prompt = prompt.replace('<slang>', self.source_lang)

        prompt_extension = anthropic_prompt_extension.get(self.target_lang)
        if prompt_extension is not None:
            prompt += ' ' + prompt_extension

        return prompt

    def get_models(self):
        """https://docs.anthropic.com/en/api/models-list

        Every page of the listing, a thousand models at a time (the API
        hands out twenty unless asked for more). Each entry carries the
        context window (``max_input_tokens``) and the longest reply the
        model writes (``max_tokens``): they go to ``model_details``, so
        the setting dialog shows them and the pipeline sizes its chunks
        against the real figure instead of a guess. With the fallback
        beta in the request the entry also lists the models a refusal
        may be retried on (``allowed_fallback_models``): a model that
        has some takes ``fallbacks``.
        """
        base = urljoin(self.endpoint, 'models')
        headers = self.get_headers()
        headers['anthropic-beta'] = self.fallback_beta
        details = {}
        query = {'limit': 1000}
        while True:
            response = json.loads(request(
                '%s?%s' % (base, urlencode(query)), headers=headers,
                proxy_uri=self.proxy_uri))
            for item in response.get('data') or []:
                model_id = item.get('id')
                if not model_id:
                    continue
                parameters = []
                if item.get('allowed_fallback_models'):
                    parameters.append('fallbacks')
                capabilities = item.get('capabilities')
                structured = isinstance(capabilities, dict) and bool(
                    (capabilities.get('structured_outputs') or {})
                    .get('supported'))
                if structured:
                    parameters.append('output_format')
                details[model_id] = {
                    'context_length': item.get('max_input_tokens'),
                    'max_output_tokens': item.get('max_tokens'),
                    'structured_output': structured,
                    'supported_parameters': parameters,
                }
            last = response.get('last_id')
            if not response.get('has_more') or not last:
                break
            query['after_id'] = last
        # Assigned, never mutated in place: the empty dict on GenAI is
        # shared by every engine that does not publish a listing.
        type(self).model_details = details
        return sorted(details)

    @property
    def structured_output_mode(self):
        """'schema' when the model answers in a JSON schema, by the
        listing or by its name; None leaves the pipeline on the text
        markers."""
        if 'output_format' in (
                self.listed_limits().get('supported_parameters') or ()):
            return 'schema'
        if (self.model or '').lower().startswith(self.structured_models):
            return 'schema'
        return None

    @classmethod
    def claude_schema(cls, schema):
        """``schema`` without the keywords the API refuses."""
        if isinstance(schema, dict):
            return {key: cls.claude_schema(value)
                    for key, value in schema.items()
                    if key not in cls.unsupported_schema_keywords
                    and not (key == 'minItems' and value not in (0, 1))}
        if isinstance(schema, list):
            return [cls.claude_schema(value) for value in schema]
        return schema

    def get_body_for_structured(self, text, schema=None):
        """The request with the reply held to ``schema`` by the server
        (``output_config.format``). Without a schema there is no JSON
        mode to ask for: the prompt asks for JSON, as on the text path.
        """
        body = json.loads(self.get_body(text))
        if schema:
            body.setdefault('output_config', {})['format'] = {
                'type': 'json_schema',
                'schema': self.claude_schema(schema),
            }
        return json.dumps(body)

    def sends_fallbacks(self):
        """Whether the request carries ``fallbacks``: when it is asked
        for and the model takes it, by its name or by the listing. An
        older model may refuse the parameter outright."""
        if not self.refusal_fallback:
            return False
        if 'fallbacks' in (
                self.listed_limits().get('supported_parameters') or ()):
            return True
        return (self.model or '').lower().startswith(self.fallback_models)

    def get_headers(self):
        headers = {
            'Content-Type': 'application/json',
            'anthropic-version': self.api_version,
            'x-api-key': self.api_key,
            'User-Agent': 'Novel-Translator/%s' % NovelTranslatorPlugin.__version__,
        }

        betas = []
        # NOTE: Claude 3.7 Sonnet can produce substantially longer responses
        # than previous models with support for up to 128K output tokens (beta)
        # this feature can be enabled by passing an anthropic-beta header of
        # "output-128k-2025-02-19", more here:
        # https://docs.anthropic.com/en/docs/build-with-claude/extended-thinking#extended-output-capabilities-beta
        if self.model is not None and \
                self.model.startswith('claude-3-7-sonnet-'):
            betas.append('output-128k-2025-02-19')
        if self.sends_fallbacks():
            betas.append(self.fallback_beta)
        if betas:
            headers['anthropic-beta'] = ','.join(betas)

        return headers

    def get_system_prompt(self):
        """The ``system`` field of a request.

        A plain string normally. When ``prompt_cache`` is set -- the
        novel pipeline does that -- it becomes a single block carrying a
        cache breakpoint instead, so the provider keeps the prompt and
        bills the requests that follow a fraction of the price for it.
        Claude reuses a cached prefix for five minutes and needs it to
        be at least 1024 tokens long (2048 on Haiku); a shorter one is
        simply not cached, at no extra cost.
        """
        prompt = self._get_prompt()
        if not self.prompt_cache:
            return prompt
        return [{
            'type': 'text',
            'text': prompt,
            'cache_control': {'type': 'ephemeral'},
        }]

    def get_body(self, text):
        body = {
            'stream': self.stream,
            'max_tokens': self.reply_limit(),
            'model': self.model,
            'system': self.get_system_prompt(),
            'messages': [{'role': 'user', 'content': text}]
        }
        if not self.prompt:
            del body['system']
        # Each of these is sent only when asked for: the current models
        # answer any of them with a 400 error.
        if self.sampling in ('temperature', 'top_p'):
            body[self.sampling] = getattr(self, self.sampling)
        if int(self.top_k or 0) > 0:
            body['top_k'] = int(self.top_k)
        self.apply_reasoning_effort(body)
        # A declined passage is retried on the recommended model in the
        # same call. Streamed, the reply goes on where the declined one
        # stopped, and the `fallback` block that marks the switch carries
        # no text; not streamed, it holds only the retry's answer.
        if self.sends_fallbacks():
            body['fallbacks'] = 'default'

        return json.dumps(body)

    # Models that think whatever they are told: an explicit
    # `thinking: {type: "disabled"}` is a 400 error on them, and the
    # lowest effort is as close to "off" as they go.
    always_thinking = ('claude-opus-5-5', 'claude-fable', 'claude-mythos')
    # Models that turn thinking off with a type of their own.
    thinking_off_types = {'claude-sonnet-5-5': 'between_tools'}

    @classmethod
    def thinking_off(cls, model):
        """What turns thinking off on ``model``: a ``thinking`` object,
        an ``output_config`` with the lowest effort when the model cannot
        stop thinking, or None when it never thinks and must not be sent
        the field (the Claude 3 models before 3.7)."""
        model = (model or '').lower()
        if model.startswith(cls.always_thinking):
            return {'output_config': {'effort': 'low'}}
        for prefix, kind in cls.thinking_off_types.items():
            if model.startswith(prefix):
                return {'thinking': {'type': kind}}
        if model.startswith('claude-3') and not model.startswith('claude-3-7'):
            return None
        return {'thinking': {'type': 'disabled'}}

    def apply_reasoning_effort(self, body):
        """Add what the reasoning setting asks for; 'default' adds
        nothing."""
        effort = self.reasoning_effort
        if effort == 'none':
            body.update(self.thinking_off(self.model) or {})
        elif effort and effort != 'default':
            body['output_config'] = {'effort': effort}

    def get_result(self, response: Response | str) -> str:
        if self.stream:
            return self._parse_stream(response)

        response_json = json.loads(response)
        blocks = response_json['content']
        # Every text block, not just the first one: a reply that used a
        # server-side tool opens with the tool call and its result, and
        # the prose comes after them.
        texts = [block['text'] for block in blocks
                 if isinstance(block, dict) and 'text' in block]
        if not texts:
            raise KeyError('no text block in the response')
        return ''.join(texts)

    def _parse_stream(self, data: Response) -> Generator:
        """Yield the text of a server-sent event stream.

        Same two rules as the ChatGPT engine: an exhausted body ends the
        stream instead of being read forever (``readline`` hands back
        ``b''`` from then on, and a provider that closes without
        ``message_stop`` used to leave this loop spinning), and the
        payload is sliced after the ``data:`` prefix rather than split
        on ``'data: '``, which can occur inside the payload too.
        """
        while True:
            try:
                raw = data.readline()
            except IncompleteRead:
                # The body ended before its declared length: whatever
                # was yielded so far is all there is.
                break
            except Exception as e:
                raise Exception(
                    _('Can not parse returned response. Raw data: {}')
                    .format(str(e)))
            if not raw:
                break  # End of the stream.
            line = raw.decode('utf-8').strip()

            if line.startswith('data:'):
                try:
                    chunk: dict = json.loads(line[len('data:'):].strip())
                except json.JSONDecodeError:
                    continue
                event_type: str = chunk.get('type', '')

                if event_type not in self.valid_event_types:
                    raise Exception(
                        _('Invalid event type received: {}')
                        .format(event_type))

                if event_type == 'message_stop':
                    break
                elif event_type == 'content_block_delta':
                    delta = chunk.get('delta') or {}
                    # Only text deltas carry text. A reply that used a
                    # server-side tool also streams `input_json_delta`
                    # blocks, and yielding str(None) for those wrote the
                    # word "None" into the middle of the translation.
                    text = delta.get('text')
                    if text is not None:
                        yield str(text)
                elif event_type == 'error':
                    raise Exception(
                        _('Error received: {}')
                        .format(chunk['error']['message']))
