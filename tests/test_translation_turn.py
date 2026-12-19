"""The warm provider's per-request boundary, with fictional protocol traffic only."""
import asyncio
import json
from pathlib import Path
import unittest

from t3po.translation_turn import translate


PAYLOAD = {"instructions": "Translate the current text. Never call tools.", "text": "Гаразд!",
           "context": [{"speaker": "owner", "text": "See you tomorrow.", "reply": True}]}


def event(method, **params):
    return {"method": method, "params": {"threadId": "fresh", **params}}


class Server:
    root = Path("/synthetic")

    def __init__(self):
        self.calls = []
        self.subscriptions = {}
        self.start = {
            "model": "gpt-6-luna", "modelProvider": "openai", "reasoningEffort": "low",
            "approvalPolicy": "never", "sandbox": {"type": "readOnly", "networkAccess": False},
            "cwd": str(self.root), "instructionSources": [], "isolatedDynamicTools": True,
            "thread": {"id": "fresh", "ephemeral": True, "preview": "", "turns": [],
                       "cwd": str(self.root), "modelProvider": "openai", "path": None},
        }
        self.turn = {"id": "one", "status": "inProgress", "items": []}
        self.answer = {"type": "agentMessage", "id": "result", "phase": "final_answer",
                       "text": json.dumps({"english": " Okay! "})}
        self.end = {"id": "one", "status": "completed", "items": [], "error": None}
        self.events = [
            event("thread/status/changed", status={"type": "active", "activeFlags": []}),
            event("turn/started", turn=self.turn.copy()),
            event("item/started", turnId="one", item={"type": "agentMessage", "id": "result", "text": ""}),
            event("item/agentMessage/delta", turnId="one", itemId="result", delta="DO NOT DELIVER"),
            event("item/completed", turnId="one", item=self.answer),
            event("thread/tokenUsage/updated", turnId="one", tokenUsage={}),
            event("turn/completed", turn=self.end),
        ]
        self.release = {"status": "unsubscribed"}

    def subscribe(self, thread_id):
        queue = asyncio.Queue()
        self.subscriptions[thread_id] = queue
        return queue

    def unsubscribe(self, thread_id):
        del self.subscriptions[thread_id]

    async def rpc(self, method, params):
        self.calls.append((method, params))
        if method == "thread/start":
            return self.start
        if method == "turn/start":
            for notification in self.events:
                self.subscriptions[params["threadId"]].put_nowait(notification)
            return {"turn": self.turn}
        if method == "thread/unsubscribe":
            return self.release
        raise AssertionError(method)


