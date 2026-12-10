from ..engines.base import Base

from .config import get_config
from .presets import Presets
from .settings import GENERAL_SETTINGS, PRESET_SETTINGS


def get_engine_class(preset=None) -> type[Base]:
    """The engine class of ``preset``, configured as the preset says; of
    the preset last used when none is given."""
    presets = Presets()
    return presets.engine_class(preset or presets.current)


def get_translator(engine_class=None) -> Base:
    config = get_config()
    engine_class = engine_class or get_engine_class()
    translator = engine_class()
    if config.get('proxy_enabled'):
        proxy_type: str | None = config.get('proxy_type')
        proxy_setting: dict[str, list] | None = config.get('proxy_setting')
        if proxy_type is not None and proxy_setting is not None:
            # Compatible with old proxy settings stored as a list.
            if isinstance(proxy_setting, list):
                proxy_setting = {'http': proxy_setting}
            host, port = proxy_setting.get(proxy_type) or ['', '']
            translator.set_proxy(proxy_type, host, port)
    return translator


def get_novel_config(preset=None) -> dict:
    """The settings a run uses: those of the book and of taste, which hold
    for every translation, and those of ``preset`` (the one last used
    when none is given). A run reads the defaults of what is missing
    itself (``NovelTranslator._cfg``)."""
    config = get_config()
    values = {setting.key: config.get(setting.key)
              for setting in GENERAL_SETTINGS}
    preset = preset or Presets(config).current
    values.update({setting.key: preset.settings.get(
        setting.key, setting.default) for setting in PRESET_SETTINGS})
    return values
