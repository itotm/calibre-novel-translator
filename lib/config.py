from typing import Any

from calibre.utils.config import JSONConfig  # type: ignore

from .settings import GENERAL_SETTINGS, defaults_of
from .upgrade import upgrade_file


defaults: dict[str, Any] = {
    # Whether the button has been put on calibre's toolbars once. The
    # plugin does that on its first run; after that the toolbars are the
    # user's to arrange.
    'toolbar_placed': False,
    'to_library': True,
    'output_path': None,
    'proxy_enabled': False,
    'proxy_type': 'http',
    'proxy_setting': {},
    'cache_enabled': True,
    'cache_path': None,
    'show_notification': True,
    # Where the translation sits relative to the original in the output:
    # 'below', 'above', 'right', 'left', or 'only' for a translated book
    # with no original left in it, which is what a novel wants.
    'translation_position': 'only',
    'column_gap': {
        '_type': 'percentage',
        'percentage': 10,
        'space_count': 6,
    },
    'original_color': None,
    'translation_color': None,
    'priority_rules': [],
    'rule_mode': 'normal',
    'filter_scope': 'text',
    'filter_rules': [],
    'ignore_rules': [],
    'reserve_rules': [],
    # What the output book's metadata gets. 'lang_code' stamps the
    # target language on the book, so calibre and readers treat it as
    # what it is: a book in that language.
    'ebook_metadata': {'lang_code': True},
    # The languages of a new translation, as the engines name them. None
    # leaves the source to be detected and the target to calibre's own
    # language. Not part of a preset: what language one reads does not
    # change with the model.
    'source_lang': None,
    'target_lang': None,
    # The presets, {id: preset}, the one last used or edited, and what is
    # known about each server -- its API keys -- which the presets on it
    # share. See lib.presets.
    'presets': {},
    'preset': None,
    'servers': {},
    **defaults_of(GENERAL_SETTINGS),
}


class Configuration:
    def __init__(self, config={}):
        self.preferences = config

    def get(self, key, default=None):
        """Get config value with dot flavor. e.g. get('a.b.c')"""
        if key is None:
            return default
        temp = self.preferences
        for key in key.split('.'):
            if isinstance(temp, dict) and key in temp:
                temp = temp.get(key)
                continue
            temp = defaults.get(key)
        return default if temp is None else temp

    def set(self, key, value):
        """Set config value with dot flavor. e.g. set('a.b.c', '1')"""
        temp = self.preferences
        keys = key.split('.')
        while len(keys) > 0:
            key = keys.pop(0)
            if len(keys) > 0:
                if key in temp and isinstance(temp.get(key), dict):
                    temp = temp[key]
                    continue
                temp[key] = {}
                temp = temp.get(key)
                continue
        temp[key] = value

    def update(self, *args, **kwargs):
        self.preferences.update(*args, **kwargs)

    def delete(self, key):
        if key in self.preferences:
            del self.preferences[key]
            return True
        return False

    def refresh(self):
        self.preferences.refresh()

    def commit(self):
        self.preferences.commit()

    def save(self, *args, **kwargs):
        self.update(*args, **kwargs)
        self.commit()


def get_config():
    preferences = JSONConfig('plugins/novel_translator')
    upgrade_file(preferences)
    preferences.defaults = defaults
    return Configuration(preferences)