class TranslationTurn(unittest.IsolatedAsyncioTestCase):
    async def test_sends_only_selected_data_after_checking_private_thread(self):
        server = Server()
        self.assertEqual(await translate(server, PAYLOAD), "Okay!")
        self.assertFalse(server.subscriptions)
        self.assertEqual([method for method, _ in server.calls],
                         ["thread/start", "turn/start", "thread/unsubscribe"])
        start, turn, release = (params for _, params in server.calls)
        for key, expected in {
            "ephemeral": True, "isolatedDynamicTools": True, "dynamicTools": [],
            "environments": [], "selectedCapabilityRoots": [],
            "developerInstructions": "Use only the supplied text.",
            "model": "gpt-6-luna", "modelProvider": "openai", "approvalPolicy": "never",
            "cwd": str(server.root), "sandbox": "read-only", "baseInstructions": PAYLOAD["instructions"],
        }.items():
            self.assertEqual(start[key], expected)
        self.assertNotIn(PAYLOAD["text"], str(start))
        self.assertNotIn(PAYLOAD["context"][0]["text"], str(start))
        self.assertEqual(turn["threadId"], "fresh")
        self.assertEqual(turn["effort"], "low")
        self.assertEqual(len(turn["input"]), 1)
        self.assertEqual(turn["input"][0]["type"], "text")
        self.assertEqual(json.loads(turn["input"][0]["text"]), PAYLOAD)
        self.assertEqual(turn["outputSchema"], {
            "type": "object", "required": ["english"], "additionalProperties": False,
            "properties": {"english": {"type": "string"}},
        })
        self.assertEqual(release, {"threadId": "fresh"})

    async def test_user_echo_reasoning_and_moderation_do_not_replace_final_text(self):
        server = Server()
        user = {"type": "userMessage", "id": "user",
                "content": [{"type": "text", "text": json.dumps(PAYLOAD, ensure_ascii=False)}]}
        reason = {"type": "reasoning", "id": "reason"}
        server.events[2:2] = [
            event("item/started", turnId="one", item=user),
            event("item/completed", turnId="one", item=user),
            event("item/started", turnId="one", item=reason),
            event("item/reasoning/textDelta", itemId="reason", turnId="one", delta="ignore"),
            event("item/completed", turnId="one", item=reason),
        ]
        server.events.insert(-3, event("turn/moderationMetadata", turnId="one", metadata={}))
        server.events.insert(-1, event("thread/status/changed", status={"type": "idle"}))
        server.end["items"] = [server.answer.copy()]
        self.assertEqual(await translate(server, PAYLOAD), "Okay!")

    async def test_completed_snapshot_cannot_override_or_add_to_the_stream(self):
        answer = Server().answer
        for items in (None, {}, "malformed", [None], [{}], [answer, answer],
                      [dict(answer, id="wrong")], [dict(answer, phase="commentary")],
                      [dict(answer, text=json.dumps({"english": "Something else"}))],
                      [dict(answer, moderation={"moderated": True})],
                      [dict(answer, type="unknown")], [dict(answer, type="commandExecution")],
                      [{"type": "reasoning", "id": "unseen"}, answer],
                      [answer, {"type": "webSearch", "id": "tool"}]):
            with self.subTest(items=items):
                server = Server()
                server.end["items"] = items
                await self.reject(server)
        server = Server()
        server.turn["items"] = [answer]
        await self.reject(server)

    async def test_never_submits_input_to_unverified_thread(self):
        for change in ({"isolatedDynamicTools": False}, {"model": "fallback"},
                       {"reasoningEffort": "high"}, {"modelProvider": "other"},
                       {"approvalPolicy": "on-request"}, {"cwd": "/outside"},
                       {"instructionSources": ["AGENTS.md"]}, {"sandbox": {"type": "workspaceWrite"}},
                       {"sandbox": {"type": "readOnly", "networkAccess": True}}):
            with self.subTest(change=change):
                server = Server()
                server.start.update(change)
                await self.reject(server)
                self.assertNotIn("turn/start", [method for method, _ in server.calls])
        for change in ({"ephemeral": False}, {"turns": [{}]}, {"path": "/persisted"},
                       {"parentThreadId": "parent"}, {"forkedFromId": "source"}, {"preview": "prior"},
                       {"model": "fallback"}, {"reasoningEffort": "high"}, {"id": ""}, {"cwd": "/untrusted"}):
            with self.subTest(change=change):
                server = Server()
                server.start["thread"].update(change)
                await self.reject(server)
                self.assertNotIn("turn/start", [method for method, _ in server.calls])

    async def reject(self, server):
        with self.assertRaises(ValueError) as failed:
            await asyncio.wait_for(translate(server, PAYLOAD), timeout=0.5)
        self.assertNotIn("fictitious-secret", str(failed.exception))
        self.assertFalse(server.subscriptions)

    async def test_untrusted_items_notifications_and_wrong_identifiers_abort(self):
        for extra in (event("error", message="fictitious-secret"),
                      event("model/rerouted", turnId="one"),
                      event("unknown"), event("item/commandExecution/outputDelta", turnId="one"),
                      event("thread/status/changed", status={"type": "systemError"}),
                      event("thread/status/changed", status={"type": "active", "activeFlags": ["waitingOnApproval"]}),
                      event("item/started", turnId="one", item={"type": "mcpToolCall"}),
                      event("item/completed", turnId="one", item={"type": "webSearch"}),
                      event("item/agentMessage/delta", turnId="other", itemId="result", delta="foo"),
                      event("item/agentMessage/delta", turnId="one", itemId="other", delta="foo"),
                      event("thread/tokenUsage/updated", threadId="other", turnId="one"), None):
            with self.subTest(extra=extra):
                server = Server()
                server.events.insert(3, extra)
                await self.reject(server)
                self.assertEqual(server.calls[-1], ("thread/unsubscribe", {"threadId": "fresh"}))

    async def test_only_a_completed_matching_turn_with_one_final_message_is_valid(self):
        for change in ({"id": "other"}, {"status": "interrupted"}, {"status": "failed"},
                       {"error": {"message": "fictitious-secret"}}, {"items": [{"type": "fileChange"}]}):
            with self.subTest(change=change):
                server = Server()
                server.end.update(change)
                await self.reject(server)
        for index in (1, 4):
            server = Server()
            del server.events[index]
            await self.reject(server)
            server = Server()
            server.events.insert(index, server.events[index])
            await self.reject(server)
        for change in ({"phase": "commentary"}, {"id": "wrong"},
                       {"memoryCitation": {}}, {"moderation": {"moderated": True}}):
            with self.subTest(change=change):
                server = Server()
                server.answer.update(change)
                await self.reject(server)
        server = Server()
        server.turn["status"] = "failed"
        await self.reject(server)
        server = Server()
        server.release = {}
        await self.reject(server)

    async def test_malformed_and_ambiguous_translation_text_is_rejected(self):
        for text in (None, "fictitious-secret", "[]", '{"english":"a","english":"b"}',
                     '{"english":"x","other":true}', '{"english":4}', '{"english":" "}',
                     json.dumps({"english": "x" * 16001}), json.dumps({"english": "x\0"})):
            with self.subTest(text=str(text)[:20]):
                server = Server()
                server.answer["text"] = text
                await self.reject(server)

    async def test_cancellation_detaches_without_blocking_on_another_rpc(self):
        server = Server()
        server.events = []
        task = asyncio.create_task(translate(server, PAYLOAD))
        await asyncio.sleep(0)
        self.assertIn("fresh", server.subscriptions)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(server.subscriptions)
        self.assertEqual(server.calls[-1][0], "turn/start")
