"""
title: 📚 Books
description: Translates a whole EPUB book attached to the chat, in the background (hours); tells how far it is and gives the translated EPUB.
version: 0.2.0
license: GPL-3.0
"""

# A tool of Open WebUI (native tool calling). It does not translate: it puts the book in a folder that the service of Novel
# Translator (server/service.py) watches. A job is QUEUE/<id>/ with original.epub and job.json, written here, status.json and
# translated.epub, written by the service. Models, qualities and paces are in the config.json of the service, which hands the
# paces over in QUEUE/.qualities.json. The docstrings are short on purpose: they are in the prompt of every request.

import asyncio
import filecmp
import io
import json
import os
import re
import shutil
import time
import uuid
import zipfile

from pydantic import BaseModel, Field

OPEN = ("queued", "running")


class Refusal(Exception):
    """Something to tell the user, not a fault."""


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, data):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def _hours(hours: float) -> str:
    if hours < 1:
        return f"{max(5, round(hours * 12) * 5)} minutes"
    return f"{hours:.1f} hours" if hours < 10 else f"{hours:.0f} hours"


def _when(seconds) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds or 0))


def _count_words(path: str) -> int:
    """Words of the book, counted roughly: enough for the estimate."""
    count = 0
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "META-INF/container.xml" not in names:
            raise Refusal("The file is not an EPUB book.")
        if "META-INF/encryption.xml" in names and re.search(
                rb'CipherReference[^>]*URI="[^"]+\.x?html?"', z.read("META-INF/encryption.xml"), re.I):
            raise Refusal("The book is protected (DRM): it cannot be read.")
        for name in names:
            if re.search(r"\.(x?html?|xht)$", name, re.I):
                count += len(re.sub(rb"(?is)<(head|style|script)\b.*?</\1>|<[^>]+>", b" ", z.read(name)).split())
    return count


