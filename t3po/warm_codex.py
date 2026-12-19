"""Bounded, private stdio transport for concurrent, ephemeral text translations."""

import asyncio
import json
import os
from pathlib import Path
import signal
import stat
import tempfile
import threading

from . import codex, translation_turn


_MAX_FRAME = 512 * 1024
_MAX_TRAFFIC = 2 * 1024 * 1024


class _Session:
    """One subprocess. Only the dedicated event loop touches its pipes and routes."""

    def __init__(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp", prefix="t3po-warm-")
        self.home = Path(self.temp.name)
        self.root = self.home / "work"
        self.process = self.reader = self.idle = self.cleanup = None
        self.active = 0
        self.dead = False
        self.pending = {}
        self.subscriptions = {}
        self.sequence = 0
        self.starting = asyncio.create_task(self._start())

    async def _start(self):
        binary, home, path = codex._runtime()
        # The app server lacks exec's --ignore-user-config. Use an empty private
        # home with only a reference to Codex's own login. Never open the secret.
        auth = home / ".codex" / "auth.json"
        info = auth.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError
        private = self.home / ".codex"
        private.mkdir(mode=0o700)
        (private / "auth.json").symlink_to(auth)
        self.root.mkdir(mode=0o700)
        env = {"HOME": str(self.home), "CODEX_HOME": str(private), "PATH": path, "RUST_LOG": "off"}
        args = [binary, "--no-daemon", "app-server", "--stdio", "--strict-config"]
        for feature in codex._DISABLED:
            args.extend(("--disable", feature))
        args.extend(("--enable", "skip_host_skill_discovery"))
        for setting in (*codex._CONFIG, 'model="gpt-6-luna"', 'sandbox_mode="read-only"',
                        'cli_auth_credentials_store="file"'):
            args.extend(("-c", setting))
        self.process = await asyncio.create_subprocess_exec(
            *args, env=env, cwd=self.root, start_new_session=True,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=_MAX_FRAME)
        if self.dead:
            raise ValueError
        self.reader = asyncio.create_task(self._read())
        init = await self.rpc("initialize", {"clientInfo": {"name": "t3po", "version": "1.0"},
                                             "capabilities": {"experimentalApi": True}})
        if init.get("codexHome") != str(private):
            raise ValueError
        await self._write({"method": "initialized", "params": {}})
        identity = await self.rpc("account/read", {"refreshToken": False})
        account = identity.get("account")
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            raise ValueError

    async def _write(self, message):
        if self.dead:
            raise ValueError
        data = json.dumps(message, ensure_ascii=False).encode() + b"\n"
        if len(data) > _MAX_FRAME:
            raise ValueError
        self.process.stdin.write(data)
        await self.process.stdin.drain()

    async def rpc(self, method, params):
        self.sequence += 1
        key = self.sequence
        response = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self._write({"id": key, "method": method, "params": params})
            return await response
        finally:
            self.pending.pop(key, None)

    def subscribe(self, thread_id):
        if self.dead or thread_id in self.subscriptions:
            raise ValueError
        queue = asyncio.Queue(maxsize=2048)
        self.subscriptions[thread_id] = [queue, 0]
        return queue

    def unsubscribe(self, thread_id):
        self.subscriptions.pop(thread_id, None)

    def _receive(self, frame):
        event = json.loads(frame)
        if not isinstance(event, dict):
            raise ValueError
        if "id" in event:
            # A server-initiated request (tools, approvals, auth) is never valid.
            key = event["id"]
            if (type(key) is not int or key not in self.pending or "method" in event
                    or "error" in event or not isinstance(event.get("result"), dict)):
                raise ValueError
            self.pending[key].set_result(event["result"])
            return
        method, params = event["method"], event["params"]
        if not isinstance(method, str) or not isinstance(params, dict):
            raise ValueError
        if method == "account/updated" and params.get("authMode") != "chatgpt":
            raise ValueError
        if method in ("warning", "thread/started", "thread/closed", "account/updated",
                      "account/rateLimits/updated", "remoteControl/status/changed"):
            return
        route = self.subscriptions.get(params.get("threadId"))
        if route is None:
            # Late status updates can arrive after a thread has been released.
            if method == "thread/status/changed":
                return
            raise ValueError
        route[1] += len(frame)
        if route[1] > _MAX_TRAFFIC:
            raise ValueError
        route[0].put_nowait(event)

    async def _read(self):
        try:
            while frame := await self.process.stdout.readline():
                if not frame.endswith(b"\n"):
                    raise ValueError
                self._receive(frame)
        except Exception:
            # Raw provider errors or partial frames may contain private text.
            pass
        finally:
            self.stop()

    def stop(self):
        if not self.dead:
            self.dead = True
            if self.idle:
                self.idle.cancel()
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ValueError())
            for queue, _ in self.subscriptions.values():
                if not queue.full():
                    queue.put_nowait({})
            self.cleanup = asyncio.create_task(self._cleanup())
        return self.cleanup

    async def _cleanup(self):
        # A reset can race the tiny interval before create_subprocess_exec returns.
        # Let it publish its handle, then always reap the entire launcher group.
        if self.process:
            self.starting.cancel()
        await asyncio.gather(self.starting, return_exceptions=True)
        if self.reader:
            self.reader.cancel()
        if self.process:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await self.process.wait()
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)
        self.temp.cleanup()


class WarmServer:
    """A lazy loop shared by the translation workers. No live loop objects cross threads."""

    def __init__(self, idle_seconds):
        self.generation = 0
        self._idle_seconds = idle_seconds
        self._mutex = threading.Lock()
        self._loop = self._thread = self._session = None
        self._closed = False

    def translate(self, payload, generation):
        with self._mutex:
            if self._closed or generation != self.generation:
                raise ValueError
            if not self._loop:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._loop.run_forever, daemon=True,
                                                name="t3po-codex-io")
                self._thread.start()
            future = asyncio.run_coroutine_threadsafe(self._translate(payload, generation), self._loop)
        try:
            result = future.result(timeout=codex._REQUEST_TIMEOUT + 5)
        except TimeoutError:
            future.cancel()
            raise
        if generation != self.generation:
            raise ValueError
        return result

    async def _translate(self, payload, generation):
        if generation != self.generation:
            raise ValueError
        if self._session is None or self._session.dead:
            self._session = _Session()
        session = self._session
        if session.idle:
            session.idle.cancel()
        session.active += 1
        try:
            async with asyncio.timeout(codex._REQUEST_TIMEOUT):
                await asyncio.shield(session.starting)
                if generation != self.generation:
                    raise ValueError
                return await translation_turn.translate(session, payload)
        except BaseException:
            await asyncio.shield(session.stop())
            raise
        finally:
            session.active -= 1
            if not session.active and not session.dead:
                session.idle = self._loop.call_later(self._idle_seconds, session.stop)

    async def _reset(self):
        if self._session:
            await self._session.stop()
            self._session = None

    def reset(self, *, close=False):
        with self._mutex:
            self.generation += 1
            self._closed |= close
            if self._loop:
                asyncio.run_coroutine_threadsafe(self._reset(), self._loop).result(timeout=5)
                if close:
                    self._loop.call_soon_threadsafe(self._loop.stop)
                    self._thread.join(timeout=5)
                    self._loop.close()
                    self._loop = self._thread = None

    def close(self):
        self.reset(close=True)
