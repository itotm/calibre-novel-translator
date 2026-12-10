"""Bring the configuration of an older version to the layout of this one.

Before 1.4 there was one set of pipeline settings for every model and one
set of preferences per engine, the OpenAI-compatible engine keeping the
keys, the endpoint and the model of each provider aside. Each engine and
provider that had been set up becomes a preset (``lib.presets``) with
the settings of the pipeline as they were, so nothing changes for a
translation until a preset is edited.
"""
import os
import shutil

from .settings import PRESET_SETTINGS, changed_values
from .utils import log, traceback_error


# Settings nothing read any more: the interval between requests, the
# errors in a row and the concurrency went with the pipeline that used
# them, and "Show translation" with its job log.
DROPPED = ('openrouter_advanced_parameters', 'log_translation')
OLD = ('engine_preferences', 'translate_engine', *DROPPED)
# What a provider of the OpenAI-compatible engine kept for itself.
PER_PROVIDER = ('api_keys', 'endpoint', 'model', 'model_max_output_tokens',
                'model_supported_parameters')


def needs_upgrade(data):
    return any(key in data for key in OLD) or any(
        setting.key in data for setting in PRESET_SETTINGS)


def engine_setups(preferences, current):
    """The engines and providers that were set up, one after the other:
    ``(engine name, provider, preferences)``, the current one first."""
    setups = []
    for name, stored in (preferences or {}).items():
        if not isinstance(stored, dict):
            continue
        shared = {key: value for key, value in stored.items()
                  if key != 'providers'}
        provider = shared.pop('provider', None)
        setups.append((name, provider, shared))
        common = {key: value for key, value in shared.items()
                  if key not in PER_PROVIDER}
        for other, own in (stored.get('providers') or {}).items():
            # Left by a visit to the provider list: nothing was set.
            if other == provider or not isinstance(own, dict) \
                    or not (own.get('api_keys') or own.get('endpoint')):
                continue
            setups.append((name, other, {**common, **own}))
    setups.sort(key=lambda setup: setup[0] != current)
    return setups


def upgrade(data):
    """The new keys of the configuration ``data``: the presets, the keys
    of their servers and the languages. ``data`` is left alone."""
    # Imported here: the engines read the settings, and the
    # configuration is read while they are being imported.
    from ..engines import builtin_engines, OpenRouterTranslate
    from .presets import Preset, Presets, engine_named

    current = data.get('translate_engine') or OpenRouterTranslate.name
    preferences = data.get('engine_preferences') or {}
    settings = changed_values(PRESET_SETTINGS, data)
    known = {engine.name for engine in builtin_engines}
    setups = [setup for setup in engine_setups(preferences, current)
              if setup[0] in known]
    if not setups:
        setups = [(current if current in known
                   else OpenRouterTranslate.name, None, {})]

    presets = Presets.empty()
    for name, provider, stored in setups:
        base = engine_named(name)
        config = {}
        if getattr(base, 'providers', None):
            # A provider this version does not know is a server at an
            # address: a custom one.
            config['provider'] = provider if provider in base.providers \
                else 'custom' if provider else base.provider
        kept = {setting.key for setting in base.settings} \
            | {'model', *base.model_facts}
        preset = Preset('', name, config, settings)
        preset.set_engine_values(stored)
        for key in kept - {setting.key for setting in base.settings}:
            if stored.get(key):
                preset.engine_config[key] = stored[key]
        preset.name = preset.engine_label
        if preset.provider == 'custom' and preset.model:
            # "Custom endpoint" says nothing about which one it is.
            preset.name = preset.model
        presets.add(preset)
        if stored.get('api_keys'):
            presets.set_keys(preset.server, stored['api_keys'])

    result = presets.dump()
    for key in ('source_lang', 'target_lang'):
        for _name, _provider, stored in setups:
            if stored.get(key):
                result[key] = stored[key]
                break
    return result


def upgrade_file(preferences):
    """Upgrade ``preferences`` (a JSONConfig) on disk, once, keeping the
    file as it was next to it."""
    if not needs_upgrade(preferences):
        return
    try:
        new = {} if preferences.get('presets') else upgrade(dict(preferences))
    except Exception:
        # The settings would read as a fresh installation; the file is
        # left as it is for another version, or another try.
        log.error('Failed to convert the settings: %s' % traceback_error())
        return
    path = preferences.file_path
    if new and os.path.exists(path):
        backup = os.path.splitext(path)[0] + '.before-1.4.json'
        if not os.path.exists(backup):
            shutil.copy2(path, backup)
    # The new keys first: deleting one writes the file.
    preferences.update(new)
    for key in [*OLD, *(setting.key for setting in PRESET_SETTINGS)]:
        if key in preferences:
            del preferences[key]
    preferences.commit()
