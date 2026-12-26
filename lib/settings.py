"""Every setting of the plugin that has a widget, declared once.

A setting is one :class:`Setting`: its key, its default, what values it
takes, and how the settings window shows it. Everything else is read off
the declaration -- the defaults of the configuration, the widget that
edits it (``components.settings_form``), the value a run gets
(``NovelTranslator._cfg``) -- so adding one is adding one entry here.

Where a setting belongs decides where it is stored:

* ``PRESET_SETTINGS`` depend on the model and on the server behind it:
  how much it reads and writes at once, how reliable its replies are. A
  preset keeps its own (``lib.presets``).
* ``GENERAL_SETTINGS`` depend on the book and on taste: where chapters
  begin, how dialogue is punctuated. They hold for every preset.

The knobs of an engine (the timeout, the sampling, the provider routing)
are declared the same way on the engine class, in ``settings``; their
default is the class attribute of the same name.
"""
import json

from calibre.utils.localization import _  # type: ignore


load_translations()  # type: ignore


class Setting:
    """One setting: what it is, what it can be, how it is shown.

    :key: the name it is stored under.
    :default: its value when nobody chose one. None on an engine
        setting, whose default is the class attribute.
    :kind: 'int', 'float', 'bool', 'choice', 'line' (one line of text),
        'text' (several) or 'json' (a JSON object, typed as text).
    :label: the form row. Consecutive settings with the same ``row``
        share one, under that label.
    :title: the text of a check box, or the prefix of a spin box in a
        shared row.
    :minimum, maximum, step, decimals, suffix: of a spin box; ``zero``
        is what it shows instead of its minimum.
    :choices: ((value, text), ...), or a function that returns them.
    :placeholder: shown greyed out in an empty field; also a function.
    :height: of a text field, in pixels.
    :blank: an empty field is a value of its own, not the default.
    :advanced: hidden until asked for, unless it has been changed.
    """

    def __init__(self, key, default, kind, label='', title='', tooltip='',
                 minimum=0, maximum=999999, step=1, decimals=1, suffix='',
                 zero='', choices=(), placeholder='', height=60, row='',
                 blank=False, advanced=False):
        self.key = key
        self.default = default
        self.kind = kind
        self.label = label
        self.title = title
        self.tooltip = tooltip
        self.minimum = minimum
        self.maximum = maximum
        self.step = step
        self.decimals = decimals
        self.suffix = suffix
        self.zero = zero
        self._choices = choices
        self._placeholder = placeholder
        self.height = height
        self.row = row
        self.blank = blank
        self.advanced = advanced

    @property
    def choices(self):
        return self._choices() if callable(self._choices) else self._choices

    @property
    def placeholder(self):
        return self._placeholder() if callable(self._placeholder) \
            else self._placeholder

    def clean(self, value, default=None):
        """``value`` as this setting takes it, or the default when it is
        missing or is not one of its values: a configuration written by
        another version, or by hand, must not stop a run."""
        default = self.default if default is None else default
        if value is None:
            return default
        if self.kind == 'bool':
            return bool(value)
        if self.kind in ('int', 'float'):
            try:
                return int(value) if self.kind == 'int' else float(value)
            except (TypeError, ValueError):
                return default
        if self.kind == 'choice':
            return value if value in [item[0] for item in self.choices] \
                else default
        if isinstance(value, dict):  # 'json' typed into the file by hand
            return json.dumps(value)
        # An empty field means the default, so that a longer list or a
        # better prompt shipped later reaches whoever never wrote one.
        text = str(value).strip()
        return text if text or self.blank else default


def merged(settings, *changes):
    """``settings`` with each of ``changes`` in the place of the one that
    has its key, or at the end: how an engine adapts what it inherits."""
    changed = {setting.key: setting for setting in changes}
    result = [changed.pop(setting.key, setting) for setting in settings]
    return tuple(result) + tuple(
        setting for setting in changes if setting.key in changed)


def defaults_of(settings):
    return {setting.key: setting.default for setting in settings}


def changed_values(settings, values, default_of=None):
    """The ``values`` that are not the default. Only these are stored, so
    that a default improved by a later version reaches whoever left the
    setting alone."""
    changed = {}
    for setting in settings:
        if setting.key not in values:
            continue
        default = default_of(setting) if default_of else setting.default
        value = setting.clean(values[setting.key], default)
        if value != default:
            changed[setting.key] = value
    return changed


def _novel():
    # Asked for when a form is built: lib.novel reads its defaults here.
    from . import novel
    return novel


def dialogue_choices():
    return (
        ('auto', _('Follow the source')),
        *((key, convention['label']) for key, convention
          in _novel().DIALOGUE_CONVENTIONS.items()),
        ('off', _('Leave it to the model')))


