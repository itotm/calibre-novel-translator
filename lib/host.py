"""What the translation takes from the program it runs in.

Inside calibre this is calibre. Without it -- a service on a server, a
script -- the same few things are plain Python, so that ``lib.novel``, the
engines, the settings and the cache are one code for both. Nothing else in
those packages may import calibre: a module that has to belongs to the
plugin, as ``lib.conversion`` and the windows do.

Without calibre the package needs ``mechanize`` and, for ``lib.element``,
``lxml``. Settings and caches live in the usual directories of the user, or
under ``NOVEL_TRANSLATOR_HOME`` when it is set.
"""
try:
    from calibre import get_proxies  # type: ignore
    from calibre import prepare_string_for_xml  # type: ignore
    from calibre.constants import cache_dir, DEBUG  # type: ignore
    from calibre.customize import InterfaceActionBase  # type: ignore
    from calibre.utils.config import JSONConfig  # type: ignore
    from calibre.utils.localization import (  # type: ignore
        _, lang_as_iso639_1)
    from calibre.utils.logging import Log  # type: ignore
    standalone = False
except ModuleNotFoundError as error:
    if (error.name or '').split('.')[0] != 'calibre':
        raise
    import builtins
    import json
    import os
    import sys
    from urllib.request import getproxies
    from xml.sax.saxutils import escape, quoteattr

    standalone = True
    DEBUG = bool(os.environ.get('CALIBRE_DEBUG'))
    InterfaceActionBase = object

    # calibre puts this in every module of a plugin, to load its
    # translations of the interface. Here the interface is in English.
    if not hasattr(builtins, 'load_translations'):
        builtins.load_translations = lambda: None

    def _(message):
        return message

    def lang_as_iso639_1(code):
        """The languages of the engines are already two letters, but for
        the ones that have no such code."""
        code = str(code or '').split('-')[0].split('_')[0].lower()
        return code if len(code) == 2 else None

    def get_proxies(debug=True):
        return getproxies()

    def prepare_string_for_xml(raw, attribute=False):
        return quoteattr(raw)[1:-1] if attribute else escape(raw)

    def _directory(variable, *default):
        home = os.environ.get('NOVEL_TRANSLATOR_HOME')
        if home:
            return home
        return os.path.join(
            os.environ.get(variable) or os.path.expanduser(
                os.path.join('~', *default)), 'novel-translator')

    def cache_dir():
        return _directory('XDG_CACHE_HOME', '.cache')

    class JSONConfig(dict):
        """A dict kept in a JSON file, with ``defaults`` for the keys it
        does not have, as calibre's."""

        def __init__(self, name):
            super().__init__()
            self.defaults = {}
            self.file_path = os.path.join(
                _directory('XDG_CONFIG_HOME', '.config'), name + '.json')
            self.refresh()

        def refresh(self, clear_current=True):
            if clear_current:
                self.clear()
            try:
                with open(self.file_path, encoding='utf-8') as file:
                    self.update(json.load(file))
            except FileNotFoundError:
                pass

        def commit(self):
            os.makedirs(os.path.dirname(self.file_path), exist_ok=True)
            temporary = self.file_path + '.new'
            # The file holds the keys of the servers.
            with open(os.open(
                    temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
                    'w', encoding='utf-8') as file:
                json.dump(self, file, ensure_ascii=False, indent=2)
            os.replace(temporary, self.file_path)

        def __missing__(self, key):
            return self.defaults[key]

        def get(self, key, default=None):
            if key in self:
                return self[key]
            return self.defaults.get(key, default)

    class Log:
        DEBUG, INFO, WARN, ERROR = range(4)

        def __init__(self, level=INFO):
            self.level = level

        def _print(self, level, *args):
            if level >= self.level:
                print(*args, file=sys.stderr, flush=True)

        def debug(self, *args, **kwargs):
            self._print(self.DEBUG, *args)

        def info(self, *args, **kwargs):
            self._print(self.INFO, *args)

        def warn(self, *args, **kwargs):
            self._print(self.WARN, *args)

        def error(self, *args, **kwargs):
            self._print(self.ERROR, *args)

        warning = warn
        exception = error
        __call__ = info
