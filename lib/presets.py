"""Presets: everything a translation needs to know about a model.

A preset names an engine and, for the OpenAI-compatible one, a provider;
holds the endpoint, the model, the sampling and the other knobs of the
engine; and holds the settings of the pipeline that depend on the model
(``lib.settings.PRESET_SETTINGS``): how large a chunk, how many at once,
how much context. Presets are independent of each other: one is made
from a starting point (:func:`starting_points`) or by duplicating
another, and changing it changes nothing else. The engine and the
provider are chosen when it is made and stay: another server is another
preset.

Only what differs from the defaults is stored, so a default improved by
a later version reaches the presets that never touched it.

The API keys are not in the preset. They belong to the server it talks
to (:func:`server_id`): the presets on one server share them, a key
typed for one server is never sent to another, and what is copied out of
a preset -- into the cache of a translation, say -- carries no secret.
"""
import copy
import uuid
from urllib.parse import urlsplit

from calibre.utils.localization import _  # type: ignore

from ..engines import builtin_engines, OpenRouterTranslate
from ..engines.openai import OPENAI_PROVIDERS, ChatgptTranslate

from .config import get_config
from .settings import PRESET_SETTINGS, changed_values


load_translations()  # type: ignore


def engine_named(name):
    """The engine class called ``name``. OpenRouter stands in for a name
    that matches nothing: it is the default engine."""
    for engine in builtin_engines:
        if engine.name == name:
            return engine
    return OpenRouterTranslate


class Preset:
    def __init__(self, name, engine, engine_config=None, settings=None,
                 identity=None):
        """
        :engine: the name of an engine class.
        :engine_config: the knobs of the engine, and what the provider
            said about the model (``GenAI.model_facts``).
        :settings: the ``PRESET_SETTINGS`` that were changed.
        """
        self.id = identity or uuid.uuid4().hex[:12]
        self.name = name
        self.engine = engine
        self.engine_config = dict(engine_config or {})
        self.settings = dict(settings or {})

    @classmethod
    def load(cls, identity, data):
        return cls(
            data.get('name') or _('Unnamed'), data.get('engine'),
            copy.deepcopy(data.get('engine_config') or {}),
            copy.deepcopy(data.get('settings') or {}), identity)

    def dump(self):
        return {
            'name': self.name, 'engine': self.engine,
            'engine_config': copy.deepcopy(self.engine_config),
            'settings': copy.deepcopy(self.settings)}

    def duplicate(self, name):
        data = self.dump()
        return Preset(
            name, data['engine'], data['engine_config'], data['settings'])

    @property
    def base_class(self):
        return engine_named(self.engine)

    @property
    def provider(self):
        """The provider of the OpenAI-compatible engine; None for an
        engine that is one provider."""
        base = self.base_class
        if not getattr(base, 'providers', None):
            return None
        provider = self.engine_config.get('provider')
        return provider if provider in base.providers else base.provider

    @property
    def model(self):
        return self.engine_config.get('model') \
            or self.base_class.default_for('model', self.engine_config) or ''

    @property
    def endpoint(self):
        return self.engine_config.get('endpoint') \
            or self.base_class.default_for('endpoint', self.engine_config)

    @property
    def server(self):
        return server_id(self.engine, self.endpoint)

    @property
    def engine_label(self):
        """The engine, or the provider where there are several: what the
        user picked to make the preset."""
        base = self.base_class
        if self.provider:
            return base.providers[self.provider]['label']
        return base.alias

    def set_engine_values(self, values):
        """Keep of ``values`` what is not the default of the engine or of
        the provider, and leave what has no widget as it is."""
        base = self.base_class
        for setting in base.settings:
            self.engine_config.pop(setting.key, None)
        self.engine_config.update(changed_values(
            base.settings, values,
            lambda setting: base.default_for(
                setting.key, self.engine_config)))

    def set_settings(self, values):
        self.settings = changed_values(PRESET_SETTINGS, values)

    def set_model(self, model, limits=None):
        """Choose ``model``.

        :limits: what the provider says it can do (its reply limit, the
            parameters it takes), None when no listing says. What was
            known stands while the model is the same and is forgotten
            with it: the parameter list of one model applied to another
            filtered the request wrongly, and with require_parameters on
            OpenRouter found no provider for it.
        """
        if model != self.model:
            for key in ('model', *self.base_class.model_facts):
                self.engine_config.pop(key, None)
            # Empty, the engine or the provider has one of its own.
            if model and model != self.model:
                self.engine_config['model'] = model
        if limits is not None:
            self.engine_config.update(
                model_max_output_tokens=int(
                    limits.get('max_output_tokens') or 0),
                model_supported_parameters=list(
                    limits.get('supported_parameters') or []))


