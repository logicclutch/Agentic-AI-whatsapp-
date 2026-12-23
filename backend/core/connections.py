"""Connections to the apps that bring leads: IndiaMART (Pull API) and Telegram (a bot).

The keys are saved in data/connections.json, readable only by this computer's user, and are never sent to the page.
Real time is used here, not the demo clock: IndiaMART and Telegram do not know about the demo.

IndiaMART rules (help.indiamart.com/knowledge-base/lms-crm-integration-v2): at most one request every 5 minutes, at most
7 days in one request, a key expires after 7 days without use. We ask again for the last 5 minutes each time, as they
advise; enquiries we already have are recognised by their UNIQUE_QUERY_ID.
"""

import json
import logging
import os
import re
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)  # its normal log lines contain the keys

INDIAMART_URL = "https://mapi.indiamart.com/wservce/crm/crmListing/v2/"
TELEGRAM_URL = "https://api.telegram.org"
EVERY = 5 * 60       # seconds between two IndiaMART requests
BLOCKED = 15 * 60    # wait after "too many requests"
OVERLAP = timedelta(minutes=5)
IST = timezone(timedelta(hours=5, minutes=30))
SECRET = {"indiamart": "key", "telegram": "token"}


class BadKey(Exception):
    """The other side refused the key."""


class Trouble(Exception):
    """It did not work now, but may work later."""

    def __init__(self, text, wait=EVERY):
        super().__init__(text)
        self.wait = wait


def _json(method, url, timeout, **more):
    """The answer as a dict, whatever the HTTP status is. Never puts the address (it contains the key) in an error."""
    try:
        r = httpx.request(method, url, timeout=timeout, **more)
        data = r.json()
    except httpx.HTTPError:
        raise Trouble("could not be reached. Check the internet connection") from None
    except ValueError:
        raise Trouble("sent an answer that could not be read") from None
    if not isinstance(data, dict):
        raise Trouble("sent an answer that could not be read")
    return data


def indiamart_enquiries(key: str, start: datetime, end: datetime) -> list:
    stamp = "%d-%b-%Y%H:%M:%S"
    data = _json("GET", INDIAMART_URL, 40, params={
        "glusr_crm_key": key, "start_time": start.astimezone(IST).strftime(stamp), "end_time": end.astimezone(IST).strftime(stamp)})
    code = str(data.get("CODE") or "")
    if code == "200":
        rows = data.get("RESPONSE")
        if not isinstance(rows, list):
            raise Trouble("sent an answer that could not be read")
        return rows
    if code == "204":  # no enquiries in this time
        return []
    if code == "401":
        raise BadKey("IndiaMART did not accept this key: it is wrong or has expired. Generate a new key in "
                     "IndiaMART Lead Manager and paste it here.")
    if code == "429":
        raise Trouble("allows one check every 5 minutes, and there were too many", BLOCKED)
    raise Trouble(f"answered with an error (code {code or 'unknown'})")


def telegram(token: str, method: str, seconds=20, **data):
    answer = _json("POST", f"{TELEGRAM_URL}/bot{token}/{method}", seconds, json=data)
    if answer.get("ok"):
        return answer.get("result")
    code = answer.get("error_code")
    if code in (401, 404):
        raise BadKey("Telegram did not accept this bot token. Copy it again from @BotFather.")
    if code == 409:
        raise Trouble("says that another program is already reading this bot", 30)
    if code == 429:
        raise Trouble("asks us to slow down", int((answer.get("parameters") or {}).get("retry_after") or 30))
    if code == 403:
        raise Trouble("says this person has blocked the bot")
    raise Trouble(f"answered with an error (code {code})", 30)