CHUNKS = (
    # What a request for a translation looks like.
    #   'numbered' -> the system prompt, the numbered paragraphs, the
    #                 reply as JSON or with [N] markers. Default.
    #   'hy_mt'    -> the request Tencent documents for Hy-MT: no system
    #                 prompt, plain text, a short list of tasks.
    # On one chapter with Hy-MT3 30B the second took 39 minutes against
    # 91, and wrote "Thornton" where the first repeated the full name
    # of the glossary. Index-Translate gained nothing from a request of
    # its own, and has none here.
    Setting(
        'novel_request_format', 'numbered', 'choice',
        label=_('Request format'),
        choices=(
            ('numbered', _('Numbered paragraphs')),
            ('hy_mt', _('Hy-MT (plain text, no JSON)')),
        ),
        tooltip=_(
            'What a request for a translation looks like.\n\n'
            '"Numbered paragraphs" suits every general model: '
            'instructions, numbered paragraphs, and a reply that keeps '
            'the numbers.\n\n'
            '"Hy-MT" is the request Tencent documents for its translation '
            'models: no system prompt and no JSON, the text as it is and '
            'a few lines with the names, the forms of address and the '
            'dialogue marks it needs. Hy-MT3 30B took less than half the '
            'time with it. The paragraphs are paired by counting them; '
            'when the count is wrong the passage is asked for again in '
            'halves. Keep the chunks small: about 1000 tokens and 15 '
            'paragraphs.\n\n'
            'With it the translation prompt and the author brief do not '
            'reach the translator, and "Structured output" concerns only '
            'the summary and the glossary. Set "Model that reads the '
            'chapters" too: a model trained only to translate is poor at '
            'that part.')),
    # How many chunks of one chapter may be in flight at once. 1 is the
    # sequential pipeline. More sends the chunks of a chapter together,
    # each on its own copy of the engine, with the source text around
    # each chunk as context (the translated overlap needs the previous
    # chunk to be done). Chapters stay sequential whatever the value.
    Setting(
        'novel_parallel_chunks', 1, 'int',
        label=_('Chunks in flight at once'),
        minimum=1, maximum=16,
        tooltip=_(
            'How many chunks of one chapter may be in flight at once.\n\n'
            '1 by default: one request at a time, each chunk reading '
            'the translation of the previous one. More than 1 sends the '
            'chunks of a chapter together, each on its own copy of the '
            'engine, and a chapter of three chunks takes about as long '
            'as its longest one. The context around each chunk is then '
            'the source text before and after it (see the next row), '
            'because the translated overlap needs the previous chunk to '
            'be done. Chapters stay one after the other whatever the '
            'value: each depends on the summary of the one before. '
            'Providers apply their own limits on concurrent requests; '
            'a rate limit is waited out as usual.')),
    # Chunks in flight together are cut to about the same size: the
    # chapter takes as long as its longest chunk, and 3637 + 1945 + 674
    # tokens waits for the first while 2085 + 2085 + 2086 is done in
    # two thirds of the time. Sequential chunks are filled to the cap
    # instead, which is the fewest requests.
    Setting(
        'novel_balanced_chunks', True, 'bool',
        label=_('Chunks in flight'),
        title=_('Cut them to the same size'),
        tooltip=_(
            'When chunks are in flight together, cut the chapter into '
            'chunks of about the same size instead of filling each to '
            'the cap and leaving the remainder to the last.\n\n'
            'On by default. A chapter takes as long as its longest '
            'chunk: 3637 + 1945 + 674 tokens waits for the first while '
            'the third is done in a quarter of the time, 2085 + 2085 + '
            '2086 is done in two thirds of it. The number of chunks and '
            'the caps do not change. Sequential chunks are always filled '
            'to the cap, which is the fewest requests.')),
    # Sized for the context windows current models actually have,
    # but capped by what a model can *write* rather than read: the
    # reply is about as long as the chunk, and output limits are far
    # lower than context windows (8k-32k tokens on most models).
    # Seventy-five paragraphs is a comfortable answer for any of them.
    Setting(
        'novel_chunk_tokens', 16000, 'int',
        label=_('Max tokens per chunk'),
        minimum=1024, maximum=1000000, step=1024,
        tooltip=_(
            'Maximum estimated tokens per translation chunk. Together '
            'with "Max paragraphs per chunk" it forms a dual-cap: the '
            'chunk is closed as soon as either limit is reached.\n\n'
            'The limit that bites is not the context window but how much '
            'the model may write in one reply: it has to emit the whole '
            'chunk translated, which is as long as the chunk itself or '
            'longer. Recent hosted models allow 64k output tokens and up, '
            'while smaller and local ones often stop at 8k-16k and would '
            'truncate a large chunk mid-chapter.')),
    Setting(
        'novel_max_paragraphs_per_chunk', 50, 'int',
        label=_('Max paragraphs per chunk'),
        minimum=0, maximum=5000, step=10,
        tooltip=_(
            'Maximum number of paragraphs per translation chunk. '
            'The chunk is closed as soon as either the token budget or '
            'this paragraph cap is reached, whichever comes first.\n\n'
            'On a novel this is the cap that fires first, and it is the '
            'one that matters: the token budget above limits what the '
            'model has to read, but the translation costs about as much '
            'again to write, and a model that reads 200k tokens will '
            'only write 8k to 32k of them. Too many paragraphs in one '
            'chunk means a reply the model cannot finish, which arrives '
            'truncated. It also keeps the LLM from losing track of the '
            '[N] alignment markers when paragraphs are short (dialogue, '
            'TOC lists).\n\n'
            'Lower it to 40-80 for a small or local model, which loses '
            'markers well before a hosted one does. '
            'Set to 0 to disable and use only the token budget.')),
    # Cap the chunk budget with the longest reply the chosen model can
    # write, as its provider reports it (OpenRouter publishes the figure
    # for every model it proxies). Reading room and writing room have
    # nothing to do with each other -- context windows run to hundreds of
    # thousands of tokens, reply limits start at 4096 -- and a chunk the
    # model cannot finish is paid for twice.
    Setting(
        'novel_output_aware_chunking', True, 'bool',
        label=_('Chunk size against the reply limit'),
        title=_('Cap it with the model limit'),
        tooltip=_(
            'Never ask for a chunk longer than the model can answer.\n\n'
            'On by default. The token cap above says how much to send; '
            'it says nothing about how much the model is able to write '
            'back, and the two are unrelated -- context windows run to '
            'hundreds of thousands of tokens while reply limits start at '
            '4096. A chunk that cannot be finished is cut mid-answer and '
            'the lost paragraphs are asked for again, so the request is '
            'paid twice.\n\n'
            'The reply room is the lower of the limit the provider '
            'reported when the model was picked in the Model row above '
            '(known for engines that publish it, OpenRouter today) and '
            '"Reply room per chunk" below; a chunk carries about a 2.2th '
            'of it in source, the rest being what the translation and '
            'the JSON around it add. With neither figure, the cap above '
            'is used as it stands.')),
    # The most a translation request may ask the model to write, in
    # tokens, when the engine leaves the figure to the provider (0 on
    # OpenRouter means "not sent"). Left out, many providers apply 4096
    # and a chunk comes back cut at a third. Each chunk asks for twice
    # its own size plus room for the JSON, up to this. 0 sends nothing.
    Setting(
        'novel_reply_max_tokens', 16384, 'int',
        label=_('Reply room per chunk (tokens)'),
        minimum=0, maximum=1000000, step=1024,
        tooltip=_(
            'The most a translation request may ask the model to write, '
            'in tokens, on engines that otherwise leave the figure to the '
            'provider (OpenRouter with "max_tokens" at 0). Left out, many '
            'providers apply 4096 and a chunk comes back cut at a third. '
            'Each chunk asks for twice its own size plus room for the '
            'JSON, up to this cap and to what the model can write. 0 '
            'sends nothing.')),
    # What a chunk is shown of its surroundings: 'translated', the last
    # paragraphs of the previous chunk as the model rendered them (the
    # overlap above; sequential only), or 'source', the source text of
    # the paragraphs before and after it, which also shows what comes
    # next. Forced to 'source' when chunks are in flight together.
    Setting(
        'novel_chunk_context', 'translated', 'choice',
        label=_('Context around a chunk'),
        choices=(
            ('translated', _('The previous chunk, translated')),
            ('source', _('The source text before and after')),
        ),
        tooltip=_(
            'What a chunk is shown of its surroundings, for reading '
            'only.\n\n'
            '"The previous chunk, translated" is the default: the last '
            'paragraphs of the previous chunk as the model rendered '
            'them, which carries its choices of wording across the '
            'boundary. Sequential only. "The source text before and '
            'after" shows the source paragraphs around the chunk, so '
            'it needs nothing to have been translated yet and also '
            'shows what comes next; it is what chunks in flight '
            'together use, whatever is chosen here.')),
    Setting(
        'novel_overlap_paragraphs', 5, 'int',
        label=_('Overlap paragraphs'),
        minimum=0, maximum=50,
        tooltip=_(
            'Number of already-translated paragraphs from the previous '
            'chunk to replay as context for the next chunk. Similar to '
            'the sliding-window overlap used in RAG chunking, this '
            'preserves dialogue threads, pronoun referents and stylistic '
            'continuity across chunk boundaries. The overlap paragraphs '
            'are shown to the LLM as already-translated text (do NOT '
            'retranslate), so they consume some of the token budget but '
            'do not cause double translations.\n\n'
            'Recommended: 5 for most novels; up to 10 for dense narrative '
            'with long scenes. Set to 0 to disable overlap.')),
    # Source paragraphs shown before and after a chunk with 'source'.
    Setting(
        'novel_source_context_paragraphs', 5, 'int',
        label=_('Source context paragraphs'),
        minimum=0, maximum=30,
        tooltip=_(
            'How many source paragraphs before and after a chunk are '
            'shown as context, when the context is the source text.\n\n'
            '5 by default, each way. They are input tokens, the cheap '
            'kind: about a fifth more on a chunk of 50. 0 shows '
            'nothing.')),
    # Structured output policy for the novel translator.
    #   'auto'  -> use JSON structured output when the engine advertises
    #              support (see engines.genai.GenAI.structured_output_mode),
    #              otherwise fall back to text markers [N]. Default.
    #   'off'   -> always use text markers, even on capable engines.
    #   'force' -> always use JSON structured output, even on engines that
    #              don't advertise it
    Setting(
        'novel_structured_output', 'auto', 'choice',
        label=_('Structured output'),
        choices=(
            ('auto', _('Auto (recommended)')),
            ('off', _('Off (text markers [N])')),
            ('force', _('Force JSON on any engine')),
        ),
        tooltip=_(
            'How to format the LLM response for paragraph alignment.\n\n'
            '- Auto: use native JSON structured output when the engine '
            'supports it (OpenAI, Gemini, Ollama via OpenAI-compatible '
            'endpoint). Falls back to text markers [N] otherwise. '
            'Recommended.\n'
            '- Off: always use text markers [N]. Slightly less reliable '
            'above 60-80 paragraphs per chunk on medium models but '
            'works everywhere.\n'
            '- Force: always request JSON output, even from engines that '
            'do not advertise support. Useful for custom OpenAI-compatible '
            'endpoints (Ollama exotics, LM Studio, vLLM) that accept '
            '"response_format" but are not recognised by the plugin.\n\n'
            'Structured output removes the marker-dropping limit, but '
            'not the model\'s output limit: however the response is '
            'formatted, a chunk is only translatable if the model can '
            'write the whole reply. Raise "Max paragraphs per chunk" '
            'past 100 only if the log shows no truncated responses.')),
    # Ask the engine to keep the prompt prefix in its cache. Every chunk
    # of a chapter carries the same system prompt -- role, languages,
    # running summary and glossary -- and a prefix the provider already
    # holds is billed at a fraction of the price. Only engines with
    # explicit cache breakpoints (Claude) read this; the ones that cache
    # on their own are unaffected either way.
    Setting(
        'novel_prompt_cache', True, 'bool',
        label=_('Prompt prefix'),
        title=_('Ask the engine to cache it'),
        tooltip=_(
            'Ask the engine to keep the prompt prefix in its cache.\n\n'
            'On by default. Every chunk of a chapter is sent with the '
            'same system prompt -- role, languages, running summary and '
            'glossary -- and a prefix the provider already holds is '
            'billed at a fraction of the price.\n\n'
            'Only engines whose API needs an explicit cache breakpoint '
            '(Claude) read this. The ones that cache on their own '
            '(OpenAI, Gemini, DeepSeek, OpenRouter) do it either way.')),
)

