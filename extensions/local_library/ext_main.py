import asyncio
import json
import uuid
import time
from synth_sdk.runtime import WebResponse
from library_store import Library
from library_context import references
import library_rank


async def main(ctx):
    path = ctx.data_dir / "library.sqlite"
    library_rank.ROOT = ctx.data_dir / "models"
    library = Library(path)
    lock = asyncio.Lock()
    uploads = {}

    async def execute(body):
        async with lock:
            return await asyncio.to_thread(library.run, body)

    async def prompt(turn):
        if any(
            turn.get(k)
            for k in ("beat", "beat_type", "internal", "system", "sender_is_bot")
        ):
            return []
        text = await references(
            turn.get("text"), turn.get("interface"), turn.get("interface_path"), path
        )
        if not text:
            return []
        return [
            dict(
                slot="current_turn" if turn.get("owner") is True else "scene",
                label="Library quotations",
                text=text[:3999],
            )
        ]

    async def command(*words, interface_path=""):
        if not interface_path.startswith("synth_webui/") or not words:
            return "Use /library [fast|deep|multi] query in WebUI."
        mode = "fast"
        if words[0] in ("fast", "deep", "multi"):
            mode, *words = words
        try:
            result = await execute(
                dict(op="search", chat=True, query=" ".join(words), mode=mode)
            )
        except (RuntimeError, ValueError):
            return "Search unavailable. Try fast mode with a keyword."
        return (
            "\n".join(
                f"{h['name']}:{h['line']} {h['text'][:320]}" for h in result["hits"][:5]
            )
            or "No matches."
        )

    async def web(req):
        if (
            req.method != "POST"
            or req.path.strip("/") != "library"
            or req.headers.get("x-requested-with") != "Library"
            or req.headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            return WebResponse(status=403, body={})
        try:
            data = req.json()
            if not isinstance(data, dict):
                raise ValueError()
            now = time.monotonic()
            for k in list(uploads):
                if now - uploads[k][0] > 90:
                    del uploads[k]
            if data.get("op") == "chunk":
                token = data.get("token")
                if not token:
                    if len(uploads) >= 2:
                        return WebResponse(status=429, body={})
                    token = uuid.uuid4().hex
                    uploads[token] = (now, [])
                parts = uploads[token][1]
                if (
                    len(parts) != data["index"]
                    or len(parts) >= 256
                    or not isinstance(data["part"], str)
                    or len(data["part"]) > 64000
                ):
                    raise ValueError()
                parts.append(data["part"])
                if not data.get("last"):
                    return WebResponse(body={"token": token})
                del uploads[token]
                data = json.loads("".join(parts))
                if data["op"] != "save":
                    raise ValueError()
            result = await execute(data)
            for hit in result.get("hits", []):
                hit["text"] = hit["text"][:3800]
            return WebResponse(body=result, headers={"cache-control": "no-store"})
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            return WebResponse(
                status=409 if "revision conflict" in str(exc) else 400, body={}
            )
        except RuntimeError:
            return WebResponse(status=503, body={})

    ctx.web.on_request(web)
    ctx.prompt.on_contribute(prompt)
    await ctx.commands.register(
        "library", command, description="Search chat-enabled documents in WebUI"
    )
    await ctx.stopping.wait()
