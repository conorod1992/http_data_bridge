"""Shareable, allowlisted HTTP Data Bridge diagnostics."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .cleanup import cleanup_counts
from .const import (
    CONF_ENABLED,
    CONF_FIELDS,
    CONF_LOCAL_ONLY,
    DOMAIN,
    FIELD_PLATFORM,
    FIELD_STORE_IN_ATTRIBUTE,
    PLATFORM_BINARY_SENSOR,
    SUBENTRY_TYPE_SOURCE,
)

_REJECTIONS = frozenset({"invalid_json", "integer_out_of_range", "payload_too_large"})


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Build from fixed fields. Do not copy entry data or expose identity or URLs."""
    integration = await async_get_integration(hass, DOMAIN)
    manager = getattr(entry, "runtime_data", None)
    now = dt_util.utcnow()
    sources = []
    for key, subentry in entry.subentries.items():
        if subentry.subentry_type != SUBENTRY_TYPE_SOURCE:
            continue
        runtime = manager.sources.get(key) if manager else None
        if entry.state is not ConfigEntryState.LOADED or (
            runtime and not runtime.matches_subentry(subentry)
        ):
            runtime = None
        counts = {"sensor": 0, "binary_sensor": 0, "attribute": 0}
        for field in subentry.data.get(CONF_FIELDS, []):
            if field.get(FIELD_STORE_IN_ATTRIBUTE):
                counts["attribute"] += 1
            elif field.get(FIELD_PLATFORM) == PLATFORM_BINARY_SENSOR:
                counts["binary_sensor"] += 1
            else:
                counts["sensor"] += 1
        received = runtime.last_received if runtime else None
        reason = (runtime.last_request or {}).get("reason") if runtime else None
        sources.append(
            {
                "partial": bool(subentry.data.get("partial")),
                "changes_only": bool(subentry.data.get("changes_only")),
                "overdue": runtime.overdue if runtime else None,
                "conversions": sum(bool(field.get("conversion")) for field in subentry.data.get(CONF_FIELDS, [])),
                "enabled": bool(subentry.data.get(CONF_ENABLED, True)),
                "local_only": bool(subentry.data.get(CONF_LOCAL_ONLY, False)),
                "registered": bool(runtime and runtime.webhook_registered),
                "fresh": bool(runtime and runtime.available),
                "last_accepted_seconds_ago": (
                    max(0, int((now - received).total_seconds())) if received else None
                ),
                "last_rejection": reason if reason in _REJECTIONS else None,
                "mappings": counts,
            }
        )
    return {
        "home_assistant_version": HA_VERSION,
        "integration_version": str(integration.version),
        "sources": sources,
        "pending_cleanup": cleanup_counts(hass),
    }
