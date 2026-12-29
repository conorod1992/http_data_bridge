"""Home Assistant config/subentry-flow tests for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient
import pytest

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.http_data_bridge.config_flow import HttpDataBridgeSourceFlow
from custom_components.http_data_bridge.const import (
    CONF_CLOUDHOOK_URL,
    CONF_ENABLED,
    CONF_FIELD_VERSIONS,
    CONF_FIELDS,
    CONF_LEGACY_INVALIDATED,
    CONF_LOCAL_ONLY,
    CONF_SAMPLE_METHOD,
    CONF_SAMPLE_PAYLOAD,
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_STALE_AFTER,
    CONF_WEBHOOK_ID,
    DOMAIN,
    FIELD_NAME,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    PARENT_TITLE,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
    SAMPLE_METHOD_KEEP,
    SAMPLE_METHOD_LIVE,
    SAMPLE_METHOD_PASTE,
    SUBENTRY_TYPE_SOURCE,
)


async def _start_source_flow(hass: HomeAssistant, entry) -> dict:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_SOURCE),
        context={"source": config_entries.SOURCE_USER},
    )


def _fake_cloud(*, cloudhook_url: str | None = None) -> Mock:
    """Return the small Home Assistant Cloud surface source setup needs."""
    cloud = Mock()
    cloud.CloudNotAvailable = RuntimeError
    cloud.async_active_subscription.return_value = True
    cloud.async_is_connected.return_value = True
    cloud.async_get_or_create_cloudhook = AsyncMock(return_value=cloudhook_url)
    cloud.async_delete_cloudhook = AsyncMock()
    return cloud


async def _enter_pasted_sample(
    hass: HomeAssistant,
    parent,
    *,
    name: str = "Website status",
    payload: str = '{"temperature":21.4,"online":true}',
    stale_after: int = 120,
    local_only: bool = False,
) -> dict:
    """Enter source settings and one pasted setup sample."""
    result = await _start_source_flow(hass, parent)
    schema = result["data_schema"].schema
    assert "changes_only" not in schema
    assert next(key for key in schema if key == CONF_SAMPLE_METHOD).default() == SAMPLE_METHOD_PASTE
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_SOURCE_NAME: name,
            CONF_SAMPLE_METHOD: SAMPLE_METHOD_PASTE,
            CONF_STALE_AFTER: stale_after,
            CONF_LOCAL_ONLY: local_only,
            CONF_ENABLED: True,
        },
    )
    assert result["step_id"] == "sample"
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={CONF_SAMPLE_PAYLOAD: payload},
    )


async def _configure_normal_sensor(
    hass: HomeAssistant,
    result: dict,
    *,
    name: str,
    unit: str = "",
) -> dict:
    """Configure the current value as a normal state-backed sensor."""
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={FIELD_NAME: name, FIELD_PLATFORM: PLATFORM_SENSOR},
    )
    assert result["step_id"] == "configure_sensor"
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            FIELD_STORE_IN_ATTRIBUTE: False,
            **({FIELD_UNIT: unit} if unit else {}),
        },
    )


async def test_parent_flow_creates_single_parent_and_chains_source_flow(
    hass: HomeAssistant,
) -> None:
    """Adding the integration should create one parent then start Add source."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == PARENT_TITLE
    assert result["data"] == {}
    assert result["next_flow"][0] is config_entries.FlowType.CONFIG_SUBENTRIES_FLOW

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_pasted_sample_creates_native_mapping_subentry(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """The explicit pasted-sample path should still drive complete setup."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")

    with (
        patch(
            "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
            return_value="generated-webhook-id",
        ),
        patch(
            "custom_components.http_data_bridge.config_flow.async_resolve_webhook_url",
            new_callable=AsyncMock,
            return_value=(
                "https://ha.example/api/webhook/generated-webhook-id",
                None,
                False,
            ),
        ),
    ):
        result = await _enter_pasted_sample(hass, parent)
        assert result["step_id"] == "select_fields"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={CONF_FIELDS: ["/temperature", "/online"]},
        )
        assert result["step_id"] == "configure_field"

        result = await _configure_normal_sensor(
            hass, result, name="Temperature", unit="°C"
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={
                FIELD_NAME: "Online",
                FIELD_PLATFORM: PLATFORM_BINARY_SENSOR,
            },
        )
        assert result["step_id"] == "confirm"
        assert "changes_only" not in result["data_schema"].schema
        assert "generated-webhook-id" in result["description_placeholders"]["webhook_url"]

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    source = next(iter(parent.subentries.values()))
    assert source.title == "Website status"
    assert source.data[CONF_WEBHOOK_ID] == "generated-webhook-id"
    assert source.data[CONF_SOURCE_ID]
    assert source.data[CONF_STALE_AFTER] == 120
    assert source.data[CONF_FIELDS] == [
        {
            FIELD_PATH: "/temperature",
            FIELD_NAME: "Temperature",
            FIELD_PLATFORM: PLATFORM_SENSOR,
            FIELD_UNIT: "°C",
        },
        {
            FIELD_PATH: "/online",
            FIELD_NAME: "Online",
            FIELD_PLATFORM: PLATFORM_BINARY_SENSOR,
        },
    ]


async def test_structured_root_can_be_stored_in_sensor_attribute(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """The complete JSON payload should be selectable as an attribute-backed sensor."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")

    with (
        patch(
            "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
            return_value="attribute-webhook-id",
        ),
        patch(
            "custom_components.http_data_bridge.config_flow.async_resolve_webhook_url",
            new_callable=AsyncMock,
            return_value=("http://ha.local/api/webhook/attribute-webhook-id", None, False),
        ),
    ):
        result = await _enter_pasted_sample(
            hass,
            parent,
            payload='{"status":"running","items":[{"id":1}]}',
            local_only=True,
        )
        assert result["step_id"] == "select_fields"
        option_values = {
            option["value"]
            for option in result["data_schema"].schema[CONF_FIELDS].config["options"]
        }
        assert "" in option_values
        assert "/items" in option_values

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={CONF_FIELDS: [""]}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={FIELD_NAME: "Full payload", FIELD_PLATFORM: PLATFORM_SENSOR},
        )
        assert result["step_id"] == "configure_sensor"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={FIELD_STORE_IN_ATTRIBUTE: False}
        )
        assert result["step_id"] == "configure_sensor"
        assert result["errors"][FIELD_STORE_IN_ATTRIBUTE] == "attribute_required"

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={FIELD_STORE_IN_ATTRIBUTE: True}
        )
        assert result["step_id"] == "confirm"
        assert "changes_only" in result["data_schema"].schema
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={"changes_only": True}
        )

    source = next(iter(parent.subentries.values()))
    assert source.data["changes_only"]
    assert source.data[CONF_FIELDS] == [
        {
            FIELD_PATH: "",
            FIELD_NAME: "Full payload",
            FIELD_PLATFORM: PLATFORM_SENSOR,
            FIELD_STORE_IN_ATTRIBUTE: True,
        }
    ]


