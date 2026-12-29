"""Exercise multi-admin changes, capture recovery and large mapping trees."""

from __future__ import annotations

import json
from urllib.parse import urlsplit


async def check_action_contrast(page):
    """Measure the rendered theme colours, including CSS color-mix(), in each engine."""
    ratios = await page.evaluate("""() => {
        const previous = panel.style.cssText;
        const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
        function luminance(css) {
            ctx.fillStyle = css;
            ctx.fillRect(0, 0, 1, 1);
            const [r, g, b] = Array.from(ctx.getImageData(0, 0, 1, 1).data, n => n / 255)
                .map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
            return .2126 * r + .7152 * g + .0722 * b + .05;
        }
        const ratios = {};
        try {
            for (const [surface, text] of [['#fff','#212121'], ['#1c1c1c','#eee']]) {
                panel.style.setProperty('--card-background-color', surface);
                panel.style.setProperty('--primary-text-color', text);
                for (const accent of ['#03a9f4', '#ffee00', '#fff', '#111']) {
                    panel.style.setProperty('--primary-color', accent);
                    for (const action of ['add', 'edit']) {
                        const el = panel.shadowRoot.querySelector('[data-action="' + action + '"]');
                        const style = getComputedStyle(el);
                        const ratio = luminance(style.color) / luminance(style.backgroundColor);
                        ratios[[surface, accent, action].join('/')] = Math.max(ratio, 1 / ratio);
                    }
                }
            }
        } finally {
            panel.style.cssText = previous;
        }
        return ratios;
    }""")
    assert min(ratios.values()) >= 4.5, ratios


