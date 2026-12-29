"""Dedicated management frontend for HTTP Data Bridge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigSubentry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .cleanup import cleanup_counts
from .const import (
    CONF_CLOUDHOOK_URL,
    CONF_ENABLED,
    CONF_FIELD_SHAPES,
    CONF_FIELDS,
    CONF_LOCAL_ONLY,
    CONF_SOURCE_ID,
    CONF_STALE_AFTER,
    DOMAIN,
    FIELD_NAME,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_PRESET,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    MAX_PAYLOAD_BYTES,
    PANEL_STATIC_URL,
    PANEL_URL_PATH,
    PANEL_WEBCOMPONENT,
    SUBENTRY_TYPE_SOURCE,
)
from .data import HttpDataBridgeManager, HttpDataBridgeRuntime
from .examples import sender_example
from .frontend_management import (
    async_cleanup_management_drafts,
    async_register_management_commands,
)
from .helpers import (
    IntegerOutOfRange,
    JsonValue,
    converted_value,
    mapping_value_is_available,
    normalise_sensor_value,
    parse_json,
    pointer_to_label,
    reserved_state_warning,
    same_json,
    source_revision,
    timestamp_value,
)
from .presets import BINARY_CLASSES, CONVERSIONS, PRESETS
from .webhooks import async_resolve_webhook_url, cloud_connected

_BACKEND_REGISTERED = "frontend_backend_registered"
_PANEL_REGISTERED = "frontend_panel_registered"
_PANEL_FILE = "http-data-bridge-panel.js"
# A query on the entry module is not inherited by relative imports. Version
# the whole directory so an open tab can load the update notice even if a
# helper's exports changed since the previous Home Assistant process.
_PANEL_ASSETS = f"{PANEL_STATIC_URL}/{uuid4().hex}"


async def async_register_frontend(hass: HomeAssistant) -> None:
    """Register the management API and, when configured, the sidebar panel."""
    domain_data = hass.data.setdefault(DOMAIN, {})

    if not domain_data.get(_BACKEND_REGISTERED):
        websocket_api.async_register_command(hass, websocket_sources)
        websocket_api.async_register_command(hass, websocket_attribute_value)
        websocket_api.async_register_command(hass, websocket_preview)
        async_register_management_commands(hass)

        frontend_dir = Path(__file__).parent / "frontend"
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(_PANEL_ASSETS, str(frontend_dir), cache_headers=False),
                # Existing dashboard sessions may still request the original URL.
                StaticPathConfig(PANEL_STATIC_URL, str(frontend_dir), cache_headers=False),
            ]
        )
        domain_data[_BACKEND_REGISTERED] = True

    # Do not leave a sidebar item behind merely because the integration module
    # was loaded to show its config flow. async_setup_entry calls this again once
    # the first parent entry actually exists.
    if not hass.config_entries.async_entries(DOMAIN):
        return

    # The sidebar is an optional presentation layer. Normal Home Assistant
    # installations have frontend loaded, while headless/test installations may
    # intentionally omit the separate hass_frontend package. Do not make the
    # push-data integration itself depend on that package.
    if "frontend" not in hass.config.components or domain_data.get(_PANEL_REGISTERED):
        return

    # Import lazily because panel_custom imports frontend at module import time.
    from homeassistant.components import panel_custom

    await panel_custom.async_register_panel(
        hass=hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_WEBCOMPONENT,
        sidebar_title="HTTP Data Bridge",
        sidebar_icon="mdi:webhook",
        module_url=f"{_PANEL_ASSETS}/{_PANEL_FILE}",
        require_admin=True,
        config_panel_domain=DOMAIN,
    )
    domain_data[_PANEL_REGISTERED] = True


@callback
def async_remove_frontend_panel(hass: HomeAssistant) -> None:
    """Remove the sidebar panel when the single parent entry is deleted."""
    domain_data = hass.data.get(DOMAIN)
    if domain_data:
        hass.async_create_task(
            async_cleanup_management_drafts(hass),
            "clean HTTP Data Bridge frontend management drafts",
        )

    if (
        not domain_data
        or not domain_data.get(_PANEL_REGISTERED)
        or "frontend" not in hass.config.components
    ):
        return

    from homeassistant.components import frontend

    frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
    domain_data[_PANEL_REGISTERED] = False


def _parent_entry(hass: HomeAssistant) -> ConfigEntry | None:
    """Return the single configured parent entry defensively."""
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        return None
    return next((item for item in entries if item.version >= 2), entries[0])


def _entity_status(
    hass: HomeAssistant, source_id: str, field: dict[str, Any]
) -> tuple[str | None, er.RegistryEntryDisabler | None, bool]:
    """Consult HA, independently of whether a payload matched a mapping."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        field[FIELD_PLATFORM], DOMAIN, f"{source_id}:{field[FIELD_PATH]}"
    )
    if entity_id is None:
        return None, None, False
    item = registry.async_get(entity_id)
    disabled_by = item.disabled_by if item else None
    state = hass.states.get(entity_id)
    return entity_id, disabled_by, bool(
        disabled_by is None and state is not None and state.state != STATE_UNAVAILABLE
    )


