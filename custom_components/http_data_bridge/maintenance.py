"""Observe subentry deletion and Cloud recovery outside the entry lifetime."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval

from . import webhooks
from .cleanup import async_cleanup_cloudhook, async_cleanup_source, pending_cleanup
from .const import (
    CONF_CLOUDHOOK_URL,
    CONF_LOCAL_ONLY,
    CONF_WEBHOOK_ID,
    DOMAIN,
    SUBENTRY_TYPE_SOURCE,
)


@callback
def async_watch_sources(hass: HomeAssistant) -> None:
    """Track only this integration's subentries, including while unloaded."""
    known = {
        entry.entry_id: dict(entry.subentries)
        for entry in hass.config_entries.async_entries(DOMAIN)
    }

    # HA mutates subentries in place. Snapshot endpoint metadata separately.
    hooks = {
        entry.entry_id: {key: sub.data for key, sub in entry.subentries.items()}
        for entry in hass.config_entries.async_entries(DOMAIN)
    }

    @callback
    def changed(change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if entry.domain != DOMAIN:
            return
        if change is ConfigEntryChange.REMOVED:
            # async_remove_entry owns whole-entry cleanup.
            hooks.pop(entry.entry_id, None)
            known.pop(entry.entry_id, None)
            return
        old_hooks = hooks.get(entry.entry_id, {})
        hooks[entry.entry_id] = {key: sub.data for key, sub in entry.subentries.items()}
        for key, sub in entry.subentries.items():
            previous_data = old_hooks.get(key, {})
            old_id = previous_data.get(CONF_WEBHOOK_ID)
            if old_id and old_id != sub.data.get(CONF_WEBHOOK_ID) and (
                previous_data.get(CONF_CLOUDHOOK_URL)
                or ("cloud" in hass.config.components and not previous_data.get(CONF_LOCAL_ONLY))
            ):
                hass.async_create_task(
                    async_cleanup_cloudhook(hass, old_id), "retire previous bridge endpoint"
                )
        previous = known.get(entry.entry_id, {})
        known[entry.entry_id] = dict(entry.subentries)
        manager = getattr(entry, "runtime_data", None)
        for key in previous.keys() - entry.subentries.keys():
            source = previous[key]
            if source.subentry_type != SUBENTRY_TYPE_SOURCE:
                continue
            if (
                manager is not None
                and entry.state
                in (
                    ConfigEntryState.LOADED,
                    ConfigEntryState.SETUP_IN_PROGRESS,
                    ConfigEntryState.UNLOAD_IN_PROGRESS,
                )
                and (key in manager.sources or key in manager.starting)
            ):
                # The writer must be retired and flushed before deleting its store.
                continue
            hass.async_create_task(
                async_cleanup_source(hass, source.data), "clean unloaded bridge source"
            )

    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, changed)

    async def retry(_event: Any) -> None:
        # An empty in-memory queue can still have outstanding work on disk
        # after a failed startup read. Loaded, empty queues return immediately.
        await pending_cleanup(hass).async_run()
        if not webhooks.cloud_connected(hass):
            return
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                await entry.runtime_data.async_sync(reconcile_cloud=True)

    @callback
    def listen_cloud() -> None:
        webhooks._get_cloud_component().async_listen_connection_change(hass, retry)

    if "cloud" in hass.config.components:
        listen_cloud()
    else:

        @callback
        def component_loaded(event: Event) -> None:
            if event.data.get("component") == "cloud":
                stop_listening()
                listen_cloud()
                hass.async_create_task(retry(event), "reconcile bridge Cloud endpoints")

        stop_listening = hass.bus.async_listen(EVENT_COMPONENT_LOADED, component_loaded)

    # A transport timeout can recover without a connection state transition.
    async_track_time_interval(hass, retry, timedelta(minutes=5), cancel_on_shutdown=True)