async def check_settings(page, item):
    """Cover guided setup, expiry, keyboard exits and edits without changing a source."""
    await check_action_contrast(page)
    await page.set_viewport_size({"width": 360, "height": 780})
    await page.locator('[data-action="add"]').first.click()
    methods = page.locator('input[data-key="method"]')
    assert await methods.count() == 3
    assert await methods.first.is_checked()
    assert await methods.first.input_value() == "paste"
    footer = await page.locator(".modal-footer").bounding_box()
    last = await methods.last.bounding_box()
    assert last["y"] + last["height"] < footer["y"]
    assert not await page.locator('[data-key="changesOnly"]').count()
    await page.keyboard.press("Escape")
    await page.locator('[role="dialog"]').wait_for(state="hidden")

    # A reading change can arrive between pointerdown and click. Invalidate
    # the card HTML to force the same replacement as a changed reading.
    settings = item.locator('[data-action="edit"]')
    await settings.evaluate("""button => {
        button.addEventListener("pointerdown", () => {
            button.closest("[data-page]").renderedHtml = null;
            panel._render({background:true});
        }, {once: true});
    }""")
    await settings.click()
    name = page.locator('[data-key="name"]')
    original = await name.input_value()
    access = page.locator('[data-key="local"]')
    await access.click()
    assert "URL may change" in await page.locator("#access-hint").inner_text()
    await access.click()
    assert "URL may change" not in await page.locator("#access-hint").inner_text()
    await name.fill("Unfinished name")
    await page.keyboard.press("Escape")
    await page.locator("dialog [data-confirm]").wait_for()
    await page.keyboard.press("Escape")
    await page.locator("dialog").wait_for(state="detached")
    assert await name.input_value() == "Unfinished name"

    # A slow save must not accept further edits and silently drop them. On
    # failure the draft should be intact and ready for another attempt.
    await page.evaluate("""() => {
        const original = panel._ws;
        panel._ws = (type, data) => {
            if (type !== "source/save") return original.call(panel, type, data);
            panel._ws = original;
            return new Promise((_, reject) => {
                window.failSave = () => reject(new Error("Retry this save"));
            });
        };
    }""")
    await page.locator('[data-action="next"]').click()
    await page.locator('[data-key="name"]:disabled').wait_for()
    assert await page.locator('[data-key="enabled"]').is_disabled()
    await page.evaluate("() => { window.failSave(); delete window.failSave; }")
    await page.locator("#editor-error").filter(has_text="Retry this save").wait_for()
    assert await name.is_editable() and await name.input_value() == "Unfinished name"
    await name.fill(original)
    await page.keyboard.press("Escape")
    await page.locator('[role="dialog"]').wait_for(state="hidden")

    await page.locator('[data-action="add"]').first.click()
    await page.locator('[data-action="next"]').click()
    assert await name.get_attribute("aria-invalid") == "true"
    # Network settings replace the name input while the error is visible.
    await access.click()
    assert await name.get_attribute("aria-invalid") == "true"
    assert await name.get_attribute("aria-describedby") == "editor-error"
    await name.fill("Long name " * 30)
    assert not await page.locator("#editor-error").count()
    await page.locator('details[data-section="updates"] summary').click()
    mode = page.locator('[data-key="stale-mode"]')
    await mode.select_option("3600")
    await page.locator('[data-key="partial"][value="keep"]').check()
    assert "1 hour after its own last update" in await page.locator("#update-hint").inner_text()
    await mode.select_option("duration")
    seconds = page.locator('[data-key="stale"]')
    await seconds.fill("0")
    await page.locator('[data-action="next"]').click()
    assert await seconds.get_attribute("aria-invalid") == "true"
    await seconds.fill("75")
    assert "75 seconds" in await page.locator("#update-hint").inner_text()
    await page.locator('[data-action="next"]').click()
    sample = page.locator('[data-key="sample"]')
    # A verbose source title must leave the JSON editor and footer reachable.
    await page.set_viewport_size({"width": 360, "height": 360})
    body = await page.locator(".modal-body").bounding_box()
    footer = await page.locator(".modal-footer").bounding_box()
    assert body["height"] >= 120 and footer["y"] + footer["height"] <= 360
    await page.set_viewport_size({"width": 360, "height": 780})
    raw = '\n{"id":"00001","energy":23}'
    await sample.fill(raw)
    await page.locator('[data-action="editor-cancel"]').click()
    await page.locator('dialog [value="cancel"]').click()
    assert await sample.input_value() == raw
    await page.locator('[data-action="back"]').click()
    await page.locator('details[data-section="updates"] summary').click()
    assert await seconds.input_value() == "75"
    await page.locator('[data-action="next"]').click()
    assert await sample.input_value() == raw
    await page.keyboard.press("Escape")
    await page.locator("dialog [data-confirm]").click()
    await page.locator('[role="dialog"]').wait_for(state="hidden")
    await page.set_viewport_size({"width": 1150, "height": 842})


