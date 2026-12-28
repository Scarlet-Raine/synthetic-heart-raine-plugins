import asyncio
import json
import importlib.util
from types import SimpleNamespace as NS
from pathlib import Path
from synth_sdk.runtime import WebRequest
from core.extensions.manifest import load_manifest

ROOT = Path(__file__).resolve().parents[1] / "extensions/local_library"


def test_library(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    spec = importlib.util.spec_from_file_location(
        "test_library_entry", ROOT / "ext_main.py"
    )
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    load_manifest(ROOT / "synth-extension.toml")

    async def exercise():
        hooks = {}

        async def register(name, fn, **kw):
            hooks[name] = fn

        stop = asyncio.Event()
        stop.set()
        await app.main(
            NS(
                data_dir=tmp_path,
                stopping=stop,
                web=NS(on_request=lambda f: hooks.update(web=f)),
                prompt=NS(on_contribute=lambda f: hooks.update(prompt=f)),
                commands=NS(register=register),
            )
        )

        async def call(**kw):
            res = await hooks["web"](
                WebRequest(
                    "POST",
                    "library",
                    {},
                    {"x-requested-with": "Library", "content-type": "application/json"},
                    json.dumps(kw).encode(),
                )
            )
            assert res.status == 200, res.body
            return res.body

        async def ask(i="telegram_bot", **extra):
            return await hooks["prompt"](
                dict(
                    interface=i, interface_path=i + "/42/3", text="bronze key", **extra
                )
            )

        item = dict(name="a.md", revision=None, text="bronze key under vase")
        doc = (await call(op="save", docs=[item]))["docs"][0]
        g = dict(op="grant", name="a.md", revision=doc["revision"])
        assert not await ask()
        await call(**g, chat=True)
        assert "vase" in await hooks["library"](
            "bronze", interface_path="synth_webui/42"
        )
        assert "vase" not in await hooks["library"](
            "bronze", interface_path="discord_bot/42"
        )
        await call(**g, automatic=True)
        assert await ask("synth_webui") and not await ask()
        await call(**g, automatic=True, all_interfaces=True)
        assert (await ask(owner=True))[0]["slot"] == "current_turn"
        assert (await ask("discord_bot"))[0]["slot"] == "scene" and not await ask(
            internal=True
        )
        target = tmp_path / "new.sqlite"
        from migrate_library import migrate

        migrate(tmp_path / "library.sqlite", target)
        assert app.Library(target).run({"op": "list"})["docs"][0]["all_interfaces"]
        await call(
            op="save",
            docs=[dict(item, revision=g["revision"], text="bronze key moved")],
        )
        assert not await ask()

        import pytest

        with pytest.raises(FileExistsError):
            migrate(tmp_path / "library.sqlite", target)
        raw = json.dumps(
            dict(
                op="save",
                docs=[dict(name="large.md", revision=None, text="row text\n" * 75000)],
            )
        )
        token = ""
        for n in range(0, len(raw), 64000):
            res = await call(
                op="chunk",
                token=token,
                index=n // 64000,
                part=raw[n : n + 64000],
                last=n + 64000 >= len(raw),
            )
            token = res.get("token")
        assert len(res["docs"]) == 2
        assert (await call(op="search", mode="fast", chat=False, query="row"))["hits"]
        assert not await ask("matrix_chat", system=True)
        assert (
            await hooks["web"](WebRequest("POST", "library", {}, {}, b"{}"))
        ).status == 403

    asyncio.run(exercise())