async def test_long_string_requires_attribute_storage(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """A sample already beyond HA's state limit should default to attribute storage."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")
    long_value = "x" * 300

    result = await _enter_pasted_sample(
        hass,
        parent,
        payload='{"message":"' + long_value + '"}',
        local_only=True,
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_FIELDS: ["/message"]}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={FIELD_NAME: "Message", FIELD_PLATFORM: PLATFORM_SENSOR},
    )
    assert result["step_id"] == "configure_sensor"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={FIELD_STORE_IN_ATTRIBUTE: False}
    )
    assert result["errors"][FIELD_STORE_IN_ATTRIBUTE] == "attribute_required"
    hass.config_entries.subentries.async_abort(result["flow_id"])


async def test_live_capture_uses_temporary_webhook_then_same_mapping_flow(
    hass: HomeAssistant,
    hass_client,
    entry_factory,
) -> None:
    """A real request should be capturable without becoming persisted source data."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")

    with patch(
        "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
        side_effect=["final-webhook-id", "temporary-capture-id"],
    ):
        result = await _start_source_flow(hass, parent)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={
                CONF_SOURCE_NAME: "Live source",
                CONF_SAMPLE_METHOD: SAMPLE_METHOD_LIVE,
                CONF_STALE_AFTER: 0,
                CONF_LOCAL_ONLY: True,
                CONF_ENABLED: True,
            },
        )
        assert result["step_id"] == "capture"
        assert "temporary-capture-id" in result["description_placeholders"]["capture_url"]

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["step_id"] == "capture"
        assert result["errors"]["base"] == "no_payload_received"

        client: TestClient = await hass_client()
        response = await client.post(
            "/api/webhook/temporary-capture-id",
            json={"temperature": 22.5, "online": True},
        )
        assert response.status == HTTPStatus.OK
        assert await response.json() == {"ok": True, "captured": True, "fields": 3}
        duplicate = await client.post(
            "/api/webhook/temporary-capture-id", json={"unexpected": 999}
        )
        assert duplicate.status == 409
        assert await duplicate.json() == {"ok": False, "error": "already_captured"}

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["step_id"] == "select_fields"
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={CONF_FIELDS: ["/temperature"]}
        )
        result = await _configure_normal_sensor(hass, result, name="Temperature")
        assert result["step_id"] == "confirm"
        assert "final-webhook-id" in result["description_placeholders"]["webhook_url"]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )

    source = next(iter(parent.subentries.values()))
    assert source.data[CONF_WEBHOOK_ID] == "final-webhook-id"
    assert source.data[CONF_FIELDS][0][FIELD_PATH] == "/temperature"
    assert CONF_SAMPLE_PAYLOAD not in source.data


