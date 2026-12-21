"""Home Assistant as an extension: its manifest, how its actions reach the Core, and the whole
thing against a fake Home Assistant (a real WebSocket and HTTP server on a local port).

Nothing here reaches a real Home Assistant."""

from __future__ import annotations

import asyncio
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from core.extensions.actions import clean_specs
from core.extensions.manifest import load_manifest

SRC = Path(__file__).resolve().parent.parent
MANIFEST = load_manifest(SRC / "synth-extension.toml")


def load(name: str) -> Any:
    sys.path.insert(0, str(SRC))
    try:
        for stale in ("ha", "ext_main"):
            sys.modules.pop(stale, None)
        spec = importlib.util.spec_from_file_location(name, SRC / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SRC))


ha = load("ha")
ext = load("ext_main")


def defaults() -> dict[str, Any]:
    return {f.key: f.default for f in MANIFEST.config if f.default is not None}


# ------------------------------------------------------------------ the package itself


def test_the_manifest_is_hers_and_asks_for_the_least() -> None:
    assert MANIFEST.id == "scarlet-raine/home_assistant"
    assert MANIFEST.authors == ("Scarlet-Raine",)
    assert set(MANIFEST.permissions.capabilities) == {
        "log",
        "config",
        "actions.provide",
        "time.house_zone",
    }
    assert MANIFEST.python_requirements == ("aiohttp>=3.9",)
    assert (SRC / "guide.md").is_file() and (SRC / "icon.svg").is_file()


def test_it_never_imports_syntH() -> None:
    for name in ("ha.py", "ext_main.py"):
        text = (SRC / name).read_text(encoding="utf-8")
        assert not re.search(
            r"^\s*(from|import)\s+(core|plugins|interface|engines)\b", text, re.M
        )


def test_every_setting_the_code_reads_is_declared_and_none_is_left_over() -> None:
    used = set(
        re.findall(r'_cfg_\w+\(\s*"(HASS_[A-Z_]+)"', (SRC / "ha.py").read_text())
    )
    declared = {f.key for f in MANIFEST.config}
    assert used <= declared, sorted(used - declared)
    # a declared setting nobody reads is a switch that does nothing
    unread = declared - used
    assert not unread, sorted(unread)


def test_the_actions_are_the_manifests_and_valid_for_the_core() -> None:
    definitions = ha.HomeAssistant().action_definitions()
    names = tuple(MANIFEST.provides.actions)
    assert (
        "hass_image_edit" not in names
    )  # it needs a picture the extension cannot read yet
    specs = ext.specs_from(definitions, names)
    assert set(specs) == set(names)
    clean = clean_specs(specs, names)  # the Core's own validation
    assert clean["hass_states"]["repeatable"] is True
    assert clean["hass_call_service"]["security_level"] == "medium"
    assert "actuation" in clean["hass_call_service"]["external_effects"]
    assert clean["hass_call_service"]["fields"]["data"]["type"] == "object"


def test_a_result_becomes_status_message_data_and_a_file() -> None:
    answer = ext.as_answer(
        {
            "status": "ok",
            "path": "/data/cache/x.png",
            "mime_type": "image/png",
            "style": "quick",
        }
    )
    assert answer["files"] == [{"path": "/data/cache/x.png", "mime_type": "image/png"}]
    assert answer["data"] == {"mime_type": "image/png", "style": "quick"}
    assert answer["status"] == "ok" and answer["message"] == ""
    plain = ext.as_answer({"status": "error", "message": "no"})
    assert plain == {"status": "error", "message": "no"}


def test_the_house_blocks_replace_the_weather_and_the_location() -> None:
    # (checked against the fake house below too)
    assert ext.FIELD_TYPES["data"] == "object"