CONTEXT = (
    # The model asked for everything that is not a translation: the
    # author brief, the summary, the glossary, the forms of address.
    # Empty, the one that translates. On the same server: the engine and
    # the keys are the preset's. The two settings after it hold for that
    # model only, since the preset's own are chosen for the translator.
    Setting(
        'novel_context_model', '', 'line', blank=True,
        label=_('Model that reads the chapters'),
        placeholder=_('The one that translates'),
        tooltip=_(
            'The model asked for the author brief, the summary, the '
            'glossary and the forms of address, by its name on the same '
            'server. Empty, the one that translates does it all.\n\n'
            'Meant for a translator that does nothing else, such as '
            'Hy-MT: a general model reads the chapter, and what it finds '
            'goes into the requests for the translation.')),
    Setting(
        'novel_context_effort', 'default', 'choice',
        label=_('Its reasoning'),
        choices=(
            ('default', _('Default')),
            ('none', 'none'), ('low', 'low'),
            ('medium', 'medium'), ('high', 'high'),
        ),
        tooltip=_(
            'How much the model that reads the chapters may think, sent '
            'as "reasoning_effort". Only with a model of its own in the '
            'row above, and in the place of "Reasoning on '
            'summary/glossary" below.\n\n'
            'Default sends what the preset says. On a chapter of a '
            'medieval novel Gemma 4 26B settled on the wrong polite form '
            'without reasoning and on the right one with "medium", for a '
            'minute and a half more.\n\n'
            'It is for the reports. Who is speaking, the marks and the '
            'choices of a second opinion are asked for without reasoning '
            'unless this is Default: there it took five times as long and '
            'changed nothing.')),
    Setting(
        'novel_context_temperature', 0.2, 'float',
        label=_('Its temperature'),
        maximum=2, step=0.1,
        tooltip=_(
            'The temperature of the model that reads the chapters. Only '
            'with a model of its own above. Low by default: a report '
            'wants what is on the page.')),
    Setting(
        'novel_read_first', False, 'bool',
        label=_('Before translating'),
        title=_('Read the whole book first'),
        tooltip=_(
            'Every chapter is read before the first one is translated, and '
            'the forms of address between the characters are judged once, '
            'on the whole book. Without it they are settled as the '
            'chapters are met, each knowing only the ones before.\n\n'
            'It costs two or three requests more for the book: the '
            'reports on the chapters are the ones asked for anyway, only '
            'earlier. The '
            'translation of a chapter still gets nothing of what the '
            'later ones reveal.\n\n'
            'Off, because the first page takes longer to come. With two '
            'models on a server that holds one at a time it also saves '
            'the switch at every chapter.')),
    Setting(
        'novel_find_speakers', False, 'bool',
        title=_('Find out who is speaking'),
        tooltip=_(
            'Before a chapter is translated, asks who speaks to whom in '
            'its lines of dialogue, and tells the translator next to the '
            'form of address of the two. A line of dialogue often names '
            'nobody, and in a language with more than one "you" the '
            'translator has to guess.\n\n'
            'It costs a request or more for each chapter. Off, because a '
            'large model works it out by itself.')),
    Setting(
        'novel_judge_model', '', 'line', blank=True,
        label=_('Model that judges'),
        placeholder=_('The one that reads the chapters'),
        tooltip=_(
            'The model asked who is speaking and, for a second opinion, '
            'which paragraphs are doubtful and which version is better. By '
            'its name on the same server; it takes the temperature of the '
            'model that reads the chapters.\n\n'
            'Empty, the model that reads the chapters does this too. They '
            'are two trades: of two models tried on the same chapter, the '
            'one that found twice as many mistranslated paragraphs was the '
            'one that left the two main characters out of the forms of '
            'address.')),
    Setting(
        'novel_context_tokens', 4000, 'int',
        label=_('Reserved for context (tokens)'),
        minimum=0, maximum=100000, step=256,
        tooltip=_(
            'How much room the running context (summaries + glossary) '
            'may take. It is both the size the context block is trimmed '
            'to and the amount held back from the chunk budget.\n\n'
            'The glossary sent with a chapter now holds only the names '
            'that chapter uses, so this no longer has to cover a '
            'glossary that grows with the book. Raise it if the log '
            'shows the oldest summaries being dropped sooner than you '
            'would like.')),
    Setting(
        'novel_summary_tokens', 600, 'int',
        label=_('Summary target size (tokens)'),
        minimum=50, maximum=5000, step=50,
        tooltip=_(
            'How long a chapter summary is expected to be. The value is '
            'reserved in the chunk budget, and it also bounds what gets '
            'stored: a summary longer than twice this size is truncated '
            'before being saved.\n\n'
            'A summary is re-read in the prompt of every chapter that '
            'follows, so a model that answers with the whole chapter '
            'instead of a few hundred words would otherwise fill the '
            'context budget for the rest of the book.')),
    # Length above which a chapter summary is truncated before being
    # stored. A summary is re-read in every later chapter's prompt, so a
    # model that answers with the whole chapter instead of 150-350 words
    # fills the context budget for the rest of the book. 0 derives the
    # limit from novel_summary_tokens (twice the target size).
    Setting(
        'novel_summary_max_chars', 0, 'int',
        label=_('Longest summary kept (chars)'),
        minimum=0, maximum=100000, step=500, zero=_('Twice the target'),
        tooltip=_(
            'Length above which a chapter summary is cut before it is '
            'stored. A summary is read again in the prompt of every '
            'later chapter, so one that runs on is paid for until the '
            'end of the book. 0, the default, allows twice the target '
            'size above.')),
    # Characters of chapter text handed to the summary and glossary
    # calls, for the source and for the translation each. Their prompts
    # open with the head of the chapter, where the characters and the
    # setting are introduced; a whole chapter would cost input tokens
    # the answer does not need. At 60000 a chapter's call was measured
    # at 30000 tokens of input, every chapter; 40000 keeps the whole of
    # most chapters and a third off the rest.
    Setting(
        'novel_summary_input_max_chars', 40000, 'int',
        label=_('Chapter text for the summary (chars)'),
        minimum=0, maximum=1000000, step=5000,
        tooltip=_(
            'How much of the chapter the report on it reads (summary, '
            'glossary, forms of address), in characters, counted from '
            'the top. The '
            'opening of a chapter is where its characters and setting '
            'are introduced; sending the whole chapter costs input tokens '
            'the answer does not need. 0 sends it whole.')),
    Setting(
        'novel_glossary_max_entries', 500, 'int',
        label=_('Glossary max entries'),
        minimum=10, maximum=5000, step=10,
        tooltip=_(
            'How many names the glossary of a book may hold. Past it the '
            'oldest entries make room for the new ones.')),
    # How many new glossary entries one chapter may add. Said in the
    # request, enforced by the JSON schema where the server honours it,
    # and cut by the parser regardless: told "at most forty", a model
    # listed ninety-eight on a crowded chapter and hit the reply cap.
    Setting(
        'novel_glossary_chapter_max_entries', 50, 'int',
        label=_('New glossary entries per chapter'),
        minimum=1, maximum=500, step=10,
        tooltip=_(
            'How many new glossary entries one chapter may add.\n\n'
            '50 by default. The request states it as a hard limit, the '
            'JSON schema enforces it where the server honours schemas, '
            'and a longer list is cut to it anyway. Told "at most '
            'forty" in prose, a model listed ninety-eight names on a '
            'crowded chapter and ran into the reply cap.')),
    # Prompts carry only the glossary entries the chapter at hand
    # mentions, capped to this many. A glossary that keeps growing
    # otherwise ends up costing input tokens on every request and, in
    # the extraction call, invites the model to copy the list of names
    # it was told to skip back as new entries.
    Setting(
        'novel_glossary_relevant_only', True, 'bool',
        label=_('Glossary sent to the model'),
        title=_('Only what the chapter uses'),
        tooltip=_(
            'Send the model only the glossary entries whose name appears '
            'in the chapter being translated, instead of the whole '
            'glossary.\n\n'
            'On by default. A glossary keeps growing while a chapter '
            'keeps needing the same handful of names: the entries a '
            'chapter never mentions cannot be mistranslated in it, and '
            'listing them costs input tokens on every request. In the '
            'entity extraction call they cost more than that, since a '
            'model handed hundreds of names to skip has been observed '
            'copying the whole list back as new entries.')),
    Setting(
        'novel_glossary_prompt_max_entries', 150, 'int',
        label=_('Glossary entries per prompt'),
        minimum=0, maximum=5000, step=10,
        tooltip=_(
            'Never put more than this many glossary entries in a single '
            'prompt, keeping the most recently learned ones. Applied '
            'after the filter above. Set to 0 for no limit.')),
    # Hard cap on what the summary and glossary calls may write. Both
    # answers are short by nature, but a model that starts repeating
    # itself only stops at its own output limit: one glossary call was
    # measured writing 131072 tokens over eight minutes. 8000 leaves
    # room for a long summary and fifty entries with their notes; 4000
    # cut a crowded chapter short. 0 disables it.
    Setting(
        'novel_context_max_tokens', 8000, 'int',
        label=_('Summary/glossary reply cap (tokens)'),
        minimum=0, maximum=200000, step=500,
        tooltip=_(
            'Hard limit on the length of the summary and glossary '
            'replies. Both are short by nature, but nothing in the '
            'request says so, and a model that starts repeating itself '
            'stops only at its own output limit: one glossary call was '
            'measured writing 131072 tokens over eight minutes, '
            're-listing names it had been told to skip.\n\n'
            '8000 by default: room for a long summary and fifty entries '
            'with their notes. 4000 cut a crowded chapter short. Only '
            'engines with a max tokens setting are affected, and a '
            'tighter limit you set yourself is left alone. Set to 0 to '
            'send no limit at all.')),
    # Whether the summary and glossary calls may spend reasoning tokens.
    # Off by default: neither task is a reasoning task, and on a measured
    # chapter the glossary call spent three quarters of its output on
    # deliberation. Only ever turns an engine's reasoning down, never on.
    Setting(
        'novel_context_reasoning', False, 'bool',
        label=_('Reasoning on summary/glossary'),
        title=_('Allow'),
        tooltip=_(
            'Let the model think before writing the chapter summary and '
            'the glossary. Off by default: neither is a reasoning task, '
            'and on a measured chapter the glossary call spent three '
            'quarters of its billed output deliberating before listing a '
            'handful of proper nouns.\n\n'
            'This only ever turns an engine\'s reasoning down for those '
            'two calls, never on, and never touches the translation '
            'itself: the engine keeps whatever the Model section says.')),
)

