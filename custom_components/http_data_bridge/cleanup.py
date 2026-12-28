"""Persist only the identifiers needed to finish interrupted source cleanup."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .const import (
    CONF_CLOUDHOOK_URL,
    CONF_LOCAL_ONLY,
    CONF_SOURCE_ID,
    CONF_WEBHOOK_ID,
    DOMAIN,
    STORAGE_VERSION,
)
from .webhooks import async_delete_cloudhook

_LOGGER = logging.getLogger(__name__)


def source_store(hass: HomeAssistant, source_id: str) -> Store[dict[str, Any]]:
    """Use one stable, atomic store per source."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{source_id}", atomic_writes=True)


class PendingCleanup:
    """Serialize cleanup with retries and never keep snapshots or endpoint URLs."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._lock = asyncio.Lock()
        self._store = Store[dict[str, list[str]]](
            hass, 1, f"{DOMAIN}.pending_cleanup", private=True, atomic_writes=True
        )
        self._loaded = False
        self._dirty = False
        self._hooks: set[str] = set()
        self._sources: set[str] = set()

    @property
    def counts(self) -> dict[str, int]:
        """Expose counts only, including for diagnostics."""
        return {"cloudhooks": len(self._hooks), "stores": len(self._sources)}

    async def _save(self) -> None:
        self._dirty = True
        try:
            await self._store.async_save(
                {
                    "cloudhooks": sorted(self._hooks),
                    "stores": sorted(self._sources),
                }
            )
        except (OSError, HomeAssistantError):
            _LOGGER.warning("Bridge cleanup queue write deferred")
        else:
            self._dirty = False

    def _owned(self, key: str, identifier: str) -> bool:
        """Check current ownership immediately before each destructive operation."""
        return any(
            subentry.data.get(key) == identifier
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            for subentry in entry.subentries.values()
        )

    async def async_run(self, *, hook: str | None = None, source: str | None = None) -> None:
        """Register new work before I/O, or retry just the outstanding work."""
        async with self._lock:
            # Queue first. A failed read must neither lose a new deletion nor
            # overwrite earlier cleanup work we have not been able to load.
            if hook:
                self._hooks.add(hook)
            if source:
                self._sources.add(source)
            # Persist any jobs queued during a previous outage after merging.
            buffered = not self._loaded and bool(self._hooks or self._sources)
            if not self._loaded:
                try:
                    previous = await self._store.async_load()
                except (OSError, HomeAssistantError):
                    _LOGGER.warning("Bridge cleanup queue unavailable, retrying later")
                    return
                if isinstance(previous, dict):
                    for key, target in (("cloudhooks", self._hooks), ("stores", self._sources)):
                        items = previous.get(key)
                        if isinstance(items, list):
                            target.update(item for item in items if isinstance(item, str) and item)
                self._loaded = True
            if not self._hooks and not self._sources:
                if self._dirty:
                    await self._save()
                return

            if self._dirty or buffered or source or hook:
                await self._save()
            if source or hook:
                sources = {source} if source else set()
                hooks = {hook} if hook else set()
            else:
                sources, hooks = self._sources.copy(), self._hooks.copy()

            # An HA backup can restore the source before a retry. Never remove
            # storage or a webhook now owned by a configured source.
            for source_id in sources:
                try:
                    if not self._owned(CONF_SOURCE_ID, source_id):
                        await source_store(self.hass, source_id).async_remove()
                except (OSError, HomeAssistantError):
                    _LOGGER.warning("Bridge storage cleanup deferred")
                else:
                    self._sources.discard(source_id)
            for webhook_id in hooks:
                try:
                    if self._owned(CONF_WEBHOOK_ID, webhook_id) or (
                        await async_delete_cloudhook(self.hass, webhook_id)
                    ):
                        self._hooks.discard(webhook_id)
                    elif hook:
                        _LOGGER.warning("Bridge Cloud cleanup deferred")
                except Exception:  # noqa: BLE001
                    # Provider failures must never mask a committed save or
                    # prevent other hooks from being disabled. Redact URLs.
                    _LOGGER.warning("Bridge Cloud cleanup deferred")
            await self._save()


def pending_cleanup(hass: HomeAssistant) -> PendingCleanup:
    """Share one queue across entry reloads, flows and temporary captures."""
    domain = hass.data.setdefault(DOMAIN, {})
    if "cleanup" not in domain:
        domain["cleanup"] = PendingCleanup(hass)
    return domain["cleanup"]


def cleanup_counts(hass: HomeAssistant) -> dict[str, int]:
    """Include remote URLs awaiting deletion on sources switched to local-only."""
    counts = pending_cleanup(hass).counts
    counts["cloudhooks"] += sum(
        1
        for entry in hass.config_entries.async_entries(DOMAIN)
        for source in entry.subentries.values()
        if source.data.get(CONF_LOCAL_ONLY) and source.data.get(CONF_CLOUDHOOK_URL)
    )
    return counts


async def async_cleanup_cloudhook(hass: HomeAssistant, webhook_id: str) -> None:
    """Remove an unowned Cloud endpoint or leave a durable retry record."""
    await pending_cleanup(hass).async_run(hook=webhook_id)


def cleanup_hook_id(hass: HomeAssistant, data: Mapping[str, Any]) -> str | None:
    """Identify the hook covered by normal source removal."""
    if (
        data.get(CONF_CLOUDHOOK_URL)
        or ("cloud" in hass.config.components and not data.get(CONF_LOCAL_ONLY, False))
    ):
        return data.get(CONF_WEBHOOK_ID)
    return None


async def async_cleanup_source(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> None:
    """Remove a source even if the entry has no live runtime."""
    await pending_cleanup(hass).async_run(
        source=data.get(CONF_SOURCE_ID), hook=cleanup_hook_id(hass, data)
    )
