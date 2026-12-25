import asyncio
import importlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from synth_sdk.runtime import Context
from synth_sdk.rpc import RpcError

ROOT = Path(__file__).resolve().parents[1]
PIN = "owner/model"
KEY = "secret-test-credential"


@pytest.fixture
def app(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    for stale in ("transport", "ext_main"):
        sys.modules.pop(stale, None)
    return importlib.import_module("ext_main")


async def test_register(app, tmp_path):
    ctx = Context(AsyncMock(), extension_id="scarlet-raine/chutes", data_dir=tmp_path)
    ctx.call = AsyncMock(side_effect=[{"exists": False}, {"id": 1}])
    ctx.stopping.set()
    await asyncio.wait_for(app.main(ctx), 1)
    assert "protocol.request" in ctx._handlers
    add = ctx.call.await_args
    assert add.args == ("endpoints.add",)
    assert add.kwargs["protocol"] == "chutes"
    assert add.kwargs["subsystem_map"] == {"cortex": True, "vision": True}
    assert not add.kwargs["extra_config"]


@pytest.fixture
def context(tmp_path):
    ctx = Context(AsyncMock(), extension_id="scarlet-raine/chutes", data_dir=tmp_path)
    settings = {
        "CHUTES_API_KEY": KEY,
        "CHUTES_MODEL": PIN,
        "CHUTES_E2EE": True,
        "CHUTES_REASONING": "default",
    }
    ctx.config.get = AsyncMock(side_effect=settings.get)
    return ctx


@pytest.mark.parametrize("pin", ["default", "default:latency", "a,b", ""])
async def test_alias_denied(app, context, pin, monkeypatch):
    context.config.get = AsyncMock(side_effect=[KEY, pin, False])
    lookup = AsyncMock()
    monkeypatch.setattr(app, "catalogue", lookup)
    with pytest.raises(RpcError):
        await app.request(context, "models", {})
    lookup.assert_not_called()


async def test_wrong_model(app, context):
    with pytest.raises(RpcError, match="differs"):
        await app.request(context, "chat", {"model": "other"})


async def test_first_probe_and_chat(app, context, monkeypatch):
    import httpx

    calls = []

    def respond(req):
        calls.append(req.url.path)
        assert req.url.host == "llm.chutes.ai"
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": PIN,
                            "confidential_compute": True,
                            "capabilities": {"vision": False},
                        }
                    ]
                },
            )
        assert req.extensions.get("encrypted_test") is True
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    client = httpx.AsyncClient

    def make_client(**opts):
        return client(
            transport=opts.pop("transport", httpx.MockTransport(respond)), **opts
        )

    def encrypted(req):
        req.extensions["encrypted_test"] = True
        return respond(req)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    monkeypatch.setattr(
        app.transport,
        "build_async_e2ee_transport",
        lambda key: httpx.MockTransport(encrypted),
    )
    models = await app.request(context, "models", {})
    assert models[0]["capabilities"]["vision"] is False
    assert (await app.request(context, "ping", {"model": PIN}))["ok"]
    assert (await app.request(context, "chat", {"messages": []}))["content"] == "OK"
    assert calls.count("/v1/chat/completions") == 2


@pytest.mark.parametrize("flag", [False, None, "true"])
def test_tee_flag_must_be_boolean(app, flag):
    with pytest.raises(ValueError):
        app.transport.validate_e2ee_model(
            PIN, [{"id": PIN, "confidential_compute": flag}]
        )


@pytest.mark.parametrize(
    "effort,expected",
    [
        ("default", {}),
        (
            "none",
            {"chat_template_kwargs": {"enable_thinking": False, "thinking": False}},
        ),
        (
            "medium",
            {
                "chat_template_kwargs": {"enable_thinking": True, "thinking": True},
                "reasoning_effort": "high",
            },
        ),
    ],
)
def test_reasoning(app, effort, expected):
    body = {}
    app.reasoning(body, effort)
    assert body == expected


async def test_transport_failure_has_no_plain_retry(app, context, monkeypatch):
    monkeypatch.setattr(app, "catalogue", AsyncMock(return_value={}))

    def fail(key):
        raise RuntimeError(KEY)

    monkeypatch.setattr(app.transport, "build_async_e2ee_transport", fail)
    context.call = AsyncMock(return_value={"exists": True})
    context.stopping.set()
    await app.main(context)
    with pytest.raises(RpcError) as err:
        await context._handlers["protocol.request"](
            {
                "protocol": "chutes",
                "op": "chat",
                "endpoint": {"name": "chutes"},
                "args": {"messages": []},
            }
        )
    assert KEY not in str(err.value)
    context.call.assert_awaited_once()
