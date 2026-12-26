# Novel Translator

![Novel Translator](images/logo.png)

A calibre plugin that translates a novel with a language model, chapter by
chapter, and keeps the model informed about the book as it goes: a running
summary of the story so far, a glossary of the names it has met, a brief on
how the author writes. The result reads like one book translated by one
translator, not like a thousand paragraphs translated by a thousand.

It talks to [OpenRouter](https://openrouter.ai) out of the box, and to any
provider that speaks the OpenAI chat API, to Claude and to Gemini.

---

## How it works

**Chapter by chapter, in order.** The book is split into chapters from its
table of contents (level 1, level 2 for anthologies whose level-1 entry is a
whole novel, or one XHTML file per chapter). Chapters are translated one
after the other, never in parallel, because each one is translated with
what the previous ones taught.

**A running summary and a dynamic glossary.** Before every chapter is
translated, one request reads its source and asks for a summary of it and
for the new names it introduces: characters, places, objects, how each is
to be translated. The names are in the prompt of every chunk of the
chapter itself, and summary and names are carried into the chapters that
follow, so names, register and terminology stay consistent over the whole
book. A prompt carries only the glossary entries the chapter mentions. The
same request says whether the chapter is part of the story at all: a
copyright page, a list of the author's other books, a preface or a note is
translated but leaves nothing in the running context.

**Forms of address settled once.** Where the target language has more
than one way to address someone (tu and Lei, du and Sie, tu and vous,
levels of politeness), the same request settles the form each character
uses with each other character who speaks in the chapter, one direction
at a time, and every request that translates the two is told to follow
it. Chunks translated apart, several at once, otherwise each choose their
own. The first form settled for a pair holds for the whole book; the
model may change it only when the story does, when one offers the other
the familiar form or they marry, and the log says so. A language that
addresses everyone alike gets nothing added.

**The whole book first, if you like.** With *Read the whole book first*
those requests are all made before the first line is translated, and the
forms of address are judged on the whole book instead of on the first page
two characters share: which ones suit the period of the story, and who uses
which with whom. Nothing of a later chapter reaches an earlier one but a
pronoun: summaries, names and notes stay with the chapter they come from. *Find out who is speaking* asks, for each chapter, who says each
line of dialogue and to whom, and tells the translator.

**A second opinion.** A second model can translate again the paragraphs
the first one was least sure of, and the model that reads the chapters
picks the better version of each. It suits a second model that is more
accurate and too slow for a whole book. All of this is off until you name
the model.

**The author is asked about once.** Before the first chapter one request
asks how this author writes, in the series the book belongs to: the
narrator, the voices of the recurring characters, the humour, the oaths,
titles and forms of address, and what they call for in the target
language. The answer is repeated in the prompt of every chapter, and
read by the request that settles the forms of address. The request
carries about 2000 words of the book, from its opening and its middle,
so the model tells the series from the names and the period in the text
rather than guessing it from the title, and checks what it remembers
against the prose. It is told to leave out the plot, and whatever it
cannot state with confidence, rather than pad the brief with
what fits any writer of the genre. A model that knows nothing reliable
about the author says so, and the Author tab of the window says so too,
rather than carry a brief the model made up. You can write the brief
yourself there instead.

**Dialogue punctuated like the source.** The quotation marks of the source
are read once, chapter by chapter, and the convention most chapters use is
stated in every request, nested quotations and dash dialogue included, so
the same book does not come back with guillemets in one chapter and
quotation marks in the next. A preface that quotes at length cannot
outvote the novel. You can also prescribe a convention outright, from
guillemets to corner brackets to dash dialogue, or write a rule of your
own.

**Chunks the model can finish.** A chapter goes to the model in chunks
sized by a token budget, a paragraph count and, where the provider publishes
it, the longest reply the model can write; each request asks for the room
its reply needs, so a provider's default limit does not cut it short.
Structured JSON output keeps the paragraphs aligned where the engine
supports it, numbered text markers elsewhere. Missing paragraphs are asked
for again, then once more in smaller chunks; what still comes back missing
stops the run so that a resume picks it up, instead of leaving a hole in
the book.

**Resumable, and built from the cache.** Everything is written to the
translation cache as it is produced, so an interrupted run resumes by
chapter and, inside a chapter, by paragraph. The metadata, the table of
contents and the front matter (title page, dedication, part dividers) are
translated too, apart from the narrative. When every chapter is done the
ebook is built from the cache with no further requests.

**Several translations of a book.** Each translation is kept apart, with
the model and the service tier it was made with, so a book can be
translated by two models and the results read side by side, corrected by
hand, and built from whichever you prefer.

The window shows the chapter list with its status, a progress bar, and tabs
for the text (to read and correct), the author brief, the summaries, the
glossary, the forms of address, the log and the report.

---

## Providers

| Engine | Notes |
|---|---|
| **OpenRouter** | The default. One key, hundreds of models. The model listing carries each model's context window, reply limit and accepted parameters; the plugin sizes its requests against them and sends only the parameters the model takes. Reasoning, service tier (flex, priority), provider routing, sampling and two escape hatches (extra headers, extra body) are settings. |
| **OpenAI-compatible** | One engine, a provider to pick: OpenAI, DeepSeek, Groq, Mistral, Together AI, Fireworks AI, xAI, Moonshot AI, Azure OpenAI, Ollama and LM Studio on this machine, or any custom endpoint. The provider fills in the endpoint, the key hint and a default model. |
| **Claude** | Anthropic's Messages API, with prompt caching and structured output. The model listing carries each model's context window and reply limit, and the requests are sized against them. Thinking is off and no sampling parameter is sent unless chosen; a passage the model declines is retried on the model Anthropic recommends. |
| **Gemini** | Google's API, with structured output. |

**Presets.** What a translation needs to know about a model is kept in a
preset: the server, the model, the sampling, and how a book is cut up for
it, from the size of a chunk to how many are in flight. A hosted model with
a window of a million tokens and one on your own machine with eight thousand
want very different figures, and each keeps its own. A preset starts from an
engine, from a provider, or from a model that needs figures of its own
(Tencent's Hy-MT behind a llama.cpp server, alone or with a second model
that reads the chapters for it), and can be duplicated, renamed and
deleted; changing one changes nothing in the others. API keys belong to the
server and are shared by the presets on it.

Every behaviour is a setting with a sensible default, under *Preferences →
Plugins → Novel Translator*, or from the plugin's own menu.

---

## Installation

Novel Translator needs calibre 7.0 or later.

Build the plugin archive from a checkout of this repository:

```sh
./build_plugin.sh
```

It writes `../novel-translator_v<version>.zip`, checks that the archive is
installable and prints the command that installs it:

```sh
calibre-customize -a ../novel-translator_v1.6.0.zip
```

In the GUI the equivalent is *Preferences → Plugins → Load plugin from
file*. Restart calibre: the plugin puts its button on the main toolbar
the first time it runs. If you take it off later it stays off; it is
under *Preferences → Toolbars & menus* whenever you want it back.

---

## Usage

1. Open the settings from the plugin's menu and, in the *Presets* tab,
   paste the API key, pick a model and save. There is a preset for
   OpenRouter to begin with; *New* makes one for another engine, provider
   or server.
2. Select one book in the library and click the plugin's button. It lists
   the translations of that book already in the cache, with the model
   that made each one.
3. *Open* one to continue it, or start a new one: choose the preset, the
   languages and the formats, then *Start new translation*. The model is
   the preset's unless you pick another for this book (and, with
   OpenRouter, the service tier, preselected as flex when the model has
   it). The translation follows its preset: what you correct there holds
   from the next start or resume. A book can have as many translations as you like, by different models or
   into different languages, and two can be open side by side.