def server_id(engine, endpoint):
    """The server behind ``endpoint``: its scheme, host and port. The
    rest of the address names an API on it, or a deployment."""
    parts = urlsplit((endpoint or '').strip())
    if not parts.netloc:
        return engine or ''
    return '%s %s://%s' % (
        engine, parts.scheme.lower(), parts.netloc.lower())


class Presets:
    """The presets in a configuration.

    Changes stay in memory until :meth:`store` writes them into the
    configuration, which its owner commits: the settings window edits a
    copy and throws it away on Cancel.
    """

    def __init__(self, config=None):
        self.config = config or get_config()
        self.items = {
            identity: Preset.load(identity, data) for identity, data
            in (self.config.get('presets') or {}).items()
            if isinstance(data, dict)}
        self.servers = copy.deepcopy(self.config.get('servers') or {})
        self.current_id = self.config.get('preset')
        if not self.items:
            # A fresh installation. With an id made up on the spot, every
            # reading of the configuration would see another preset.
            first = starting_points()[0].preset()
            first.id = 'default'
            self.add(first)
        if self.current_id not in self.items:
            self.current_id = next(iter(self.items))

    @classmethod
    def empty(cls):
        """No presets at all, to be filled: see ``lib.upgrade``."""
        presets = cls.__new__(cls)
        presets.config = None
        presets.items, presets.servers = {}, {}
        presets.current_id = None
        return presets

    def __iter__(self):
        """By name: the file keeps them in the order of their ids."""
        return iter(sorted(
            self.items.values(), key=lambda preset: preset.name.lower()))

    def __len__(self):
        return len(self.items)

    def get(self, identity):
        return self.items.get(identity)

    @property
    def current(self):
        """The preset last used or edited: the one a new translation and
        the settings window start from."""
        return self.items[self.current_id]

    def unique_name(self, name):
        taken = {preset.name for preset in self}
        candidate, number = name, 2
        while candidate in taken:
            candidate = '%s (%d)' % (name, number)
            number += 1
        return candidate

    def add(self, preset):
        preset.name = self.unique_name(preset.name)
        self.items[preset.id] = preset
        self.current_id = self.current_id or preset.id
        return preset

    def remove(self, identity):
        """Delete a preset. The last one stays: there is always one to
        translate with."""
        if len(self.items) < 2 or identity not in self.items:
            return False
        del self.items[identity]
        if self.current_id == identity:
            self.current_id = next(iter(self.items))
        return True

    def keys_for(self, server):
        return list((self.servers.get(server) or {}).get('api_keys') or [])

    def set_keys(self, server, keys):
        if keys:
            self.servers.setdefault(server, {})['api_keys'] = list(keys)
        else:
            self.servers.pop(server, None)

    def dump(self):
        """What :meth:`store` writes. The keys of a server no preset uses
        go: they would stay in the file with nothing to show them."""
        used = {preset.server for preset in self}
        return {
            'presets': {preset.id: preset.dump() for preset in self},
            'preset': self.current_id,
            'servers': {server: copy.deepcopy(data) for server, data
                        in self.servers.items() if server in used}}

    def store(self):
        self.config.update(self.dump())

    def engine_class(self, preset):
        return engine_class_for(preset, self.keys_for(preset.server))


# -- the engine of a preset -------------------------------------------------

