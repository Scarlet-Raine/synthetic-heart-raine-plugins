"""Hermes Workbench as an extension: manifest, prompt block gate, feedback dispatch,
private review turn over a fake loopback broker, and the ext_main wiring.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from core.extensions.manifest import load_manifest

SRC = Path(__file__).resolve().parent.parent
MANIFEST = load_manifest(SRC / "synth-extension.toml")
TEST_TOKEN = "d18_synth_0123456789abcdefghijklmnopqrstuvwxyz"
CARD_ID = "a" * 32


def load(name: str) -> Any:
    sys.path.insert(0, str(SRC))
    try:
        for stale in ("wb_wire", "hermes_workbench", "ext_main"):
            sys.modules.pop(stale, None)
        spec = importlib.util.spec_from_file_location(name, SRC / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SRC))


wb_wire = load("wb_wire")
hb = load("hermes_workbench")
ext_main = load("ext_main")


def defaults() -> dict[str, Any]:
    return {f.key: f.default for f in MANIFEST.config if f.default is not None}


class FakeBroker:
    def __init__(self, token: str = TEST_TOKEN) -> None:
        self.token = token
        self.snapshot_items: list[dict[str, Any]] = []
        self.feedback_requests: list[dict[str, Any]] = []
        broker = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
                return

            def _send(self, status: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                auth = self.headers.get("Authorization", "")
                length = int(self.headers.get("Content-Length", "0") or 0)
                data = json.loads(self.rfile.read(length) or b"{}")
                if auth != f"Bearer {broker.token}":
                    self._send(401, {"ok": False})
                    return
                if self.path == "/v1/snapshot":
                    self._send(200, {"ok": True, "items": broker.snapshot_items})
                    return
                if self.path == "/v1/feedback":
                    validated = wb_wire.validate("feedback", data)
                    broker.feedback_requests.append(validated)
                    note = hashlib.sha256(str(len(broker.feedback_requests)).encode())
                    self._send(
                        200,
                        {"ok": True, "status": "queued", "note_id": note.hexdigest()},
                    )
                    return
                self._send(404, {"ok": False})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def broker():
    b = FakeBroker()
    try:
        yield b
    finally:
        b.close()


def card(now: float, **over: Any) -> dict[str, Any]:
    base = {
        "project": "syntH",
        "goal": "Port the plugin",
        "change": "add extension tests",
        "question": "",
        "state": "active",
        "work_id": CARD_ID,
        "revision": 1,
        "profile": "d18",
        "updated_at": now - 30.0,
        "expires_at": now + 3600.0,
        "feedback_status": "none",
    }
    base.update(over)
    return base


def settings(broker: FakeBroker | None = None, **over: Any) -> dict[str, Any]:
    values = defaults()
    values.update(
        HERMES_WORKBENCH_BROKER_TOKEN=TEST_TOKEN,
        HERMES_WORKBENCH_OPT_IN_PATHS="telegram_bot/1",
    )
    if broker is not None:
        values["HERMES_WORKBENCH_BROKER_PORT"] = broker.port
    values.update(over)
    return values


def make(broker: FakeBroker | None = None, **over: Any):
    hb.SETTINGS = settings(broker, **over)
    return hb.HermesWorkbenchPlugin()


def owner_turn(path: str = "telegram_bot/1", **over: Any) -> dict[str, Any]:
    base = {
        "interface_path": path,
        "interface": "telegram_bot",
        "text": "hello",
        "sender_id": "1",
        "sender_is_bot": False,
        "chat_kind": "dm",
        "chat_type": "private",
        "beat": False,
        "beat_type": "",
        "internal": False,
        "system": False,
        "vessel": False,
        "owner": True,
    }
    base.update(over)
    return base


def test_the_manifest_is_hers_and_asks_for_the_least() -> None:
    assert MANIFEST.id == "scarlet-raine/hermes_workbench"
    assert MANIFEST.authors == ("Scarlet-Raine",)
    assert set(MANIFEST.permissions.capabilities) == {
        "log",
        "config",
        "prompt.contribute",
        "actions.provide",
        "turns.request",
        "interfaces.register",
    }
    assert MANIFEST.provides.actions == ("hermes_feedback",)
    assert [i.id for i in MANIFEST.provides.interfaces] == ["hermes_workbench"]
    assert set(MANIFEST.provides.interfaces[0].actions) == {"hermes_feedback"}
    assert len(MANIFEST.config) == 15
    assert all(f.safety in {"safe", "unsafe"} for f in MANIFEST.config)
    token = next(f for f in MANIFEST.config if f.key == "HERMES_WORKBENCH_BROKER_TOKEN")
    assert token.sensitive and token.safety == "unsafe"


def test_no_core_imports_inside_the_extension() -> None:
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "from core" not in text and "import core" not in text, path.name


@pytest.mark.asyncio
async def test_prompt_block_only_on_verified_owner_opt_in_turn() -> None:
    core = make(
        HERMES_WORKBENCH_ENABLED=True,
        HERMES_WORKBENCH_ADVISORY_ENABLED=True,
    )
    now = time.time()
    core._snapshot_cache = [card(now)]
    core._snapshot_cache_at = now
    block = await core.prompt_block(owner_turn())
    assert block is not None and "Port the plugin" in block
    assert "hermes_feedback" in block and "work_id=" + CARD_ID in block
    assert await core.prompt_block(owner_turn(owner=False)) is None
    assert await core.prompt_block(owner_turn(path="telegram_bot/2")) is None
    off = make(HERMES_WORKBENCH_ENABLED=False)
    off._snapshot_cache = [card(now)]
    off._snapshot_cache_at = now
    assert await off.prompt_block(owner_turn()) is None


def test_origins_are_closed(broker: FakeBroker) -> None:
    core = make(
        broker,
        HERMES_WORKBENCH_ENABLED=True,
        HERMES_WORKBENCH_ADVISORY_ENABLED=True,
        HERMES_WORKBENCH_REVIEW_ENABLED=True,
    )
    assert core.origin_for_turn(owner_turn()) == "owner_chat"
    assert core.origin_for_turn(owner_turn(owner=False)) == ""
    assert core.origin_for_turn(owner_turn(path="telegram_bot/9")) == ""
    assert core.origin_for_review({"workbench_review": True}) == "work_review"
    assert core.origin_for_review({}) == ""
    review_off = make(
        broker,
        HERMES_WORKBENCH_ENABLED=True,
        HERMES_WORKBENCH_ADVISORY_ENABLED=True,
        HERMES_WORKBENCH_REVIEW_ENABLED=False,
    )
    assert review_off.origin_for_review({"workbench_review": True}) == ""


@pytest.mark.asyncio
async def test_feedback_dispatch_validates_and_queues_once(broker: FakeBroker) -> None:
    core = make(
        broker,
        HERMES_WORKBENCH_ENABLED=True,
        HERMES_WORKBENCH_ADVISORY_ENABLED=True,
        HERMES_WORKBENCH_FEEDBACK_COOLDOWN_SECONDS=0,
    )
    now = time.time()
    broker.snapshot_items = [card(now)]
    payload = {
        "work_id": CARD_ID,
        "revision": 1,
        "observation": "tests need the new hook",
        "suggested_check": "run the new test file",
    }
    assert (await core.submit_feedback(payload, ""))["status"] == "failed"
    bad = await core.submit_feedback({"work_id": CARD_ID, "route": "x"}, "owner_chat")
    assert bad["status"] == "failed" and bad["message"] == "unexpected_fields"
    ok = await core.submit_feedback(payload, "owner_chat")
    assert ok["status"] == "success" and "queued" in ok["message"]
    assert len(broker.feedback_requests) == 1
    assert broker.feedback_requests[0]["observation"] == payload["observation"]
    dup = await core.submit_feedback(payload, "owner_chat")
    assert dup == {"status": "failed", "message": "duplicate_finding"}
    stale = await core.submit_feedback(
        {**payload, "observation": "different", "revision": 9}, "owner_chat"
    )
    assert stale["status"] == "failed"


@pytest.mark.asyncio
async def test_review_turn_queues_prompt_through_the_callback(
    broker: FakeBroker,
) -> None:
    core = make(
        broker,
        HERMES_WORKBENCH_ENABLED=True,
        HERMES_WORKBENCH_ADVISORY_ENABLED=True,
        HERMES_WORKBENCH_REVIEW_ENABLED=True,
    )
    now = time.time()
    broker.snapshot_items = [card(now, updated_at=now - 3600.0)]
    prompts: list[str] = []

    async def request_review(prompt: str) -> None:
        prompts.append(prompt)

    core.request_review = request_review
    out = await core.run_review(now)
    assert out["status"] == "ok" and out["items"] == 1, out
    assert prompts and CARD_ID in prompts[0]
    assert "hermes_feedback" in prompts[0]
    again = await core.run_review(now + 1)
    assert again["status"] == "skipped"


class FakeStopping:
    def __init__(self) -> None:
        self._event = asyncio.Event()

    def is_set(self) -> bool:
        return self._event.is_set()

    def set(self) -> None:
        self._event.set()

    async def wait(self) -> None:
        await self._event.wait()


class FakeNamespace:
    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


@pytest.mark.asyncio
async def test_main_wires_prompt_action_interface_and_review(
    broker: FakeBroker,
) -> None:
    provided: list[dict[str, Any]] = []
    registered: dict[str, Any] = {}
    handlers: dict[str, Any] = {}
    turns: list[dict[str, Any]] = []
    state = settings(
        broker,
        HERMES_WORKBENCH_ENABLED=True,
        HERMES_WORKBENCH_ADVISORY_ENABLED=True,
        HERMES_WORKBENCH_REVIEW_ENABLED=True,
    )

    class Log:
        def debug(self, message: str) -> None:
            pass

        def info(self, message: str) -> None:
            pass

        def warning(self, message: str) -> None:
            pass

        def error(self, message: str) -> None:
            pass

    async def provide(actions: dict[str, Any], *, display_name: str = "") -> list[str]:
        provided.append(actions)
        return sorted(actions)

    async def register(interface_id: str, **kwargs: Any) -> dict[str, Any]:
        registered[interface_id] = kwargs
        return {"registered": interface_id}

    async def request(*args: Any, **kwargs: Any) -> None:
        turns.append({"args": args, "kwargs": kwargs})

    async def all_config() -> dict[str, Any]:
        return dict(state)

    ctx = FakeNamespace(
        log=Log(),
        stopping=FakeStopping(),
        config=FakeNamespace(all=all_config),
        prompt=FakeNamespace(on_contribute=lambda h: handlers.setdefault("prompt", h)),
        actions=FakeNamespace(
            on_execute=lambda h: handlers.setdefault("execute", h), provide=provide
        ),
        interfaces=FakeNamespace(
            on_action=lambda h: handlers.setdefault("iface_action", h),
            register=register,
        ),
        turns=FakeNamespace(request=request),
    )
    task = asyncio.create_task(ext_main.main(ctx))
    for _ in range(50):
        if (
            "prompt" in handlers
            and "execute" in handlers
            and "iface_action" in handlers
        ):
            break
        await asyncio.sleep(0.02)
    assert "hermes_workbench" in registered
    assert set(registered["hermes_workbench"]["actions"]) == {"hermes_feedback"}
    assert provided and "hermes_feedback" in provided[0]

    assert await handlers["prompt"](owner_turn(owner=False)) == []
    broker.snapshot_items = [card(time.time())]
    denied = await handlers["execute"](
        "hermes_feedback",
        {"work_id": CARD_ID, "revision": 1, "observation": "x"},
        owner_turn(owner=False),
    )
    assert denied["status"] == "failed" and denied["message"] == "unverified_origin"
    denied_review = await handlers["iface_action"](
        "hermes_workbench",
        "hermes_feedback",
        {"work_id": CARD_ID, "revision": 1, "observation": "x"},
        {},
    )
    assert denied_review["status"] == "failed"
    ok_review = await handlers["iface_action"](
        "hermes_workbench",
        "hermes_feedback",
        {"work_id": CARD_ID, "revision": 1, "observation": "x"},
        {"workbench_review": True},
    )
    assert ok_review["status"] == "success"

    ctx.stopping.set()
    await asyncio.wait_for(task, timeout=3.0)
