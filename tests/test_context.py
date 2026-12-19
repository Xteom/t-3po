import tempfile
import unittest
from pathlib import Path

from t3po.context import Context


NOW = 2_000_000_000
SCOPE = (9, 23, 45)


def msg(n, **fields):
    return {"message_id": n, "date": NOW - 100 + n, "business_connection_id": "c",
            "chat": {"id": 45, "type": "private"}, "from": {"id": 45, "is_bot": False},
            "text": f"turn {n}", **fields}


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.cache = Context(None, SCOPE, clock=lambda: self.now)

    def test_recent_both_speakers_and_old_reply_neighbors_in_order(self):
        for n in reversed(range(1, 26)):
            self.cache.remember(msg(n))
        owner = msg(4, caption="synthetic caption", **{"from": {"id": 23, "is_bot": False}})
        del owner["text"]
        self.cache.discard("c", [4])
        self.cache.remember(owner)
        turns = self.cache.previous(msg(25, reply_to_message=msg(4, text="untrusted quote")))
        ids = list(range(1, 8)) + list(range(15, 25))
        expected = [{"speaker": "owner" if n == 4 else "contact",
                     "text": "synthetic caption" if n == 4 else f"turn {n}",
                     "reply": n == 4} for n in ids]
        self.assertEqual(turns, expected)
        overlap = self.cache.previous(msg(25, reply_to_message=msg(20)))
        self.assertEqual(len(overlap), 10)
        self.assertEqual(sum(t["reply"] for t in overlap), 1)

    def test_explicit_foreign_reply_or_uncached_quote_never_becomes_context(self):
        self.cache.remember(msg(2))
        for parent in (msg(1), msg(2, chat={"id": 777, "type": "private"}),
                       msg(2, business_connection_id="other")):
            self.assertEqual(self.cache.previous(msg(3, reply_to_message=parent)),
                             [{"speaker": "contact", "text": "turn 2", "reply": False}])
        self.assertEqual(self.cache.previous(msg(3, business_connection_id="other")), [])

    def test_ineligible_input_cannot_write_or_read(self):
        self.cache.remember(msg(1))
        for fields in ({"has_protected_content": True}, {"forward_origin": {}},
                       {"forward_from": {}}, {"external_reply": {}}, {"via_bot": {}},
                       {"chat": {"id": 45, "type": "private", "has_protected_content": True}},
                       {"chat": {"id": 45, "type": "group"}}, {"chat": {"id": 46, "type": "private"}},
                       {"from": {"id": 46}}, {"from": {"id": 45, "is_bot": True}},
                       {"sender_business_bot": {}}, {"self_destruct_period_seconds": 3},
                       {"sticker": {"is_view_once": True}}, {"video": {"ttl_seconds": 3}}, {"ephemeral_message_id": 99}, {"date": NOW - 31 * 86400},
                       {"business_connection_id": ""}, {"message_id": True}):
            with self.subTest(fields=fields):
                event = msg(2, **fields)
                self.assertEqual(self.cache.previous(event), [])
                self.cache.remember(event)
        self.assertEqual(len(self.cache.previous(msg(3))), 1)

    def test_character_budget_prioritizes_parent_then_newest(self):
        for n in range(1, 19):
            self.cache.remember(msg(n, text=str(n) * 3500))
        turns = self.cache.previous(msg(19, reply_to_message=msg(2)))
        self.assertLessEqual(sum(len(turn["text"]) for turn in turns), 8000)
        self.assertEqual(turns[0]["text"], "2" * 3500)
        self.assertTrue(turns[0]["reply"])
        self.assertTrue(turns[-1]["text"].startswith("18"))

    def test_retention_deletion_clear_and_volatile_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Context(Path(folder), SCOPE, clock=lambda: self.now, max_messages=2)
            self.assertFalse(cache.persistent)
            for n in range(1, 5):
                cache.remember(msg(n))
            self.assertEqual([t["text"] for t in cache.previous(msg(5))], ["turn 3", "turn 4"])
            cache.discard("other", [4])
            cache.discard("c", [3])
            self.assertEqual(len(cache.previous(msg(5))), 1)
            self.now += 30 * 86400
            self.assertEqual(cache.previous(msg(5, date=self.now)), [])
            cache.remember(msg(6, date=self.now))
            cache.clear()
            self.assertEqual(cache.previous(msg(7, date=self.now)), [])
            cache.remember(msg(8, date=self.now))
            cache.close()
            self.assertEqual(list(Path(folder).iterdir()), [])
            self.assertEqual(Context(Path(folder), SCOPE).previous(msg(9)), [])

    def test_failed_secure_key_provider_uses_ram(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            key = Mock(side_effect=RuntimeError("locked"))
            cache = Context(Path(folder), SCOPE, persist=True, key_provider=key,
                            clock=lambda: NOW)
            self.assertFalse(cache.persistent)
            cache.remember(msg(1))
            self.assertEqual(cache.previous(msg(2))[0]["text"], "turn 1")
            cache.close()
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_encrypted_restart_scope_activation_and_clear(self):
        try:
            from cryptography.fernet import Fernet
        except ImportError:
            self.skipTest("optional cryptography package")
        key = Fernet.generate_key()
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            def opened(scope=SCOPE):
                return Context(directory, scope, persist=True, key_provider=lambda: key,
                               clock=lambda: self.now)
            cache = opened()
            self.assertTrue(cache.persistent)
            activation = cache.activated_at
            cache.remember(msg(1, text="fictional confidential caption"))
            cache.close()
            self.now += 10
            cache = opened()
            self.assertEqual(cache.activated_at, activation)
            self.assertEqual(cache.previous(msg(2))[0]["text"], "fictional confidential caption")
            other = opened((10, 23, 45))
            self.assertEqual(other.previous(msg(2)), [])
            other.close()
            cache.clear()
            cache.close()
            cache = opened()
            self.assertEqual(cache.activated_at, self.now)
            self.assertEqual(cache.previous(msg(2)), [])
            cache.close()
            for file in directory.iterdir():
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(b"fictional confidential caption", file.read_bytes())

    def test_unusable_key_falls_back_without_modifying_encrypted_history(self):
        try:
            from cryptography.fernet import Fernet
        except ImportError:
            self.skipTest("optional cryptography package")
        with tempfile.TemporaryDirectory() as folder:
            key = Fernet.generate_key()
            def opened(secret):
                return Context(Path(folder), SCOPE, persist=True, key_provider=lambda: secret,
                               clock=lambda: NOW)
            first = opened(key)
            first.remember(msg(1))
            first.close()
            fallback = opened(Fernet.generate_key())
            self.assertFalse(fallback.persistent)
            fallback.remember(msg(2))
            fallback.close()
            first = opened(key)
            self.assertEqual([t["text"] for t in first.previous(msg(3))], ["turn 1"])
            first.close()

    def test_since_removes_prior_turns_across_connections_but_keeps_boundary(self):
        for n in range(1, 5):
            self.cache.remember(msg(n))
        self.cache.remember(msg(1, business_connection_id="other"))
        self.cache.since(msg(3)["date"])
        self.assertEqual([t["text"] for t in self.cache.previous(msg(6))], ["turn 3", "turn 4"])
        self.assertEqual(self.cache.previous(msg(6, business_connection_id="other")), [])

    def test_disappearing_applies_only_to_identified_message_or_media(self):
        from t3po.context import disappearing
        for fields in ({"is_view_once": True}, {"ephemeral_message_id": 1},
                       {"self_destruct_period_seconds": 3}, {"ttl_seconds": 10}):
            for event in (fields, {"photo": [fields]}, {"document": fields}):
                with self.subTest(event=event):
                    self.assertTrue(disappearing(event))
        for fields in ({"message_auto_delete_timer": 24}, {"auto_delete_time": 60},
                       {"is_paid_post": True}, {"ttl_seconds": 0}, {"ttl_seconds": -1},
                       {"reply_to_message": {"ttl_seconds": 5}}):
            self.assertFalse(disappearing(fields))

    def test_ram_cleanup_also_removes_saved_rows_by_scope_and_connection(self):
        try:
            from cryptography.fernet import Fernet
        except ImportError:
            self.skipTest("optional cryptography package")
        from unittest.mock import Mock
        key = Fernet.generate_key()
        for operation in ("discard", "since", "purge", "clear"):
            for request_persistence in (False, True):
                with self.subTest(operation=operation, fallback=request_persistence), \
                        tempfile.TemporaryDirectory() as folder:
                    directory = Path(folder)
                    def saved(scope=SCOPE):
                        return Context(directory, scope, clock=lambda: NOW, persist=True,
                                       key_provider=lambda: key)
                    earlier = saved()
                    earlier.remember(msg(1))
                    earlier.remember(msg(2))
                    earlier.remember(msg(1, business_connection_id="other"))
                    earlier.close()
                    independent = saved((10, 23, 45))
                    independent.remember(msg(1))
                    independent.close()
                    now = NOW
                    locked = Mock(side_effect=ValueError("locked"))
                    ram = Context(directory, SCOPE, persist=request_persistence,
                                  key_provider=locked, clock=lambda: now)
                    self.assertFalse(ram.persistent)
                    self.assertEqual(ram.previous(msg(3)), [])
                    ram.remember(msg(3, text="RAM-only synthetic turn"))
                    if operation == "clear":
                        ram.clear()
                    elif operation == "discard":
                        ram.discard("c", [1])
                    elif operation == "since":
                        ram.since(msg(2)["date"])
                    else:
                        now = msg(1)["date"] + 30 * 86400
                        ram.purge()
                    ram.close()
                    self.assertEqual(locked.call_count, int(request_persistence))
                    reopened = saved()
                    self.assertEqual([r["text"] for r in reopened.previous(msg(4))],
                                     [] if operation == "clear" else ["turn 2"])
                    self.assertEqual(len(reopened.previous(msg(4, business_connection_id="other"))),
                                     int(operation == "discard"))
                    reopened.close()
                    independent = saved((10, 23, 45))
                    self.assertEqual(len(independent.previous(msg(4))), 1)
                    independent.close()
                    self.assertNotIn(b"RAM-only synthetic turn", (directory / "context.sqlite3").read_bytes())

    def test_ram_cleanup_never_creates_missing_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "missing"
            ram = Context(directory, SCOPE)
            ram.purge()
            ram.since(NOW)
            ram.discard("c", [1])
            ram.clear()
            ram.close()
            self.assertFalse(directory.exists())
