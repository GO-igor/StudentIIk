"""Уведомления Ишки в личных сообщениях сообщества VK. Настройка в RUN_QUICK.md."""
import argparse
import datetime as dt
import hashlib
import http.client
import json
import os
import sqlite3
import time
import urllib.parse
import urllib.request

from backend import Backend
from dates import tomsk_now
from notifications import BRIEF_FROM, BRIEF_TO, brief_text, pending_notifications
from store import DEFAULT_DB, Store, login_key

MAX_LEN = 4096
HELP = ("Войди на сайт Ишки и нажми «Подключить VK». Пришли сюда команду /link с кодом. "
        "Сюда придут объявления, ДЗ, личные напоминания и брифинг. Отключить — /stop.")


class VKError(Exception):
    def __init__(self, code):
        super().__init__(f"Ошибка VK ({code})")
        self.code = code


def request_json(url, params, timeout=15, query=False):
    encoded = urllib.parse.urlencode(params)
    if query:
        url += ("&" if "?" in url else "?") + encoded
    body = None if query else encoded.encode()
    try:
        with urllib.request.urlopen(url, data=body, timeout=timeout) as response:
            result = json.load(response)
    except (OSError, ValueError, http.client.HTTPException):
        raise VKError("связь") from None
    if not isinstance(result, dict):
        raise VKError("ответ")
    return result


class VK:
    def __init__(self, token, group):
        self.token, self.group = token, group
        self.server = None

    def call(self, method, **params):
        data = request_json("https://api.vk.com/method/" + method,
                            dict(params, access_token=self.token, v="5.199"))
        if "response" not in data:
            raise VKError(data.get("error", {}).get("error_code", "ответ"))
        return data["response"]

    def send(self, peer, text, key):
        for index, part in enumerate(split_text(text)):
            # Тот же random_id при повторе или перезапуске, в том числе для частей длинного сообщения.
            raw = f"{peer}:{key}:{index}".encode()
            random_id = int.from_bytes(hashlib.sha256(raw).digest()[:4], "big") & 0x7fffffff
            self.call("messages.send", peer_id=peer, message=part, random_id=random_id or 1)

    def poll(self):
        if self.server is None:
            self.server = self.call("groups.getLongPollServer", group_id=self.group)
        server = self.server
        data = request_json(server["server"], dict(act="a_check", key=server["key"], ts=server["ts"], wait=10), query=True)
        if data.get("failed") in (2, 3):
            self.server = None
            return []
        if "ts" not in data:
            self.server = None
            raise VKError("Long Poll")
        server["ts"] = data["ts"]
        return data.get("updates", [])


def _u16(s):
    return len(s.encode("utf-16-le")) // 2


def split_text(text, limit=MAX_LEN):
    """Части не длиннее limit (единицы UTF-16), по возможности по границам строк."""
    parts, cur = [], ""
    for line in text.split("\n"):
        while _u16(line) > limit:  # одна строка длиннее лимита — режем по символам
            n = limit
            while _u16(line[:n]) > limit:
                n -= 1
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:n])
            line = line[n:]
        if cur and _u16(cur) + 1 + _u16(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur or not parts:
        parts.append(cur)
    return [p for p in parts if p.strip()] or [text[:1] or " "]


class DryRun:
    def send(self, peer, text, key):
        print(f"→ {peer}: {text}")


def tick(store, vk, now, brief=True, save=True, only=None):
    sent = 0
    for acc in store.vk_accounts():
        if only and acc["login"] != only:
            continue
        account, peer = acc["id"], acc["peer_id"]
        backend = Backend(now, store.profile(acc), store, account)
        try:
            for kind, key, text in pending_notifications(backend, "vk"):
                if store.vk_peer(account) != peer:
                    break
                vk.send(peer, text, f"{account}:{kind}:{key}")
                sent += 1
                if save:
                    store.mark_delivery(account, "vk", kind, key)
            today = now.date().isoformat()
            if (brief and BRIEF_FROM <= now.time() < BRIEF_TO and acc["brief_date"] != today
                    and store.vk_peer(account) == peer):
                summary = backend.get_daily_brief("today")
                if "error" in summary:
                    continue
                vk.send(peer, brief_text(summary), f"{account}:brief:{today}")
                sent += 1
                if save:
                    store.set_vk_brief_date(account, today)
        except (VKError, sqlite3.Error, ValueError, KeyError) as error:
            print(f"{acc['login']}: {error}", flush=True)
            if isinstance(error, VKError) and error.code in (901, 902) and save:
                store.unlink_vk(peer)
    return sent


def handle(store, vk, update):
    if update.get("type") != "message_new" or str(update.get("group_id")) != str(vk.group):
        return
    message = update.get("object", {}).get("message", {})
    peer = message.get("peer_id")
    if not isinstance(peer, int) or peer <= 0 or peer != message.get("from_id") or message.get("out"):
        return
    words = message.get("text", "").strip().split()
    if not words:
        return
    command = words[0].lower()
    if command == "/link" and len(words) == 2:
        linked = store.redeem_vk_code(words[1], peer, tomsk_now())
        reply = "Готово! Уведомления подключены." if linked else "Код истёк или уже использован. Получи новый на сайте."
    elif command in ("/stop", "/logout"):
        store.unlink_vk(peer)
        reply = "Уведомления VK отключены."
    else:
        reply = HELP
    vk.send(peer, reply, f"reply:{message.get('conversation_message_id') or message.get('id')}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=os.environ.get("ISHKA_DB") or DEFAULT_DB)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--now", help="YYYY-MM-DD HH:MM по Томску")
    parser.add_argument("--login")
    parser.add_argument("--no-brief", action="store_true")
    args = parser.parse_args()
    if (args.dry_run or args.now or args.login) and not args.once:
        parser.error("--dry-run, --now и --login требуют --once")
    if args.now and not args.dry_run and not args.login:
        parser.error("Для проверки с отправкой укажи --login")
    if not os.path.isfile(args.db):
        parser.error("Укажи существующую базу аккаунтов сайта через --db или ISHKA_DB")
    try:
        now = dt.datetime.strptime(args.now, "%Y-%m-%d %H:%M") if args.now else tomsk_now()
    except ValueError:
        parser.error("--now ожидает YYYY-MM-DD HH:MM")
    vk = DryRun()
    if not args.dry_run:
        token, group = os.getenv("VK_GROUP_TOKEN"), os.getenv("VK_GROUP_ID", "")
        if not token or not group.isdecimal():
            parser.error("Для отправки нужны VK_GROUP_TOKEN и числовой VK_GROUP_ID")
        vk = VK(token, group)
    store = Store(args.db)
    only = login_key(args.login) if args.login else None
    if only and not any(a["login"] == only for a in store.vk_accounts()):
        parser.error("Аккаунт ещё не привязан к VK")
    if args.once:
        print("Сообщений:", tick(store, vk, now, not args.no_brief, not (args.dry_run or args.now), only))
        return
    next_tick = 0
    while True:
        try:
            if time.monotonic() >= next_tick:
                now = tomsk_now()
                tick(store, vk, now, not args.no_brief)
                store.purge_notes(now.isoformat(" ", timespec="minutes"))
                store.purge_posts(now.isoformat(" ", timespec="minutes"))
                next_tick = time.monotonic() + 30
            for event in vk.poll():
                try:
                    handle(store, vk, event)
                except (VKError, sqlite3.Error) as error:
                    print(error, flush=True)
        except (VKError, sqlite3.Error) as error:
            print(error, flush=True)
            time.sleep(3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
