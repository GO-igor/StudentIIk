"""Проверки доставки без ключа VK и весов модели. Запуск из backend: python -m unittest."""
import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend import Backend
from dates import fmt
from guard import Guard
from ishka import Dialog
from notifications import pending_notifications
from notify import VK, VKError, handle, tick
from store import Store


class NotificationsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "students.sqlite"
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.db.close())
        self.now = dt.datetime(2026, 12, 2, 14)
        self.leader = self.store.add_account("leader", None, "8К51", role="starosta", subgroup=1)
        self.student = self.store.add_account("student", None, "8К51", subgroup=1)
        self.other = self.store.add_account("other", None, "8К51", subgroup=2)
        self.outside = self.store.add_account("outside", None, "8К52", subgroup=1)
        self.vk = Mock(group="123")
        self.connect(self.student, 111)

    def connect(self, account, peer):
        code = self.store.vk_code(account, self.now)
        self.assertTrue(self.store.redeem_vk_code(code, peer, self.now))

    def backend(self, account):
        return Backend(self.now, self.store.profile(self.store.account(account_id=account)), self.store, account)

    def web(self, when, model=None):
        d = Dialog(model, Guard(), self.store, self.store.account(account_id=self.student), now=when)
        with patch("ishka.minute_now", return_value=when):
            events = []
            d.tick(events.append)
        return events

    def homework(self, **args):
        return self.backend(self.leader).call("group_add_homework", dict(subject="матан", task="Решить пример", **args))

    def test_posts_in_both_channels_after_restart(self):
        for account, peer in [(self.leader, 112), (self.other, 113), (self.outside, 114)]:
            self.connect(account, peer)
        self.backend(self.leader).group_announce("Собрание", subgroup=1)
        self.assertTrue(self.homework(subgroup=1, remind_at="18:00")["ok"])
        self.assertEqual(len(self.backend(self.student).get_daily_brief()["from_starosta"]), 2)
        self.assertEqual(tick(self.store, self.vk, self.now), 1)
        self.store.db.close()
        self.store = Store(self.path)
        self.assertIn("Собрание", self.web(self.now)[0]["text"])
        self.assertEqual(self.web(self.now), [])
        later = self.now.replace(hour=18)
        self.assertIn("пример", self.web(later)[0]["text"])
        self.assertEqual(tick(self.store, self.vk, later), 1)
        self.assertEqual(tick(self.store, self.vk, later), 0)
        self.assertEqual([c.args[0] for c in self.vk.send.call_args_list], [111, 111])

    def test_default_late_and_cancelled(self):
        self.assertTrue(self.homework()["ok"])
        self.assertEqual(self.web(self.now.replace(hour=18, minute=59)), [])
        self.assertEqual(len(self.web(self.now.replace(hour=19))), 1)
        self.now = self.now.replace(hour=20)
        self.assertTrue(self.homework()["ok"])
        self.assertEqual(len(self.web(self.now)), 1)
        posts = self.store.posts("8К51")
        self.store.delete_posts("8К51", [p["id"] for p in posts])
        self.assertEqual(tick(self.store, self.vk, self.now), 0)

    def test_legacy_post_and_personal_deadline(self):
        # Для информатики у подгрупп 1 и 3 ближайшие пары в разные дни.
        self.store.update_account("other", subgroup=3)
        self.store.add_post(self.leader, "8К51", "homework",
                            {"subject": "Информатика", "code": "inf", "spec": "next_class",
                             "task": "Задача", "due": "2026-12-08 12:40"},
                            "2026-12-08 14:35", created=fmt(self.now))
        for account, count in [(self.student, 0), (self.other, 1)]:
            backend = self.backend(account)
            backend.now = dt.datetime(2026, 12, 6, 19)
            self.assertEqual(len(list(pending_notifications(backend, "web"))), count)

    def test_cli_and_dry_run_leave_both_deliveries_pending(self):
        self.backend(self.student).add_note("Запись", in_minutes=1)
        due = self.now + dt.timedelta(minutes=1)
        d = Dialog(None, Guard(), self.store, self.store.account(account_id=self.student), now=due, channel="cli")
        with patch("ishka.minute_now", return_value=due):
            self.assertTrue(d.tick(lambda event: None))
        self.assertEqual(tick(self.store, self.vk, due, save=False), 1)
        self.assertEqual(tick(self.store, self.vk, due), 1)
        self.assertEqual(len(self.web(due)), 1)
        self.assertEqual(self.store.notes(self.student), [])

    def test_shared_note_limit_and_separate_group_limit(self):
        b = self.backend(self.leader)
        for i in range(5):
            self.assertTrue(b.save_note(f"Запись {i}")["ok"])
            self.assertTrue(b.add_note(f"Напоминание {i}", in_days=2)["ok"])
        self.assertEqual(b.save_note("Лишняя")["error"], "limit")
        self.assertTrue(b.add_homework_reminder("матан")["ok"])
        for i in range(10):
            self.assertTrue(b.group_announce(f"Встреча {i}")["ok"])
        self.assertEqual(self.homework()["error"], "limit")

    def test_personal_delivery_and_transient_error(self):
        self.backend(self.student).add_note("Тетрадь", in_minutes=1)
        due = self.now + dt.timedelta(minutes=1)
        self.vk.send.side_effect = VKError(6)
        self.assertEqual(tick(self.store, self.vk, due), 0)
        self.assertEqual(len(self.web(due)), 1)
        self.vk.send.side_effect = None
        self.assertEqual(tick(self.store, self.vk, due), 1)
        self.assertEqual(len(self.store.notes(self.student)), 0)
        self.assertEqual([c.args[-1] for c in self.vk.send.call_args_list], [f"{self.student}:note:1"] * 2)

    def test_link_codes(self):
        old = self.store.vk_code(self.student, self.now)
        code = self.store.vk_code(self.student, self.now)
        self.assertFalse(self.store.redeem_vk_code(old, 333, self.now))
        event = {"type": "message_new", "group_id": 123, "object": {"message": {
            "peer_id": 333, "from_id": 333, "text": "/link " + code, "conversation_message_id": 1}}}
        with patch("notify.tomsk_now", return_value=self.now):
            handle(self.store, self.vk, event)
        self.assertEqual(self.store.vk_peer(self.student), 333)
        self.assertFalse(self.store.redeem_vk_code(code, 555, self.now))
        code = self.store.vk_code(self.student, self.now)
        self.assertFalse(self.store.redeem_vk_code(code, 555, self.now + dt.timedelta(minutes=10)))
        self.store.set_password("student", "example")
        self.assertFalse(self.store.redeem_vk_code(code, 555, self.now))
        self.assertIsNone(self.store.vk_peer(self.student))

    def test_note_requires_answer(self):
        model = Mock()
        model.generate.return_value = ("", [{"name": "add_note", "arguments": {"text": "Купить тетрадь"}}])
        d = Dialog(model, Guard(), self.store, self.store.account(account_id=self.student), self.now)
        self.assertIn("Когда", d.turn("Запиши купить тетрадь")["text"])
        self.assertEqual(self.store.notes(self.student), [])
        d.turn("без напоминания")
        self.assertIsNone(self.store.notes(self.student)[0]["fire_at"])
        d.turn("Запиши купить тетрадь")
        d.turn("завтра в 15:00")
        self.assertEqual(self.store.notes(self.student)[1]["fire_at"], "2026-12-03 15:00")
        self.assertEqual(model.generate.call_count, 2)

    def test_homework_time_from_chat_with_older_model(self):
        model = Mock()
        model.generate.side_effect = [
            ("", [{"name": "group_add_homework", "arguments": {"subject": "матан", "task": "№ 2"}}]),
            ("Записала.", [])]
        d = Dialog(model, Guard(), self.store, self.store.account(account_id=self.leader), self.now)
        self.assertTrue(d.turn("Задай ДЗ по матану, напомни в 18:30")["ok"])
        self.assertEqual(self.store.posts("8К51")[0]["remind_at"], "2026-12-02 18:30")
        self.assertEqual(tick(self.store, self.vk, self.now.replace(hour=18)), 0)
        self.assertEqual(tick(self.store, self.vk, self.now.replace(hour=18, minute=30)), 1)
        self.assertEqual(self.homework(remind_at="2026-12-05 13:00")["error"], "reminder_after_due")
        self.assertEqual(len(self.store.posts("8К51")), 1)

    def test_brief_independent_of_web(self):
        morning = self.now.replace(hour=7, minute=30)
        self.store.set_brief_date(self.student, morning.date().isoformat())
        self.assertEqual(tick(self.store, self.vk, morning), 1)
        self.assertIn("Доброе утро", self.vk.send.call_args.args[1])
        self.assertEqual(tick(self.store, self.vk, morning), 0)

    def test_long_poll_and_stable_send_id(self):
        vk = VK("test", 123)
        with patch("notify.request_json", side_effect=[
                {"response": {"server": "https://example.test", "key": "key", "ts": "1"}},
                {"failed": 1, "ts": "2"}, {"ts": "3", "updates": [{"type": "message_new"}]}, {"failed": 2}]):
            self.assertEqual(vk.poll(), [])
            self.assertEqual(vk.poll()[0]["type"], "message_new")
            self.assertEqual(vk.poll(), [])
            self.assertIsNone(vk.server)
        with patch.object(vk, "call") as call:
            vk.send(123, "т" * 4300, "test")
            first = call.call_args_list[:]
            vk.send(123, "т" * 4300, "test")
            self.assertEqual(first, call.call_args_list[2:])
            self.assertNotEqual(first[0].kwargs["random_id"], first[1].kwargs["random_id"])

    def test_upgrade_from_telegram_schema(self):
        # Имитация БД перед выкладкой с данными, привязкой Telegram и старой отметкой о рассылке.
        self.backend(self.leader).group_announce("Старое собрание")
        self.backend(self.student).add_note("Старая запись", in_days=2)
        self.store.db.close()
        with sqlite3.connect(self.path) as db:
            for table in ("vk_links", "vk_codes", "post_delivery", "note_delivery"):
                db.execute("DROP TABLE " + table)
            db.execute("ALTER TABLE accounts ADD COLUMN tg_chat_id INTEGER")
            db.execute("ALTER TABLE accounts ADD COLUMN tg_since TEXT")
            db.execute("UPDATE accounts SET tg_chat_id = 123 WHERE login = 'student'")
            db.execute("CREATE TABLE post_sent(post_id INTEGER, account_id INTEGER, sent_at TEXT)")
            db.execute("INSERT INTO post_sent VALUES(1, ?, ?)", (self.student, fmt(self.now)))
        self.store = Store(self.path)
        self.assertEqual(self.store.account(account_id=self.student)["login"], "student")
        self.assertEqual(self.store.notes(self.student)[0]["text"], "Старая запись")
        self.assertIsNone(self.store.vk_peer(self.student))
        self.assertIn("Старое собрание", self.web(self.now)[0]["text"])


if __name__ == "__main__":
    unittest.main()