# What each server lists: {server: (models, details)}, for the life of
# calibre. Kept here and not on the engine class, which two presets on
# different servers share.
_listings: dict = {}


def engine_class_for(preset, api_keys=()):
    """The engine class of ``preset``, configured: a class of its own, so
    that two presets of one engine, in two windows, do not configure each
    other."""
    base = preset.base_class
    config = copy.deepcopy(preset.engine_config)
    config['api_keys'] = list(api_keys)
    models, details = _listings.get(preset.server, ([], {}))
    return type(base.__name__, (base,), {
        'config': config, 'server': preset.server,
        'models': models, 'model_details': details})


def remember_listing(engine_class):
    """Keep the models ``engine_class`` has just listed for every preset
    on its server."""
    _listings[engine_class.server] = (
        engine_class.models, engine_class.model_details)


# -- starting points --------------------------------------------------------


class StartingPoint:
    """What a new preset can be made from."""

    def __init__(self, label, engine, engine_config=None, settings=None,
                 group='engine'):
        self.label = label
        self.engine = engine
        self.engine_config = engine_config or {}
        self.settings = settings or {}
        self.group = group

    def preset(self):
        return Preset(
            self.label, self.engine, copy.deepcopy(self.engine_config),
            copy.deepcopy(self.settings))


def starting_points():
    """In the order the window offers them: the engines, the providers of
    the OpenAI-compatible one, then models that need settings of their
    own. The first is what a fresh installation starts with."""
    points = [
        StartingPoint(engine.alias, engine.name)
        for engine in builtin_engines if engine is not ChatgptTranslate]
    points += [
        StartingPoint(
            item['label'], ChatgptTranslate.name, {'provider': key},
            group='provider')
        for key, item in OPENAI_PROVIDERS.items()]
    # Tencent's Hy-MT translation models behind a llama.cpp server. They
    # translate well and fast for their size, and that is all they were
    # trained for: no brief on the author, whom they do not know. Sized
    # for a server started with 8192 tokens of context, the prompt and
    # the reply together, and for one request at a time: on a machine of
    # one's own, requests in flight share the same memory and the same
    # context, and none of them comes back sooner.
    points.append(StartingPoint(
        _('Hy-MT translation model (llama.cpp)'), ChatgptTranslate.name,
        {'provider': 'custom',
         'endpoint': 'http://localhost:8080/v1/chat/completions',
         'request_timeout': 3600.0},
        {'novel_chunk_tokens': 3400,
         'novel_max_paragraphs_per_chunk': 20,
         'novel_context_tokens': 1500,
         'novel_summary_tokens': 400,
         'novel_reply_max_tokens': 4000,
         'novel_context_max_tokens': 2000,
         'novel_summary_input_max_chars': 12000,
         'novel_glossary_prompt_max_entries': 40,
         'novel_glossary_chapter_max_entries': 20,
         'novel_author_style': 'off'},
        group='model'))
    # The same translator with a general model beside it, on the same
    # server (llama-swap, or llama.cpp with more than one model): that
    # one reads the chapter and names both, this one gets the short
    # request it was trained on. The whole chapter is read for the
    # report, which is where the forms of address come from. 1000 tokens
    # a chunk once the reserve is off: 3340 - 1500 - 600 - 3 * 80.
    points.append(StartingPoint(
        _('Hy-MT with a second model that reads the chapters'),
        ChatgptTranslate.name,
        {'provider': 'custom',
         'endpoint': 'http://localhost:8080/v1/chat/completions',
         'temperature': 0.7,
         'request_timeout': 3600.0},
        {'novel_request_format': 'hy_mt',
         'novel_chunk_tokens': 3340,
         'novel_max_paragraphs_per_chunk': 15,
         'novel_overlap_paragraphs': 3,
         'novel_reply_max_tokens': 4096,
         'novel_context_effort': 'medium',
         # A translator that only translates needs to be told which
         # "you" the period calls for and who is speaking.
         'novel_read_first': True,
         'novel_find_speakers': True,
         'novel_context_tokens': 1500,
         'novel_summary_input_max_chars': 75000},
        group='model'))
    return points
