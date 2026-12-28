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
        lambda key, **opts: httpx.MockTransport(encrypted),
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

    def fail(key, **opts):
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


@pytest.mark.parametrize(
    "url",
    [
        "https://other.invalid/e2e/invoke",
        "https://llm.chutes.ai/v1/chat/completions",
        "http://api.chutes.ai/e2e/invoke",
    ],
)
async def test_guard(app, monkeypatch, url):
    import httpx

    sent = AsyncMock()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", sent)
    async with app.ObservedHTTP() as wire:
        with pytest.raises(RuntimeError):
            await wire.handle_async_request(
                httpx.Request("POST", url, headers={"X-Instance-Id": "test"})
            )
        sent.assert_not_awaited()


async def test_session_lifetime(app, monkeypatch, context):
    import httpx

    made = []

    def factory(key, **kw):
        wire = httpx.MockTransport(lambda req: httpx.Response(200))
        wire.aclose = AsyncMock()
        made.append(wire)
        return wire

    monkeypatch.setattr(app.transport, "build_async_e2ee_transport", factory)
    async with app.lease(KEY, True, PIN) as first:
        async with app.lease(KEY, True, PIN) as second:
            assert first is second
        async with app.lease("different", True, PIN) as rotated:
            assert first is not rotated and not first.is_closed
    assert first.is_closed
    async with app.lease("different", True, PIN + "2") as third:
        assert rotated.is_closed
    async with app.lease(KEY, False, PIN) as plain:
        assert third.is_closed and len(made) == 3
    assert plain.is_closed
    async with app.lease(KEY, True, PIN) as final:
        pass
    context.call = AsyncMock(return_value={"exists": True})
    context.stopping.set()
    await app.main(context)
    assert final.is_closed
    for wire in made:
        wire.aclose.assert_awaited_once()


async def test_alias_overlap_and_recovery(app, monkeypatch):
    import httpx
    import re
    import json

    sent = []

    async def respond(self, req):
        await asyncio.sleep(0)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)

    def factory(key, inner):
        async def route(req):
            worker = json.loads(req.content)["test"]
            sent.append(worker)
            if worker == "cancel":
                raise asyncio.CancelledError()
            if worker == "malformed":
                return httpx.Response(200, json={"choices": []})
            if worker == "fail":
                raise httpx.ReadTimeout("unknown completion")
            return await inner.handle_async_request(
                httpx.Request(
                    "POST",
                    "https://api.chutes.ai/e2e/invoke",
                    headers={"X-Instance-Id": worker},
                )
            )

        wire = httpx.MockTransport(route)
        wire.aclose = inner.aclose
        return wire

    monkeypatch.setattr(app.transport, "build_async_e2ee_transport", factory)

    async def call(worker):
        return (await app.complete(KEY, True, {"model": PIN, "test": worker}))[
            "cache_worker"
        ]

    a, b = await asyncio.gather(call("first"), call("second"))
    assert a != b and re.fullmatch("[a-f0-9]{16}", a)
    assert await call("first") == a and app._worker.get() is None
    for name, error in [
        ("malformed", IndexError),
        ("fail", httpx.ReadTimeout),
        ("cancel", asyncio.CancelledError),
    ]:
        await call("first")
        prior = app._active.client
        with pytest.raises(error):
            await call(name)
        assert prior.is_closed and app._active is None and sent.count(name) == 1


async def test_fresh_discovery_prefers_offered_worker_only(app):
    import httpx

    # Exercise the installed SDK, not a local reimplementation of discovery.
    wire = app.transport.build_async_e2ee_transport(KEY)
    d = wire._discovery
    offers = iter([("a", "b"), ("b", "a"), ("c", "b"), ("a", "c"), ("z", "c")])
    calls = []

    async def serve(request):
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "instances": [
                    dict(
                        instance_id=i,
                        e2e_pubkey="fixture",
                        nonces=[str(len(calls)) + i],
                    )
                    for i in next(offers)
                ]
            },
        )

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            ids = []
            for chute in ["one", "one", "one", "one", "two"]:
                if chute in d._nonce_cache:
                    d._nonce_cache[chute].expires_at = 0
                instance, ticket = await d.get_nonce_async(chute, client)
                assert ticket == str(len(calls)) + instance.instance_id
                ids.append(instance.instance_id)
            assert ids == ["a", "a", "c", "c", "z"]
            assert len(calls) == 5
    finally:
        await wire.aclose()


