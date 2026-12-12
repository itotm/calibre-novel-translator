import socket
from typing import Any

from mechanize import HTTPError

from calibre.utils.localization import _, lang_as_iso639_1  # type: ignore

from ..lib.settings import Setting
from ..lib.utils import log, traceback_error, request, socks_proxy
from ..lib.exception import HTTPRequestError, UnexpectedResult

from .languages import lang_directionality


load_translations()  # type: ignore


class Base:
    name: str | None = None
    alias: str | None = None

    lang_codes: dict[str, Any] = {}
    config: dict[str, Any] = {}
    endpoint: str | None = None
    method: str = 'POST'
    headers: dict[str, str] = {}
    stream = False

    need_api_key = True
    api_key_hint = _('API Keys')
    api_key_pattern = r'^[^\s]+$'
    api_key_errors = ['401']
    separator = '\n\n'
    placeholder = ('{{{{id_{}}}}}', r'({{\s*)+id\s*_\s*{}\s*(\s*}})+')
    using_tip = None

    request_attempt: int = 3
    request_timeout: float = 10.0

    # What the user can set on the engine, one Setting each (see
    # ``lib.settings``). The default is the class attribute of the same
    # name, so a subclass changes a default by assigning it; the value a
    # preset holds is read in ``__init__`` into the attribute of the
    # instance. An engine adds to what it inherits with ``merged``.
    settings: tuple[Setting, ...] = (
        Setting(
            'request_timeout', None, 'float', row=_('Request'),
            title=_('timeout'), suffix=_(' s'), minimum=0, step=10,
            tooltip=_(
                'How long the server may stay silent before the request is '
                'given up, in seconds. A local model reads the whole '
                'prompt before its first word: give it an hour rather '
                'than a minute.')),
        Setting(
            'request_attempt', None, 'int', row=_('Request'),
            title=_('attempts'), minimum=1, maximum=100,
            tooltip=_(
                'How many times a request that fails is sent before the '
                'run stops. A rate limit is waited out apart from '
                'these.')),
    )

    def __init__(self):
        self.source_lang: str
        self.target_lang: str
        # The response being read, while one is; see ``abort``.
        self.inflight = None

        self.proxy_type: str | None = None  # http, socks5
        self.proxy_host: str | None = None
        self.proxy_port: int | None = None

        self.api_keys: list = self.config.get('api_keys', [])[:]
        self.bad_api_keys = []
        self.api_key = self.get_api_key()

        for setting in self.settings:
            setattr(self, setting.key, setting.clean(
                self.config.get(setting.key),
                self.default_for(setting.key, self.config)))

    @classmethod
    def default_for(cls, key, config=None):
        """The value of a setting nobody chose, for the engine as
        ``config`` sets it up."""
        return getattr(cls, key, None)

    @classmethod
    def load_lang_codes(cls, codes):
        if not ('source' in codes or 'target' in codes):
            codes = {'source': codes, 'target': codes}
        return codes

    @classmethod
    def get_lang_directionality(cls, lang_code):
        return lang_directionality.get(lang_code, 'auto')

    @classmethod
    def get_source_code(cls, lang) -> str:
        source_codes: dict = cls.lang_codes['source']
        if lang == _('Auto detect'):
            return 'auto'
        return source_codes[lang]

    @classmethod
    def get_target_code(cls, lang) -> str:
        target_codes: dict = cls.lang_codes['target']
        return target_codes[lang]

    @classmethod
    def get_iso639_target_code(cls, lang):
        return lang_as_iso639_1(cls.get_target_code(lang))

    @classmethod
    def set_config(cls, config):
        cls.config = config

    @classmethod
    def api_key_error_message(cls):
        return _('A correct key format "{}" is required.') \
            .format(cls.api_key_hint)

    def get_api_key(self):
        if self.need_api_key and self.api_keys:
            return self.api_keys.pop(0)
        return None

    def swap_api_key(self):
        """Change the API key if the previous one cannot be used."""
        if self.api_key not in self.bad_api_keys:
            self.bad_api_keys.append(self.api_key)
            self.api_key = self.get_api_key()
            if self.api_key is not None:
                return True
        return False

    def need_swap_api_key(self, error_message):
        if self.need_api_key and len(self.api_keys) > 0 \
                and self.match_error(error_message):
            return True
        return False

    def match_error(self, error_message):
        for error in self.api_key_errors:
            if error in error_message:
                return True
        return False

    def set_source_lang(self, source_lang: str) -> None:
        self.source_lang = source_lang

    def set_target_lang(self, target_lang: str) -> None:
        self.target_lang = target_lang

    def get_target_lang(self) -> str:
        return self.target_lang

    def set_proxy(self, proxy_type: str, host: str, port: int):
        log.debug(f'Proxy - type: {proxy_type}, host: {host}, port: {port}')
        self.proxy_type = proxy_type
        self.proxy_host = host
        self.proxy_port = port

    @property
    def proxy_uri(self) -> str | None:
        if not all((self.proxy_type, self.proxy_host, self.proxy_port)):
            return None
        uri = f'{self.proxy_host}:{self.proxy_port}'
        if not uri.startswith('http'):
            uri = f'http://{uri}'
        return uri

    def _get_source_code(self):
        return self.get_source_code(self.source_lang)

    def _get_target_code(self):
        return self.get_target_code(self.target_lang)

    def _is_auto_lang(self):
        return self._get_source_code() == 'auto'

    def translate(self, content):
        response = None
        try:
            params = {
                'url': self.get_endpoint(),
                'data': self.get_body(content),
                'headers': self.get_headers(),
                'method': self.method,
                'proxy_uri': None,
                'timeout': int(self.request_timeout),
                'raw_object': self.stream,
                'keepalive': getattr(self, 'request_keepalive', False),
            }
            if self.proxy_type == 'socks5' and self.proxy_host is not None \
                    and self.proxy_port is not None:
                with socks_proxy(self.proxy_host, self.proxy_port):
                    log.debug('Used socket: ', id(socket.socket))
                    response = request(**params)
            else:
                if self.proxy_type == 'http':
                    params['proxy_uri'] = self.proxy_uri
                response = request(**params)
            if self.stream:
                self.inflight = response
            return self.get_result(response)
        except Exception as e:
            # What the provider said, for deciding whether the key is at
            # fault. The traceback is kept out of it on purpose: matched
            # as a substring, a "line 401" in a mechanize frame passed
            # for an authentication failure and burnt every spare key.
            error_text = str(e)
            if not self.stream and isinstance(response, str):
                error_text += '\n\n' + response
            # Combine the error messages for investigation.
            error_message = traceback_error() + '\n\n' + error_text
            # Swap a valid API key if necessary.
            if self.need_swap_api_key(error_text) and self.swap_api_key():
                return self.translate(content)
            if isinstance(e, HTTPRequestError):
                # The server's reason first: a 400 that says which
                # parameter it refuses was read last, below a traceback.
                error = UnexpectedResult(
                    _('The server refused the request: {}')
                    .format(e.summary()) + '\n\n' + error_message)
            else:
                error = UnexpectedResult(
                    _('Can not parse returned response. Raw data: {}')
                    .format('\n\n' + error_message))
            # What went wrong, for whoever wants to act on it rather
            # than read the traceback: a rate limit to wait out, a
            # routing dead end to work around.
            error.cause = e
            raise error

    def abort(self):
        """Cut short the response being read, from another thread.

        A cancel used to be noticed only between requests, and a model
        that takes minutes over a chunk made the user wait them out.
        Closing the response makes the read in the worker thread end
        at once; the pipeline sees the cancel and stops.
        """
        # Copies of this engine reading a chunk each (chunks in flight
        # together) are cut short as well. Each copy closes its own
        # response and nothing else: a copy is made by ``copy.copy`` and
        # so carries the same ``clones`` list as the root, and asking
        # every copy to abort its clones in turn went round the list
        # without end, swallowing one RecursionError after another, with
        # the window frozen behind it.
        for clone in list(getattr(self, 'clones', None) or []):
            if clone is not self:
                clone._close_inflight()
        self._close_inflight()

    def _close_inflight(self):
        response = self.inflight
        if response is None:
            return
        try:
            response.close()
        except Exception:
            pass

    def get_endpoint(self):
        return self.endpoint

    def get_headers(self):
        return self.headers

    def get_body(self, text):
        return text

    def get_result(self, response):
        return response

    def get_usage(self):
        return None