def _unsafe_integer(value: JsonValue) -> bool:
    """Would JSON.parse round an integer in this mapped value?"""
    if isinstance(value, list):
        return any(_unsafe_integer(item) for item in value)
    if isinstance(value, dict):
        return any(_unsafe_integer(item) for item in value.values())
    return isinstance(value, int) and abs(value) > 2**53 - 1


async def _source_snapshot(
    hass: HomeAssistant,
    entry: ConfigEntry,
    subentry: ConfigSubentry,
) -> dict[str, Any]:
    """Build the admin frontend representation of one configured source."""
    manager = getattr(entry, "runtime_data", None)
    runtime: HttpDataBridgeRuntime | None = None
    if isinstance(manager, HttpDataBridgeManager):
        runtime = manager.sources.get(subentry.subentry_id)
    if (
        entry.state is not ConfigEntryState.LOADED
        or (runtime and not runtime.matches_subentry(subentry))
    ):
        runtime = None

    enabled = bool(subentry.data.get(CONF_ENABLED, True))
    local_only = bool(subentry.data.get(CONF_LOCAL_ONLY, False))
    stale_after = max(0, int(subentry.data.get(CONF_STALE_AFTER, 0) or 0))

    webhook_url, cloudhook_url, _created = await async_resolve_webhook_url(
        hass,
        dict(subentry.data),
        create_cloudhook=False,
    )

    pending = bool(
        runtime and runtime.cloud_pending and not cloudhook_url and cloud_connected(hass)
    )
    if not enabled:
        status = "disabled"
    elif runtime is None or not runtime.webhook_registered:
        status = "unloaded"
    elif runtime.last_received is None:
        status = "waiting"
    elif runtime.available:
        status = "available"
    else:
        status = "stale"

    shapes = subentry.data.get(CONF_FIELD_SHAPES, {})
    configured_fields = subentry.data.get(CONF_FIELDS, [])
    fields: list[dict[str, Any]] = []
    for field in configured_fields:
        path = str(field[FIELD_PATH])
        entity_id, disabled_by, active = _entity_status(hass, subentry.data[CONF_SOURCE_ID], field)
        value_present = runtime is not None and path in runtime.values
        attribute_backed = bool(field.get(FIELD_STORE_IN_ATTRIBUTE, False))
        field_available = bool(
            runtime
            and runtime.field_fresh(path)
            and active
            and value_present
            and mapping_value_is_available(field, runtime.values[path])
        )
        value = runtime.values[path] if runtime and field_available and not attribute_backed else None
        if value is not None:
            value = converted_value(field, value)
        changed = runtime.changed_at.get(path) if runtime and attribute_backed and field_available else None
        fields.append(
            {
                "name": str(field[FIELD_NAME]),
                "entity_id": entity_id,
                "disabled": disabled_by is not None,
                "can_enable": enabled and runtime is not None and disabled_by in (
                    er.RegistryEntryDisabler.USER, er.RegistryEntryDisabler.INTEGRATION,
                ),
                "path": path,
                "path_label": pointer_to_label(path),
                "platform": str(field[FIELD_PLATFORM]),
                "unit": str(field.get(FIELD_UNIT, "")),
                "conversion": field.get("conversion", ""),
                "preset": str(field.get(FIELD_PRESET, "")),
                "example_kind": shapes[path][-1] if shapes.get(path) else None,
                "attribute_backed": attribute_backed,
                **({"changed_at": changed.isoformat()} if changed else {}),
                "available": field_available,
                # Attribute-backed values can approach the full 256 KiB webhook
                # limit. Keep routine panel refreshes lightweight and fetch them
                # only when an admin explicitly asks to view one.
                "value": str(value) if _unsafe_integer(value) else value,
            }
        )

    return {
        "subentry_id": subentry.subentry_id,
        "source_id": str(subentry.data.get(CONF_SOURCE_ID, "")),
        "revision": source_revision(subentry.title, subentry.data),
        "name": subentry.title,
        "enabled": enabled,
        "local_only": local_only,
        "partial": bool(subentry.data.get("partial")),
        "changes_only": bool(subentry.data.get("changes_only")),
        "overdue": runtime.overdue if runtime else None,
        "stale_after": stale_after,
        "status": status,
        "last_received": (
            runtime.last_received.isoformat()
            if runtime is not None and runtime.last_received is not None
            else None
        ),
        "webhook_url": webhook_url,
        "uses_cloudhook": bool(cloudhook_url),
        "url_provisional": pending,
        "cloud_fallback": bool(
            not pending and enabled and not local_only and not cloudhook_url
            and (subentry.data.get(CONF_CLOUDHOOK_URL) or cloud_connected(hass))
        ),
        "integration_status": "disabled" if entry.disabled_by else entry.state.value,
        "preview_ready": runtime is not None and not runtime.entities_pending,
        "endpoint_ready": bool(enabled and runtime and runtime.webhook_registered and not pending),
        "endpoint_failed": entry.state in (ConfigEntryState.SETUP_ERROR, ConfigEntryState.FAILED_UNLOAD),
        "example": sender_example(configured_fields, shapes),
        "last_request": runtime.last_request if runtime else None,
        "fields": fields,
    }


