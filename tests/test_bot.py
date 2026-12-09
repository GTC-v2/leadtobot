from auth_fixture import authenticated_registrations
import concurrent.futures
import json
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from bot import ApiError, Bot, InstanceLock
from store import Store, RuleError, parse_csv, normalize_phone


class FakeTelegram:
    def __init__(self):
        self.sent = []
        self.member = True
        self.fail = False

    def call(self, method, **payload):
        if method == "getChatMember":
            return {"status": "member" if self.member else "left"}
        if method == "sendMessage":
            if self.fail:
                raise ApiError(503)
            self.sent.append(payload)
            return {"message_id": len(self.sent)}
        return True


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        authenticated_registrations(self)
        # Stable identities for existing workflow assertions. Random allocation
        # and concurrent approval are covered separately without this fixture.
        chooser = patch('secrets.choice', side_effect=lambda values: values[0])
        chooser.start()
        self.addCleanup(chooser.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "test.sqlite3"
        self.s = Store(self.path)
        self.api = FakeTelegram()
        self.bot = Bot(self.s, self.api, {100})
        with self.s.tx() as db:
            self.s.put(db, "group", -100123)
            self.admin, _ = self.s.register(db, {"id": 100, "first_name": "Admin"}, True)
            self.a, _ = self.s.register(db, {"id": 101, "first_name": "Alice"}, True)
            self.b, _ = self.s.register(db, {"id": 102, "first_name": "Bob"}, True)
            self.s.import_rows(db, [(i, f"Example {i}", [f"+1202555{i:04d}"], "Test address") for i in range(1, 41)])
            self.s.distribute(db, [self.a['id'], self.b['id']])

    def tearDown(self):
        self.temp.cleanup()

    def get(self, user=None):
        with self.s.tx() as db:
            return self.s.next(db, user or self.a)

    def finish(self, lead, status="answered", user=None, hours=None, now=None):
        with self.s.tx() as db:
            self.s.finish(db, user or self.a, lead["id"], lead["version"], status, hours, now)

    def message(self, update_id, text="", uid=101, callback=None):
        actor = {"id": uid, "first_name": "Test User"}
        message = {"message_id": update_id, "chat": {"id": uid, "type": "private"}, "from": actor, "text": text}
        if callback:
            return {"update_id": update_id, "callback_query": {"id": str(update_id), "from": actor, "message": message, "data": callback}}
        return {"update_id": update_id, "message": message}

    def test_simultaneous_assignment_never_overlaps(self):
        with self.s.tx() as db:
            users = [self.s.register(db, {"id": 200 + i, "first_name": f"User {i}"}, True)[0] for i in range(18)]
            self.s.import_rows(db, [(i, f"Extra {i}", [f"+1202555{i:04d}"], "") for i in range(41, 65)])
            self.s.distribute(db, [u['id'] for u in users])
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            ids = list(pool.map(lambda u: self.get(u)["id"], users))
        self.assertEqual(len(set(ids)), 18)

    def test_concurrent_requests_same_user_get_same_lead(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: self.get()["id"], range(16)))
        self.assertEqual(len(set(ids)), 1)

    def test_next_cannot_skip_unfinished_lead(self):
        first = self.get()
        self.assertEqual(first["id"], self.get()["id"])

    def test_wrong_owner_and_stale_buttons_rejected(self):
        first = self.get()
        with self.assertRaises(RuleError):
            self.finish(first, user=self.b)
        self.finish(first)
        with self.assertRaises(RuleError):
            self.finish(first, "invalid")

    def test_outcomes_retained_and_do_not_reenter_pool(self):
        for status in ["answered", "no_answer", "invalid", "dnc"]:
            first = self.get()
            self.finish(first, status)
            self.assertNotEqual(first["id"], self.get(self.b)["id"])

    def test_callback_survives_restart_keeps_owner_and_prioritizes_due(self):
        first = self.get()
        now = time.time()
        self.finish(first, "callback", hours="1", now=now)
        self.s = Store(self.path)
        self.assertNotEqual(first["id"], self.get(self.b)["id"])
        with self.s.tx() as db:
            returned = self.s.next(db, self.a, now=now + 3601)
        self.assertEqual(first["id"], returned["id"])

    def test_due_callback_does_not_interrupt_active_lead(self):
        first = self.get()
        self.finish(first, "callback", hours="1", now=10)
        with self.s.tx() as db:
            second = self.s.next(db, self.a, now=20)
            self.s.due_callbacks(db, now=5000)
            current = self.s.next(db, self.a, now=5000)
        self.assertEqual(second["id"], current["id"])
        self.assertNotEqual(first["id"], current["id"])

    def test_callback_scheduler_is_idempotent(self):
        first = self.get()
        self.finish(first, "callback", hours="1", now=10)
        with self.s.tx() as db:
            self.s.due_callbacks(db, 5000)
            before = db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
            self.s.due_callbacks(db, 5000)
            after = db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
        self.assertEqual(before, after)

    def test_next_day_preserves_local_time_across_dst(self):
        from datetime import datetime
        now = datetime(2026, 10, 24, 12, tzinfo=self.s.zone).timestamp()
        first = self.get()
        self.finish(first, "callback", hours="tomorrow", now=now)
        with self.s.read() as db:
            due = db.execute("SELECT due FROM leads WHERE id=?", (first["id"],)).fetchone()[0]
        self.assertEqual(datetime.fromtimestamp(due, self.s.zone).hour, 12)
        self.assertEqual(due - now, 25 * 3600)

    def test_undo_cancels_callback_and_preserves_note(self):
        first = self.get()
        self.finish(first, "callback", hours="1", now=10)
        with self.s.tx() as db:
            self.s.note(db, self.a, "Ask for the owner")
            reopened = self.s.undo(db, self.a)
            self.s.due_callbacks(db, 5000)
            notes = db.execute("SELECT COUNT(*) FROM events WHERE kind='note'").fetchone()[0]
        self.assertEqual(reopened["status"], "active")
        self.assertIsNone(reopened["due"])
        self.assertEqual(notes, 1)

    def test_undo_does_not_displace_active_lead(self):
        first = self.get()
        self.finish(first)
        second = self.get()
        with self.s.tx() as db:
            with self.assertRaises(RuleError):
                self.s.undo(db, self.a)
        self.assertEqual(second["id"], self.get()["id"])

    def test_notes_do_not_attach_to_new_lead_implicitly(self):
        first = self.get()
        self.finish(first)
        self.get()
        with self.s.tx() as db:
            with self.assertRaises(RuleError):
                self.s.note(db, self.a, "Late note for previous lead")

    def test_revoke_blocks_actions_and_keeps_reservation(self):
        first = self.get()
        with self.s.tx() as db:
            db.execute("UPDATE users SET approved=0 WHERE id=?", (self.a["id"],))
        with self.assertRaises(RuleError):
            self.get()
        with self.assertRaises(RuleError):
            self.finish(first)
        self.assertNotEqual(first["id"], self.get(self.b)["id"])

    def test_import_normalizes_and_deduplicates_all_phones(self):
        rows, errors = parse_csv(b'business_name,phone,phone_2,address\nDuplicate,(202) 555-0001,,A\nNew,+442079460001,+12025550002,B\nValid,+442079460002,,C\nBad,letters,,D\n')
        with self.s.tx() as db:
            added, duplicates = self.s.import_rows(db, rows)
        self.assertEqual(added, 1)
        self.assertEqual(duplicates, [2, 3])
        self.assertEqual(len(errors), 1)
        self.assertEqual(normalize_phone("0012025550001"), "+12025550001")

    def test_duplicate_update_does_not_repeat_outcome_or_note(self):
        first = self.get()
        update = self.message(1, callback=f"answered:{first['id']}:{first['version']}")
        self.bot.process(update)
        self.bot.process(update)
        note = self.message(2, "Call went well")
        self.bot.process(note)
        self.bot.process(note)
        with self.s.read() as db:
            running = self.s.current(db, self.a)
        end = self.message(3, callback=f"end:{running['id']}:{running['version']}")
        self.bot.process(end)
        self.bot.process(end)
        with self.s.read() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='call_started'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='answered'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='note'").fetchone()[0], 1)

    def test_non_admin_cannot_approve_or_see_identity_directory(self):
        self.bot.process(self.message(1, "/users"))
        self.bot.process(self.message(2, callback=f"approve:{self.b['id']}"))
        with self.s.read() as db:
            private = [json.loads(r[0])["text"] for r in db.execute("SELECT payload FROM outbox WHERE chat_id=101")]
        self.assertFalse(any("Telegram ID:" in t for t in private))
        self.assertTrue(any("Unknown" in t for t in private))

    def test_non_member_cannot_receive_new_leads(self):
        self.api.member = False
        self.bot.process(self.message(1, "/next"))
        with self.s.read() as db:
            self.assertIsNone(self.s.current(db, self.a))

    def test_pending_user_has_unique_id_but_no_lead(self):
        self.bot.process(self.message(1, "/start", uid=999))
        self.bot.process(self.message(2, "/next", uid=999))
        with self.s.read() as db:
            user = db.execute("SELECT * FROM users WHERE telegram_id=999").fetchone()
            self.assertEqual(user["approved"], 0)
            self.assertIsNone(self.s.current(db, user))
            request = db.execute("SELECT payload FROM outbox WHERE chat_id=100").fetchone()
            self.assertIn("Access request", request[0])

    def test_main_group_has_compact_status_and_full_notes_without_contact_fields(self):
        first = self.get()
        self.finish(first)
        with self.s.tx() as db:
            self.s.note(db, self.a, "Follow up with the owner")
        with self.s.read() as db:
            messages = "\n".join(r[0] for r in db.execute("SELECT payload FROM outbox WHERE chat_id=-100123"))
        self.assertIn("Alice (USER-2)", messages)
        self.assertIn("Follow up with the owner", messages)
        self.assertNotIn("+12025550001", messages)
        self.assertIn("Alice", messages)
        self.assertIn("added a note", messages)

    def test_outbox_failure_does_not_lose_notification(self):
        self.finish(self.get(), "no_answer")
        self.api.fail = True
        self.bot.flush()
        with self.s.read() as db:
            row = db.execute("SELECT * FROM outbox LIMIT 1").fetchone()
        self.assertIsNone(row["sent"])
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["dead"], 0)

    def test_stale_callback_reminder_suppressed_after_undo(self):
        first = self.get()
        self.finish(first, "callback", hours="1", now=10)
        with self.s.tx() as db:
            self.s.due_callbacks(db, 5000)
            self.s.undo(db, self.a)
        for _ in range(8):
            self.bot.last_send.clear()
            self.bot.flush()
        self.assertFalse(any("CALLBACK DUE" in m["text"] for m in self.api.sent))

    def test_group_backlog_does_not_starve_private_messages(self):
        with self.s.tx() as db:
            for i in range(150):
                self.s.send(db, -100123, f"Group {i}")
            self.s.send(db, 101, "Private response")
        self.bot.flush()
        self.assertTrue(any(m["text"] == "Private response" for m in self.api.sent))

    def test_backup_is_consistent(self):
        self.get()
        dest = Path(self.temp.name) / "backup.sqlite3"
        self.s.backup(dest)
        restored = Store(dest)
        with restored.read() as db:
            self.assertIsNotNone(restored.current(db, self.a))

    def test_second_local_poller_blocked(self):
        with InstanceLock(self.path):
            with self.assertRaises(SystemExit):
                with InstanceLock(self.path):
                    pass


if __name__ == "__main__":
    unittest.main()