async def check_editor(page, item, session, base, call):
    """Use the registered panel, an admin socket and actual temporary webhooks."""

    async def click(action):
        await page.locator(f'button[data-action="{action}"]').first.click()

    async def discover(method):
        await item.locator('[data-action="entities"]').click()
        await click("discover")
        await page.locator(f'input[value="{method}"]').check()
        await click("next")

    before = next(s for s in (await call("sources"))["sources"] if s["name"] == "Office")
    await item.locator('[data-action="edit"]').click()
    assert not await page.locator('[data-key="changesOnly"]').count()
    await page.locator('input[data-key="partial"][value="keep"]').check()
    await page.locator('details[data-section="rotation"] summary').click()
    await page.locator('input[data-key="rotate"]').check()
    await click("next")
    await page.locator("dialog [data-confirm]").wait_for()
    await page.keyboard.press("Escape")
    assert await page.locator('input[data-key="rotate"]').is_checked()
    assert before["webhook_url"] == next(
        s["webhook_url"] for s in (await call("sources"))["sources"] if s["name"] == "Office"
    )
    await click("next")
    await page.locator("dialog [data-confirm]").click()
    await page.locator('[data-action="sender-close"]').click()
    current = next(s for s in (await call("sources"))["sources"] if s["name"] == "Office")
    assert current["partial"] and not current["changes_only"]
    assert current["webhook_url"] != before["webhook_url"]
    assert current["source_id"] == before["source_id"]
    await item.locator('[data-action="preview"]').click()
    proposal = '\n{"order_id":9007199254740993}'
    await page.locator('[data-key="preview"]').fill(proposal)
    await click("preview-run")
    await page.locator("[data-preview-result]").filter(has_text="Value unchanged").wait_for()
    # Another administrator switches from partial updates to full snapshots.
    await call(
        "source/save", source_id=current["source_id"], revision=current["revision"],
        name="Office", enabled=True, local_only=True, stale_after=0,
        replace_mappings=False, partial=False,
    )
    await page.evaluate("() => panel._load(true)")
    await page.locator(".modal").filter(has_text="Missing fields would become unavailable").wait_for()
    assert await page.locator('[data-key="preview"]').input_value() == proposal
    assert not await page.locator("[data-preview-result]").inner_text()
    await click("preview-run")
    await page.locator("[data-preview-result]").filter(has_text="Would become unavailable").wait_for()
    await click("preview-close")
    await page.locator("dialog [data-confirm]").click()
    url = base + urlsplit(current["webhook_url"]).path
    async with session.post(url, json={"typo": 1}) as reply:
        assert (await reply.json())["result"] == "no_matches"
    await item.get_by_text("No configured fields matched this request").wait_for()
    await discover("paste")
    await page.locator('[data-key="sample"]').fill('{"humid":"48","door":"ON"}')
    await click("analyze")
    for path in ("/humid", "/door"):
        await page.locator(f'input[data-field="selected"][data-path="{path}"]').check()
    await page.locator('[data-field="conversion"][data-path="/humid"]').select_option("number")
    await page.locator('[data-field="preset"][data-path="/humid"]').select_option("humidity")
    await page.locator('[data-field="platform"][data-path="/door"]').select_option("binary_sensor")
    await page.locator('[data-field="conversion"][data-path="/door"]').select_option("on_off")
    await page.locator('[data-field="preset"][data-path="/door"]').select_option("door")
    await click("review")
    # Keep the second round trip open after HA has acknowledged the save.
    # The source list should never invite clicks that the panel will ignore.
    await page.evaluate("""() => {
        const refresh = panel._refreshAfterWrite;
        panel._refreshAfterWrite = async () => {
            panel._refreshAfterWrite = refresh;
            await new Promise(resolve => { window.finishRefresh = resolve; });
            await refresh.call(panel);
        };
    }""")
    await click("save")
    await page.wait_for_function("() => !!window.finishRefresh")
    assert await page.locator('[data-action="save"]').is_disabled()
    assert await page.locator('[data-action="back"]').is_disabled()
    assert await item.evaluate("el => el.closest('[data-page]').inert")
    await page.evaluate("() => { window.finishRefresh(); delete window.finishRefresh; }")
    await item.get_by_text("Humid", exact=True).wait_for()
    await discover("build")
    await page.locator('[data-builder-field="name"]').fill("speed")
    await page.locator('[data-builder-field="value"]').fill("fast")
    await page.locator('[data-builder-field="type"]').select_option("number")
    assert await page.locator('[data-builder-field="value"]').input_value() == "fast"
    await click("builder-use")
    assert "valid JSON number" in await page.locator("[data-builder-error]").inner_text()
    await page.locator('[data-builder-field="value"]').fill("17")
    await page.locator('[data-mode="json"]').click()
    await page.locator('[data-mode="fields"]').click()
    await page.locator('[data-builder-field="value"]').fill("")
    await page.locator('[data-mode="json"]').click()
    assert await page.locator("[data-builder-json]").input_value() == ""
    assert "valid JSON number" in await page.locator("[data-builder-error]").inner_text()
    raw = '{"speed":22,"unit":"C","nested":[9007199254740993]}'
    await page.locator("[data-builder-json]").fill(raw)
    await page.locator('[data-mode="fields"]').click()
    await page.locator('[data-mode="json"]').click()
    assert await page.locator("[data-builder-json]").input_value() == raw
    await click("builder-use")
    await page.locator('input[data-field="selected"][data-path="/speed"]').check()
    # Changing the browser wall clock cannot expire a fresh server draft.
    assert await page.evaluate("""() => {
        const original = Date.now;
        try {
            Date.now = () => original() + 20 * 60 * 1000;
            panel._updateDraftTime();
            return !panel._editor.expired;
        } finally {
            Date.now = original;
        }
    }""")
    await page.locator('[data-field="preset"][data-path="/speed"]').select_option("power")
    await page.locator('[data-field="unit"][data-path="/speed"]').select_option("kW")
    for _ in range(3):
        await click("back")
    await page.locator(".entity-heading").filter(has_text="Pending addition").wait_for()
    await click("review")
    review = await page.locator(".review-list").inner_text()
    assert "kW" in review and "Power" in review
    # A timer tick must preserve focus and any click still in progress.
    renew = page.locator('[data-action="renew-draft"]')
    await renew.focus()
    assert await renew.evaluate("""button => {
        panel._updateDraftTime();
        return button.isConnected && button.matches(":focus");
    }""")
    # Invalidate the sample server-side while the user is still editing.
    await call("source/draft/cancel", draft_id=await page.evaluate("panel._editor.draftId"))
    await click("renew-draft")
    await page.locator("[data-draft-status]").filter(has_text="expired").wait_for()
    await page.locator('[data-action="replace-sample"]').evaluate("""button => {
        button.addEventListener("pointerdown", () => panel._updateDraftTime(), {once: true});
    }""")
    await click("replace-sample")
    assert await page.locator("[data-builder-json]").input_value() == raw
    await click("builder-use")
    await page.locator('input[data-path="/speed"][data-field="selected"]:checked').wait_for()
    assert await page.locator('[data-field="unit"][data-path="/speed"]').input_value() == "kW"
    assert "Could not extend" not in await page.locator("[data-draft-status]").inner_text()
    await click("review")
    await click("save")
    expand = item.locator('[data-action="all-readings"]')
    await expand.wait_for()
    assert await item.locator("tbody tr").count() == 6
    await expand.click()
    await item.get_by_text("Speed", exact=True).wait_for()
    revealed = item.locator("tr[data-reveal]")
    assert await revealed.evaluate("el => el.matches(':focus')")
    bounds = await revealed.bounding_box()
    assert bounds["y"] >= 0 and bounds["y"] + bounds["height"] <= page.viewport_size["height"]
    await expand.click()
    assert await expand.evaluate("el => el.matches(':focus')")
    await expand.click()
    await page.evaluate("() => panel._load(true)")
    assert await expand.get_attribute("aria-expanded") == "true"

    # Editing one field shouldn't require scanning every open form.
    await item.locator('[data-action="entities"]').click()
    assert not await page.locator(".mapping-editor").count()
    search = page.locator('[data-key="entity-search"]')
    original = await search.element_handle()
    await search.fill("speed")
    assert await original.evaluate("el => el.isConnected")
    assert await page.locator(".entity-heading").count() == 1
    await search.press("Escape")
    assert await search.input_value() == ""
    assert await page.locator(".entity-heading").count() > 6
    await search.fill("speed")
    await page.locator(".entity-heading").click()
    entity_name = page.locator('[data-path="/speed"][data-field="name"]')
    await entity_name.fill("")
    await page.locator(".entity-heading").click()
    await page.locator('[data-key="entity-search"]').fill("online")
    await click("review")
    assert await entity_name.evaluate("el => el.matches(':focus')")
    assert await entity_name.get_attribute("aria-invalid") == "true"
    assert "/speed" in await page.locator("#editor-error").inner_text()
    heading = page.locator('[data-action="toggle-entity"][data-path="/speed"]')
    await heading.click()
    await heading.click()
    assert await entity_name.get_attribute("aria-describedby") == "editor-error"
    await entity_name.fill("Speed")
    assert not await page.locator("#editor-error").count()
    await page.locator('[data-path="/speed"][data-field="unit"]').select_option("W")
    await click("review")
    await page.locator(".review-list").filter(has_text="next compatible update").wait_for()
    await click("back")
    assert await page.locator('[data-field="unit"][data-path="/speed"]').input_value() == "W"
    await click("editor-cancel")
    await page.locator("dialog [data-confirm]").click()

    # Using the builder during live setup should discard the unused webhook.
    await discover("live")
    await page.locator("#capture-url").wait_for()
    temporary = await page.evaluate("panel._editor.captureId")
    assert temporary
    await click("builder-toggle")
    await page.locator('[data-mode="json"]').click()
    nested = '{"door":{"open":true}}'
    draft = page.locator("[data-builder-json]")
    # Editing and then undoing the edit must not leave the newly generated
    # code (or the same validation error) hidden by an earlier render.
    for raw, output in [("{", "[data-builder-error]"), (nested, "[data-builder-output] pre")]:
        await draft.fill(raw)
        await click("builder-generate")
        await page.locator(output).first.wait_for()
        await draft.fill("{}")
        assert not await page.locator(output).first.is_visible()
        await draft.fill(raw)
        await click("builder-generate")
        await page.locator(output).first.wait_for()
    await click("builder-use")
    await page.locator('[data-key="search"]').wait_for()
    status = await page.evaluate(
        """draft_id => hdbCall({type:"http_data_bridge/source/capture/status", draft_id})""",
        temporary,
    )
    assert not status["success"] and status["error"]["code"] == "not_found"
    await click("back")
    assert await page.locator("[data-builder-json]").input_value() == nested
    await click("builder-use")
    # Replace the converted ON/OFF mapping with an attribute-backed object.
    whole = page.locator('[data-action="select-whole"][data-path="/door"]')
    assert "Use entire group" in await whole.inner_text()
    await whole.click()
    assert "Remove whole group" in await whole.inner_text()
    await click("review")
    await page.locator('[data-key="changesOnly"]').select_option("changed")
    await click("save")
    await page.locator('[role="dialog"]').wait_for(state="hidden")
    # Save closes the dialog before Home Assistant finishes replacing the
    # binary sensor. During that handover the webhook returns source_changed.
    await item.locator('[data-action="preview"]:enabled').wait_for()
    updated = next(s for s in (await call("sources"))["sources"] if s["name"] == "Office")
    assert updated["changes_only"] and updated["preview_ready"] and updated["endpoint_ready"]
    await item.locator('[data-action="edit"]').click()
    assert await page.locator('[data-key="changesOnly"]').input_value() == "changed"
    await click("editor-cancel")
    door = next(field for field in updated["fields"] if field["path"] == "/door")
    assert door["attribute_backed"] and not door["conversion"] and not door["preset"]

    async with session.post(url, json={"door": {"state": "first"}}) as reply:
        result = await reply.json()
        assert reply.status == 200 and result.get("matched") == 1, (reply.status, result)
    await page.evaluate("() => panel._load(true)")
    await item.locator('[data-action="view"][data-path="/door"]').click()
    await page.locator(".value-view").filter(has_text="first").wait_for()
    async with session.post(url, json={"door": {"state": "second"}}) as reply:
        result = await reply.json()
        assert reply.status == 200 and result.get("matched") == 1, (reply.status, result)
    await page.evaluate("() => panel._load(true)")
    await page.locator(".modal").filter(has_text="A newer value").wait_for()
    assert not await page.locator(".value-view").count()
    await click("view-refresh")
    await page.locator(".value-view").filter(has_text="second").wait_for()
    await click("view-close")

    await discover("live")
    capture = await page.locator("#capture-url").input_value()
    assert capture.startswith(base + "/api/webhook/")
    # Simulate one disconnected status check. The next one uses the live API.
    await page.evaluate("""async () => {
      const ws = panel._ws.bind(panel);
      panel._ws = async (type, data) => {
        if (type !== "source/capture/status") return ws(type, data);
        panel._ws = ws;
        throw new Error("Temporary disconnect");
      };
      await panel._pollCapture();
    }""")
    await page.locator(".modal .error").filter(has_text="Retrying").wait_for()
    assert (await session.post(capture, json={"live": True, "online": True})).status == 200
    assert (await session.post(capture, json={"other": 1})).status == 409
    await page.locator('input[data-field="selected"][data-path="/live"]').check(timeout=12000)
    await page.locator('[data-field="platform"][data-path="/online"]').select_option("sensor")
    await click("back")
    await click("back")
    await page.locator(".entity-heading").filter(has_text="Pending addition").wait_for()
    await click("review")
    assert (
        "A different entity ID will be created" in await page.locator(".review-list").inner_text()
    )
    await click("save")
    await item.get_by_text("Live", exact=True).wait_for()
    await item.locator('[data-action="details"]').click()
    await item.get_by_text("sensor.office_online", exact=True).wait_for()
    assert not await item.get_by_text("binary_sensor.office_online", exact=True).count()

    # A problem beyond the initial six rows must be reachable on a phone.
    # Correcting it moves the reveal marker but not the user's keyboard focus.
    await page.set_viewport_size({"width": 360, "height": 780})
    await expand.click()
    readings = {
        "temp": 21, "online": True, "order_id": 45, "extra": "ok",
        "humid": "40", "door": {"state": "open"}, "speed": 3,
    }
    async with session.post(url, json={**readings, "live": "oops"}) as reply:
        assert (await reply.json())["result"] == "partial"
    await page.evaluate("() => panel._load(true)")
    await expand.filter(has_text="Check Live").wait_for()
    await expand.click()
    problem = item.locator('tr[data-path="/live"]')
    assert await problem.evaluate("el => el.matches(':focus')")
    assert "true or false" in await problem.inner_text()
    async with session.post(url, json={**readings, "live": True}) as reply:
        assert (await reply.json())["result"] == "applied"
    await page.evaluate("() => panel._load(true)")
    # Details are expanded, so the value cell also includes the raw boolean.
    value = problem.locator("td").last
    await value.get_by_text("true", exact=True).wait_for()
    assert (await value.inner_text()).startswith("On")
    assert await problem.evaluate("el => el.matches(':focus')")

    async def analyze_large(name, sample):
        raw = json.dumps(sample, separators=(",", ":"))
        await page.locator('[data-key="sample"]').fill(raw)
        start = await page.evaluate("performance.now()")
        await click("analyze")
        await page.locator('[data-key="search"]').wait_for()
        elapsed, size = await page.evaluate(
            """start => [
            Math.round(performance.now()-start),
            new TextEncoder().encode(JSON.stringify(panel._editor.nodes)).length
        ]""",
            start,
        )
        print(
            name,
            "input bytes",
            len(raw.encode()),
            "node bytes",
            size,
            "click to selection including WebSocket (ms)",
            elapsed,
            flush=True,
        )

    # Search to the last of 4,000 flat fields, expand a long token and verify
    # that the text fits the selection column.
    await discover("paste")
    payload = {f"x3999_{i}" if i < 100 else f"x{i}": i for i in range(4000)}
    payload["x3999"] = "LongToken" * 24
    await analyze_large("Flat", payload)
    await page.locator('[data-action="show-more"]').first.wait_for()
    assert await page.locator(".leaf-node").count() <= 100
    timing = await page.evaluate("""() => {
      const measurements = [];
      for (let i=0; i<7; i++) {
        const start = performance.now();
        panel._mappingsStep();
        measurements.push(performance.now()-start);
      }
      return measurements.sort((a,b)=>a-b)[3];
    }""")
    print("4,000 fields, median visible HTML render (ms)", timing, flush=True)
    search = page.locator('[data-key="search"]')
    original = await search.element_handle()
    await search.fill("/x3999")
    assert await original.evaluate("el => el.isConnected")
    await search.press("Escape")
    assert await search.input_value() == ""
    await search.fill("/x3999")
    await click("expand-value")
    preview = page.locator(".leaf-select span").first
    await preview.filter(has_text=payload["x3999"]).wait_for()
    assert await preview.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    assert await page.locator(".modal-body").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    await click("technical")
    assert await page.locator(".technical code").first.inner_text() == "/x3999"
    await page.locator('[data-field="selected"][data-path="/x3999"]').check()
    end_name = page.locator('[data-field="name"][data-path="/x3999"]')
    await end_name.fill(" ")
    await page.locator('[data-key="search"]').fill("")
    assert not await end_name.count()
    await click("review")
    assert await end_name.evaluate("el => el.matches(':focus')")
    await click("editor-cancel")
    await page.locator("dialog [data-confirm]").click()

    # The sign of a long numeric string comes from the full sample, not the
    # shortened preview. Correcting the preset should clear the review error.
    await discover("paste")
    await analyze_large("Long number", {"energy": "-0." + "0" * 270 + "1"})
    await page.locator('[data-field="selected"][data-path="/energy"]').check()
    await page.locator('[data-field="store"][data-path="/energy"]').uncheck()
    await page.locator('[data-field="conversion"][data-path="/energy"]').select_option("number")
    preset = page.locator('[data-field="preset"][data-path="/energy"]')
    await preset.select_option("energy_increasing")
    await click("review")
    await page.locator("#editor-error").filter(has_text="non-negative").wait_for()
    assert await preset.evaluate("el => el.matches(':focus')")
    await preset.select_option("power")
    assert not await page.locator("#editor-error").count()
    await click("review")
    await page.locator(".review-list").filter(has_text="Power").wait_for()
    await click("editor-cancel")
    await page.locator("dialog [data-confirm]").click()

    # CR/LF and NUL/replacement-character keys must stay distinct across
    # HTML parsing, selection and editing. Use a real server-produced tree.
    await discover("paste")
    unusual = {"a\rb": 1, "a\nb": 2, "c\0d": 3, "c\ufffdd": 4}
    await analyze_large("Special keys", unusual)
    for i in range(len(unusual)):
        await page.locator('[data-field="selected"]').nth(i).check()
        await page.locator('[data-field="name"]').nth(i).fill(f"Field {i}")
    selected = await page.evaluate("""() => panel._editor.nodes
        .filter(node => node.path)
        .map(({path}) => [path, panel._editor.mappings.get(path)?.name])""")
    assert selected == [[f"/{key}", f"Field {i}"] for i, key in enumerate(unusual)], selected
    await click("review")
    await page.locator(".review-list").filter(has_text="Field 3").wait_for()
    await click("editor-cancel")
    await page.locator("dialog [data-confirm]").click()

    # Expanding a deep tree should not consume the entire input width.
    await discover("paste")
    deep = {"reading": 42}
    for _ in range(120):
        deep = {"g": deep}
    await analyze_large("Deep", deep)
    await page.locator('[data-key="search"]').fill("reading")
    await page.locator('[data-field="selected"]').check()
    await page.locator('[data-key="search"]').fill("")
    leaf = page.locator('.depth-5 [data-field="name"]')
    assert (await leaf.bounding_box())["width"] >= 160
    assert await page.locator(".modal-body").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    await click("editor-cancel")
    await page.locator("dialog [data-confirm]").click()

    await discover("paste")
    rooms = [{"temp": 21, "online": True, "id": i} for i in range(1000)]
    await analyze_large("Nested", {"rooms": rooms})
    await page.locator('[data-key="search"]').fill("/rooms/999/temp")
    await page.locator('[data-field="selected"][data-path="/rooms/999/temp"]').check()
    field = page.locator('[data-field="name"][data-path="/rooms/999/temp"]')
    assert await field.input_value() == "Item 1000 Temp"
    await page.locator('[data-key="search"]').fill("/rooms/999")
    assert await field.count() == 1
    await click("review")
    await page.locator(".review-list").filter(has_text="/rooms/999/temp").wait_for()
    await click("editor-cancel")
    await page.locator("dialog [data-confirm]").click()