async def test_live_capture_rejects_bad_json_but_accepts_empty_container(
    hass: HomeAssistant,
    hass_client,
    entry_factory,
) -> None:
    """Structured payloads including empty containers should be valid capture samples."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")

    with patch(
        "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
        side_effect=["final-webhook", "capture-webhook"],
    ):
        result = await _start_source_flow(hass, parent)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={
                CONF_SOURCE_NAME: "Live source",
                CONF_SAMPLE_METHOD: SAMPLE_METHOD_LIVE,
                CONF_STALE_AFTER: 0,
                CONF_LOCAL_ONLY: True,
                CONF_ENABLED: True,
            },
        )
        client: TestClient = await hass_client()

        response = await client.post("/api/webhook/capture-webhook", data=b"{bad")
        assert response.status == HTTPStatus.BAD_REQUEST
        assert (await response.json())["error"] == "invalid_json"

        response = await client.post("/api/webhook/capture-webhook", json={})
        assert response.status == HTTPStatus.OK
        assert await response.json() == {"ok": True, "captured": True, "fields": 1}

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["step_id"] == "select_fields"
        hass.config_entries.subentries.async_abort(result["flow_id"])


async def test_nonlocal_source_prefers_nabu_casa_cloudhook(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """Local-only off should surface a real cloudhook when HA Cloud is available."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")
    hass.config.components.add("cloud")
    cloud = _fake_cloud(cloudhook_url="https://hooks.nabu.casa/example")

    with (
        patch(
            "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
            return_value="cloud-webhook-id",
        ),
        patch(
            "custom_components.http_data_bridge.webhooks._get_cloud_component",
            return_value=cloud,
        ),
    ):
        result = await _enter_pasted_sample(
            hass,
            parent,
            name="Remote source",
            payload='{"value":1}',
            stale_after=0,
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={CONF_FIELDS: ["/value"]}
        )
        result = await _configure_normal_sensor(hass, result, name="Value")

        assert result["step_id"] == "confirm"
        assert result["description_placeholders"]["webhook_url"] == (
            "https://hooks.nabu.casa/example"
        )
        cloud.async_get_or_create_cloudhook.assert_awaited_once_with(
            hass, "cloud-webhook-id"
        )

        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )

    source = next(iter(parent.subentries.values()))
    assert source.data[CONF_CLOUDHOOK_URL] == "https://hooks.nabu.casa/example"


