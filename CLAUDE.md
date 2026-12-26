# Novel Translator -- notes for Claude

A calibre plugin that translates a novel chapter by chapter with a
language model, keeping a running summary and glossary. Forked from
bookfere's Ebook-Translator-Calibre-Plugin; the chapter-by-chapter
pipeline originated in upstream PR #590 by BiG86. Those two credits stay
in the README and the About dialog; no other upstream branding, links or
legacy modes come back. The plugin does one thing, so nothing in it is
called "Novel Mode": there is no other mode for it to be set against.

## Every editing session ends with a rebuilt, installed package

The user runs the plugin from the zip installed in calibre, not from the
working tree. A session that changes the plugin is not finished until:

1. `tests/run_tests.sh` passes;
2. `./build_plugin.sh` has rebuilt `../novel-translator_vX.Y.Z.zip`;
3. the zip is installed into the flatpak calibre, with calibre closed
   (`pgrep -af calibre` first):
   `flatpak run --command=calibre-customize com.calibre_ebook.calibre -a ../novel-translator_vX.Y.Z.zip`
4. the final message says so, with the version.

When the version changes, bump `__init__.py` (`version = (X, Y, Z)`), the
install line in README.md and the section title in CHANGELOG.md together,
and remove the previous zip from the parent directory.

## Rules of the code

- Everything configurable, with a default that needs no configuration. A
  setting is declared once, as a `Setting` in `lib/settings.py` with a
  tooltip saying why the default is what it is: in a preset section when
  its right value depends on the model or its server, in a general one
  when it depends on the book or on taste. The widget, the storage and the
  default all come from there; `lib/novel/options.py` reads it through
  `NovelTranslator._cfg`. An engine's knob is a class attribute (its
  default) plus a `Setting` in the engine's `settings`.
- A preset (`lib/presets.py`) is complete and independent: no inheritance
  between presets, no ceiling applied behind the user's back. A model that
  needs figures of its own is a `StartingPoint`, whose figures become
  ordinary settings of the preset made from it. Only what differs from the
  default is stored. API keys are stored per server, never in a preset.
- `get_config()` converts a file written by an older version
  (`lib/upgrade.py`). Deleting a key from calibre's `JSONConfig` writes
  the file at once: the settings window works on a copy.
- Chapters are translated one after the other, always: each depends on
  the summary and glossary of the one before, and the summary/glossary
  calls are never concurrent. Chunks inside a chapter may be in flight
  together only through `novel_parallel_chunks` (default 1); then each
  runs on a clone of the translator with its own engine copy (engines
  swap prompt, body builder and reply facts per request), the context
  around a chunk is the source text and not the translated overlap, and
  cache writes stay on the worker's own thread. Do not raise the default.
- With `novel_read_first` the reports are all made before the first
  chapter is translated (`lib/novel/reading.py`). They are gathered in a
  context of their own and kept by chapter: nothing of a later chapter may
  reach the translation of an earlier one except a form of address, whose
  length is checked. Asking the model to be discreet is not enough.
- Nothing the pipeline finds out waits for the user to confirm it: names,
  forms and doubtful paragraphs are settled by the models and can be
  corrected afterwards.
- A server may lack a feature (`logprobs`, JSON schema): whatever uses one
  has another way when it is not there. No model's name decides what the
  code does; a model with needs of its own is a starting point.
- The model's reply carries the translation keyed by its paragraph
  number, never the source text echoed back.
- A book has any number of translations, each a cache of its own whose
  id is unique to it (`lib/book_translations.py`): the cache records the
  book, the engine, the model and the service tier, and those, not the
  preset's, are what a run of that translation uses. Everything else comes
  from the preset it records, read again at every run. Nothing may work a
  cache id out from the book again, except to recognise a cache written
  before 1.3.
- OpenRouter is the primary engine: the default, listed first, the one new
  features are designed against. Other OpenAI-compatible providers are
  entries of `OPENAI_PROVIDERS`, not engine classes.
- `lib/novel/`, `engines/` and the rest of `lib/` run without calibre too:
  what they take from it comes from `lib/host.py`, which has a plain
  Python version of each. `lib/book.py` prepares a book and translates it
  from beginning to end, for the window, the conversion and a program
  outside calibre alike: what all three need goes there. Only
  `lib/conversion.py` and the windows import calibre. A program that uses
  the translation puts the working tree on `sys.path` as a package named
  `novel_translator`.
- The pipeline is the package `lib/novel/`. `NovelTranslator` is one object
  made of several classes, a module each (its `__init__.py` says which does
  what); a new step goes in the module of its kind, not in `translator.py`.
  The rest of the plugin imports from `lib.novel`, the tests from the
  module that holds the function.
- Text sent to the model is wrapped in `model_text()`, user-facing text in
  `_()`.
- `server/` is the service without calibre and the tool of Open WebUI. It
  is not in the plugin's archive and nothing in the plugin imports it. It
  knows no model and no machine: they are in its `config.json`, which is
  not committed.

## Tests

`tests/run_tests.sh` runs the suite with the flatpak calibre; a file name
and a method pattern narrow it (`tests/run_tests.sh test_novel.py chunk`).
The tests have a configuration and a cache directory of their own;
`tests/test_windows.py` drives the windows offscreen and takes a small
book from the dialog to the EPUB.
`tests/run_tests.sh --live` also sends five paragraphs to the engine
configured in calibre, with the user's key: only on request.