def _same_reading(field: dict[str, Any], old: JsonValue, new: JsonValue) -> bool:
    """Compare the values the mapping presents, including equivalent time zones."""
    if field.get(FIELD_PRESET) == "timestamp":
        # HA publishes timestamp states at whole-second precision.
        before, after = timestamp_value(old), timestamp_value(new)
        if before is None or after is None:
            return before is after
        return before.replace(microsecond=0) == after.replace(microsecond=0)
    if field.get(FIELD_STORE_IN_ATTRIBUTE):
        return same_json(old, new)
    # HA publishes scalar states as strings. Keep JSON null distinct from text.
    def state(value: JsonValue) -> str | None:
        scalar = normalise_sensor_value(converted_value(field, value))
        return None if scalar is None else str(scalar)

    return state(old) == state(new)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/sources"})
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_sources(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return configured sources and selected values for the admin panel."""
    entry = _parent_entry(hass)
    if entry is None:
        connection.send_result(msg["id"], {"entry_id": None, "sources": []})
        return

    sources = [
        await _source_snapshot(hass, entry, subentry)
        for subentry in tuple(entry.subentries.values())
        if subentry.subentry_type == SUBENTRY_TYPE_SOURCE
    ]
    sources.sort(key=lambda item: item["name"].casefold())
    connection.send_result(
        msg["id"],
        {
            "entry_id": entry.entry_id,
            "server_time": dt_util.utcnow().isoformat(),
            "sources": sources,
            "pending_cleanup": cleanup_counts(hass),
            "binary_classes": BINARY_CLASSES,
            "conversions": CONVERSIONS,
            "presets": {
                key: {"label": preset.label, "units": list(preset.units)}
                for key, preset in PRESETS.items()
            },
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/attribute_value",
        vol.Optional("revision"): str,
        vol.Required("source_id"): str,
        vol.Required("path"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_attribute_value(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return one selected attribute-backed value only on explicit admin request."""
    entry = _parent_entry(hass)
    if entry is None:
        connection.send_error(
            msg["id"], "not_found", "HTTP Data Bridge is not configured"
        )
        return

    source_id = str(msg["source_id"])
    path = str(msg["path"])
    subentry = next(
        (
            item
            for item in entry.subentries.values()
            if item.subentry_type == SUBENTRY_TYPE_SOURCE
            and str(item.data.get(CONF_SOURCE_ID, "")) == source_id
        ),
        None,
    )
    if subentry is None:
        connection.send_error(msg["id"], "not_found", "Push source not found")
        return

    if "revision" in msg and msg["revision"] != source_revision(subentry.title, subentry.data):
        connection.send_error(msg["id"], "source_changed", "Source changed. Reopen the value.")
        return

    mapping = next(
        (
            field
            for field in subentry.data.get(CONF_FIELDS, [])
            if str(field.get(FIELD_PATH, "")) == path
            and bool(field.get(FIELD_STORE_IN_ATTRIBUTE, False))
        ),
        None,
    )
    if mapping is None:
        connection.send_error(
            msg["id"], "not_found", "Attribute-backed mapping not found"
        )
        return

    manager = getattr(entry, "runtime_data", None)
    runtime = (
        manager.sources.get(subentry.subentry_id)
        if isinstance(manager, HttpDataBridgeManager)
        else None
    )
    if (
        runtime is None
        or entry.state is not ConfigEntryState.LOADED
        or not runtime.matches_subentry(subentry)
        or not _entity_status(hass, source_id, mapping)[2]
        or not runtime.field_fresh(path)
        or path not in runtime.values
        or not mapping_value_is_available(mapping, runtime.values[path])
    ):
        connection.send_result(msg["id"], {"available": False, "value": None})
        return

    value = runtime.values[path]
    result: dict[str, Any] = {"available": True}
    # Revision-aware clients compare the read with later source listings.
    if "revision" in msg and (changed := runtime.changed_at.get(path)):
        result["changed_at"] = changed.isoformat()
    if _unsafe_integer(value):
        # A JSON text representation preserves nested numeric types and digits
        # without sending a second copy of a potentially large attribute.
        result["value_json"] = json.dumps(value, ensure_ascii=False)
    else:
        result["value"] = value
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/preview",
        vol.Required("source_id"): str,
        vol.Required("revision"): str,
        vol.Required("sample_payload"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_preview(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Evaluate a proposed snapshot without writing, retaining or echoing it."""
    entry = _parent_entry(hass)
    manager = getattr(entry, "runtime_data", None)
    if entry is None or entry.state is not ConfigEntryState.LOADED or manager is None:
        connection.send_error(msg["id"], "unloaded", "Load HTTP Data Bridge to preview a snapshot")
        return
    source = next(
        (item for item in entry.subentries.values() if item.data.get(CONF_SOURCE_ID) == msg["source_id"]),
        None,
    )
    if source is None or msg["revision"] != source_revision(source.title, source.data):
        connection.send_error(msg["id"], "source_changed", "Source changed. Reopen the preview.")
        return
    runtime = manager.sources.get(source.subentry_id)
    if runtime is None or runtime.entities_pending or not runtime.matches_subentry(source):
        connection.send_error(msg["id"], "source_loading", "Applying source settings. Try again shortly.")
        return
    raw = msg["sample_payload"]
    try:
        if len(raw.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            connection.send_error(msg["id"], "payload_too_large", "Payload exceeds 256 KiB")
            return
        payload = parse_json(raw)
    except IntegerOutOfRange as err:
        connection.send_error(msg["id"], "integer_out_of_range", str(err))
        return
    except (ValueError, RecursionError):
        connection.send_error(msg["id"], "invalid_json", "Enter valid UTF-8 JSON")
        return

    selected, unmatched = runtime.evaluate_payload(payload)
    outcomes = []
    for index, field in enumerate(runtime.config[CONF_FIELDS]):
        problem = unmatched.get(str(index))
        path = field[FIELD_PATH]
        entity_id, disabled_by, active = _entity_status(hass, runtime.source_id, field)
        if not runtime.enabled:
            action = "source_disabled"
        elif disabled_by is not None:
            action = "disabled"
        elif not entity_id:
            action = "unregistered"
        elif problem == "retained":
            available = active and runtime.field_fresh(path) and mapping_value_is_available(
                field, selected[path]
            )
            action = "retain" if available else "retain_unavailable"
        elif problem:
            action = "unavailable"
        elif warning := reserved_state_warning(field, selected[path]):
            action = "unknown" if warning == "reserved_unknown" else "unavailable"
            problem = warning
        elif (
            active and runtime.field_fresh(path)
            and mapping_value_is_available(field, runtime.values[path])
            and _same_reading(field, runtime.values[path], selected[path])
        ):
            action = "unchanged"
        elif selected[path] is None and not field.get(FIELD_STORE_IN_ATTRIBUTE):
            action = "unknown"
        else:
            action = "update"
        outcomes.append({"action": action, "reason": problem})
    connection.send_result(msg["id"], {"outcomes": outcomes})