REPLIES = (
    # Check the translations of a reply against their paragraphs before
    # keeping them -- an ellipsis in place of text, placeholders unlike
    # the source, the same text under two numbers, dialogue where the
    # source has none, a length out of proportion -- and ask again for
    # the ones that fail. The number a model puts on a translation is
    # the only thing that pairs it with its paragraph, and a model that
    # skips one paragraph and numbers on from there files everything
    # after it under the wrong number.
    Setting(
        'novel_verify_alignment', True, 'bool',
        label=_('Translations that come back'),
        title=_('Check them against the source'),
        tooltip=_(
            'Check every translation that comes back against its '
            'paragraph before keeping it, and ask again for the ones '
            'that cannot be right.\n\n'
            'On by default. The number the model puts on a translation '
            'is the only thing that pairs it with its paragraph, and a '
            'model that skips one paragraph and numbers on from there '
            'files everything after it under the wrong number, with '
            'nothing in the reply to show for it. The checks cost no '
            'request: an ellipsis in place of text, placeholders unlike '
            'the source, the same text under two numbers, a line that '
            'opens as dialogue where the source does not, a length out '
            'of proportion with the rest of the reply. A paragraph set '
            'aside for one of the milder signs is kept when it comes '
            'back the same way a second time: an unusual paragraph '
            'looks like that too.')),
    # A reply whose numbers slipped -- the model skipped a paragraph and
    # numbered on -- is read as it was meant instead of asked for again,
    # when the translations make sense one or more places further on and
    # nowhere else. Logged as a warning either way: it means the model or
    # the provider loses count at this chunk size.
    Setting(
        'novel_realign_shifted_replies', True, 'bool',
        label=_('Replies whose numbers slipped'),
        title=_('Read them as they were meant'),
        tooltip=_(
            'When the numbers of a reply slipped -- the model skipped a '
            'paragraph and numbered on from there -- move the '
            'translations back under their paragraph instead of asking '
            'for them again.\n\n'
            'On by default. A translation is moved only when it fails '
            'the checks where it stands, passes them a few places '
            'further on, and the next ones do too: one odd paragraph '
            'moves nothing. It is logged as a warning either way, '
            'because it means the model or the provider loses count at '
            'this chunk size, and the report says how often it '
            'happened.')),
    # A retry asks for the missing paragraphs in two halves rather than
    # all at once: what the model could not manage at one size it seldom
    # manages again at the same size.
    Setting(
        'novel_retry_split', True, 'bool',
        label=_('Retries'),
        title=_('Ask for them in two halves'),
        tooltip=_(
            'A retry asks for the paragraphs that are still missing in '
            'two requests of half the size rather than one of the same '
            'size as the request that failed.\n\n'
            'On by default. What a model could not manage at one size '
            'it seldom manages again at the same size: a chunk of 75 '
            'that came back with 65 missing used to be asked for again '
            'twice at 65 before the chapter-level pass in smaller '
            'chunks.')),
    # How many unreliable replies (shifted numbers, less than half of
    # what was asked) a provider may give before the engine is told not
    # to route to it for the rest of the run. 0 never excludes anyone.
    # Only engines that route between providers (OpenRouter) act on it,
    # and only for the run: the setting on disk is not touched.
    Setting(
        'novel_provider_failures_before_exclusion', 2, 'int',
        label=_('Provider failures before exclusion'),
        minimum=0, maximum=50,
        tooltip=_(
            'How many unreliable replies -- slipped numbers, or less '
            'than half of what was asked -- a provider may give before '
            'the engine is told not to route to it for the rest of the '
            'run.\n\n'
            '2 by default. Only engines that route between providers '
            '(OpenRouter) act on it, and only for the run: the '
            '"Provider: ignore" setting on disk is not touched, because '
            'a provider unreliable with one model today is not '
            'unreliable with every model always. 0 never excludes '
            'anyone; the report still names the providers that '
            'misbehaved.')),
    # How long a rate-limited request may be waited out, in seconds,
    # before it counts as a failure. A 429 says "not now", not
    # "never": the attempts used to be spent in a second on a provider
    # that asked for one second of patience. 0 treats it as an error.
    Setting(
        'novel_rate_limit_max_wait', 600, 'int',
        label=_('Wait out rate limits for (seconds)'),
        minimum=0, maximum=86400, step=60,
        tooltip=_(
            'How long a request refused for the moment (HTTP 429, a '
            'provider at capacity) may be waited out, in seconds, before '
            'it counts as a failed attempt. The wait follows what the '
            'provider asks and grows a little each time. 0 treats a rate '
            'limit like any other error.')),
    # How many characters of a reply that covered fewer paragraphs than
    # asked go into the log, so what the model did instead can be seen.
    # 0 logs the count only.
    Setting(
        'novel_log_reply_excerpt', 300, 'int',
        label=_('Reply excerpt in the log'),
        minimum=0, maximum=5000, step=100,
        tooltip=_(
            'How many characters of a reply that covered fewer '
            'paragraphs than asked go into the log.\n\n'
            '300 by default. The log otherwise shows how small the '
            'reply was and nothing of what the model wrote instead, '
            'which is what tells a refusal from a reply cut short or '
            'from a model that numbered the paragraphs its own way. '
            '0 logs the count only.')),
)

