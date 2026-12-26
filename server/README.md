# Books: "translate this EPUB" in Open WebUI

Attach an EPUB to a chat, write "translate this book", and get the translated EPUB some hours later. The translation is
the one of the calibre plugin, run by a service without calibre: same code, same settings.

- `books.py` is the tool of Open WebUI. It puts the book in a folder, tells how far it is and hands over the result.
- `service.py` watches that folder and translates one book at a time. Stopped and started again, it goes on from the
  last chunk.
- `epub.py` reads and writes the EPUB. Pages, style sheets, pictures and contents stay as they are.

The two talk through the folder only: no port is opened. The service must see the same folder as Open WebUI and reach
the server of the models, any one with an OpenAI-compatible API.

## Install the service

Python 3.13 or later (`epublib` needs it), on the machine that runs Open WebUI:

```sh
git clone https://github.com/itotm/calibre-novel-translator ~/calibre-novel-translator
cd ~/calibre-novel-translator/server
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.json config.json
```

Then edit `config.json` and start the service:

```sh
cp novel-translator-books.service ~/.config/systemd/user/
systemctl --user enable --now novel-translator-books
loginctl enable-linger
```

## Install the tool

In Open WebUI, *Workspace → Tools → +*, paste `books.py` and save. If the folder is not `/app/backend/data/books` as Open
WebUI sees it, change it in the valves of the tool. The chat model must use native tool calling.

## Configuration

| Key | What it is |
| --- | --- |
| `queue` | the folder shared with Open WebUI, as the service sees it |
| `data` | where the service keeps its cache; the translations in progress are here |
| `endpoint` | the chat completions address of the server of the models |
| `api_key_env` | the environment variable with the API key (`api_key` for the key itself) |
| `notify_url_env` | the environment variable with an address that gets a line at the end of a book, for example an ntfy topic (`notify_url` for the address itself). The title of the book is not sent |
| `notify_title`, `notify_done`, `notify_error` | the words of that line, in your language |
| `default_language`, `default_quality` | when the user asks for nothing in particular |
| `settings` | general settings of the plugin, for every book |
| `qualities` | what "fast", "recommended" and "accurate" mean here |

A quality is a preset of the plugin: `engine` has the model and its temperature, `settings` has the settings of
`lib/settings.py`, by name. `hours_fixed` and `hours_per_1000_words` are only for the estimate given to the user. **The
models and the hours of the example are those of one machine without a GPU: put yours.** One quality is enough; an unknown
one becomes the default.

## Limits

- EPUB only, without DRM.
- One book at a time; the others wait.
- A model that also answers the chats is slower while a book is being translated.

## Tests

```sh
.venv/bin/pip install pydantic
.venv/bin/python test_service.py
```

They use a book made on the spot and models that are not there.