# ---------------------------------------------------------------- a fake Home Assistant

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
STATES = [
    {
        "entity_id": "light.kitchen",
        "state": "on",
        "attributes": {"friendly_name": "Kitchen"},
    },
    {
        "entity_id": "sensor.living_temperature",
        "state": "21.4",
        "attributes": {
            "friendly_name": "Living room temperature",
            "unit_of_measurement": "°C",
        },
    },
    {
        "entity_id": "person.alex",
        "state": "home",
        "attributes": {"friendly_name": "Alex"},
    },
    {
        "entity_id": "weather.home",
        "state": "cloudy",
        "attributes": {"temperature": 18.2, "humidity": 70, "friendly_name": "Home"},
    },
    {"entity_id": "lock.front", "state": "locked", "attributes": {}},
]


class FakeHA:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.tokens: list[str] = []

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required", "ha_version": "2025.1"})
        auth = await ws.receive_json()
        self.tokens.append(auth.get("access_token", ""))
        if auth.get("access_token") != "good":
            await ws.send_json({"type": "auth_invalid", "message": "nope"})
            return ws
        await ws.send_json({"type": "auth_ok", "ha_version": "2025.1"})
        async for message in ws:
            if message.type != aiohttp.WSMsgType.TEXT:
                continue
            frame = message.json()
            kind = frame.get("type")
            reply: dict[str, Any] = {
                "id": frame["id"],
                "type": "result",
                "success": True,
            }
            if kind == "get_states":
                reply["result"] = STATES
            elif kind == "call_service":
                self.calls.append(frame)
                reply["result"] = {"context": {"id": "c"}}
            elif kind == "get_state":
                reply["result"] = next(
                    (s for s in STATES if s["entity_id"] == frame["entity_id"]), None
                )
            else:
                reply["result"] = None
            await ws.send_json(reply)
        return ws

    async def config(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "time_zone": "Europe/Rome",
                "location_name": "Casa",
                "latitude": 45.47,
                "longitude": 13.67,
                "elevation": 12,
            }
        )

    async def camera(self, request: web.Request) -> web.Response:
        return web.Response(body=PNG, content_type="image/png")


@pytest.fixture
async def house(tmp_path: Path):
    fake = FakeHA()
    app = web.Application()
    app.router.add_get("/api/websocket", fake.websocket)
    app.router.add_get("/api/config", fake.config)
    app.router.add_get("/api/camera_proxy/{name}", fake.camera)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    fake.url = f"http://127.0.0.1:{port}"  # type: ignore[attr-defined]
    yield fake
    await runner.cleanup()


class FakeCtx:
    """The little of ``synth_sdk.Context`` the extension uses, recording what it is told."""

    def __init__(self, tmp: Path, settings: dict[str, Any]) -> None:
        self.settings = settings
        self.data_dir = tmp
        self.stopping = asyncio.Event()
        self.logged: list[str] = []
        self.injected: list[dict[str, Any]] = []
        self.provided: dict[str, Any] = {}
        self.zones: list[str] = []
        self.handler: Any = None
        ctx = self

        class Config:
            async def all(self) -> dict[str, Any]:
                return dict(ctx.settings)

        class Actions:
            def on_execute(self, handler: Any) -> None:
                ctx.handler = handler

            async def provide(
                self, specs: dict[str, Any], *, display_name: str = ""
            ) -> list[str]:
                ctx.provided = specs
                return sorted(specs)

            async def inject(self, blocks: dict[str, Any]) -> list[str]:
                ctx.injected.append(blocks)
                return sorted(blocks)

        class Timezone:
            async def set(self, zone: str) -> str:
                ctx.zones.append(zone)
                return zone

        class Log:
            def __getattr__(self, level: str) -> Any:
                return lambda message: ctx.logged.append(f"{level}: {message}")

        self.config = Config()
        self.actions = Actions()
        self.timezone = Timezone()
        self.log = Log()

    async def wait_for(self, check: Any, seconds: float = 8.0) -> None:
        end = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < end:
            if check():
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"timed out; log: {self.logged[-5:]}")


async def start(
    tmp: Path, house: FakeHA, **settings: Any
) -> tuple[FakeCtx, asyncio.Task[None]]:
    ext.PUSH_SECONDS = 0.05
    config = {
        **defaults(),
        "HASS_BASE_URL": house.url,
        "HASS_TOKEN": "good",
        **settings,
    }  # type: ignore[attr-defined]
    ctx = FakeCtx(tmp, config)
    task = asyncio.create_task(ext.main(ctx))  # type: ignore[arg-type]
    await ctx.wait_for(lambda: ctx.handler is not None and ctx.provided)
    return ctx, task