async def test_local_only_source_does_not_create_cloudhook(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """The simple local-only switch remains authoritative over cloud availability."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")
    hass.config.components.add("cloud")

    with (
        patch(
            "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
            return_value="local-webhook-id",
        ),
        patch(
            "custom_components.http_data_bridge.webhooks._get_cloud_component"
        ) as get_cloud,
        patch(
            "custom_components.http_data_bridge.webhooks.webhook.async_generate_url",
            return_value="http://192.168.1.2:8123/api/webhook/local-webhook-id",
        ),
    ):
        result = await _enter_pasted_sample(
            hass,
            parent,
            name="LAN source",
            payload='{"value":1}',
            stale_after=0,
            local_only=True,
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={CONF_FIELDS: ["/value"]}
        )
        result = await _configure_normal_sensor(hass, result, name="Value")

    assert "192.168.1.2" in result["description_placeholders"]["webhook_url"]
    get_cloud.assert_not_called()


async def test_settings_only_reconfigure_preserves_ids_and_mappings(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """A settings-only source reconfigure should preserve stable identity."""
    versions = {"/temperature": "existing"}
    parent = entry_factory(extra_source_data={
        CONF_FIELD_VERSIONS: versions, CONF_LEGACY_INVALIDATED: ["/online", "/removed"]
    })
    source = parent.subentries["test-source-subentry"]
    original_fields = list(source.data[CONF_FIELDS])

    with patch(
        "custom_components.http_data_bridge.config_flow.async_resolve_webhook_url",
        new_callable=AsyncMock,
        return_value=("https://ha.example/api/webhook/test", None, False),
    ):
        result = await parent.start_subentry_reconfigure_flow(
            hass, source.subentry_id
        )
        assert result["step_id"] == "reconfigure"
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={
                CONF_SOURCE_NAME: "Renamed source",
                CONF_SAMPLE_METHOD: SAMPLE_METHOD_KEEP,
                CONF_STALE_AFTER: 300,
                CONF_LOCAL_ONLY: True,
                CONF_ENABLED: True,
            },
        )
        assert result["step_id"] == "confirm_existing"
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.ABORT
    updated = parent.subentries[source.subentry_id]
    assert updated.title == "Renamed source"
    assert updated.data[CONF_SOURCE_ID] == "test-source-id"
    assert updated.data[CONF_WEBHOOK_ID] == "test-http-data-bridge-webhook"
    assert updated.data[CONF_FIELDS] == original_fields
    assert updated.data[CONF_FIELD_VERSIONS] == versions
    assert updated.data[CONF_LEGACY_INVALIDATED] == ["/online"]
    assert updated.data[CONF_STALE_AFTER] == 300
    assert updated.data[CONF_LOCAL_ONLY] is True


async def test_native_confirmation_rejects_stale_source_settings(
    hass: HomeAssistant, entry_factory,
) -> None:
    original_url = "https://hooks.example/ORIGINAL_PLACEHOLDER"
    parent = entry_factory(extra_source_data={CONF_CLOUDHOOK_URL: original_url})
    source = parent.subentries["test-source-subentry"]
    result = await parent.start_subentry_reconfigure_flow(hass, source.subentry_id)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        user_input={
            CONF_SOURCE_NAME: "Pending name",
            CONF_SAMPLE_METHOD: SAMPLE_METHOD_KEEP,
            CONF_STALE_AFTER: 300,
            CONF_LOCAL_ONLY: True,
            CONF_ENABLED: True,
        },
    )
    assert result["step_id"] == "confirm_existing"
    hass.config_entries.async_update_subentry(
        parent, source, title="Current source", data={**source.data, CONF_STALE_AFTER: 90},
    )
    with patch(
        "custom_components.http_data_bridge.config_flow.async_cleanup_cloudhook",
        new_callable=AsyncMock,
    ) as delete_cloudhook:
        result = await hass.config_entries.subentries.async_configure(result["flow_id"], user_input={})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "source_changed"
    assert source.title == "Current source" and source.data[CONF_STALE_AFTER] == 90
    assert not source.data[CONF_LOCAL_ONLY]
    assert source.data[CONF_CLOUDHOOK_URL] == original_url
    delete_cloudhook.assert_not_awaited()


async def test_live_reconfigure_uses_temporary_webhook_and_preserves_real_id(
    hass: HomeAssistant,
    hass_client,
    entry_factory,
) -> None:
    """Live rediscovery must not collide with an already registered source webhook."""
    parent = entry_factory()
    source = parent.subentries["test-source-subentry"]
    assert await hass.config_entries.async_setup(parent.entry_id)
    await hass.async_block_till_done()

    with patch(
        "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
        return_value="reconfigure-capture-webhook",
    ):
        result = await parent.start_subentry_reconfigure_flow(hass, source.subentry_id)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={
                CONF_SOURCE_NAME: "Test source",
                CONF_SAMPLE_METHOD: SAMPLE_METHOD_LIVE,
                CONF_STALE_AFTER: 0,
                CONF_LOCAL_ONLY: True,
                CONF_ENABLED: True,
            },
        )
        assert result["step_id"] == "capture"
        assert "reconfigure-capture-webhook" in result["description_placeholders"]["capture_url"]

        client: TestClient = await hass_client()
        response = await client.post(
            "/api/webhook/reconfigure-capture-webhook", json={"new_value": 7}
        )
        assert response.status == HTTPStatus.OK
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["step_id"] == "select_fields"
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={CONF_FIELDS: ["/new_value"]}
        )
        result = await _configure_normal_sensor(hass, result, name="New value")
        review = result["description_placeholders"]["mapping_review"]
        assert "Add New value" in review
        assert "Keep Temperature (missing from this example)" in review
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )

    updated = parent.subentries[source.subentry_id]
    assert updated.data[CONF_WEBHOOK_ID] == "test-http-data-bridge-webhook"
    assert set(updated.data[CONF_FIELD_VERSIONS]) == {"/new_value"}
    assert {field[FIELD_PATH] for field in updated.data[CONF_FIELDS]} == {
        "/temperature", "/online", "/new_value",
    }


async def test_invalid_pasted_samples_are_recoverable(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """Malformed, non-finite, and pathologically nested samples stay on sample form."""
    parent = entry_factory()
    hass.config_entries.async_remove_subentry(parent, "test-source-subentry")

    for index, sample in enumerate(
        ("{not-json}", '{"value":1e400}', "[" * 2000 + "0" + "]" * 2000)
    ):
        with patch(
            "custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
            return_value=f"invalid-webhook-{index}",
        ):
            result = await _start_source_flow(hass, parent)
            result = await hass.config_entries.subentries.async_configure(
                result["flow_id"],
                user_input={
                    CONF_SOURCE_NAME: "Invalid",
                    CONF_SAMPLE_METHOD: SAMPLE_METHOD_PASTE,
                    CONF_STALE_AFTER: 0,
                    CONF_LOCAL_ONLY: False,
                    CONF_ENABLED: True,
                },
            )
            assert result["step_id"] == "sample"
            result = await hass.config_entries.subentries.async_configure(
                result["flow_id"], user_input={CONF_SAMPLE_PAYLOAD: sample}
            )
            assert result["step_id"] == "sample"
            assert result["errors"][CONF_SAMPLE_PAYLOAD] == "invalid_json"
            hass.config_entries.subentries.async_abort(result["flow_id"])


async def test_reconfigure_remote_source_to_local_defers_cloud_cleanup(
    hass: HomeAssistant,
    entry_factory,
) -> None:
    """Keep the cleanup marker through the commit and leave Cloud I/O to setup."""
    parent = entry_factory(
        extra_source_data={CONF_CLOUDHOOK_URL: "https://hooks.nabu.casa/old"}
    )
    source = parent.subentries["test-source-subentry"]

    with (
        patch(
            "custom_components.http_data_bridge.config_flow.async_resolve_webhook_url",
            new_callable=AsyncMock,
            return_value=("http://ha.local/api/webhook/test", None, False),
        ),
        patch(
            "custom_components.http_data_bridge.config_flow.async_cleanup_cloudhook",
            new_callable=AsyncMock,
            return_value=True,
        ) as delete_cloudhook,
    ):
        result = await parent.start_subentry_reconfigure_flow(hass, source.subentry_id)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            user_input={
                CONF_SOURCE_NAME: "Test source",
                CONF_SAMPLE_METHOD: SAMPLE_METHOD_KEEP,
                CONF_STALE_AFTER: 0,
                CONF_LOCAL_ONLY: True,
                CONF_ENABLED: True,
            },
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.ABORT
    delete_cloudhook.assert_not_awaited()
    updated = parent.subentries[source.subentry_id]
    assert updated.data[CONF_CLOUDHOOK_URL] == "https://hooks.nabu.casa/old"
    assert updated.data[CONF_LOCAL_ONLY] is True


async def test_removed_source_aborts_native_confirmation(hass, entry_factory):
    """Deleting a source during reconfiguration must not raise UnknownSubEntry."""
    entry = entry_factory(local_only=True)
    assert await hass.config_entries.async_setup(entry.entry_id)
    flow = await entry.start_subentry_reconfigure_flow(hass, "test-source-subentry")
    result = await hass.config_entries.subentries.async_configure(
        flow["flow_id"], user_input={
            "source_name": "Updated", "enabled": True, "sample_method": "keep",
            "local_only": True, "stale_after": 60,
        },
    )
    assert result["step_id"] == "confirm_existing"
    assert hass.config_entries.async_remove_subentry(entry, "test-source-subentry")
    await hass.async_block_till_done()
    final = await hass.config_entries.subentries.async_configure(flow["flow_id"], user_input={})
    assert final["type"] == "abort" and final["reason"] == "source_removed"
    assert not entry.subentries


async def test_native_measurement_preset_requires_matching_unit(hass, entry_factory):
    parent = entry_factory(local_only=True)
    result = await _enter_pasted_sample(hass, parent, local_only=True)
    configure = hass.config_entries.subentries.async_configure
    flow = result["flow_id"]
    await configure(flow, user_input={CONF_FIELDS: ["/temperature"]})
    result = await configure(flow, user_input={FIELD_NAME: "Outside", FIELD_PLATFORM: "sensor"})
    assert result["step_id"] == "configure_sensor"
    settings = {FIELD_STORE_IN_ATTRIBUTE: False, "preset": "temperature"}
    invalid = await configure(flow, user_input={**settings, FIELD_UNIT: "W"})
    assert invalid["errors"]["preset"] == "invalid_preset"
    review = await configure(flow, user_input={**settings, FIELD_UNIT: "°F"})
    assert review["step_id"] == "confirm"
    summary = review["description_placeholders"]["mapping_review"]
    assert "Temperature" in summary and "°F" in summary and "/temperature" in summary
    result = await configure(flow, user_input={})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_FIELDS][0]["preset"] == "temperature"


async def test_native_examples_need_a_host_and_integral_timeout(hass, entry_factory):
    """Native setup must not emit a relative URL in a ready-to-run sender."""
    parent = entry_factory(local_only=True)
    flow = (await _start_source_flow(hass, parent))["flow_id"]
    configure = hass.config_entries.subentries.async_configure
    settings = {
        CONF_SOURCE_NAME: "Room", CONF_SAMPLE_METHOD: SAMPLE_METHOD_PASTE,
        CONF_LOCAL_ONLY: True, CONF_ENABLED: True,
    }
    invalid = await configure(flow, user_input={**settings, CONF_STALE_AFTER: 1.5})
    assert invalid["errors"][CONF_STALE_AFTER] == "invalid_timeout"
    await configure(flow, user_input={**settings, CONF_STALE_AFTER: 15})
    await configure(flow, user_input={CONF_SAMPLE_PAYLOAD: '{"temperature": 21}'})
    selected = await configure(flow, user_input={CONF_FIELDS: ["/temperature"]})
    with patch(
        "custom_components.http_data_bridge.config_flow.async_resolve_webhook_url",
        return_value=("/api/webhook/relative", None, False),
    ):
        result = await _configure_normal_sensor(hass, selected, name="Temperature")
    placeholders = result["description_placeholders"]
    assert placeholders["webhook_url"] == "/api/webhook/relative"
    assert "WEBHOOK_URL" in placeholders["example_note"]
    for key in ("powershell", "curl", "php", "javascript"):
        code = placeholders[f"{key}_example"]
        assert "WEBHOOK_URL" in code and "/api/webhook/relative" not in code
    hass.config_entries.subentries.async_abort(flow)


async def test_native_rotation_is_opt_in(hass, entry_factory):
    parent = entry_factory(local_only=True, fields=[{
        FIELD_PATH: "/data", FIELD_NAME: "Data", FIELD_PLATFORM: PLATFORM_SENSOR,
        FIELD_STORE_IN_ATTRIBUTE: True,
    }])
    source = parent.subentries["test-source-subentry"]
    original = source.data[CONF_WEBHOOK_ID]
    flow = await parent.start_subentry_reconfigure_flow(hass, source.subentry_id)
    configure = hass.config_entries.subentries.async_configure
    step = await configure(flow["flow_id"], user_input={
        CONF_SOURCE_NAME: "Renamed", CONF_SAMPLE_METHOD: SAMPLE_METHOD_KEEP,
        CONF_STALE_AFTER: 300, CONF_LOCAL_ONLY: True, CONF_ENABLED: True,
        "rotate": True, "partial": True, "changes_only": True,
    })
    assert step["step_id"] == "confirm_existing"
    assert source.data[CONF_WEBHOOK_ID] == original
    await configure(flow["flow_id"], user_input={})
    assert source.data[CONF_WEBHOOK_ID] != original
    assert source.data["partial"] and source.data["changes_only"]


async def test_native_converted_values(hass, entry_factory):
    parent = entry_factory(local_only=True)
    start = await _enter_pasted_sample(
        hass, parent, local_only=True, payload='{"humid":"45","door":"ON"}'
    )
    configure = hass.config_entries.subentries.async_configure
    flow = start["flow_id"]
    await configure(flow, user_input={CONF_FIELDS: ["/humid", "/door"]})
    step = await configure(flow, user_input={FIELD_NAME: "Humidity", FIELD_PLATFORM: "sensor"})
    assert step["step_id"] == "configure_sensor"
    step = await configure(flow, user_input={
        FIELD_STORE_IN_ATTRIBUTE: False, "conversion": "number", "preset": "humidity", FIELD_UNIT: "%",
    })
    assert step["step_id"] == "configure_field"
    step = await configure(flow, user_input={
        FIELD_NAME: "Door", FIELD_PLATFORM: "binary_sensor",
        "conversion": "on_off", "binary_class": "door",
    })
    assert step["step_id"] == "confirm"
    result = await configure(flow, user_input={})
    assert [f["conversion"] for f in result["data"][CONF_FIELDS]] == ["number", "on_off"]
    assert [f["preset"] for f in result["data"][CONF_FIELDS]] == ["humidity", "door"]


async def test_native_cancelled_capture_can_restart(hass):
    flow = HttpDataBridgeSourceFlow()
    flow.hass = hass
    with (
        patch("custom_components.http_data_bridge.config_flow.async_resolve_webhook_url",
              side_effect=[asyncio.CancelledError(), ("http://example.test/next", None, False)]),
        patch("custom_components.http_data_bridge.config_flow.webhook.async_generate_id",
              side_effect=["interrupted", "replacement"]),
    ):
        try:
            with pytest.raises(asyncio.CancelledError):
                await flow._ensure_capture_endpoint()
            assert not flow._capture_registered
            assert await flow._ensure_capture_endpoint() == "http://example.test/next"
            assert flow._capture_webhook_id == "replacement"
        finally:
            flow.async_remove()


async def test_native_duplicate_selection_configures_once(hass, entry_factory):
    selection = await _enter_pasted_sample(hass, entry_factory(), local_only=True)
    flow = selection["flow_id"]
    configure = hass.config_entries.subentries.async_configure
    step = await configure(flow, user_input={CONF_FIELDS: ["/online", "/online"]})
    assert step["description_placeholders"]["total"] == "1"
    step = await configure(flow, user_input={FIELD_NAME: "Online", FIELD_PLATFORM: PLATFORM_BINARY_SENSOR})
    assert step["step_id"] == "confirm"
    result = await configure(flow, user_input={})
    assert len(result["data"][CONF_FIELDS]) == 1


async def test_native_disabled_creation_waits_for_enable(hass, entry_factory):
    parent = entry_factory(local_only=True)
    flow = (await _start_source_flow(hass, parent))["flow_id"]
    configure = hass.config_entries.subentries.async_configure
    await configure(flow, user_input={
        CONF_SOURCE_NAME: "Paused", CONF_SAMPLE_METHOD: SAMPLE_METHOD_PASTE,
        CONF_LOCAL_ONLY: False, CONF_ENABLED: False, CONF_STALE_AFTER: 0,
    })
    await configure(flow, user_input={CONF_SAMPLE_PAYLOAD: '{"x":1}'})
    selected = await configure(flow, user_input={CONF_FIELDS: ["/x"]})
    cloud = _fake_cloud(cloudhook_url="https://hooks.example/paused")
    hass.config.components.add("cloud")
    with patch("custom_components.http_data_bridge.webhooks._get_cloud_component", return_value=cloud):
        await _configure_normal_sensor(hass, selected, name="X")
        result = await configure(flow, user_input={})
        cloud.async_get_or_create_cloudhook.assert_not_awaited()
        assert CONF_CLOUDHOOK_URL not in result["data"]


@pytest.mark.parametrize("reason", ["payload_too_large", "invalid_json"])
async def test_native_paste_validates_original_text(hass, entry_factory, reason):
    payload = " " * (256 * 1024) + "{}" if reason == "payload_too_large" else "\u00a0{}"
    result = await _enter_pasted_sample(hass, entry_factory(), payload=payload)
    assert result["step_id"] == "sample"
    assert result["errors"][CONF_SAMPLE_PAYLOAD] == reason
    step = await hass.config_entries.subentries.async_configure(
        result["flow_id"], user_input={CONF_SAMPLE_PAYLOAD: '  {"valid":true}\n'}
    )
    assert step["step_id"] == "select_fields"
    hass.config_entries.subentries.async_abort(result["flow_id"])


@pytest.mark.parametrize("attribute", [True, False])
async def test_native_reserved_state_guidance(hass, entry_factory, attribute):
    selected = await _enter_pasted_sample(
        hass, entry_factory(), local_only=True, payload='{"status":"unavailable"}'
    )
    flow = selected["flow_id"]
    configure = hass.config_entries.subentries.async_configure
    await configure(flow, user_input={CONF_FIELDS: ["/status"]})
    step = await configure(flow, user_input={FIELD_NAME: "Status", FIELD_PLATFORM: PLATFORM_SENSOR})
    assert "reserves" in step["description_placeholders"]["storage_guidance"]
    review = await configure(flow, user_input={FIELD_STORE_IN_ATTRIBUTE: attribute})
    assert ("reserved state" in review["description_placeholders"]["mapping_review"]) == (not attribute)
    hass.config_entries.subentries.async_abort(flow)


async def test_native_rotation_survives_validation_error(hass, entry_factory):
    parent = entry_factory(local_only=True)
    source = parent.subentries["test-source-subentry"]
    flow = await parent.start_subentry_reconfigure_flow(hass, source.subentry_id)
    step = await hass.config_entries.subentries.async_configure(flow["flow_id"], user_input={
        CONF_SOURCE_NAME: " ", CONF_SAMPLE_METHOD: SAMPLE_METHOD_KEEP,
        CONF_STALE_AFTER: 300, CONF_LOCAL_ONLY: True, CONF_ENABLED: True, "rotate": True,
    })
    assert step["errors"][CONF_SOURCE_NAME] == "empty_name"
    key = next(key for key in step["data_schema"].schema if key == "rotate")
    assert key.default() is True
    hass.config_entries.subentries.async_abort(flow["flow_id"])
