"""Home Assistant Core smoke test with real HA, loopback HTTP/WS and an isolated browser.
Run from a checkout. Only a temporary directory, local URLs and synthetic examples are used.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
from unittest.mock import patch
from urllib.parse import urlsplit

import aiohttp

from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components import frontend
from homeassistant.helpers import entity_registry as er

ROOT = Path.cwd()
DOMAIN = "http_data_bridge"
OUT = Path(os.environ["BRIDGE_SCREENSHOTS"]) if "BRIDGE_SCREENSHOTS" in os.environ else None
VERSION = importlib.metadata.version("homeassistant")


def record(*facts):
    text = " ".join(map(str, facts))
    print(text, flush=True)


def get_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def execute(work):
    port = get_port()
    base = f"http://127.0.0.1:{port}"
    hass = core.HomeAssistant(str(work))
    loader.async_setup(hass)
    hass.config.skip_pip = True
    config = {
        "homeassistant": {
            "name": "Test",
            "latitude": 53.35,
            "longitude": -6.26,
            "elevation": 1,
            "unit_system": "metric",
            "time_zone": "Europe/Dublin",
            "currency": "EUR",
            "country": "IE",
            "internal_url": base,
        },
        "http": {"server_host": ["127.0.0.1"], "server_port": port},
        "frontend": {},
        "webhook": {},
        "websocket_api": {},
        "diagnostics": {},
    }
    if "--shell" in sys.argv or "--history" in sys.argv:
        config["recorder"] = {
            "db_url": "sqlite:///" + str(work / "review.db"),
            "commit_interval": 1,
        }
    try:
        boot = await bootstrap.async_from_config_dict(config, hass)
        assert boot is not None
        await hass.async_start()
        record("Boot", hass.state, "frontend", "frontend" in hass.config.components)
        assert "frontend" in hass.config.components
        first = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        entry = first["result"]
        await hass.async_block_till_done()
        record(
            "Parent",
            first["type"],
            entry.state,
            "follow-up",
            first.get("next_flow", (None,))[0],
        )
        assert entry.state == config_entries.ConfigEntryState.LOADED
        assert first["next_flow"][0] == "config_subentries_flow"
        hass.config_entries.subentries.async_abort(first["next_flow"][1])
        assert frontend.async_panel_exists(hass, "http-data-bridge")
        record("Panel visible in frontend registry", True)
        assert hass.data[DOMAIN].get("frontend_panel_registered")
        admin = await hass.auth.async_create_user("Local fixture", group_ids=[GROUP_ID_ADMIN])
        refresh = await hass.auth.async_create_refresh_token(admin, client_id=base + "/")
        token = hass.auth.async_create_access_token(refresh)
        async with (
            aiohttp.ClientSession() as session,
            session.ws_connect(
                base + "/api/websocket", timeout=aiohttp.ClientWSTimeout(ws_receive=8)
            ) as ws,
        ):
            assert (await ws.receive_json())["type"] == "auth_required"
            await ws.send_json({"type": "auth", "access_token": token})
            assert (await ws.receive_json())["type"] == "auth_ok"
            lock = asyncio.Lock()
            counter = 0

            async def rpc(payload):
                nonlocal counter
                async with lock:
                    counter += 1
                    await ws.send_json({"id": counter, **payload})
                    return await ws.receive_json()

            async def call(method, **data):
                msg = await rpc({"type": DOMAIN + "/" + method, **data})
                assert msg["success"], (method, msg.get("error", {}).get("code"))
                return msg.get("result")

            assert not (await call("sources"))["sources"]
            response = await session.get(
                base + "/http_data_bridge_static/http-data-bridge-panel.js"
            )
            js = await response.text()
            record("Panel asset", response.status, "bytes", len(js.encode()))
            assert response.status == 200 and "class HttpDataBridgePanel" in js
            draft = await call(
                "source/prepare_sample",
                sample_payload='{"temperature":21.4,"online":true}',
            )
            fields = [
                {
                    "name": "Temperature",
                    "path": "/temperature",
                    "platform": "sensor",
                    "unit": "°C",
                    "preset": "temperature",
                },
                {"name": "Online", "path": "/online", "platform": "binary_sensor"},
            ]
            create = await call(
                "source/save",
                name="Room A",
                enabled=True,
                local_only=True,
                stale_after=0,
                replace_mappings=True,
                fields=fields,
                draft_id=draft["draft_id"],
            )
            await hass.async_block_till_done()
            source = (await call("sources"))["sources"][0]
            record(
                "Source saved",
                create["created"],
                "state",
                source["status"],
                "fields",
                len(source["fields"]),
            )
            path = urlsplit(source["webhook_url"]).path
            async with session.post(base + path, json={"temperature": 18.2, "online": True}) as r:
                assert (await r.json())["ok"] is True
                assert r.status == 200
            entity_id = er.async_get(hass).async_get_entity_id(
                "sensor", DOMAIN, source["source_id"] + ":/temperature"
            )
            record("Sensor", entity_id, hass.states.get(entity_id).state)
            assert hass.states.get(entity_id).state == "18.2"
            assert hass.states.get(entity_id).attributes["state_class"] == "measurement"
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert hass.states.get(entity_id).state == "18.2"
            record("Reload restored state", hass.states.get(entity_id).state)
            if "--shell" in sys.argv:
                from dashboard import check_ha_shell

                await check_ha_shell(base, token, refresh.token, session, call, hass, OUT, record)
            if "--browser" in sys.argv:
                await check_browser(hass, session, base, rpc, call)
            if "--history" in sys.argv:
                await check_history(hass, work, session, base, call)
            await call(
                "source/delete",
                source_id=source["source_id"],
                revision=source["revision"],
            )
            await hass.async_block_till_done()
            record(
                "After deletion",
                "sources",
                len((await call("sources"))["sources"]),
                "sensor in registry",
                er.async_get(hass).async_get(entity_id) is not None,
            )
            assert er.async_get(hass).async_get(entity_id) is None
            assert not (await call("sources"))["sources"]
            await hass.config_entries.async_remove(entry.entry_id)
            await hass.async_block_till_done()
            assert not frontend.async_panel_exists(hass, "http-data-bridge")
            record(
                "Panel removed",
                not hass.data[DOMAIN].get("frontend_panel_registered"),
            )
    finally:
        await hass.async_stop(force=True)


async def check_history(hass, work, session, base, call):
    """Verify selected attribute storage, on-demand access and Recorder history."""
    import sqlite3

    from homeassistant.components.recorder import get_instance

    sample = await call("source/prepare_sample", sample_payload='{"details":{"note":"setup"}}')
    added = await call(
        "source/save",
        name="Archive",
        changes_only=True,
        enabled=True,
        local_only=True,
        stale_after=0,
        replace_mappings=True,
        fields=[
            {
                "name": "Details",
                "path": "/details",
                "platform": "sensor",
                "store_in_attribute": True,
            }
        ],
        draft_id=sample["draft_id"],
    )
    await hass.async_block_till_done()
    url = base + urlsplit(added["webhook_url"]).path
    sid = added["source_id"]
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, sid + ":/details")
    for i in [True, True, 1]:
        marker = {"note": "REVIEW_ATTRIBUTE_VALUE", "readings": [1, 2, i]}
        async with session.post(
            url, json={"details": marker, "irrelevant": "UNMAPPED_DATA"}
        ) as response:
            assert response.status == 200 and (await response.json())["ok"]
        await hass.async_block_till_done()
        attributes = hass.states.get(entity_id).attributes
        assert attributes["value"] == marker
        assert type(attributes["value"]["readings"][-1]) is type(i)
        assert attributes["value_changed_at"]
        await asyncio.sleep(1.05)
    listing = next(s for s in (await call("sources"))["sources"] if s["source_id"] == sid)
    assert listing["fields"][0]["value"] is None
    assert (await call("attribute_value", source_id=sid, path="/details"))["value"] == marker
    await get_instance(hass).async_block_till_done()

    def read_rows():
        db = sqlite3.connect(f"file:{work}/review.db?mode=ro", uri=True)
        try:
            return db.execute(
                """
                SELECT s.state, a.shared_attrs FROM states s
                JOIN states_meta m ON s.metadata_id=m.metadata_id
                LEFT JOIN state_attributes a ON s.attributes_id=a.attributes_id
                WHERE m.entity_id=? ORDER BY s.state_id""",
                (entity_id,),
            ).fetchall()
        finally:
            db.close()

    rows = await hass.async_add_executor_job(read_rows)
    updated = [row for row in rows if row[0] not in ("unknown", "unavailable", None)]
    attr_recorded = any({"value", "value_changed_at"}.intersection(json.loads(row[1] or "{}")) for row in rows)
    record(
        "Attribute accessed on demand, absent from regular listing. Recorder rows",
        len(rows),
        "timestamp rows",
        len(updated),
        "value recorded",
        attr_recorded,
    )
    assert len(updated) == 2 and not attr_recorded and "REVIEW_ATTRIBUTE_VALUE" not in repr(rows)
    await call("source/delete", source_id=sid, revision=listing["revision"])
    await hass.async_block_till_done()


def main():
    logging.basicConfig(level=logging.WARNING)
    record("Home Assistant", VERSION)
    if OUT:
        OUT.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="http-bridge-core-") as tmp:
        work = Path(tmp)
        os.environ["TMPDIR"] = tmp
        (work / ".storage").mkdir()
        if "--shell" in sys.argv:
            from homeassistant.components.onboarding import STEPS, STORAGE_VERSION

            (work / ".storage" / "onboarding").write_text(
                json.dumps(
                    {
                        "version": STORAGE_VERSION,
                        "minor_version": 1,
                        "key": "onboarding",
                        "data": {"done": STEPS},
                    }
                ),
                encoding="utf-8",
            )
        shutil.copytree(
            ROOT / "custom_components",
            work / "custom_components",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        sys.path.insert(0, tmp)
        asyncio.run(asyncio.wait_for(execute(work), timeout=280))


async def check_browser(hass, session, base, rpc, call):
    """Use the registered HA asset, with HA's sendMessagePromise bridged to the test WebSocket."""
    from playwright.async_api import async_playwright

    listing = (await rpc({"type": "get_panels"}))["result"]["http-data-bridge"]
    assert listing["require_admin"]
    module = listing["config"]["_panel_custom"]["module_url"]
    parent, version, name = module.rsplit("/", 2)
    assert parent == "/http_data_bridge_static" and version and name == "http-data-bridge-panel.js"
    record("Admin panel with versioned asset directory", True)
    fixture = """<!doctype html><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>body{margin:0;--primary-text-color:#202124;--secondary-text-color:#555;--primary-color:#007fab;
      --card-background-color:white;--secondary-background-color:#eff3f6;--divider-color:#d0d5d9;background:#f6f7f9}</style>"""
    async with async_playwright() as pw:
        for engine in ("chromium", "firefox", "webkit"):
            browser = await getattr(pw, engine).launch()
            record("Engine", engine, browser.version)
            try:
                page = await browser.new_page(
                    viewport={
                        "width": 390 if engine == "webkit" else 1150,
                        "height": 842,
                    }
                )
                errors = []
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                page.set_default_timeout(15000)
                await page.route(
                    base + "/audit-fixture",
                    lambda r: r.fulfill(status=200, body=fixture, content_type="text/html"),
                )
                await page.goto(base + "/audit-fixture")
                await page.expose_function("hdbCall", rpc)
                # Simulate the old module still in a tab's module cache after
                # upgrading. A query on the entry script alone won't isolate it.
                legacy = base + "/http_data_bridge_static/mapping-view.js"
                await page.route(legacy, lambda route: route.fulfill(
                    content_type="text/javascript", body="export const legacy = true;",
                ))
                assert await page.evaluate("url => import(url).then(m => m.legacy)", legacy)
                await page.unroute(legacy)
                await page.add_script_tag(url=base + module, type="module")
                await page.wait_for_function("() => !!customElements.get('http-data-bridge-panel')")
                await page.evaluate("""() => {
                    window.panel=document.createElement('http-data-bridge-panel');
                    panel.hass={connection:{sendMessagePromise:async (message)=>{
                        const r=await hdbCall(message); if(!r.success) throw r.error;return r.result;
                    }}};
                    Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{window.copied=text;}}});
                    document.body.appendChild(panel);
                }""")
                await page.locator("section.card").first.wait_for()

                async def click(action, page=page):
                    await page.locator(f'button[data-action="{action}"]').first.click()

                await click("add")
                name = page.locator('input[data-key="name"]')
                await name.fill("Office")
                await page.locator('input[data-key="local"]').check()
                await page.locator('input[value="paste"]').check()
                await click("next")
                await page.locator('[data-key="sample"]').fill(
                    '{"temp":21.4,"online":true,"order_id":9007199254740993,"other":"not-selected"}'
                )
                await click("analyze")
                for path in ("/temp", "/online", "/order_id"):
                    await page.locator(f'[data-field="selected"][data-path="{path}"]').check()
                await page.locator('[data-field="unit"][data-path="/temp"]').fill("°C")
                await page.locator('[data-key="use-sample"]').check()
                await click("review")
                review = await page.locator(".review-list").inner_text()
                await click("save")
                await page.locator("#sender-url").wait_for()
                await hass.async_block_till_done()
                await page.evaluate("() => panel._load(true)")
                await page.wait_for_function(
                    "() => !!panel.shadowRoot.querySelector('#sender-url').value"
                )
                url = await page.locator("#sender-url").input_value()
                await click("builder-copy")
                public = await page.evaluate("window.copied")
                assert (
                    "WEBHOOK_URL" in public
                    and "9007199254740993" not in public
                    and "not-selected" not in public
                )
                await click("builder-copy-url")
                private = await page.evaluate("window.copied")
                assert (
                    url in private
                    and "9007199254740993" in private
                    and "not-selected" not in private
                )
                assert urlsplit(url).path.startswith("/api/webhook/")
                # The waiting card and the sender dialog each have a URL action.
                item = page.locator("section.card").filter(has_text="Office")
                await page.locator('.url [data-action="copy"]').click()
                assert await page.evaluate("window.copied") == url
                await page.keyboard.press("Escape")
                await page.evaluate("window.copied = ''")
                await item.locator('[data-action="copy"]').click()
                assert await page.evaluate("window.copied") == url
                await item.locator('[data-action="sender"]').click()
                async with session.post(
                    base + urlsplit(url).path,
                    data='{"temp":22,"online":true,"order_id":9007199254740993}',
                ) as res:
                    assert res.status == 200 and (await res.json())["ok"]
                await page.evaluate("() => panel._load(true)")
                observation = await page.locator("[data-sender-observation]").inner_text()
                assert "3 of 3" in observation, observation
                await page.keyboard.press("Escape")
                await page.locator('[role="dialog"]').wait_for(state="hidden")
                assert not await item.locator('[data-action="copy"]').count()
                panel_value = (
                    await item.locator("tbody tr")
                    .filter(has_text="Order")
                    .locator("td")
                    .last.inner_text()
                )
                source = next(
                    s for s in (await call("sources"))["sources"] if s["name"] == "Office"
                )
                id_entity = er.async_get(hass).async_get_entity_id(
                    "sensor", DOMAIN, source["source_id"] + ":/order_id"
                )
                await item.locator('[data-action="details"]').click()
                await item.locator('tbody tr').filter(has_text="Order").locator(
                    '[data-action="copy-id"]'
                ).click()
                assert await page.evaluate("window.copied") == id_entity
                await item.locator('[data-action="details"]').click()
                record(
                    "First POST applied 3/3, shareable and private copy checks passed.",
                    "Unit in review",
                    "°C" in review,
                    "HA state",
                    hass.states.get(id_entity).state,
                    "panel text",
                    panel_value,
                )
                await item.locator('[data-action="entities"]').click()
                await click("discover")
                await click("next")
                await page.locator('[data-key="sample"]').fill('{"temp":23,"extra":"unknown"}')
                await click("analyze")
                await page.locator('input[data-field="selected"][data-path="/extra"]').check()
                for _ in range(3):
                    await click("back")
                visible = await page.locator(".entity-heading").all_inner_texts()
                await click("review")
                reviewed = await page.locator(".review-list").inner_text()
                assert "attribute storage" in reviewed
                # Hold the real handover open after the save response. The
                # current revision is valid, but cannot be previewed yet.
                entry = hass.config_entries.async_entries(DOMAIN)[0]
                runtime = entry.runtime_data.sources[source["subentry_id"]]
                flush = runtime.async_fence_and_flush
                started, release = asyncio.Event(), asyncio.Event()

                async def hold_flush(flush=flush, started=started, release=release):
                    started.set()
                    await release.wait()
                    await flush()

                with patch.object(runtime, "async_fence_and_flush", hold_flush):
                    try:
                        await click("save")
                        await asyncio.wait_for(started.wait(), 5)
                        await page.locator('[role="dialog"]').wait_for(state="hidden")
                        await page.wait_for_function("() => !panel._busy")
                        assert await item.locator('[data-action="preview"]').is_disabled()
                        async with session.post(
                            base + urlsplit(url).path, json={"temp": 99}
                        ) as response:
                            assert response.status == 503
                            assert await response.json() == {"ok": False, "error": "source_changed"}
                        record("Pending source edit rejected a POST with retryable 503")
                    finally:
                        release.set()
                await hass.async_block_till_done()
                # Let normal polling enable preview without reopening the panel.
                assert any("Extra" in line for line in visible) and "Extra" in reviewed
                assert panel_value == "9007199254740993" and "°C" in review
                assert await item.get_by_text("Extra", exact=True).count()
                record("Pending addition visible after Back and saved")
                await item.locator('[data-action="preview"]').click()
                await page.locator('[data-key="preview"]').fill('{"temp":23,"online":"no","extra":"unavailable"}')
                await click("preview-run")
                await (
                    page.locator("[data-preview-result]").filter(has_text="Would update").wait_for()
                )
                feedback = await page.locator("[data-preview-result]").inner_text()
                assert "Would become unavailable" in feedback and "missing" in feedback.lower()
                assert "true or false" in feedback
                assert '"unavailable"' in feedback and "attribute storage" in feedback
                assert hass.states.get(id_entity).state == "9007199254740993"
                await click("preview-close")
                await page.locator("dialog [data-confirm]").click()
                from interactions import (
                    check_editor,
                    check_sender,
                    check_settings,
                    check_stale_delete,
                )

                await check_settings(page, item)
                await check_editor(page, item, session, base, call)
                await check_sender(page, item, call)
                await check_stale_delete(page, item, call)
                record("Draft recovery, 4,000-field search and multi-admin checks passed")
                await item.locator('[data-action="delete"]').click()
                await click("delete-go")
                await page.locator('[role="dialog"]').wait_for(state="hidden")
                await hass.async_block_till_done()
                assert len((await call("sources"))["sources"]) == 1
                await page.evaluate("asset=>import(asset)", base + module + "?second=1")
                await page.locator('[data-action="reload-panel"]').wait_for()
                record("Browser JS errors", len(errors))
                assert not errors, errors[:1]
            finally:
                await browser.close()


if __name__ == "__main__":
    main()