class Connections:
    """take_indiamart(rows) and take_telegram(message) turn what arrives into leads. is_on(): may we take leads now?"""

    def __init__(self, path: Path, take_indiamart, take_telegram, is_on=lambda: True):
        self.path, self.take_indiamart, self.take_telegram, self.is_on = path, take_indiamart, take_telegram, is_on
        self._lock, self._fetching, self._wake = threading.RLock(), threading.Lock(), threading.Event()
        self.data = {"indiamart": {}, "telegram": {}, "website": {}}
        if path.exists():
            try:
                saved = json.loads(path.read_text("utf-8"))
                self.data.update({k: dict(saved[k]) for k in self.data if k in saved})
            except (ValueError, TypeError):
                path.replace(path.with_suffix(".broken.json"))
                print("Could not read the saved lead sources: please enter the keys again on the Lead sources page.")

    def _save(self, source, **values):
        with self._lock:
            self.data[source].update(values)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            draft = self.path.with_suffix(".tmp")
            with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            draft.replace(self.path)

    def secret(self, source):
        return self.data[source].get(SECRET[source])

    def owner(self, source):
        return self.data.get(source, {}).get("owner")

    def set_owner(self, source, name):
        self._save(source, owner=name)

    def view(self, source) -> dict:
        """For the page: never the key itself, only its last 4 characters."""
        with self._lock:
            d = self.data[source]
            secret = d.get(SECRET.get(source, ""))
            return {"connected": bool(secret), "hint": f"••••{secret[-4:]}" if secret else None, "owner": d.get("owner"),
                    "state": d.get("state"), "note": d.get("note"), "bot": d.get("bot"), "last_ok": d.get("last_ok")}

    def connect(self, source, secret) -> str:
        """Tries the key and saves it. ValueError if it is refused: an older key then stays as it was."""
        secret = re.sub(r"\s+", "", str(secret or ""))
        if not 8 <= len(secret) <= 300:
            raise ValueError("this key does not look complete. Copy the whole key and paste it again.")
        if source == "telegram":
            if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", secret):
                raise ValueError("a Telegram bot token looks like 123456789:AAE... Copy it from @BotFather.")
            return self._connect_telegram(secret)
        try:
            found = self._fetch(secret)
        except BadKey as e:
            raise ValueError(str(e))
        except Trouble as e:
            self._save("indiamart", key=secret, state="wait", note=f"IndiaMART {e}. The key is saved but not checked yet.")
            return f"Key saved, but not checked yet: IndiaMART {e}. It will be tried again automatically."
        return f"IndiaMART is connected. {found} enquiries from the last days arrived." if found else \
            "IndiaMART is connected. No new enquiries yet."

    def _connect_telegram(self, token) -> str:
        try:
            bot = telegram(token, "getMe")
            hook = telegram(token, "getWebhookInfo")
        except BadKey as e:
            raise ValueError(str(e))
        except Trouble as e:
            raise ValueError(f"Telegram {e}. Nothing was saved, please try again.")
        if hook.get("url"):
            raise ValueError("this bot is already connected to another system. Make a new bot with @BotFather for this page.")
        same = token == self.secret("telegram")
        self._save("telegram", token=token, bot=bot.get("username"), state="ok", note=None, last_ok=time.time(),
                   offset=self.data["telegram"].get("offset", 0) if same else 0)
        self._wake.set()
        return f"Telegram is connected. Write to @{bot.get('username')} in Telegram to test it."

    def disconnect(self, source):
        with self._lock:
            self.data[source] = {"owner": self.data[source].get("owner")}
            self._save(source)

    # --- IndiaMART: ask every 5 minutes

    def _fetch(self, key) -> int:
        """Gets the new enquiries and hands them on. The end time moves only when all of that worked."""
        with self._fetching:
            now, d = time.time(), self.data["indiamart"]
            end = datetime.fromtimestamp(now, IST)
            start = end - timedelta(hours=24)
            if d.get("last_end"):
                start = max(datetime.fromtimestamp(d["last_end"], IST) - OVERLAP, end - timedelta(days=7) + timedelta(minutes=1))
            rows = indiamart_enquiries(key, start, end)
            self._save("indiamart", key=key, next_try=now + EVERY)
            new = self.take_indiamart(rows) if rows else 0
            self._save("indiamart", state="ok", note=None, last_ok=now, last_end=now)
            return new

    def check_indiamart(self) -> str:
        """The scheduled check, also behind the button. Returns a line for the page."""
        d, key = self.data["indiamart"], self.secret("indiamart")
        if not key:
            raise ValueError("save an IndiaMART key first")
        if d.get("state") == "error":
            raise ValueError(d["note"])
        wait = d.get("next_try", 0) - time.time()
        if wait > 0:
            return f"IndiaMART allows one check every 5 minutes. The next one is in {max(1, round(wait / 60))} min."
        try:
            new = self._fetch(key)
            return f"{new} new enquiries from IndiaMART." if new else "No new enquiries on IndiaMART."
        except BadKey as e:
            changes, text = {"state": "error", "note": str(e)}, str(e)
        except Trouble as e:
            changes = {"state": "wait", "note": f"IndiaMART {e}. Trying again soon.", "next_try": time.time() + e.wait}
            text = changes["note"]
        except Exception:  # our own mistake: do not ask IndiaMART again every few seconds
            traceback.print_exc()
            changes, text = {"state": "wait", "note": "The enquiries could not be saved. Trying again soon.",
                             "next_try": time.time() + EVERY}, "The enquiries could not be saved."
        if self.secret("indiamart") == key:  # not changed or removed meanwhile
            self._save("indiamart", **changes)
        return text

    def _indiamart_loop(self):
        while True:
            d = self.data["indiamart"]
            if d.get("key") and d.get("state") != "error" and time.time() >= d.get("next_try", 0) and self.is_on():
                self.check_indiamart()
            time.sleep(10)

    # --- Telegram: wait for messages

    def poll_telegram(self, wait=25) -> int:
        token = self.secret("telegram")
        updates = telegram(token, "getUpdates", wait + 15, offset=self.data["telegram"].get("offset", 0), timeout=wait,
                           allowed_updates=["message"])
        for u in updates:
            if self.secret("telegram") != token:  # disconnected while we waited
                return 0
            try:
                if u.get("message"):
                    self.take_telegram(u["message"])
            except Exception:  # one strange message must not stop the others
                traceback.print_exc()
            self._save("telegram", offset=u["update_id"] + 1)
        if self.secret("telegram") == token and self.data["telegram"].get("state") != "ok":
            self._save("telegram", state="ok", note=None)
        self.data["telegram"]["last_ok"] = time.time()
        return len(updates)

    def _telegram_loop(self):
        while True:
            self._wake.clear()
            pause = 3
            token = self.secret("telegram")
            if token and self.data["telegram"].get("state") != "error" and self.is_on():
                try:
                    self.poll_telegram()
                    continue
                except BadKey as e:
                    changes = {"state": "error", "note": str(e)}
                except Trouble as e:
                    changes, pause = {"state": "wait", "note": f"Telegram {e}. Trying again soon."}, min(e.wait, 30)
                except Exception:
                    traceback.print_exc()
                    changes, pause = {"state": "wait", "note": "Something went wrong. Trying again soon."}, 30
                if self.secret("telegram") == token:
                    self._save("telegram", **changes)
            self._wake.wait(pause)

    def telegram_send(self, chat: str, text: str) -> None:
        """Raises BadKey or Trouble if it could not be delivered."""
        token = self.secret("telegram")
        if not token:
            raise Trouble("is not connected")
        for part in [text[i:i + 4000] for i in range(0, len(text), 4000)]:
            try:
                telegram(token, "sendMessage", chat_id=int(chat), text=part)
            except Trouble as e:
                if "slow down" not in str(e) or e.wait > 60:
                    raise
                time.sleep(e.wait)
                telegram(token, "sendMessage", chat_id=int(chat), text=part)

    def telegram_send_file(self, chat: str, path: str, name: str, caption: str = "") -> None:
        """A document (e.g. a catalogue PDF). Raises BadKey or Trouble if it could not be delivered."""
        token = self.secret("telegram")
        if not token:
            raise Trouble("is not connected")
        with open(path, "rb") as f:
            answer = _json("POST", f"{TELEGRAM_URL}/bot{token}/sendDocument", 60,
                           data={"chat_id": str(int(chat)), "caption": caption[:1000]}, files={"document": (name, f, "application/pdf")})
        if not answer.get("ok"):
            code = answer.get("error_code")
            if code in (401, 404):
                raise BadKey("Telegram did not accept this bot token. Copy it again from @BotFather.")
            raise Trouble(f"did not take the file (code {code})", 30)

    def start(self):
        for loop in (self._indiamart_loop, self._telegram_loop):
            threading.Thread(target=loop, daemon=True).start()
