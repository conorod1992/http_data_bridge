"""Download real integration diagnostics and check the disclosure boundary."""

from __future__ import annotations

import json

from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)


async def test_diagnostics_allowlist(hass, entry_factory, hass_client):
    entry = entry_factory(
        local_only=True,
        title="PRIVATE_SOURCE",
        source_id="PRIVATE_ID",
        webhook_id="PRIVATE_WEBHOOK",
        subentry_id="PRIVATE_SUBENTRY",
        fields=[
            {"path": "/PRIVATE_PATH", "name": "PRIVATE_LABEL", "platform": "sensor"},
            {"path": "/PRIVATE_ON", "name": "Status", "platform": "binary_sensor"},
            {
                "path": "/PRIVATE_GROUP",
                "name": "Details",
                "platform": "sensor",
                "store_in_attribute": True,
            },
        ],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "diagnostics", {})
    client = await hass_client()
    url = "/api/webhook/PRIVATE_WEBHOOK"
    response = await client.post(
        url,
        json={
            "PRIVATE_PATH": "PRIVATE_VALUE",
            "PRIVATE_ON": False,
            "PRIVATE_GROUP": {"key": "PRIVATE_DATA"},
        },
    )
    assert response.status == 200
    assert (await client.post(url, data="PRIVATE_RAW")).status == 400
    report = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert report["home_assistant_version"] and report["integration_version"]
    assert report["pending_cleanup"] == {"cloudhooks": 0, "stores": 0}
    assert len(report["sources"]) == 1
    source = report["sources"][0]
    assert source["registered"] and source["fresh"] and source["local_only"]
    assert source["last_rejection"] == "invalid_json"
    assert source["last_accepted_seconds_ago"] >= 0
    assert source["mappings"] == {"sensor": 1, "binary_sensor": 1, "attribute": 1}
    rendered = json.dumps(report).lower()
    for token in ("private", "sensor.", "binary_sensor.", "/api/", "://", entry.entry_id):
        assert token.lower() not in rendered
