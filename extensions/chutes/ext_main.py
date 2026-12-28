"""Direct Chutes endpoint. Only the extension owns the inference credentials."""

import asyncio
import base64
from contextlib import asynccontextmanager
from contextvars import ContextVar
import hashlib
import os
import json
from pathlib import Path

import httpx
from synth_sdk.rpc import ErrorCode, RpcError

import transport


def unavailable(reason):
    return RpcError(ErrorCode.UNAVAILABLE, reason)


async def catalogue(key, pin, encrypted):
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        response = await client.get(
            transport.DEFAULT_BASE_URL + "/models",
            headers={"Authorization": "Bearer " + key},
        )
        response.raise_for_status()
        rows = response.json()["data"]
    entry = next((row for row in rows if row.get("id") == pin), None)
    if entry is None:
        raise unavailable(
            "Pinned model is unavailable. Check CHUTES_MODEL and probe again."
        )
    if encrypted:
        try:
            transport.validate_e2ee_model(pin, [entry])
        except ValueError:
            raise unavailable(
                "The pinned model does not declare confidential compute."
            ) from None
    spec = entry.get("model_spec") or {}
    inputs = entry.get("input_modalities") or spec.get("input_modalities") or ["text"]
    caps = entry.get("capabilities") or spec.get("capabilities") or {}
    vision = (
        "image" in inputs
        or (isinstance(caps, dict) and caps.get("vision") is True)
        or (isinstance(caps, list) and "vision" in caps)
    )
    return {
        "id": pin,
        "name": entry.get("name") or pin,
        "input_modalities": inputs,
        "capabilities": {"cortex": True, "vision": vision},
    }


def reasoning(body, effort):
    if effort in (None, "", "default"):
        return
    if effort not in ("none", "low", "medium", "high", "max"):
        raise unavailable("Invalid CHUTES_REASONING setting.")
    enabled = effort != "none"
    body["chat_template_kwargs"] = {"enable_thinking": enabled, "thinking": enabled}
    if enabled:
        body["reasoning_effort"] = "high" if effort == "medium" else effort


_worker = ContextVar("worker", default=None)
_salt = os.urandom(16)
_active = None


