"""Hermes Workbench extension wiring.

The work lives in ``hermes_workbench.py`` (the broker contract, card rendering,
review scheduling and feedback dispatch). This module is the only part that talks
to SyntH, through ``ctx``:

* ``prompt.contribute``: a ``current_turn`` block on verified private owner turns
  whose exact interface path is opted in (the Core gates again, fail closed);
* ``actions.provide`` / ``actions.on_execute``: the ``hermes_feedback`` action while
  the advisory mode is on, withdrawn (``actions.provide({})``) when it is switched off;
* its own non-user-facing interface (``hermes_workbench``) and ``turns.request``:
  one background review turn on changed work, with only ``hermes_feedback`` allowed;
* the interface's action handler receives the review turn's context marker.

It never imports SyntH. Settings are re-read every few seconds, so a change in the
WebUI lands without a restart.
"""

from __future__ import annotations

import asyncio
from typing import Any

from synth_sdk.runtime import Context

import hermes_workbench as hb

INTERFACE_ID = "hermes_workbench"
FEEDBACK = "hermes_feedback"
SETTINGS_SECONDS = 5.0
BLOCK_LABEL = "Hermes workbench (private, this turn only, verified private owner)"
BLOCK_END = "hermes workbench"


async def main(ctx: Context) -> None:
    hb.LOG = ctx.log
    hb.SETTINGS = dict(await ctx.config.all())
    core = hb.HermesWorkbenchPlugin()
    provided = False

    async def on_prompt(turn: dict[str, Any]) -> list[dict[str, Any]]:
        block = await core.prompt_block(turn)
        if not block:
            return []
        return [
            {
                "slot": "current_turn",
                "label": BLOCK_LABEL,
                "end": BLOCK_END,
                "text": block,
            }
        ]

    ctx.prompt.on_contribute(on_prompt)

    async def execute(
        name: str, payload: dict[str, Any], turn: dict[str, Any]
    ) -> dict[str, Any]:
        if name != FEEDBACK:
            return {"status": "failed", "message": "unsupported_action"}
        origin = core.origin_for_turn(turn)
        if not origin:
            return {"status": "failed", "message": "unverified_origin"}
        return await core.submit_feedback(payload, origin)

    ctx.actions.on_execute(execute)

    async def handle_interface_action(
        interface_id: str,
        name: str,
        payload: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        if interface_id != INTERFACE_ID or name != FEEDBACK:
            return {"status": "failed", "message": "unsupported_action"}
        origin = core.origin_for_review(context)
        if not origin:
            return {"status": "failed", "message": "unverified_origin"}
        return await core.submit_feedback(payload, origin)

    ctx.interfaces.on_action(handle_interface_action)
    await ctx.interfaces.register(
        INTERFACE_ID,
        display_name="Hermes Workbench",
        path_hint=f"{INTERFACE_ID}/review",
        description=(
            "Private work review. It is not a chat: to send a finding use the "
            "hermes_feedback action; stay silent when nothing useful can be added."
        ),
        actions={FEEDBACK: core.interface_action_spec()},
    )

    async def request_review(prompt: str) -> None:
        await ctx.turns.request(
            INTERFACE_ID,
            f"{INTERFACE_ID}/review",
            prompt,
            allowed_actions=[FEEDBACK],
            sender_name="Hermes Workbench",
            priority="background",
            context={"workbench_review": True},
        )

    core.request_review = request_review

    async def sync_actions() -> None:
        nonlocal provided
        want = core._advisory_active()
        if want and not provided:
            await ctx.actions.provide(
                core.action_spec(), display_name="Hermes Workbench"
            )
            provided = True
        elif not want and provided:
            await ctx.actions.provide({})
            provided = False

    async def refresh_loop() -> None:
        warned = False
        while not ctx.stopping.is_set():
            if core.is_enabled():
                try:
                    ok = await core.refresh_snapshot()
                    if not ok and not warned:
                        ctx.log.error(
                            "[hermes_workbench] No authenticated snapshot; retry scheduled"
                        )
                        warned = True
                except Exception as exc:  # noqa: BLE001 - the loop must survive
                    ctx.log.error(
                        f"[hermes_workbench] refresh error: {type(exc).__name__}"
                    )
            interval = max(5, hb._cfg("HERMES_WORKBENCH_REFRESH_SECONDS", 30, int))
            try:
                await asyncio.wait_for(ctx.stopping.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def review_loop() -> None:
        while not ctx.stopping.is_set():
            interval = max(
                30,
                hb._cfg("HERMES_WORKBENCH_REVIEW_INTERVAL_SECONDS", 300, int),
            )
            try:
                await asyncio.wait_for(ctx.stopping.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            if ctx.stopping.is_set() or not core._review_active():
                continue
            try:
                await core.run_review()
            except Exception as exc:  # noqa: BLE001 - bounded background work
                ctx.log.debug(f"[hermes_workbench] review loop error: {exc}")

    async def config_loop() -> None:
        while not ctx.stopping.is_set():
            try:
                current = dict(await ctx.config.all())
            except Exception:  # noqa: BLE001 - keep the last known settings
                current = hb.SETTINGS
            if current != hb.SETTINGS:
                hb.SETTINGS = current
            try:
                await sync_actions()
            except Exception as exc:  # noqa: BLE001 - a failed refresh is retried
                ctx.log.warning(f"[hermes_workbench] actions refresh skipped: {exc}")
            try:
                await asyncio.wait_for(ctx.stopping.wait(), timeout=SETTINGS_SECONDS)
            except asyncio.TimeoutError:
                pass

    await sync_actions()
    ctx.log.info(
        f"[hermes_workbench] Reader started; configured={bool(hb._configured_token())}, "
        f"paths={len(hb._opt_in_paths())}"
    )
    tasks = [
        asyncio.create_task(refresh_loop()),
        asyncio.create_task(review_loop()),
        asyncio.create_task(config_loop()),
    ]
    try:
        await ctx.stopping.wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
