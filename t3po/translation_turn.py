"""One isolated translation on a shared Codex stdio connection."""
import asyncio
import json

from . import codex


_MODEL = "gpt-6-luna"
_SCHEMA = {"type": "object", "required": ["english"], "additionalProperties": False,
           "properties": {"english": {"type": "string"}}}
_METADATA = ("thread/tokenUsage/updated", "turn/moderationMetadata",
             "item/reasoning/summaryPartAdded", "item/reasoning/summaryTextDelta", "item/reasoning/textDelta")


def _check_thread(start, cwd):
    thread = start["thread"]
    sandbox = start["sandbox"]
    if (start["isolatedDynamicTools"] is not True or start["approvalPolicy"] != "never"
            or start["model"] != _MODEL or start["modelProvider"] != "openai"
            or start["reasoningEffort"] != "low" or start.get("instructionSources", []) != []
            or sandbox["type"] != "readOnly" or sandbox.get("networkAccess", False) is not False
            or start["cwd"] != cwd or thread["cwd"] != cwd or thread["modelProvider"] != "openai"
            or thread.get("model") not in (None, _MODEL) or thread.get("reasoningEffort") not in (None, "low")
            or thread["ephemeral"] is not True or thread["turns"] != [] or thread["preview"] != ""
            or thread.get("path") is not None or thread.get("parentThreadId") is not None
            or thread.get("forkedFromId") is not None):
        raise ValueError


def _check_turn(turn, turn_id, status, answer=None):
    if turn["id"] != turn_id or turn["status"] != status or turn.get("error") is not None:
        raise ValueError
    # The host may repeat the final item in its completion snapshot. Never use
    # the snapshot to supply missing output or accept an unobserved item.
    if turn["items"] != [] and (answer is None or turn["items"] != [answer]):
        raise ValueError


def _one_field(pairs):
    # A normal JSON decode would silently accept two competing "english" fields.
    if len(pairs) != 1:
        raise ValueError
    return dict(pairs)


def _final_text(item, message_id):
    if (message_id is None or item["id"] != message_id or not isinstance(item["text"], str)
            or item.get("phase") not in (None, "final_answer") or item.get("memoryCitation") is not None
            or (item.get("moderation") or {}).get("moderated")):
        raise ValueError
    return item["text"]


async def _result(queue, thread_id, turn_id):
    started = False
    message_id = None
    answer = None
    while True:
        event = await queue.get()
        method, params = event["method"], event["params"]
        if params["threadId"] != thread_id:
            raise ValueError
        if method == "thread/status/changed":
            status = params["status"]
            if status["type"] not in ("idle", "active") or status.get("activeFlags", []) != []:
                raise ValueError
        elif method == "turn/started" and not started:
            _check_turn(params["turn"], turn_id, "inProgress")
            started = True
        elif not started:
            raise ValueError
        elif method == "turn/completed":
            _check_turn(params["turn"], turn_id, "completed", answer)
            if answer is None:
                raise ValueError
            decoded = json.loads(_final_text(answer, message_id), object_pairs_hook=_one_field)
            english = codex._validated(decoded, ("english",))["english"]
            if not english:
                raise ValueError
            return english
        elif params["turnId"] != turn_id:
            raise ValueError
        elif method == "item/agentMessage/delta":
            if message_id is None or params["itemId"] != message_id or answer is not None:
                raise ValueError
        elif method in ("item/started", "item/completed"):
            item = params["item"]
            if item["type"] not in ("userMessage", "reasoning", "agentMessage"):
                raise ValueError
            if item["type"] != "agentMessage":
                continue
            if method == "item/started":
                if message_id is not None or not isinstance(item["id"], str) or not item["id"]:
                    raise ValueError
                message_id = item["id"]
            elif answer is None:
                answer = item
            else:
                raise ValueError
        elif method not in _METADATA:
            raise ValueError


async def translate(server, payload: dict) -> str:
    """Send the quoted payload only after the host confirms tool and history isolation."""
    cwd = str(server.root)
    try:
        start = await server.rpc("thread/start", {
            "cwd": cwd, "model": _MODEL, "modelProvider": "openai", "ephemeral": True,
            "sandbox": "read-only", "approvalPolicy": "never", "isolatedDynamicTools": True,
            "dynamicTools": [], "environments": [], "selectedCapabilityRoots": [],
            "baseInstructions": payload["instructions"], "developerInstructions": "Use only the supplied text.",
        })
        thread_id = start["thread"]["id"]
        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError
        queue = server.subscribe(thread_id)
        try:
            _check_thread(start, cwd)
            reply = await server.rpc("turn/start", {
                "threadId": thread_id, "effort": "low", "outputSchema": _SCHEMA,
                "input": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            })
            turn_id = reply["turn"]["id"]
            if not isinstance(turn_id, str) or not turn_id:
                raise ValueError
            _check_turn(reply["turn"], turn_id, "inProgress")
            return await _result(queue, thread_id, turn_id)
        finally:
            server.unsubscribe(thread_id)
            # On cancellation the owner tears down the process. Another RPC could
            # otherwise hang indefinitely after the request deadline.
            if not asyncio.current_task().cancelling():
                release = await server.rpc("thread/unsubscribe", {"threadId": thread_id})
                if release["status"] != "unsubscribed":
                    raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError from None