async def stop(ctx: FakeCtx, task: asyncio.Task[None]) -> None:
    ctx.stopping.set()
    await asyncio.wait_for(task, 10)


@pytest.mark.asyncio
async def test_the_house_reaches_the_prompt_as_blocks_the_core_can_use(
    tmp_path: Path, house: FakeHA
) -> None:
    ctx, task = await start(tmp_path, house)
    try:
        await ctx.wait_for(lambda: any(b for b in ctx.injected))
        blocks = next(b for b in ctx.injected if b)
        assert blocks["home"]["when"] == "chat" and "21.4" in blocks["home"]["text"]
        assert blocks["home_weather"]["supersedes"] == "weather"
        assert blocks["home_location"]["supersedes"] == "location"
        # exactly what the Core's own validation accepts
        from core.extensions.actions import clean_blocks

        assert set(clean_blocks(blocks)) == set(blocks)
        assert "home_beat" not in blocks  # beat awareness is off by default
        # the house's own time zone is handed to the Core's clock
        await ctx.wait_for(lambda: "Europe/Rome" in ctx.zones)
    finally:
        await stop(ctx, task)
    assert (
        ctx.zones[-1] == "" and ctx.injected[-1] == {}
    )  # given back, blocks withdrawn


@pytest.mark.asyncio
async def test_actions_read_and_change_the_house_and_refuse_what_is_denied(
    tmp_path: Path, house: FakeHA
) -> None:
    ctx, task = await start(tmp_path, house)
    try:
        states = await ctx.handler("hass_states", {"domain": "light"}, {})
        assert states["status"] == "ok" and "light.kitchen" in str(states["data"])
        done = await ctx.handler(
            "hass_call_service",
            {"domain": "light", "service": "turn_on", "entity_id": "light.kitchen"},
            {"beat": False},
        )
        assert done["status"] == "ok"
        mine = [
            x for x in house.calls if x["domain"] != "weather"
        ]  # (forecast reads are its own)
        assert mine[-1]["domain"] == "light" and mine[-1]["service"] == "turn_on"
        locked = await ctx.handler(
            "hass_call_service",
            {"domain": "lock", "service": "unlock", "entity_id": "lock.front"},
            {},
        )
        assert locked["status"] == "error"  # denied by default
        assert [x for x in house.calls if x["domain"] != "weather"] == mine
        unknown = await ctx.handler("hass_nothing", {}, {})
        assert unknown["status"] == "error"
    finally:
        await stop(ctx, task)


@pytest.mark.asyncio
async def test_the_house_is_not_hers_to_move_on_her_own_beats(
    tmp_path: Path, house: FakeHA
) -> None:
    ctx, task = await start(tmp_path, house)
    try:
        refused = await ctx.handler(
            "hass_call_service",
            {"domain": "light", "service": "turn_on", "entity_id": "light.kitchen"},
            {"beat": True, "beat_type": "morning"},
        )
        assert refused["status"] == "error" and "beats" in refused["message"]
        assert [c for c in house.calls if c["domain"] != "weather"] == []
        read = await ctx.handler(
            "hass_state", {"entity_id": "light.kitchen"}, {"beat": True}
        )
        assert read["status"] == "ok"  # looking is allowed
    finally:
        await stop(ctx, task)


@pytest.mark.asyncio
async def test_beat_awareness_is_a_beat_block_narrowed_to_the_kinds_listed(
    tmp_path: Path, house: FakeHA
) -> None:
    ctx, task = await start(
        tmp_path,
        house,
        HASS_BEAT_AWARENESS_ENABLED=True,
        HASS_BEAT_AWARENESS_BEATS="morning*,evening",
    )
    try:
        await ctx.wait_for(lambda: any(b.get("home_beat") for b in ctx.injected if b))
        beat = next(b for b in ctx.injected if b.get("home_beat"))["home_beat"]
        assert beat["when"] == "beat" and beat["beat_types"] == ["morning*", "evening"]
    finally:
        await stop(ctx, task)


