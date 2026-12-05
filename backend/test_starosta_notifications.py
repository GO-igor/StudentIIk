"""Проверки доставки записей старосты через опрос сайта и планировщик Telegram."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend import Backend
from dates import fmt
from ishka import Dialog
from notify import TelegramError, tick
from server import App, Session
from store import Store


class PostNotificationsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "accounts.sqlite")
        self.addCleanup(self.store.db.close)
        self.created = dt.datetime(2026, 10, 12, 13)
        author = self.account("head", role="starosta", subgroup=1)
        self.head = Backend(self.created, self.store.profile(author), self.store, author["id"])
        self.student = self.account("student", subgroup=2)
        self.store.link_telegram(self.student["id"], 42, fmt(self.created))
        self.tg = Mock()
        self.app = App(SimpleNamespace(db=self.store.path, now=None, url="http://localhost",
                                       api="completion", name="ishka", debug=False))
        self.session = self.web_session(self.student)

    def account(self, login, group="8К51", **profile):
        account_id = self.store.add_account(login, None, group, **profile)
        return self.store.account(account_id=account_id)

    def web_session(self, account):
        dialog = Dialog(None, None, self.store, account, self.created)
        return Session(dialog, self.store, account, account["pw_hash"])

    def web(self, now, session=None):
        session = session or self.session
        with patch("ishka.minute_now", return_value=now):
            return self.app.updates(session, session.seq)["events"]

    def telegram(self, now):
        return tick(self.store, self.tg, now, brief=False)

    def test_announcement_on_both_channels_once_and_only_for_recipients(self):
        self.head.group_announce("Собрание", subgroup=2)
        for excluded in (self.store.account(login="head"), self.account("other", subgroup=1),
                         self.account("outsider", group="8К52", subgroup=2)):
            self.assertEqual(self.web(self.created, self.web_session(excluded)), [])
        [event] = self.web(self.created)
        self.assertEqual(event["kind"], "reminder")
        self.assertIn("Собрание", event["text"])
        self.assertEqual(self.telegram(self.created), 1)
        self.tg.send.assert_called_once_with(42, event["text"])
        self.assertEqual(self.web(self.created, self.web_session(self.student)), [])
        self.assertEqual(self.telegram(self.created), 0)
        self.assertEqual(self.store.notes(self.student["id"]), [])
        self.assertEqual(self.session.dialog.backend.get_daily_brief()["from_starosta"][0]["text"], "Собрание")

    def test_explicit_homework_time_and_telegram_retry(self):
        result = self.head.call("group_add_homework", {"subject": "матлог", "task": "№5", "remind_at": "18:00"})
        self.assertEqual(result["remind_at"], "2026-10-12 18:00")
        fire = dt.datetime.fromisoformat(result["remind_at"])
        early = fire - dt.timedelta(minutes=1)
        # Первое подключение после выдачи Д/З, но до напоминания.
        self.store.unlink_telegram(42)
        self.store.link_telegram(self.student["id"], 42, fmt(early))
        self.assertEqual(self.web(early), [])
        self.assertEqual(self.telegram(early), 0)
        self.tg.send.side_effect = [TelegramError(503, "попробуй позже"), None]
        self.assertEqual(self.telegram(fire), 0)
        self.assertEqual(self.telegram(fire), 1)
        [event] = self.web(fire)
        self.assertIn("№5", event["text"])
        self.assertEqual(self.tg.send.call_args.args, (42, event["text"]))
        self.assertEqual(self.web(fire), [])
        self.assertEqual(self.telegram(fire), 0)

    def test_homework_defaults_to_day_before_recipient_class(self):
        self.head.call("group_add_homework", {"subject": "матлог", "task": "№7"})
        fire = dt.datetime(2026, 10, 14, 14, 35)  # пара 15 октября в 14:35
        self.assertEqual(self.web(fire - dt.timedelta(minutes=1)), [])
        self.assertEqual(self.telegram(fire - dt.timedelta(minutes=1)), 0)
        self.assertEqual(self.telegram(fire), 1)
        [event] = self.web(fire)
        self.assertIn("15.10 в 14:35", event["text"])

    def test_date_only_late_publication_and_deleted_homework(self):
        self.head.group_add_homework("матлог", "На пятницу", due="friday")  # в пятницу пары нет
        fire = dt.datetime(2026, 10, 15, 19)
        self.assertEqual(self.web(fire - dt.timedelta(minutes=1)), [])
        self.assertEqual(len(self.web(fire)), 1)
        self.head.now = fire + dt.timedelta(minutes=10)
        self.head.group_add_homework("матлог", "Дополнение", due="friday")
        self.assertEqual(len(self.web(self.head.now)), 1)
        ids = [p["id"] for p in self.store.posts("8К51")]
        self.store.delete_posts("8К51", ids)
        self.assertEqual(self.telegram(self.head.now), 0)
        self.assertEqual(self.store.sent_posts(self.student["id"], "web"), set())

    def test_upgrade_preserves_telegram_announcements_and_schedules_existing_homework(self):
        self.head.group_announce("Собрание")
        self.head.group_add_homework("матлог", "№7")
        with self.store.db:
            self.store.db.execute("DROP TABLE post_sent")
            self.store.db.execute("""CREATE TABLE post_sent (post_id INTEGER, account_id INTEGER, sent_at TEXT,
                                     PRIMARY KEY (post_id, account_id))""")
            self.store.db.execute("INSERT INTO post_sent SELECT id, ?, ? FROM group_posts",
                                  (self.student["id"], fmt(self.created)))
        upgraded = Store(self.store.path)
        self.addCleanup(upgraded.db.close)
        self.assertEqual(tick(upgraded, self.tg, self.created, brief=False), 0)
        fire = dt.datetime(2026, 10, 14, 14, 35)
        self.assertEqual(tick(upgraded, self.tg, fire, brief=False), 1)
        self.assertEqual(tick(upgraded, self.tg, fire, brief=False), 0)
        self.assertIn("№7", self.tg.send.call_args.args[1])
        self.assertEqual(len(self.web(fire)), 2)

    def test_expiry_and_invalid_time(self):
        for invalid in ("yesterday", "today 12:00", "2026-10-16 20:00"):
            result = self.head.group_add_homework("матлог", "№7", remind_at=invalid)
            self.assertIn("error", result)
        self.assertEqual(self.store.posts("8К51"), [])
        self.head.group_add_homework("матлог", "№7")
        deadline = dt.datetime(2026, 10, 15, 14, 35)
        self.assertEqual(self.web(deadline), [])
        self.assertEqual(self.telegram(deadline), 0)


if __name__ == "__main__":
    unittest.main()
