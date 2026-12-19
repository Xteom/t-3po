"""Exercise a real stdio child process with an entirely fictional subscription."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import socket
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from t3po.codex import Codex, CodexError


_FAKE = r'''
import json, os, sys, time
from pathlib import Path
base = Path(__file__).parent
config = (base / "mode").read_text()
def record(**fields):
    with (base / "events").open("a") as log:
        print(json.dumps(dict(pid=os.getpid(), **fields)), file=log)
def write(**fields):
    print(json.dumps(fields), flush=True)
record(event="boot", cwd=os.getcwd(), home=os.environ["HOME"], env=list(os.environ),
       args=sys.argv[1:], auth=Path(os.environ["CODEX_HOME"],"auth.json").is_symlink())
held = []
def complete(tid, text):
    turn = "turn-" + tid
    def emit(method, **kw):
        write(method=method, params=dict(threadId=tid, turnId=turn, **kw))
    emit("turn/started", turn=dict(id=turn,status="inProgress",items=[]))
    emit("item/started", item=dict(type="agentMessage",id="answer",text=""))
    emit("item/completed", item=dict(type="agentMessage",id="answer",text=json.dumps(dict(english=text))))
    emit("turn/completed", turn=dict(id=turn,status="completed",items=[]))
for line in sys.stdin:
    r=json.loads(line)
    method=r["method"]
    params=r.get("params",{})
    record(event=method)
    if "id" not in r: continue
    def respond(**fields): write(id=r["id"],result=fields)
    if method=="initialize":
        assert params["capabilities"]["experimentalApi"]
        respond(codexHome=os.environ["CODEX_HOME"])
    elif method=="account/read":
        respond(account=dict(type="apiKey" if config=="billing" else "chatgpt"),
                requiresOpenaiAuth=True)
    elif method=="thread/start":
        tid=str(r["id"])
        respond(thread=dict(id=tid,ephemeral=True,preview="",turns=[],cwd=os.getcwd(),
                            modelProvider="openai",path=None),
                model="gpt-6-luna",modelProvider="openai",approvalPolicy="never",reasoningEffort="low",
                sandbox=dict(type="readOnly",networkAccess=False),cwd=os.getcwd(),instructionSources=[],
                isolatedDynamicTools=True)
    elif method=="turn/start":
        tid=params["threadId"]
        source=json.loads(params["input"][0]["text"])["text"]
        if config=="crash": sys.exit(2)
        if config=="hang": time.sleep(20)
        if config=="invalid": print("garbage",flush=True); continue
        if config=="overflow": print("q"*700000,flush=True); continue
        if config=="request": write(method="item/commandExecution/requestApproval",id=321,params={});continue
        if config=="signout": write(method="account/updated",params=dict(authMode=None));continue
        respond(turn=dict(id="turn-"+tid,status="inProgress",items=[]))
        if config == "overlap":
            held.append((tid, source))
            if len(held)==2:
                for entry in reversed(held): complete(*entry)
        else:
            if config=="busy": time.sleep(.25)
            complete(tid,source)
    elif method=="thread/unsubscribe": respond(status="unsubscribed")
'''


class WarmTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # asyncio uses a local socket pair to wake the loop from worker threads.
        # Some restricted test runners allow socketpair() but deny send().
        try:
            reader, writer = socket.socketpair()
            with reader, writer:
                writer.sendall(b"x")
        except PermissionError:
            raise unittest.SkipTest("Local asyncio wakeup sockets are disabled in this environment")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        binary = self.home / "codex"
        binary.write_text("#!" + sys.executable + "\n" + _FAKE)
        binary.chmod(0o700)
        auth = self.home / ".codex" / "auth.json"
        auth.parent.mkdir(mode=0o700)
        auth.write_text("fixture")
        auth.chmod(0o600)
        self.mode = self.home / "mode"
        self.mode.write_text("normal")
        env = patch.dict(os.environ, HOME=str(self.home), PATH=str(self.home),
                         CODEX_HOME="untrusted", OPENAI_API_KEY="no", T3PO_BOT_TOKEN="no")
        env.start()
        self.addCleanup(env.stop)
        self.provider = Codex(warm=True, idle_seconds=0.15)
        self.addCleanup(self.provider.close)

    def events(self, name):
        source = self.home / "events"
        if not source.exists():
            return []
        return [r for r in map(json.loads, source.read_text().splitlines()) if r["event"] == name]

    def until(self, condition):
        deadline = time.monotonic() + 3
        while not condition():
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for the fake server")
            time.sleep(0.01)

    def test_lazy_private_launch_reuses_one_child_and_reaps_on_idle(self):
        self.assertFalse(self.events("boot"))
        self.assertEqual(self.provider.translate("first", []), "first")
        self.assertEqual(self.provider.translate("second", []), "second")
        boot, = self.events("boot")
        self.assertIn("app-server", boot["args"])
        self.assertIn("--stdio", boot["args"])
        self.assertNotIn("first", str(boot))
        self.assertNotIn("T3PO_BOT_TOKEN", boot["env"])
        self.assertNotIn("OPENAI_API_KEY", boot["env"])
        self.assertTrue(boot["auth"])
        self.assertNotEqual(boot["home"], str(self.home))
        self.assertEqual(len(self.events("thread/start")), 2)
        self.assertEqual(len(self.events("thread/unsubscribe")), 2)
        self.until(lambda: not Path(boot["cwd"]).exists())
        self.assertEqual(self.provider.translate("third", []), "third")
        self.assertEqual(len(self.events("boot")), 2)
        self.provider.close()
        self.assertFalse(Path(self.events("boot")[-1]["home"]).exists())

    def test_reversed_simultaneous_responses_and_busy_child(self):
        self.mode.write_text("overlap")
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.provider.translate, word, []) for word in ("one", "two")]
            self.assertEqual([f.result(timeout=5) for f in futures], ["one", "two"])
        self.assertEqual(len(self.events("boot")), 1)
        self.provider.reset()
        self.mode.write_text("busy")
        self.assertEqual(self.provider.translate("long", []), "long")

    def test_rejects_billing_change_and_unsafe_config_before_sending_text(self):
        self.mode.write_text("billing")
        with self.assertRaises(CodexError):
            self.provider.translate("fictional", [])
        self.assertFalse(self.events("turn/start"))
        (self.home / ".codex" / "AGENTS.md").touch()
        with self.assertRaises(CodexError):
            self.provider.translate("fictional", [])
        self.assertEqual(len(self.events("boot")), 1)

    def test_reset_invalidates_pending_data_without_starting_a_new_child(self):
        old = self.provider.translation_request("old", [])
        self.provider.reset()
        with self.assertRaises(CodexError):
            old()
        self.assertFalse(self.events("boot"))
        self.mode.write_text("hang")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.provider.translate, "stale", [])
            self.until(lambda: self.events("turn/start"))
            self.provider.reset()
            with self.assertRaises(CodexError):
                future.result(timeout=2)
        self.mode.write_text("normal")
        self.assertEqual(self.provider.translate("fresh", []), "fresh")
        self.provider.close()
        with self.assertRaises(CodexError):
            self.provider.translate("closed", [])

    def test_deadline_crash_bad_frames_and_signout_fail_closed_then_recover(self):
        with patch("t3po.codex._REQUEST_TIMEOUT", .8):
            for mode in ("crash", "invalid", "overflow", "request", "signout", "hang"):
                with self.subTest(mode=mode):
                    self.mode.write_text(mode)
                    with self.assertRaisesRegex(CodexError, "unavailable"):
                        self.provider.translate("do not print", [])
                    self.until(lambda: not Path(self.events("boot")[-1]["cwd"]).exists())
        self.mode.write_text("normal")
        self.assertEqual(self.provider.translate("recovered", []), "recovered")
        self.assertEqual(len(self.events("boot")), 7)