@pytest.mark.asyncio
async def test_a_camera_picture_is_handed_over_as_a_file_in_the_data_directory(
    tmp_path: Path, house: FakeHA
) -> None:
    ctx, task = await start(
        tmp_path, house, HASS_ALLOWED_DOMAINS="light,camera,weather"
    )
    try:
        got = await ctx.handler("hass_snapshot", {"entity_id": "camera.porch"}, {})
        assert got["status"] == "ok"
        (file,) = got["files"]
        path = Path(file["path"])
        assert path.is_file() and path.read_bytes() == PNG
        assert tmp_path in path.parents and file["mime_type"] == "image/png"
        assert "path" not in got.get("data", {})
    finally:
        await stop(ctx, task)


@pytest.mark.asyncio
async def test_a_wrong_token_is_an_error_not_a_crash(
    tmp_path: Path, house: FakeHA
) -> None:
    ctx, task = await start(tmp_path, house, HASS_TOKEN="bad")
    try:
        got = await ctx.handler("hass_status", {}, {})
        assert got["status"] in ("error", "ok")
        states = await ctx.handler("hass_states", {}, {})
        # the first attempt says why; one made within seconds of it only says it is retrying
        assert states["status"] == "error"
        assert any(m in states["message"].lower() for m in ("token", "reconnecting"))
        assert house.tokens and set(house.tokens) == {"bad"}
        assert not any(
            ctx.injected[1:] and b for b in ctx.injected
        )  # nothing about the house
    finally:
        await stop(ctx, task)


@pytest.mark.asyncio
async def test_without_a_token_the_extension_is_off_and_says_so(
    tmp_path: Path, house: FakeHA
) -> None:
    ctx, task = await start(tmp_path, house, HASS_TOKEN="")
    try:
        got = await ctx.handler("hass_states", {}, {})
        assert got["status"] == "error" and "not configured" in got["message"]
        assert house.tokens == []  # it never even connected
    finally:
        await stop(ctx, task)


def test_tls_is_verified_only_when_asked() -> None:
    plugin = ha.HomeAssistant()
    ha.SETTINGS = {"HASS_VERIFY_TLS": False}
    assert plugin.tls() is False  # aiohttp: do not verify (a self-signed certificate)
    ha.SETTINGS = {"HASS_VERIFY_TLS": True}
    assert plugin.tls() is None  # aiohttp: verify
    ha.SETTINGS = {}


def _house_state_with(monkeypatch: pytest.MonkeyPatch, **settings: Any) -> str:
    states = {
        "binary_sensor.iphone_kiosk_screensaver": {
            "state": "off",
            "attributes": {"friendly_name": "iPhone Kiosk Screensaver"},
        },
        "binary_sensor.front_door": {
            "state": "on",
            "attributes": {"friendly_name": "Front Door"},
        },
        "person.raine": {"state": "home", "attributes": {"friendly_name": "raineadmin"}},
    }
    monkeypatch.setattr(ha, "SETTINGS", {"HASS_AWARENESS_ENTITIES": "binary_sensor.*,person.*", **settings})
    bridge = ha.HomeAssistant()
    bridge._client._states = states
    return bridge._render_house_state()


def test_an_excluded_entity_leaves_the_house_state_block(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _house_state_with(
        monkeypatch, HASS_AWARENESS_EXCLUDE="binary_sensor.iphone_kiosk_screensaver"
    )
    assert "Kiosk" not in text
    assert "Front Door on" in text and "raineadmin home" in text


def test_without_an_exclusion_the_block_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "Kiosk Screensaver off" in _house_state_with(monkeypatch)


def test_exclusion_accepts_wildcards(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _house_state_with(monkeypatch, HASS_AWARENESS_EXCLUDE="binary_sensor.iphone_*")
    assert "Kiosk" not in text and "Front Door on" in text