class Tools:
    class Valves(BaseModel):
        queue: str = Field(default="/app/backend/data/books",
                           description="Folder shared with the translation service, as Open WebUI sees it")

    def __init__(self):
        self.valves = self.Valves()
        self.citation = False

    async def translate_book(self, quality: str = "", language: str = "", __files__=None, __user__=None, __metadata__=None) -> str:
        """
        Start translating the EPUB book attached to the chat. It runs for hours in the background; the answer says how long.
        :param quality: empty for the usual one; "fast" only if the user asks for speed; "accurate" only if the user asks for the best quality
        :param language: target language, English name; empty for the usual one
        """
        try:
            book = await self._attached(__files__, __metadata__)
            return await asyncio.to_thread(self._start, book, str(quality or "").strip().lower(), str(language or "").strip(),
                                           (__user__ or {}).get("id"))
        except Refusal as e:
            return f"Not started. {e}"

    async def book_status(self, __user__=None, __request__=None, __event_emitter__=None) -> str:
        """
        How far the book translations are. When one is finished it also gives the user the translated EPUB to download.
        """
        jobs = await asyncio.to_thread(self._jobs, (__user__ or {}).get("id"))
        if not jobs:
            return "No book translations. Tell the user to attach an EPUB and ask to translate it."
        lines, cards = [], []
        for name, job, status in jobs[-5:]:
            lines.append(self._line(job, status))
            if status.get("state") == "done":
                cards.append(await self._deliver(name, job, status, __request__, __user__))
        if cards and __event_emitter__:
            # "files" and not "chat:message:files": it is saved in the chat even if the page is closed
            await __event_emitter__({"type": "files", "data": {"files": cards}})
            lines.append("The finished EPUBs are shown as download cards under your answer: do not write links.")
        if not self._service_alive():
            lines.append("WARNING: the translation service on the server is not running: say it to the user.")
        return "\n".join(lines)

    async def cancel_book(self, book: str = "", __user__=None) -> str:
        """
        Stop a book translation. Only when the user asks for it.
        :param book: words of the title, if more than one book is being translated
        """
        return await asyncio.to_thread(self._cancel, str(book or ""), (__user__ or {}).get("id"))

    # -- private: Open WebUI does not offer these to the model --------------

    def _path(self, *names) -> str:
        return os.path.join(self.valves.queue, *names)

    def _service_alive(self) -> bool:
        return time.time() - ((_read(self._path(".service.json")) or {}).get("alive") or 0) < 180

    def _jobs(self, user) -> list:
        """(folder, job, status), the oldest first. None: of everybody, only to estimate the wait."""
        found = []
        for name in sorted(os.listdir(self.valves.queue)) if os.path.isdir(self.valves.queue) else []:
            job = None if name.startswith(".") else _read(self._path(name, "job.json"))
            if job and (user is None or job.get("user") == user):
                found.append((name, job, _read(self._path(name, "status.json")) or {"state": "queued"}))
        return found

    @staticmethod
    def _title(job, status) -> str:
        return status.get("title") or re.sub(r"\.epub$", "", job.get("name") or "book", flags=re.I)

    @staticmethod
    def _left(job, status) -> float:
        if status.get("expected_end"):
            return max(0, status["expected_end"] - time.time()) / 3600
        return job.get("hours") or 0

    def _line(self, job, status) -> str:
        text = f"- {self._title(job, status)} (into {job.get('language')}, {job.get('quality')}): "
        state = status.get("state")
        again = "asking for the translation again, with the EPUB attached, goes on from there"
        if state == "done":
            text += f"finished on {_when(status.get('finished'))}, in {_hours((status.get('finished', 0) - status.get('started', 0)) / 3600)}"
            if status.get("untranslated"):
                text += f"; {status['untranslated']} paragraphs stayed in the original language"
        elif state == "error":
            text += f"stopped by an error: {status.get('message')}; {again}"
        elif state == "cancelled":
            text += f"stopped by the user; {again}"
        elif state == "running":
            if status.get("phase") == "reading":
                text += f"reading the book before translating, {status.get('chapters_read') or 0} of {status.get('chapters')} sections read"
            else:
                text += f"translating, {100 * (status.get('words_done') or 0) // max(1, status.get('words') or 1)}% done"
                if status.get("chapter_title"):
                    text += f", now at «{status['chapter_title']}»"
            if status.get("expected_end"):
                text += f"; about {_hours(self._left(job, status))} left for the whole book (it ends around {_when(status['expected_end'])})"
            if status.get("message"):
                text += f"; last problem, it tries again by itself: {status['message']}"
        else:
            text += f"waiting its turn, about {_hours(job.get('hours') or 0)} of work"
        return text + "."

    async def _attached(self, files, metadata) -> dict:
        from open_webui.models.files import Files
        from open_webui.storage.provider import Storage

        found = {}
        for item in list(files or []) + list(((metadata or {}).get("user_message") or {}).get("files") or []):
            item = item if isinstance(item, dict) else {}
            inner = item.get("file") if isinstance(item.get("file"), dict) else {}
            name, identity = str(item.get("name") or inner.get("filename") or ""), item.get("id") or inner.get("id")
            if name.lower().endswith(".epub") and identity:
                found[identity] = name
        if not found:
            raise Refusal("There is no EPUB attached to this chat: ask the user to attach one (only EPUB, not PDF or MOBI).")
        identity, name = list(found.items())[-1]  # the last one attached
        file = await Files.get_file_by_id(identity)
        if not file or not file.path:
            raise Refusal("The attached file is no longer there: ask the user to attach it again.")
        return {"id": identity, "name": name, "path": await asyncio.to_thread(Storage.get_file, file.path)}

    def _start(self, book, quality, language, user) -> str:
        offered = _read(self._path(".qualities.json"))
        if not offered:
            raise Refusal("The translation service has never run on the server: say it to the user.")
        quality = quality if quality in offered["qualities"] else offered["default"]
        language = language[:1].upper() + language[1:] or offered["language"]
        for name, job, status in self._jobs(user):
            if job.get("quality") != quality or job.get("language") != language or status.get("state") == "done" \
                    or not filecmp.cmp(book["path"], self._path(name, "original.epub"), shallow=False):
                continue
            stopped = os.path.exists(self._path(name, "cancel"))
            if status.get("state") in OPEN and not stopped:
                return "Already started, do not start it again. " + self._line(job, status)
            # Stopped halfway: what was translated is in the cache of the service
            if stopped:
                os.remove(self._path(name, "cancel"))
            _write(self._path(name, "status.json"), {
                **status, "state": "queued", "attempts": 0, "retry_at": 0, "message": "", "expected_end": None})
            done = 100 * (status.get("words_done") or 0) // max(1, status.get("words") or 1)
            return (f"Started again from where it had stopped: «{self._title(job, status)}», {done}% was already translated. It goes on "
                    "with the chat closed.")
        try:
            words = _count_words(book["path"])
        except zipfile.BadZipFile:
            raise Refusal("The file is damaged or is not an EPUB book.")
        if words < 50:
            raise Refusal("There is no text in the book (perhaps it is made of pictures).")
        fixed, pace = offered["qualities"][quality]
        hours = fixed + words / 1000 * pace
        wait = sum(self._left(job, status) for _, job, status in self._jobs(None) if status.get("state") in OPEN)
        name = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        os.makedirs(self._path(name))
        shutil.copyfile(book["path"], self._path(name, "original.epub"))
        # Last: from here on the service sees the job
        _write(self._path(name, "job.json"), {
            "file": book["id"], "name": book["name"], "quality": quality, "language": language, "user": user,
            "created": time.time(), "words": words, "hours": round(hours, 2)})
        text = f"Started. Tell the user, in this order: 1) «{book['name']}», {words} words, into {language}, quality {quality}: it takes about {_hours(hours)}"
        if wait > 0.05:
            text += f", after about {_hours(wait)} of books already waiting"
        text += ("; 2) it goes on with the chat closed; 3) chats may be slower meanwhile; 4) they can ask how far the book is, here or in "
                 "a new chat, and get the file there when it is finished. Do not translate anything yourself.")
        if not self._service_alive():
            text += " WARNING: the translation service on the server is not running, so the book waits: say it to the user."
        return text

    def _cancel(self, book, user) -> str:
        jobs = [x for x in self._jobs(user) if x[2].get("state") in OPEN]
        jobs = [x for x in jobs if book.lower() in self._title(x[1], x[2]).lower()] or jobs
        if not jobs:
            return "Nothing to stop: no translation is running or waiting."
        if len(jobs) > 1:
            return "Ask the user which one: " + "; ".join(self._title(job, status) for _, job, status in jobs)
        name, job, status = jobs[0]
        open(self._path(name, "cancel"), "w").close()
        return f"Stopped: {self._title(job, status)}."

    async def _deliver(self, name, job, status, request, user) -> dict:
        """The translated book among the files of Open WebUI: uploaded once, then the card is always the same."""
        from fastapi import UploadFile
        from open_webui.models.files import Files
        from open_webui.models.users import UserModel
        from open_webui.routers.files import upload_file_handler
        from starlette.datastructures import Headers

        card = _read(self._path(name, "delivered.json"))
        if card and await Files.get_file_by_id(card["id"]):
            return card
        with open(self._path(name, "translated.epub"), "rb") as f:
            content = f.read()
        title = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", self._title(job, status)).strip()[:80] or "book"
        file = UploadFile(io.BytesIO(content), size=len(content), filename=f"{title} ({job.get('language')}, {job.get('quality')}).epub",
                          headers=Headers({"content-type": "application/epub+zip"}))
        user = UserModel(**{k: v for k, v in dict(user).items() if k != "valves"})
        item = await upload_file_handler(request, file, metadata={}, process=False, user=user)
        item = item if isinstance(item, dict) else item.model_dump()
        card = {"type": "file", "id": item["id"], "url": f"/api/v1/files/{item['id']}/content", "name": file.filename, "size": len(content)}
        _write(self._path(name, "delivered.json"), card)
        return card