AUTHOR = (
    # Research once per book, before the first chapter, how its author
    # writes, and repeat the answer in the prompt of every chapter. A
    # chapter is translated by requests that know the story so far but
    # nothing about the manner it was told in, and the result drifts
    # towards neutral prose.
    #   'model' -> ask the model what it knows of the author's prose.
    #              Default. (A web search used to be an option: the
    #              pages it found were about the plot of other books,
    #              and the model declined or placed the book in the
    #              wrong century. 'auto' from then reads as 'model'.)
    #   'off'   -> do not ask at all.
    Setting(
        'novel_author_style', 'model', 'choice',
        label=_('How the author writes'),
        choices=(
            ('model', _('Ask the model')),
            ('off', _('Do not ask')),
        ),
        tooltip=_(
            'Before the first chapter, ask the model once how this '
            'author writes, in the series this book belongs to: the '
            'narrator, the voices of the recurring characters, the '
            'humour, the oaths, titles and forms of address, and what '
            'they call for in the target language. The answer is '
            'repeated in the prompt of every chapter so the translation '
            'keeps the author\'s manner instead of drifting into neutral '
            'prose.\n\n'
            'The brief says how the forms of address of the target '
            'language fit the book; which form each pair of characters '
            'uses is settled chapter by chapter, by the report that '
            'reads it ("Forms of address").\n\n'
            'It costs one small request per book. The model is told to '
            'leave out the plot, and whatever it cannot state with '
            'confidence, rather than fill the brief with what fits any '
            'writer of the genre. An answer that admits it knows nothing '
            'about the author is discarded rather than used.\n\n'
            'The book needs an author in its calibre metadata. The brief '
            'is stored with the summaries, so it is paid for once and '
            'reused when you resume; "Reset context" in the translation '
            'window discards it.\n\n'
            'The Author tab of the translation window can take a brief '
            'of your own, or correct the model\'s, before the '
            'translation starts or while it is stopped. A brief there is '
            'always used, even with "Do not ask", and the model is then '
            'not asked.')),
    # Before the brief, ask the model whether it knows the author at
    # all: one small request. Asked for a brief on an invented name, a
    # model wrote a confident one; asked first whether it can name real
    # books by that name, the same model says no.
    Setting(
        'novel_author_check', True, 'bool',
        label=_('The author'),
        title=_('Ask first whether it knows them'),
        tooltip=_(
            'Before asking for the brief, ask the model whether it can '
            'name real books by this author, and give up on the brief '
            'when it cannot.\n\n'
            'On by default. It costs one small request. Asked for a '
            'brief on an invented name, a model wrote a confident one '
            'about nobody; asked first whether it knows the author, the '
            'same model said no. The titles it names go into the request '
            'for the brief, which keeps it about this author and not '
            'another of the same name.')),
    # Words of the book sent with the request for the brief, half from
    # its opening and half from its middle; 0 sends none. Given only the
    # title, models put a book in the wrong one of its author's series;
    # given the names and the period of the text, they placed it right.
    Setting(
        'novel_author_excerpt_words', 2000, 'int',
        label=_('Book text for the brief'),
        minimum=0, maximum=20000, step=500,
        suffix=_(' words'), zero=_('None'),
        tooltip=_(
            'How much of the book goes with the request for the author '
            'brief: half from its opening, where the historical note and '
            'the list of characters usually are, half from its middle. '
            '0 sends none.\n\n'
            'The default of 2000 words is about 3000 tokens, once per '
            'book. Asked with the title alone, models placed a book in '
            'the wrong one of its author\'s series, or described another '
            'writer\'s detective. With the text in front of them they '
            'named the right series from its names and its period, and '
            'based the brief on its actual prose.')),
)