class ObservedHTTP(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        if request.method == "POST":
            instance = request.headers.get("X-Instance-Id")
            if (
                request.url != httpx.URL(transport.E2EE_API_BASE + "/e2e/invoke")
                or not instance
            ):
                raise RuntimeError("Unexpected Chutes invocation route")
            _worker.set(
                hashlib.blake2b(instance.encode(), key=_salt, digest_size=8).hexdigest()
            )
        elif not (
            request.method == "GET"
            and (
                request.url == httpx.URL(transport.DEFAULT_BASE_URL + "/models")
                or (
                    request.url.scheme == "https"
                    and request.url.host == "api.chutes.ai"
                    and request.url.port in (None, 443)
                    and request.url.path.startswith("/e2e/instances/")
                )
            )
        ):
            raise RuntimeError("Unexpected Chutes discovery route")
        return await super().handle_async_request(request)


async def retire():
    global _active
    current, _active = _active, None
    if current and not current.users:
        await current.client.aclose()


class Session:
    def __init__(self, key, model):
        self.key = key
        self.model = model
        self.users = 0
        wire = transport.build_async_e2ee_transport(
            key, inner=ObservedHTTP(trust_env=False)
        )
        if wire is None:
            raise RuntimeError("Missing encrypted transport")
        self.client = httpx.AsyncClient(transport=wire, timeout=300, trust_env=False)


@asynccontextmanager
async def lease(key, encrypted, model):
    # Single extension event loop. Never close another task's in-flight call.
    global _active
    if not isinstance(encrypted, bool):
        raise ValueError("Missing encryption choice")
    if not encrypted:
        await retire()
        async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
            yield client
        return
    while _active and (_active.key != key or _active.model != model):
        await retire()
    if _active is None:
        _active = Session(key, model)
    current = _active
    current.users += 1
    try:
        yield current.client
    except BaseException:
        if current is _active:
            _active = None
        raise
    finally:
        current.users -= 1
        if current is not _active and not current.users:
            await current.client.aclose()


def route_for(body):
    messages = body.get("messages") or []
    first = messages[0] if isinstance(messages, list) and messages else None
    if not isinstance(first, dict) or first.get("role") != "system":
        return "default", None
    text = first.get("content")
    if not isinstance(text, str):
        return "default", None
    route = next(
        (
            name
            for head, name in (
                ("This is a Recon prompt", "recon"),
                ("You extract TEMPORAL", "notes"),
                ("GRILLO: Only outbound may send. ", "grillo"),
                ("GRILLO INTERNAL MODE:", "internal"),
                ("Write each message in the language", "outbound"),
            )
            if text.startswith(head)
        ),
        "chat",
    )
    digest = (
        hashlib.blake2b(
            text[:4000].encode("utf-8", "surrogatepass"), key=_salt, digest_size=16
        ).digest()
        if len(text) >= 4000
        else None
    )
    return route, digest


async def complete(key, encrypted, body):
    token = _worker.set(None)
    try:
        if not encrypted:
            return await _complete(key, encrypted, body)
        with transport.route_scope(*route_for(body)) as trial:
            answer = await _complete(key, encrypted, body)
            trial.report(answer["usage"].get("cached_tokens"))
            return answer
    finally:
        _worker.reset(token)


async def _complete(key, encrypted, body):
    async with lease(key, encrypted, body["model"]) as client:
        response = await client.post(
            transport.DEFAULT_BASE_URL + "/chat/completions",
            headers={"Authorization": "Bearer " + key},
            json=body,
        )
        response.raise_for_status()
        return _parse_completion(response.json(), body, encrypted)


def _parse_completion(data, body, encrypted):
    choice = data["choices"][0]
    message = choice["message"]
    content = message.get("content") or ""
    if message.get("tool_calls"):
        actions = []
        for call in message["tool_calls"]:
            fn = call["function"]
            args = json.loads(fn.get("arguments") or "{}")
            if not isinstance(args, dict):
                raise unavailable("Invalid tool arguments.")
            actions.append({"type": fn["name"], "payload": args})
        result = {"actions": actions}
        if content and not any(
            a["type"] == "send_message" or a["type"].startswith("message_")
            for a in actions
        ):
            result["message"] = content
        content = json.dumps(result, ensure_ascii=False)
    usage = data.get("usage") or {}
    counts = {k: v for k, v in usage.items() if isinstance(v, int)}
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if isinstance(cached, int):
        counts["cached_tokens"] = cached
    return {
        "content": content,
        "cache_worker": _worker.get() if encrypted else None,
        "model": body["model"],
        "usage": counts,
        "finish_reason": choice.get("finish_reason") or "stop",
    }


async def request(ctx, op, args):
    key = await ctx.config.get("CHUTES_API_KEY")
    pin = str(await ctx.config.get("CHUTES_MODEL") or "").strip()
    encrypted = await ctx.config.get("CHUTES_E2EE")
    if not key or not isinstance(encrypted, bool) or transport.is_failover_alias(pin):
        raise unavailable(
            "Configure a direct account, encryption mode and exact model ID."
        )
    kwargs = args.get("kwargs") or {}
    if any(
        model and model != pin for model in (args.get("model"), kwargs.get("model"))
    ):
        raise unavailable(
            "Requested model differs from CHUTES_MODEL. Re-probe the endpoint."
        )
    entry = await catalogue(key, pin, encrypted)
    if op == "models":
        return [entry]
    if op == "health":
        return True
    if op == "capabilities":
        return entry["capabilities"]
    if op == "ping":
        messages = [{"role": "user", "content": "Reply OK"}]
    elif op == "vision":
        path = Path(args["path"]).resolve(strict=True)
        if (
            not path.is_relative_to(ctx.data_dir.resolve() / "outbox")
            or not path.is_file()
        ):
            raise unavailable("Expected a staged image.")
        mime = args.get("mime_type") or "image/jpeg"
        if mime not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
            raise unavailable("Unsupported image type.")
        image = base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode(
            "ascii"
        )
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": args.get("prompt") or "Describe the image.",
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{image}"},
                    },
                ],
            }
        ]
    elif op == "chat":
        messages = args["messages"]
    else:
        raise RpcError(ErrorCode.METHOD_NOT_FOUND, "Unsupported Chutes operation")
    body = {"messages": messages, "model": pin, "stream": False}
    for field in (
        "temperature",
        "top_p",
        "max_tokens",
        "max_completion_tokens",
        "stop",
        "response_format",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "frequency_penalty",
        "presence_penalty",
        "seed",
    ):
        if kwargs.get(field) is not None:
            body[field] = kwargs[field]
    reasoning(body, await ctx.config.get("CHUTES_REASONING"))
    if op == "ping":
        body["max_tokens"] = 32
    answer = await complete(key, encrypted, body)
    if op == "chat":
        return answer
    return {"ok": bool(answer["content"]), "text": answer["content"]}


async def main(ctx):
    async def dispatch(protocol, op, endpoint, api_key, args):
        if protocol != "chutes" or endpoint.get("name") != "chutes":
            raise unavailable("Use the extension-managed Chutes endpoint.")
        try:
            return await request(ctx, op, args)
        except RpcError:
            raise
        except httpx.HTTPStatusError as exc:
            raise unavailable(f"Chutes HTTP {exc.response.status_code}") from None
        except Exception:
            raise unavailable(
                "Chutes request failed. Check the key, model and transport."
            ) from None

    ctx.protocols.on_request(dispatch)
    if not (await ctx.endpoints.get("chutes")).get("exists"):
        await ctx.endpoints.add(
            "chutes",
            "",
            display_label="Chutes (TEE)",
            protocol="chutes",
            subsystem_map={"cortex": True, "vision": True},
        )
    try:
        await ctx.stopping.wait()
    finally:
        await retire()
