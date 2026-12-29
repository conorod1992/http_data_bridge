"""Use the real Home Assistant web app in a disposable, loopback-only browser context."""

import json
import re
import time
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from homeassistant.helpers import entity_registry as er


async def check_ha_shell(base, token, refresh, session, call, hass, out, record):
    # The disposable local HA server supplies all credentials for this empty browser profile.
    tokens = {
        "hassUrl": base,
        "clientId": base + "/",
        "access_token": token,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": 1800,
        "expires": int(time.time() * 1000) + 1800000,
    }
    state = {
        "cookies": [],
        "origins": [
            {
                "origin": base,
                "localStorage": [
                    {"name": "hassTokens", "value": json.dumps(tokens)},
                    {"name": "selectedLanguage", "value": '"en"'},
                ],
            }
        ],
    }
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            context = await browser.new_context(
                storage_state=state,
                viewport={"width": 1280, "height": 864},
                service_workers="block",
            )

            async def local_only(route):
                if route.request.url.startswith(base + "/"):
                    await route.continue_()
                else:
                    await route.abort()

            await context.route("**/*", local_only)
            page = await context.new_page()
            await page.add_init_script("""
                window.reviewEvents=[];
                addEventListener("unhandledrejection",event=>{
                    const {code,message} = event.reason||{};
                    window.reviewEvents.push([String(code),String(message).slice(0,100)]);
                });
            """)
            commands = {}
            failed = []

            def observe(ws):
                def sent(frame):
                    if not isinstance(frame, str) or not frame.startswith("{"):
                        return
                    payload = json.loads(frame)
                    if payload.get("type") != "auth" and "id" in payload:
                        commands[payload["id"]] = payload["type"]

                def received(frame):
                    if not isinstance(frame, str):
                        return
                    payload = json.loads(frame)
                    for msg in payload if isinstance(payload, list) else [payload]:
                        if isinstance(msg, dict) and msg.get("success") is False:
                            failed.append(
                                (
                                    commands.get(msg.get("id")),
                                    msg.get("error", {}).get("code"),
                                )
                            )

                ws.on("framesent", sent)
                ws.on("framereceived", received)

            page.on("websocket", observe)
            errors = []

            def browser_error(e):
                summary = (str(e) + " " + str(e.stack or ""))[:460]
                summary = re.sub(r"[\w.-]{30,}", "[omitted]", summary.replace(base, "[loopback]"))
                errors.append(summary)

            page.on("pageerror", browser_error)
            page.set_default_timeout(20000)
            response = await page.goto(base + "/http-data-bridge", wait_until="domcontentloaded")
            record("Dashboard", response.status, "Chromium", browser.version)
            panel = page.locator("http-data-bridge-panel")
            card = panel.locator("section.card").filter(has_text="Room A")
            try:
                await card.wait_for()
            except Exception:
                record(
                    "Panel did not render. Page path",
                    urlsplit(page.url).path,
                    "panel count",
                    await panel.count(),
                    "browser errors",
                    errors,
                )
                raise
            record(
                "Panel inside dashboard loaded",
                bool(await card.is_visible()),
                "initial 18.2 shown",
                "18.2" in await card.inner_text(),
            )

            async def rebuild_panel():
                # Exercise the actual HA wrapper's hidden-tab teardown and rebuild.
                wrapper = page.locator("ha-panel-custom").first
                await wrapper.evaluate("""el => {
                    const parent = el.parentNode;
                    Object.defineProperty(document, 'hidden', {value:true, configurable:true});
                    try { el.remove(); } finally { delete document.hidden; }
                    parent.appendChild(el);
                }""")

            async def screenshot(name):
                # Prevent inclusion of any endpoint URL, including a test hook.
                visible = await panel.inner_text()
                assert "/api/webhook/" not in visible
                assert not await panel.locator('[id="sender-url"],[id="capture-url"]').count()
                if out:
                    await page.screenshot(path=str(out / f"shell-{name}.png"))

            assert "18.2" in await card.inner_text()
            await page.evaluate("document.fonts.ready")
            pending = page.locator("dialog-http-pending-config")
            await pending.wait_for(state="attached", timeout=15000)
            confirm = pending.get_by_text("Confirm", exact=True).last
            await confirm.click()
            await confirm.wait_for(state="hidden")
            source = (await call("sources"))["sources"][0]
            res = await session.post(
                base + urlsplit(source["webhook_url"]).path,
                json={"temperature": 18.2, "online": True},
            )
            assert (await res.json())["ok"]
            await card.get_by_text("Both fields matched", exact=False).wait_for()
            await screenshot("desktop")
            before = (await call("sources"))["sources"][0]
            await card.locator('[data-action="preview"]').click()
            await panel.locator('[data-key="preview"]').fill('{"temperature": 20.5}')
            await panel.locator('[data-action="preview-run"]').click()
            feedback = panel.locator("[data-preview-result]")
            await feedback.filter(has_text="Would become unavailable").wait_for()
            assert "Would update" in await feedback.inner_text()
            await screenshot("preview")
            await rebuild_panel()
            proposed = panel.locator('[data-key="preview"]')
            await proposed.wait_for()
            assert await proposed.input_value() == '{"temperature": 20.5}'
            assert not await feedback.inner_text()
            await panel.locator('[data-action="preview-close"]').click()
            await panel.locator("dialog [data-confirm]").click()
            assert "18.2" in await card.inner_text()
            after = (await call("sources"))["sources"][0]
            assert after["last_received"] == before["last_received"]
            assert after["last_request"] == before["last_request"]

            await card.locator('[data-action="sender"]').click()
            await panel.locator("[data-sender-edit] summary").click()
            working = panel.locator("[data-builder-json]")
            await working.fill('{"temperature": 22.7}')
            await rebuild_panel()
            await working.wait_for()
            assert await working.input_value() == '{"temperature": 22.7}'
            assert await panel.locator('[data-action="builder-copy-url"]').is_enabled()
            await panel.locator('[data-action="sender-close"]').click()
            await panel.locator("dialog [data-confirm]").click()
            record("Temporary test and sender JSON survived panel recreation")
            await page.set_viewport_size({"width": 360, "height": 780})
            await page.wait_for_timeout(750)
            record(
                "Mobile 360",
                "visible Home Assistant menu buttons",
                await page.locator("ha-menu-button:visible").count(),
                "viewport overflow",
                await page.evaluate("document.documentElement.scrollWidth-innerWidth"),
            )
            assert await panel.locator("ha-menu-button:visible").count() == 1
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await screenshot("mobile")
            first_reading = await card.locator(".readings tbody td").nth(1).bounding_box()
            record("Mobile first reading row starts at", round(first_reading["y"]))
            assert first_reading["y"] + first_reading["height"] < 390
            assert "°C" in await card.locator(".readings tbody td").nth(1).inner_text()
            await card.locator('[data-action="details"]').click()
            await card.get_by_text("/temperature", exact=True).wait_for()
            await card.locator('[data-action="collapse"]').click()
            assert not await card.locator("table").count()
            await card.locator('[data-action="collapse"]').click()
            await card.get_by_text("/temperature", exact=True).wait_for()
            await card.locator('[data-action="details"]').click()
            assert not await card.get_by_text("/temperature", exact=True).count()
            await card.locator('[data-action="edit"]').click()
            await screenshot("settings")
            await page.keyboard.press("Escape")

            async def click(action):
                await panel.locator(f'button[data-action="{action}"]').first.click()

            await card.locator('[data-action="entities"]').click()
            await panel.locator('[data-action="toggle-entity"][data-path="/temperature"]').click()
            await panel.locator('[data-field="name"][data-path="/temperature"]').fill(
                "Outdoor temperature"
            )
            await click("review")
            assert await panel.locator(".review-list li > b").evaluate_all(
                """labels => labels.every(el => {
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    return range.getClientRects().length === 1;
                })"""
            )
            await screenshot("mapping-review")
            await page.keyboard.press("Escape")
            await panel.locator("dialog [data-confirm]").click()
            assert not await card.get_by_text("Outdoor temperature").count()

            await click("add")
            await screenshot("setup")
            assert await panel.locator('input[value="paste"]').is_checked()
            footer = await panel.locator(".modal-footer").bounding_box()
            last = await panel.locator('input[value="build"]').bounding_box()
            assert last["y"] + last["height"] < footer["y"]
            await panel.locator('input[data-key="name"]').fill("Weather station")
            await panel.locator('input[data-key="local"]').check()
            await panel.locator('input[value="live"]').check()
            await click("next")
            capture = await panel.locator("#capture-url").input_value()
            assert capture.startswith(base + "/api/webhook/")
            await rebuild_panel()
            await panel.locator("#capture-url").wait_for()
            assert await panel.locator("#capture-url").input_value() == capture
            record("Temporary URL survived panel recreation")
            res = await session.post(capture, data=b"bad")
            assert res.status == 400
            await click("capture-check")
            await panel.get_by_text("Request received but rejected", exact=True).wait_for()
            record("Live sample invalid JSON", res.status, "rejection visible")
            res = await session.post(capture, json={"temperature": 17, "online": True})
            assert (await res.json())["captured"]
            await panel.locator('input[data-field="selected"][data-path="/temperature"]').check()
            await panel.locator('input[data-field="selected"][data-path="/online"]').check()
            await panel.locator('input[data-field="unit"][data-path="/temperature"]').fill("°C")
            await click("review")
            assert "°C" in await panel.locator(".review-list").inner_text()
            await screenshot("review")
            await click("save")
            url = panel.locator("#sender-url")
            await url.wait_for()
            await panel.locator('[data-action="builder-copy-url"]:enabled').wait_for()
            async def sender_screenshot(name):
                if out:
                    await page.screenshot(
                        path=str(out / f"shell-{name}.png"), mask=[url], mask_color="#31465f",
                    )

            if out:
                await page.set_viewport_size({"width": 1280, "height": 864})
                await sender_screenshot("connection")
                await page.set_viewport_size({"width": 360, "height": 780})
                await page.emulate_media(color_scheme="dark")
                await page.wait_for_timeout(500)
                await sender_screenshot("connection-mobile")
                await page.emulate_media(color_scheme="light")
                await page.wait_for_timeout(500)
            destination = await url.input_value()
            assert destination != capture and destination.startswith(base + "/api/webhook/")
            res = await session.post(destination, json={"temperature": 17})
            assert (await res.json())["ok"]
            feedback = panel.locator("[data-sender-observation]")
            await feedback.filter(has_text="1 of 2").wait_for()
            record("Sent partial snapshot", "1 of 2" in await feedback.inner_text())
            await sender_screenshot("feedback")
            res = await session.post(destination, json={"temperature": 18, "online": True})
            assert (await res.json())["ok"]
            await feedback.filter(has_text="2 of 2").wait_for()
            record("Sent complete snapshot", "2 of 2" in await feedback.inner_text())
            await page.keyboard.press("Escape")
            await panel.locator('[role="dialog"]').wait_for(state="hidden")
            record(
                "Focus after Escape",
                await panel.evaluate("el=>el.shadowRoot.activeElement?.dataset.action"),
            )
            new_card = panel.locator("section.card").filter(has_text="Weather station")
            await new_card.scroll_into_view_if_needed()
            await screenshot("cards")
            await new_card.locator('[data-action="more"]').click()
            await new_card.locator('[data-action="delete"]').click()
            await click("delete-go")
            await new_card.wait_for(state="hidden")
            await hass.async_block_till_done()
            record(
                "Removed added source, count",
                len((await call("sources"))["sources"]),
                "JS errors",
                len(errors),
            )
            await panel.locator('.panel-footer [data-action="settings"]').click()
            await page.wait_for_url(base + "/config/integrations/integration/http_data_bridge")
            await panel.wait_for(state="hidden")
            await page.get_by_text("Room A", exact=True).first.wait_for()
            record(
                "Settings linked away",
                not await panel.is_visible(),
                "Room A found on the integration screen",
            )
            await page.go_back()
            await card.wait_for()
            record("Back to panel", await card.is_visible())
            sidebar = page.locator("ha-sidebar")
            await sidebar.wait_for(state="hidden")
            await panel.locator("ha-menu-button:visible").click()
            await sidebar.wait_for()
            await page.keyboard.press("Escape")
            await sidebar.wait_for(state="hidden")
            await card.locator('[data-action="entity-info"]').first.click()
            info = page.locator("ha-more-info-info")
            await info.wait_for()
            await page.keyboard.press("Escape")
            await info.wait_for(state="hidden")
            record("Mobile sidebar and entity details opened and closed")

            registry = er.async_get(hass)
            sensor = source["fields"][0]["entity_id"]
            registry.async_update_entity(sensor, disabled_by=er.RegistryEntryDisabler.USER)
            enable = card.locator('[data-action="enable-entity"]')
            await enable.click()
            await page.keyboard.press("Escape")
            assert registry.async_get(sensor).disabled
            await enable.click()
            await panel.locator("dialog [data-confirm]").click()
            await panel.locator("[data-notice]").filter(has_text="Temperature enabled").wait_for()
            assert not registry.async_get(sensor).disabled
            await card.get_by_text("Temperature", exact=True).wait_for()
            await card.locator("tbody").filter(has_text="18.2").wait_for(timeout=60000)
            record("Re-enabled the disabled sensor from the panel and restored its reading")
            for error in errors[:3]:
                record("Browser message", error)
            record("Failed WS commands", failed[:12])
            record(
                "Unhandled promise errors",
                re.sub(
                    r"[\w.-]{30,}",
                    "[omitted]",
                    str(await page.evaluate("window.reviewEvents")),
                ),
            )
            assert not errors, errors[:2]
            assert not failed, failed[:12]
            assert await page.evaluate("window.reviewEvents") == []
            await context.close()
        finally:
            await browser.close()