PROMPT = (
    Setting(
        'novel_translation_prompt', None, 'text',
        label=_('Translation prompt'),
        height=200,
        placeholder=lambda: _novel().DEFAULT_NOVEL_TRANSLATION_PROMPT,
        tooltip=_(
            'The system prompt of every chunk. Leave it empty to use the '
            'shipped one, shown greyed out.\n\n'
            'Write it in plain prose: no placeholder is required. The '
            'languages and the running summary and glossary are added on '
            'their own when you do not mention them. Should you want to '
            'place them yourself, <slang> and <tlang> are the languages '
            'and {context} is the summary and glossary block, which is '
            'best kept last so the rest of the prompt stays reusable '
            'from the provider cache chapter after chapter.')),
    Setting(
        'novel_plain_style',
        'the prose of a novel published in <tlang>: natural, idiomatic, '
        'faithful to the tone of the original', 'line',
        label=_('Style, with the Hy-MT request'),
        tooltip=_(
            'The one line on style that goes with the Hy-MT request, '
            'which has no system prompt. A few words on the period and '
            'the tone do more than a long text. The polite form can be '
            'said here too, for whoever the chapter report does not '
            'list. <tlang> is the language of the translation.')),
)

CHAPTERS = (
    Setting(
        'novel_chapter_source', 'toc_level_1', 'choice',
        label=_('Chapter detection'),
        choices=(
            ('toc_level_1', _('Table of Contents (level 1)')),
            ('toc_level_2', _('Table of Contents (level 2)')),
            ('xhtml_file', _('One XHTML file per chapter')),
        ),
        tooltip=_(
            'How to detect chapter boundaries.\n\n'
            '- TOC level 1: use the top-level Table of Contents entries as '
            'chapter boundaries. Best for single-book EPUBs.\n'
            '- TOC level 2: use the second-level TOC entries (sub-chapters). '
            'Recommended for multi-book anthologies (e.g. a complete series '
            'in one EPUB) where level 1 maps each full novel to a single '
            '"chapter". Level 2 maps individual chapters, giving the LLM '
            'the correct chapter title and preventing front-matter pages '
            '(Cover, Titlepage) from polluting the first translation chunk.\n'
            '- One XHTML file: each XHTML file in the spine becomes one '
            'chapter. Useful when the TOC is missing or unreliable.')),
    # Pages whose total non-ignored text (in chars) is below this threshold
    # are treated as front/back matter (Cover, Titlepage, decorative pages)
    # and excluded from chapter narrative content. Set to 0 to disable.
    Setting(
        'novel_front_matter_min_chars', 100, 'int',
        label=_('Skip front matter under (chars)'),
        minimum=0, maximum=5000, step=50,
        tooltip=_(
            'XHTML pages whose total text content is shorter than this '
            'many characters are treated as front/back matter (Cover, '
            'Titlepage, decorative pages) and excluded from chapter '
            'narrative content. Their paragraphs are still translated by '
            'the auxiliary pipeline (metadata/TOC titles).\n\n'
            'A typical Titlepage in a multi-book anthology contains only '
            'the book title as a single heading (~25 chars) -- well below '
            'the default of 100. Set to 0 to include all pages.')),
    # Words a chapter title carries when the chapter is not part of the
    # story: it is translated, but no summary or glossary is asked for
    # it. Comma-separated, matched as whole words, case-insensitive.
    # None means the shipped list (see lib.novel.FRONT_MATTER_TITLES).
    Setting(
        'novel_front_matter_titles', None, 'line',
        label=_('Front matter by title'),
        placeholder=lambda: _novel().FRONT_MATTER_TITLES,
        tooltip=_(
            'Words a chapter title carries when the chapter is not part '
            'of the story: it is translated, but no summary or glossary '
            'is asked for it. Comma-separated, matched as whole words, '
            'case-insensitive.\n\n'
            'The shipped list is shown greyed out and used when the '
            'field is empty. A copyright page, a list of the author\'s '
            'other books, the praise page each used to cost one request '
            'to be told they are not part of the story.')),
    # Words a chapter title carries when the chapter stays in its
    # original language, such as the list of the author's other books.
    # None means the shipped list (see lib.novel.UNTRANSLATED_TITLES).
    Setting(
        'novel_untranslated_titles', None, 'line',
        label=_('Kept in the original language'),
        placeholder=lambda: _novel().UNTRANSLATED_TITLES,
        tooltip=_(
            'Words a chapter title carries when the chapter stays in '
            'its original language. Comma-separated, matched as whole '
            'words, case-insensitive.\n\n'
            'The shipped list is shown greyed out and used when the '
            'field is empty. The list of the author\'s other books is a '
            'list of titles the reader will look for as they were '
            'published; translated, it names books that do not exist.')),
)