async def check_sender(page, item, call):
    """A working draft must survive failures and updates from another admin."""
    await item.locator('[data-action="sender"]').click()
    assert not await page.locator("[data-sender-code]").is_visible()
    await page.locator('[data-section="code"] summary').focus()
    await page.keyboard.press("Enter")
    await page.keyboard.press("Tab")
    assert await page.locator("[data-sender-code]").evaluate("el => el.matches(':focus')")
    await page.locator("[data-sender-edit] summary").click()
    # A copy confirmation must refer to the current content, even after a
    # language switch, a JSON edit, or a second copy.
    code = page.locator('[data-action="builder-copy-url"]')
    await code.click()
    assert await code.inner_text() == "Copied"
    await page.locator('[data-tab="php"]').click()
    assert await code.inner_text() == "Copy with URL"
    await code.click()
    assert await code.inner_text() == "Copied"
    raw = '\n{"working_copy":9007199254740993}'
    await page.locator("[data-builder-json]").fill(raw)
    assert await code.inner_text() == "Copy with URL"
    await code.click()
    await page.locator('[data-action="sender-copy-draft"]').click()
    assert await page.evaluate("window.copied") == raw
    assert await code.inner_text() == "Copy with URL"
    description = page.locator("[data-sender-description]")
    assert "private values" in await description.inner_text()
    await page.locator('[data-tab="curl"]').click()
    assert await page.locator("[data-sender-code]").is_visible()
    assert await page.locator("[data-builder-json]").input_value() == raw
    # Keep the simulated outage active through the assertions. If a scheduled
    # refresh is in flight, let it finish before requesting a failed refresh.
    transport = await page.evaluate_handle("""() => {
        const original = panel._ws;
        panel._ws = async () => { throw new Error("Offline"); };
        return original;
    }""")
    try:
        await page.wait_for_function("() => !panel._loading && !panel._busy")
        await page.evaluate("() => panel._load(true)")
        await page.locator("[data-sender-notice]").filter(has_text="Offline").wait_for()
        for action in ("copy", "builder-copy", "builder-copy-url"):
            assert await page.locator(f'[role="dialog"] [data-action="{action}"]').is_disabled()
    finally:
        await page.evaluate("original => { panel._ws = original; }", transport)
        await transport.dispose()
    source = next(s for s in (await call("sources"))["sources"] if s["name"] == "Office")
    await call(
        "source/save",
        name="Office renamed",
        source_id=source["source_id"],
        enabled=True,
        local_only=True,
        stale_after=0,
        replace_mappings=False,
        revision=source["revision"],
        remove_paths=["/live"],
    )
    await page.evaluate("() => panel._load(true)")
    await page.locator("[data-sender-notice]").filter(has_text="Office renamed").wait_for()
    assert await page.locator("[data-builder-json]").input_value() == raw
    assert await page.locator('[data-action="builder-copy-url"]').is_disabled()
    await page.locator('[data-action="sender-review"]').click()
    await page.locator(".modal-head").filter(has_text="Office renamed").wait_for()
    assert "live" not in await page.locator("[data-builder-json]").input_value()
    assert "sample values" in await description.inner_text()
    await page.get_by_text("Previous working JSON").click()
    await page.locator('[data-action="sender-restore"]').click()
    assert await page.locator("[data-builder-json]").input_value() == raw
    assert "private values" in await description.inner_text()
    await page.locator('[data-action="sender-close"]').click()
    await page.locator("dialog [data-confirm]").click()


async def check_stale_delete(page, item, call):
    """Another administrator changes the source while the confirmation is open."""
    await item.locator('[data-action="more"]').click()
    await item.locator('[data-action="delete"]').click()
    await page.locator('[data-action="delete-go"]').wait_for()
    source = next(s for s in (await call("sources"))["sources"] if s["name"] == "Office renamed")
    await call(
        "source/save",
        name="Office sensors",
        source_id=source["source_id"],
        enabled=True,
        local_only=True,
        stale_after=0,
        replace_mappings=False,
        revision=source["revision"],
        remove_paths=["/speed"],
    )
    await page.locator('[data-action="delete-go"]').click()
    await page.locator('[role="dialog"]').wait_for(state="hidden")
    await (
        page.locator(".notice")
        .filter(has_text=f"Office sensors changed and now has {len(source['fields']) - 1} mappings")
        .wait_for()
    )
    assert await item.is_visible()
    assert len((await call("sources"))["sources"]) == 2