4. The window prepares the book, lists its chapters and waits. *Start /
   Resume* runs the translation; *Cancel* stops it at once, cutting short
   the request in flight, and everything done so far is kept. The log of
   a run is kept with the translation and shown again when it reopens.
   Before the first start, or while the translation is stopped, the
   *Author* tab takes a brief of your own (or a correction of the
   model's), which is then used instead of asking the model, and the
   *Glossary* tab takes names and how to translate them: *Add entry*,
   edit any cell, *Remove*. The *Address* tab does the same for the forms
   of address: who speaks, to whom, the form, and the chapter it holds
   from. An entry you wrote or corrected is never changed by the model.
   Editing any of them once something is translated brings up a warning that the book may not read consistently, until
   the translation starts again.
5. The *Text* tab shows the chapter chosen on the left, original and
   translation side by side; *Search* looks through that chapter or the
   whole book, in both.
   Select a paragraph to correct its translation and save it: the book is
   built from what is saved.
6. When every chapter is done, *Build translated ebook* writes the
   translated book, in the output format chosen next to it, into the
   library (or to the folder set in the General tab); build again after a
   correction. *Re-run all* translates the whole book again while keeping
   the summaries, the glossary, the forms of address and the author
   brief, and replaces the
   corrections, which it says first; *Reset context* discards those too.

To compare translations of a book, select two or more of them, in the
list of the book or in the cache manager, and click *Compare*: the
original and every translation side by side, paragraph by paragraph, to
read, correct, and copy a paragraph from one translation into another.

The cache manager, in the plugin's menu, lists every translation in the
cache with its model and lets you open, compare, move, inspect or delete
them. The cache
lives under calibre's own cache directory and survives calibre being
closed, so a book can be finished across several sessions.

---

## Without calibre: from an Open WebUI chat

[`server/`](server/README.md) has a service that translates EPUBs with the
same code on a machine without calibre, and a tool for Open WebUI: attach
a book to a chat, write "translate this book" and get the translated EPUB
some hours later. It is not in the plugin's archive.

---

## Settings worth knowing

*General*: where the output goes, preferred formats, proxy, cache and
notifications.

*Presets*: for each preset the server with its API keys, the model and the
engine's own options, then among others:

* how many chunks are in flight at once: one, unless you raise it;
* the chunk caps: tokens, paragraphs, overlap, and whether the reply limit
  of the model caps them;
* structured output: automatic, off, or forced;
* the context budget, the summary size, the glossary caps and whether the
  prompt carries only the glossary entries the chapter uses;
* the model that reads the chapters, when it is not the one that
  translates, and whether it reads the whole book first and finds out who
  is speaking;
* the second model, how much of a chapter may go to it, and how the
  doubtful paragraphs are found;
* whether the author brief is asked for and how much of the book goes
  with the request;
* the translation prompt, plain prose with no mandatory placeholder. The
  summary, glossary and author-brief prompts are the plugin's own: they
  ask for a shape the code parses, and are not settings.

*Test the model* sends five paragraphs with the preset as it is on the
page and shows what came back, before a book does.

*Translation*, for every preset:

* the languages a new translation starts with;
* chapter detection and the front-matter threshold;
* whether the forms of address are settled pair by pair, and whether the
  last chapter skips the request that reports on it;
* how dialogue is punctuated;
* what to do with paragraphs the model never returns.

*Content*: where the translation sits relative to the original (alone by
default, or below, above or beside it), colours, CSS rules for elements
to prioritise, ignore or keep, and the metadata written into the output;
by default the output book carries the target language as its language.

---

## Which options to turn on

Everything in this table is off until you turn it on, works without asking
you anything, and is in the preset, so two presets can translate the same
book in two ways. The times are what each added to a novel of 140,000
words on one home server without a graphics card, where Hy-MT alone took
ten hours. A hosted model takes minutes: there the cost to look at is the
number of requests.

| Option | What it is for | What it adds | Turn it on when |
|---|---|---|---|
| *Model that reads the chapters* | A translator that only translates (Hy-MT) cannot write the summary, the names and the forms of address: another model does | The time to load it, at every chapter | The model that translates is not a general one |
| *Read the whole book first* | Forms of address that suit the period and stay the same from the first page | Two or three requests; the first page comes later (75 minutes there) | The target language has more than one "you" |
| *Find out who is speaking* | The right "you", he or she in lines that name nobody | One request or more for each chapter (1 hour) | There is a lot of dialogue and the translator is a small model |
| *Second model* | Paragraphs the first one got wrong: another translator does the doubtful ones again and the better version stays | With a quarter of the chapter: 3 to 4 hours | You would rather wait than correct, and have two good translators of different make |
| *Chosen by* | How the doubtful paragraphs are found | *The model that judges*: a request for every twenty paragraphs. *How sure the translator was*: nothing | Leave it on the model that judges, unless that one is weak |
| *Model that judges* | Another model than the one that reads, to say who is speaking, which paragraphs are doubtful and which version is better | Nothing, if the server can keep both models loaded | One of your models is better at the reports and another at finding mistakes |
| *Its request format: Hy-MT* | The request Hy-MT was trained on, in place of numbered paragraphs | Nothing; it is shorter | The model is Hy-MT |

Three ways to put them together:

* **Fast.** One model translates and reads, none of the options above. For
  a hosted model, or a local one that follows instructions well.
* **Recommended for Hy-MT.** Hy-MT translates, a general model reads the
  chapters, *Read the whole book first* and *Find out who is speaking* are
  on. It is the starting point *Hy-MT with a second model that reads the
  chapters*: only the names of the two models are missing.
* **Most accurate.** The same, with a *Second model* on 25% of the
  chapter and, if you have one that finds more mistakes than the reader,
  a *Model that judges*. On the one chapter it was judged on, blind, the paragraphs with
  a mistake of meaning or grammar went from 20 to 15 in 120.

## Development

```sh
tests/run_tests.sh                 # the whole suite, on the working tree
tests/run_tests.sh test_novel.py   # one module
python3 translations/update.py     # refresh the translation catalogs
python3 images/artwork.py          # redraw the icon and the logo
```

The test runner needs a calibre: `calibre-debug` on the PATH, the one
named in `$CALIBRE_DEBUG`, or the `com.calibre_ebook.calibre` flatpak.
See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Credits

Novel Translator is a fork of
[Ebook Translator](https://github.com/bookfere/Ebook-Translator-Calibre-Plugin)
by bookfere.com, whose code is still most of what runs here: the ebook
handling, the caches, the settings dialog and the engines all come from
there. The chapter-by-chapter translation with a running summary and
glossary, the idea this plugin is built around, originated in
[pull request #590](https://github.com/bookfere/Ebook-Translator-Calibre-Plugin/pull/590)
to that project by [Simone Norcini (BiG86)](https://github.com/BiG86).
Thank you both.

This fork is developed with the help of a large language model (Claude, by
Anthropic).

## License

[GNU General Public License v3.0](LICENSE)