STORY = (
    # Settle, in the report on each chapter, how its characters address
    # each other where the target language has more than one way to
    # (tu and Lei, du and Sie, levels of politeness): one form per
    # speaker and listener, kept for the whole book unless the story
    # changes it, and stated in every request. Chunks translated apart
    # otherwise each choose their own.
    Setting(
        'novel_address_forms', True, 'bool',
        label=_('Forms of address'),
        title=_('Settle per pair of characters'),
        tooltip=_(
            'Where the target language has more than one way to address '
            'someone -- tu and Lei, du and Sie, tu and vous, levels of '
            'politeness -- the report on each chapter, asked before it '
            'is translated, settles the form each character uses with '
            'each other character who speaks in it, and every request '
            'is told to follow it.\n\n'
            'On by default. The chunks of a chapter are translated '
            'apart, several at once, and without it each chose its own: '
            'two friends switched from "tu" to "voi" and back within a '
            'page. The first form settled for a pair holds for the whole '
            'book; the model may change it only when the story does -- '
            'one offers the other the familiar form, they marry -- and '
            'the log says so. A language that addresses everyone alike '
            'gets nothing added.\n\n'
            'The Address tab of the translation window shows the forms '
            'settled and takes corrections, between runs.')),
    # Keep the summary and the glossary only for chapters that belong
    # to the story. The model that summarises a chapter says whether it
    # is one; a copyright page, a list of the author's other books, a
    # preface or a note would otherwise be carried into every later
    # prompt as if it were plot.
    Setting(
        'novel_context_narrative_only', True, 'bool',
        label=_('Summary and glossary of'),
        title=_('Story chapters only'),
        tooltip=_(
            'Keep the summary and the glossary only for chapters that '
            'belong to the story. The model that summarises a chapter '
            'is asked whether the chapter is part of the story at all; '
            'a copyright page, a list of the author\'s other books, a '
            'preface, an afterword or a note then gets no summary and '
            'no glossary entries.\n\n'
            'On by default: a summary of the copyright page was carried '
            'into every later prompt as if it were plot. Turn it off to '
            'keep a summary of everything.')),
    # Chapters with fewer translated characters than this threshold are
    # translated normally but skip the summary + glossary extraction
    # LLM calls. Typical target: front/back matter (Copyright, Table of
    # Contents, About the Author, ...) which is not narrative content.
    Setting(
        'novel_min_chars_for_context', 300, 'int',
        label=_('Skip context under (chars)'),
        minimum=0, maximum=100000, step=50,
        tooltip=_(
            'Chapters shorter than this many characters skip the report '
            'on them (summary, glossary, forms of address). Useful to '
            'avoid wasting time on Copyright, Table of Contents, About '
            'the Author, etc. Set to 0 to always run summary/glossary.')),
    # Skip the report on the last chapter. Its summary is read by
    # nobody, but its names and forms of address keep its own chunks
    # consistent: off by default, one request per book.
    Setting(
        'novel_skip_context_last_chapter', False, 'bool',
        label=_('Context of the last chapter'),
        title=_('Skip'),
        tooltip=_(
            'Do not ask for the report on the last chapter: its summary, '
            'its new names, its forms of address.\n\n'
            'Off by default. The report is asked before the chapter is '
            'translated, and the names and forms of address it settles '
            'keep the chunks of the chapter agreeing with one another; '
            'only the summary is never read. Skipping it saves one '
            'request per book.')),
)