async def test_sdk_discovery_serialized_not_invocation(app):
    from types import SimpleNamespace
    import httpx

    in_progress = 0
    calls = []

    async def get_next(chute_id, client):
        nonlocal in_progress
        in_progress += 1
        await asyncio.sleep(0)
        assert in_progress == 1
        calls.append(chute_id)
        in_progress -= 1
        return object()

    discovery = SimpleNamespace(_model_map_loaded_at=0, get_nonce_async=get_next)
    wire = SimpleNamespace(_discovery=discovery)
    app.transport._patch_model_map_discovery(wire, app.transport.DEFAULT_BASE_URL)
    fetches = []

    async def fake(req):
        fetches.append(req.url.path)
        await asyncio.sleep(0)
        return httpx.Response(200, json={"data": [{"id": PIN, "chute_id": "mock"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:

        async def resolve():
            await discovery._maybe_refresh_model_map_async(client)
            return await discovery.get_nonce_async(discovery._model_map[PIN], client)

        a, b = await asyncio.gather(resolve(), resolve())
    assert a is not b and calls == ["mock", "mock"]
    assert fetches == ["/v1/models"]


async def test_route_split_live_pool_and_retention(app):
    import httpx

    wire = app.transport.build_async_e2ee_transport(KEY)
    d = wire._discovery
    calls = []

    async def serve(req):
        calls.append(req.url.path)
        return httpx.Response(
            200,
            json={
                "instances": [
                    dict(
                        instance_id=i,
                        e2e_pubkey="fixture",
                        nonces=[f"{i}{n}" for n in range(10)],
                    )
                    for i in "abc"
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:

        async def take(route, cached):
            with app.transport.route_scope(route, b"prefix") as trial:
                instance, ticket = await d.get_nonce_async("one", client)
                trial.report(cached)
                return instance.instance_id, ticket

        try:
            pairs = await asyncio.gather(
                take("chat", 0),
                take("notes", 0),
                take("chat", 400),
                take("notes", 0),
                take("notes", 0),
                take("notes", 0),
                take("chat", 400),
            )
            assert [i for i, _ in pairs] == list("ababbca")
            assert len(set(pairs)) == 7 and len(calls) == 1
        finally:
            await wire.aclose()


def test_system_routes_and_miss_guards(app):
    for head, route in [
        ("GRILLO INTERNAL MODE:", "internal"),
        ("Write each message in the language", "outbound"),
        ("You extract TEMPORAL", "notes"),
        ("This is a Recon prompt", "recon"),
        ("hello", "chat"),
    ]:
        body = {"messages": [{"role": "system", "content": head + "a" * 5000}]}
        name, fp = app.route_for(body)
        assert name == route and len(fp) == 16
        body["messages"][0]["role"] = "user"
        assert app.route_for(body) == ("default", None)
    a = app.transport.Affinity()
    for prefix, cached in [(b"x", 0), (b"y", 0), (b"y", None), (b"y", 0), (b"y", 100)]:
        a.record("chat", "a", prefix, cached)
        assert a.history["chat", "a"][1] < 2
    assert a.history["chat", "a"][1] == 0


def test_shared_grillo_only_on_new_header(app):
    def routed(head):
        return app.route_for({"messages": [{"role": "system", "content": head}]})

    intro = "GRILLO: Only outbound may send. " + "x" * 5000
    assert routed(intro + " GRILLO INTERNAL MODE:")[0] == "grillo"
    assert routed(intro + " GRILLO INTERNAL MODE:") == routed(intro + " OUTBOUND:")
    assert routed("GRILLO INTERNAL MODE:")[0] == "internal"
    assert routed("ordinary " + intro)[0] == "chat"
