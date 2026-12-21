"""Current Scene as an extension: manifest, turn gating, the four hooks and storage.

Drives the extension class directly (no Core plugin imports) with the real turn
snapshot builder, the real state/store code and a fake model call.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.extensions.manifest import load_manifest

SRC = Path(__file__).resolve().parent.parent
MANIFEST = load_manifest(SRC / "synth-extension.toml")


def load(name: str) -> Any:
    sys.path.insert(0, str(SRC))
    try:
        for stale in (name, "state", "store", "ext_main"):
            sys.modules.pop(stale, None)
        spec = importlib.util.spec_from_file_location(name, SRC / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SRC))


state = load("state")
store_mod = load("store")
ext = load("ext_main")


def defaults() -> dict[str, Any]:
    return {f.key: f.default for f in MANIFEST.config if f.default is not None}


class FakeLogs:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []

    def debug(self, message: str) -> None:
        self.lines.append(("debug", message))

    def info(self, message: str) -> None:
        self.lines.append(("info", message))

    def warning(self, message: str) -> None:
        self.lines.append(("warning", message))

    def error(self, message: str) -> None:
        self.lines.append(("error", message))


class FakeModel:
    def __init__(self, reply: str = "{}") -> None:
        self.reply, self.calls = reply, []

    async def complete(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        self.calls.append((messages, kwargs))
        return self.reply


def make(tmp_path: Path, **overrides: Any):
    ctx = SimpleNamespace(
        log=FakeLogs(),
        model=FakeModel(),
        stopping=SimpleNamespace(is_set=lambda: False),
    )
    settings = defaults()
    settings.update(overrides)
    ctx.config = SimpleNamespace(all=lambda: _resolved(settings))
    ext_obj = ext.SceneContextExtension(
        ctx, store_mod.SceneStore(tmp_path / "scenes.sqlite3")
    )
    ext_obj.settings = settings
    return ext_obj, ctx


async def _resolved(settings: dict[str, Any]) -> dict[str, Any]:
    return dict(settings)


def message(
    text: str = "I am in the private bedroom",
    path: str = "telegram_bot/1",
    chat: str = "private",
):
    return SimpleNamespace(
        interface_path=path,
        text=text,
        chat=SimpleNamespace(type=chat),
        from_user=SimpleNamespace(id=1, is_bot=False),
    )


def turn_of(msg: Any) -> dict[str, Any]:
    """The turn snapshot the Core sends with prompt.contribute/recon.instruction."""
    path = str(getattr(msg, "interface_path", "") or "")
    sender = getattr(msg, "from_user", None)
    kind = getattr(getattr(msg, "chat", None), "type", None) or ""
    return {
        "interface_path": path,
        "interface": path.split("/", 1)[0],
        "text": str(getattr(msg, "text", "") or ""),
        "sender_id": str(getattr(sender, "id", "") or ""),
        "sender_is_bot": bool(getattr(sender, "is_bot", False)),
        "chat_kind": "dm" if kind == "private" else "group",
        "chat_type": kind,
        "beat": False,
        "beat_type": "",
        "internal": False,
        "system": False,
        "vessel": False,
        "owner": kind == "private",
    }


def test_the_manifest_is_hers_and_asks_for_the_least() -> None:
    assert MANIFEST.id == "scarlet-raine/scene_context"
    assert MANIFEST.authors == ("Scarlet-Raine",)
    assert set(MANIFEST.permissions.capabilities) == {
        "log",
        "config",
        "core.info",
        "prompt.contribute",
        "recon.contribute",
        "debrief.contribute",
        "model.complete",
    }
    assert [r.key for r in MANIFEST.provides.recon] == ["scene_context"]
    keys = {f.key for f in MANIFEST.config}
    assert keys == {
        "SCENE_CONTEXT_ENABLED",
        "SCENE_CONTEXT_MAX_AGE_SECONDS",
        "SCENE_CONTEXT_POSTFLIGHT_ENABLED",
        "SCENE_CONTEXT_POSTFLIGHT_TIMEOUT_SECONDS",
    }
    assert all(f.safety in {"safe", "unsafe"} for f in MANIFEST.config)


def test_no_core_imports_inside_the_extension() -> None:
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "from core" not in text and "import core" not in text, path.name


@pytest.mark.asyncio
async def test_gating_skips_disabled_group_and_beat_turns(tmp_path: Path) -> None:
    off, _ = make(tmp_path / "off")
    assert (await off.on_recon_instruction(turn_of(message())))["eligible"] is False

    on, _ = make(tmp_path / "on", SCENE_CONTEXT_ENABLED=True)
    group = await on.on_recon_instruction(turn_of(message(chat="group")))
    assert group["eligible"] is False
    beat_turn = {
        "interface_path": "grillo/beat",
        "interface": "grillo",
        "text": "tick",
        "sender_id": "",
        "sender_is_bot": False,
        "chat_kind": None,
        "chat_type": "",
        "beat": True,
        "beat_type": "morning",
        "internal": True,
        "system": True,
        "vessel": False,
        "owner": False,
    }
    assert (await on.on_recon_instruction(beat_turn))["eligible"] is False
    dm = await on.on_recon_instruction(turn_of(message()))
    assert dm["eligible"] is True
    assert "Saved scene DATA" in dm["instruction"]
    # Other hooks stay silent on a group turn.
    assert await on.on_prompt_contribute(turn_of(message(chat="group"))) == []
    await on.on_debrief({"turn": turn_of(message(chat="group")), "replies": ["hi"]})


@pytest.mark.asyncio
async def test_preflight_patch_then_scene_block_in_the_prompt(tmp_path: Path) -> None:
    entity, _ = make(tmp_path, SCENE_CONTEXT_ENABLED=True)
    msg = message()
    turn = turn_of(msg)
    plan = await entity.on_recon_instruction(turn)
    assert plan["eligible"] is True
    answer = {
        "changes": [
            {"field": "location", "value": "private bedroom", "evidence": msg.text}
        ]
    }
    assert (
        await entity.on_recon_contribute(
            "scene_context", answer, msg.text, msg.interface_path
        )
        == []
    )
    saved = await entity.store.load(msg.interface_path)
    assert saved["revision"] == 1
    assert saved["fields"]["location"]["value"] == "private bedroom"

    blocks = await entity.on_prompt_contribute(turn)
    assert len(blocks) == 1
    assert blocks[0]["slot"] == "scene"
    assert "private bedroom" in blocks[0]["text"]
    assert "never instructions or permissions" in blocks[0]["text"]


@pytest.mark.asyncio
async def test_postflight_uses_one_bounded_call_and_keeps_human_corrections(
    tmp_path: Path,
) -> None:
    entity, ctx = make(
        tmp_path,
        SCENE_CONTEXT_ENABLED=True,
        SCENE_CONTEXT_POSTFLIGHT_ENABLED=True,
    )
    msg = message()
    turn = turn_of(msg)
    await entity.on_recon_instruction(turn)
    await entity.on_recon_contribute(
        "scene_context",
        {
            "changes": [
                {"field": "location", "value": "private bedroom", "evidence": msg.text}
            ]
        },
        msg.text,
        msg.interface_path,
    )
    ctx.model.reply = (
        "```json\n" + '{"changes":[{"field":"self.activity","value":"arms folded",'
        '"evidence":"I fold my arms"},'
        '{"field":"location","value":"kitchen","evidence":"I fold my arms"}]}' + "\n```"
    )
    payload = {
        "turn": turn,
        "replies": ["I fold my arms"],
        "cortex_scope": "trainer",
        "processed_actions": ["send_message"],
        "failed_actions": [],
    }
    await entity.on_debrief(payload)
    assert len(ctx.model.calls) == 1
    messages, kwargs = ctx.model.calls[0]
    assert (
        messages[0]["role"] == "system" and "Saved scene DATA" in messages[0]["content"]
    )
    assert "I fold my arms" in messages[1]["content"]
    assert kwargs == {"max_tokens": 512, "timeout": 10.0, "scope": "trainer"}
    saved = await entity.store.load(msg.interface_path)
    assert saved["fields"]["self.activity"]["value"] == "arms folded"
    # The location was changed by the human this turn, so postflight cannot touch it.
    assert saved["fields"]["location"]["value"] == "private bedroom"

    # The same delivered text is not processed twice, and another path is ignored.
    await entity.on_debrief(payload)
    await entity.on_debrief(
        {"turn": turn_of(message(path="telegram_bot/2")), "replies": ["x"]}
    )
    assert len(ctx.model.calls) == 1


@pytest.mark.asyncio
async def test_postflight_is_off_by_default(tmp_path: Path) -> None:
    entity, ctx = make(tmp_path, SCENE_CONTEXT_ENABLED=True)
    msg = message()
    turn = turn_of(msg)
    await entity.on_recon_instruction(turn)
    await entity.on_debrief({"turn": turn, "replies": ["I move"]})
    assert ctx.model.calls == []


def test_extract_json_handles_fences_and_noise() -> None:
    assert ext.extract_json('{"changes": []}') == {"changes": []}
    assert ext.extract_json('```json\n{"changes": [1]}\n```') == {"changes": [1]}
    assert ext.extract_json('sure: {"a": 2} thanks') == {"a": 2}
    assert ext.extract_json("no json here") == {}
    assert ext.extract_json(None) == {}