DIALOGUE = (
    # How direct speech is punctuated. 'auto' reads it off the source,
    # chapter by chapter, and states the answer in every request; a key
    # of lib.novel.DIALOGUE_CONVENTIONS prescribes that convention;
    # 'off' leaves the choice to the model, which is how the same book
    # came back with guillemets in one chapter and quotation marks in
    # the next. A rule typed in novel_dialogue_rules replaces either.
    Setting(
        'novel_dialogue_convention', 'auto', 'choice',
        label=_('Dialogue punctuation'),
        choices=dialogue_choices,
        tooltip=_(
            'How direct speech is punctuated. A chapter is translated by '
            'several independent requests and none of them can see what '
            'the others chose, so a model left to itself opens one '
            'chapter with guillemets and the next with quotation '
            'marks.\n\n'
            '"Follow the source" reads the marks off the book, chapter '
            'by chapter, and goes with what most chapters use -- it '
            'costs nothing, the text is already here -- and states the '
            'answer in every request. Pick a convention instead when the '
            'source is inconsistent or you want the translation to use '
            'another one. Fill the field below to prescribe a rule of '
            'your own in words.')),
    Setting(
        'novel_dialogue_rules', None, 'text',
        label=_('Dialogue rule'),
        height=60,
        placeholder=_(
            'Empty: read the convention off the source text.'),
        tooltip=_(
            'Your own rule for punctuating dialogue, in the language of '
            'the prompt, added to every request instead of the one read '
            'off the source. For example: Mark direct speech with '
            '« guillemets » and a quotation inside it with '
            'double quotation marks.')),
)

PARAGRAPHS = (
    # Keep the paragraphs the cache already holds instead of translating
    # them again. Progress only advances at the end of a chapter while
    # translations are stored after every chunk, so a run cancelled at
    # chunk 7 of 9 would otherwise pay for those seven chunks twice.
    Setting(
        'novel_reuse_translated_paragraphs', True, 'bool',
        label=_('Paragraphs already translated'),
        title=_('Keep'),
        tooltip=_(
            'Keep the paragraphs already translated in the cache instead '
            'of sending them to the model again.\n\n'
            'On by default. Translations are written after every chunk '
            'while the chapter counter only moves once a chapter is '
            'over, so a run cancelled at chunk 7 of 9 pays for those '
            'seven chunks a second time when it resumes. Turn it off to '
            'translate every pending chapter from scratch.')),
    # What to do with paragraphs the model never returned, after the
    # retries inside a chunk and one more pass in smaller chunks.
    #   'stop'     -> end the run with the chapter unfinished; a resume
    #                 asks for exactly those paragraphs again. Default.
    #   'continue' -> log them and go on to the next chapter; they keep
    #                 their source text and nothing comes back for them.
    Setting(
        'novel_on_missing_paragraphs', 'stop', 'choice',
        label=_('Paragraphs the model never returns'),
        choices=(
            ('stop', _('Stop, so a resume asks again')),
            ('continue', _('Skip them and go on')),
        ),
        tooltip=_(
            'What to do with paragraphs the model never returns, once '
            'the retries inside a chunk and one more pass in smaller '
            'chunks have all been tried.\n\n'
            'Stop leaves the chapter unfinished, so its progress is not '
            'recorded and a resume asks for exactly those paragraphs '
            'again. Skip logs them and goes on to the next chapter: they '
            'keep their source text in the output, and nothing comes '
            'back for them later.')),
)

# Another model for the paragraphs the first one is least sure of (see
# ``lib.novel.second``). On the same server, as the model that reads the
# chapters.
SECOND = (
    Setting(
        'novel_second_model', '', 'line', blank=True,
        label=_('Second model'),
        placeholder=_('None'),
        tooltip=_(
            'When a chapter is done, the paragraphs that look least '
            'certain are translated again by this model, and the model '
            'that reads the chapters picks the better of the two '
            'versions. By its name on the same server. Empty, every '
            'paragraph keeps its first translation.\n\n'
            'Meant for two translators of different make, which seldom '
            'make the same mistakes. A second model that is more accurate '
            'and too slow for a whole book is the case it was made for.')),
    Setting(
        'novel_second_format', 'numbered', 'choice',
        label=_('Its request format'),
        choices=(
            ('numbered', _('Numbered paragraphs')),
            ('hy_mt', _('Hy-MT (plain text, no JSON)')),
        ),
        tooltip=_(
            'What a request to the second model looks like: see "Request '
            'format" among the chunks.')),
    Setting(
        'novel_second_temperature', 0.3, 'float',
        label=_('Its temperature'),
        maximum=2, step=0.1,
        tooltip=_(
            'The temperature of the second model. Its other parameters '
            'are the ones of the preset.')),
    Setting(
        'novel_second_share', 25, 'int',
        label=_('At most (% of the chapter)'),
        minimum=1, maximum=100, step=5,
        tooltip=_(
            'How much of a chapter may go to the second model, the most '
            'doubtful paragraphs first. It is what the second opinion '
            'costs: with 25 a model three times as slow as the first adds '
            'three quarters to the time. With 100 every paragraph is '
            'translated twice.')),
    Setting(
        'novel_second_pick', 'reader', 'choice',
        label=_('Chosen by'),
        choices=(
            ('reader', _('The model that judges')),
            ('confidence', _('How sure the translator was of its words')),
        ),
        tooltip=_(
            'How the doubtful paragraphs are found.\n\n'
            'The first way has the model that judges go '
            'through the translation and give a mark to each paragraph. '
            'It finds more of the mistakes, the better the reader the '
            'more.\n\n'
            'The second way asks the server for the probability of each '
            'word ("logprobs") while it translates, and costs nothing, '
            'but a mistake is often made with confidence. Not every '
            'server gives it: where it does not, the first way is used.')),
)

# What the settings window shows, section by section: (heading, settings).
PRESET_SECTIONS = (
    (_('Chunks'), CHUNKS),
    (_('Summary and glossary'), CONTEXT),
    (_('Second opinion'), SECOND),
    (_('Replies and retries'), REPLIES),
    (_('Author brief'), AUTHOR),
    (_('Prompt'), PROMPT),
)
GENERAL_SECTIONS = (
    (_('Chapters'), CHAPTERS),
    (_('What the book carries along'), STORY),
    (_('Dialogue'), DIALOGUE),
    (_('Paragraphs'), PARAGRAPHS),
)

PRESET_SETTINGS = CHUNKS + CONTEXT + SECOND + REPLIES + AUTHOR + PROMPT
GENERAL_SETTINGS = CHAPTERS + STORY + DIALOGUE + PARAGRAPHS
PIPELINE_SETTINGS = {
    setting.key: setting for setting in PRESET_SETTINGS + GENERAL_SETTINGS}
