"""Runtime data handling for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from aiohttp.web import Request, Response

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .cleanup import async_cleanup_cloudhook, async_cleanup_source, cleanup_hook_id, source_store
from .const import (
    CONF_CLOUDHOOK_URL,
    CONF_ENABLED,
    CONF_FIELD_VERSIONS,
    CONF_FIELDS,
    CONF_LEGACY_INVALIDATED,
    CONF_LOCAL_ONLY,
    CONF_SOURCE_ID,
    CONF_STALE_AFTER,
    CONF_WEBHOOK_ID,
    DOMAIN,
    FIELD_PATH,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    STORAGE_SAVE_DELAY,
    SUBENTRY_TYPE_SOURCE,
)
from .helpers import (
    JsonValue,
    get_by_pointer,
    mapping_value_problem,
    reserved_state_warning,
    same_json,
)
from .webhooks import (
    async_delete_cloudhook,
    async_handle_payload_request,
    async_resolve_webhook_url,
)

if TYPE_CHECKING:
    from .entity import HttpDataBridgeEntity

_LOGGER = logging.getLogger(__name__)

UpdateListener = Callable[[], None]


def _snapshot_time(raw: Any) -> datetime | None:
    """Read one persisted timestamp without failing unrelated sources."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = dt_util.parse_datetime(raw)
        return dt_util.as_utc(parsed) if parsed is not None else None
    except (ValueError, OverflowError):
        return None


class HttpDataBridgeManager:
    """Own all push sources belonging to one parent config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.sources: dict[str, HttpDataBridgeRuntime] = {}
        self._platforms: list[Callable[[HttpDataBridgeRuntime], Awaitable[None]]] = []
        self.lock = asyncio.Lock()
        self.closing = False
        self._cancel_retry: Callable[[], None] | None = None
        self.starting: set[str] = set()

    @callback
    def register_platform(
        self,
        add_entities: AddConfigEntryEntitiesCallback,
        build: Callable[[HttpDataBridgeRuntime], list[Entity]],
    ) -> None:
        """Set up existing sources and remember how to add one after an edit."""
        platform = async_get_current_platform()

        async def add_source(runtime: HttpDataBridgeRuntime) -> None:
            if runtime.matches_subentry(
                self.entry.subentries.get(runtime.subentry.subentry_id)
            ) and (entities := runtime.new_entities(build(runtime))):
                # Wait until addition completes before processing a subsequent edit.
                await platform.async_add_entities(
                    entities, config_subentry_id=runtime.subentry.subentry_id
                )

        self._platforms.append(add_source)
        for key, runtime in self.sources.items():
            if runtime.matches_subentry(self.entry.subentries.get(key)):
                add_entities(build(runtime), config_subentry_id=key)

    @callback
    def _schedule_retry(self) -> None:
        """Retry failed handovers without waiting for another configuration edit."""
        if self.closing or self._cancel_retry:
            return

        @callback
        def retry(_now: datetime) -> None:
            self._cancel_retry = None
            if not self.closing:
                self.entry.async_create_task(self.hass, self.async_sync(), "retry bridge sources")

        self._cancel_retry = async_call_later(self.hass, 10, retry)

    async def async_sync(self, *, reconcile_cloud: bool = False) -> None:
        """Commit local changes before waiting on any remote provider."""
        removed = []
        changed = set()
        async with self.lock:
            if self.closing:
                return
            for key, old in tuple(self.sources.items()):
                current = self.entry.subentries.get(key)
                if old.matches_subentry(current) and old.enabled == old.webhook_registered:
                    if old.entities_pending:
                        await self._async_add_source_entities(key)
                    continue

                # Fence late bodies, but leave the handler returning 503 while
                # draining disk writes. Never reload an older snapshot on edits.
                try:
                    await old.async_fence_and_flush()
                except (OSError, HomeAssistantError):
                    _LOGGER.warning("Snapshot flush failed, keeping live readings")
                if self.entry.subentries.get(key) is not old.subentry:
                    old.retire()
                    self._unregister(old)
                    del self.sources[key]
                    await old.async_remove_entities()
                    removed.append(old)
                    continue
                try:
                    await self._async_setup_source(old.subentry, replacing=old)
                except Exception:  # noqa: BLE001 - avoid exposing URLs
                    _LOGGER.warning("Bridge handover deferred, retrying in 10 seconds")
                    self._schedule_retry()
                    continue
                old.retire()
                await old.async_remove_entities(self.sources[key])
                await self._async_add_source_entities(key)
                changed.add(key)

            for key, source in tuple(self.entry.subentries.items()):
                if key not in self.sources and source.subentry_type == SUBENTRY_TYPE_SOURCE:
                    try:
                        await self._async_setup_source(source)
                    except Exception:  # noqa: BLE001 - avoid exposing URLs
                        _LOGGER.warning("Bridge source setup deferred, retrying in 10 seconds")
                        self._schedule_retry()
                        continue
                    await self._async_add_source_entities(key)
                    changed.add(key)

            pending = [
                runtime for key, runtime in self.sources.items()
                if reconcile_cloud or key in changed
            ]

        # Cleanup must follow any creation still in flight for this source.
        # Neither operation holds the manager lock needed by local senders.
        for old in removed:
            async with old.cloud_lock:
                await self._async_cleanup_removed_source(old.subentry)
        for runtime in pending:
            async with runtime.cloud_lock:
                if self.closing or self.sources.get(runtime.subentry.subentry_id) is not runtime:
                    continue
                runtime.cloud_pending = runtime.enabled and not runtime.local_only
                try:
                    await self._async_reconcile_cloudhook(runtime.subentry)
                except Exception:  # noqa: BLE001 - never log provider URLs
                    _LOGGER.warning("Cloud endpoint reconciliation deferred")
                finally:
                    runtime.cloud_pending = False

    async def _async_add_source_entities(self, key: str) -> None:
        if runtime := self.sources.get(key):
            pending = False
            for add_source in self._platforms:
                try:
                    await add_source(runtime)
                except Exception:  # noqa: BLE001 - isolate platform errors without logging payloads
                    # Keep other platforms and the handler live. On retry,
                    # new_entities skips mappings already attached to HA.
                    pending = True
                    _LOGGER.warning("Bridge entity setup deferred, retrying in 10 seconds")
                    self._schedule_retry()
            runtime.entities_pending = pending

    async def async_setup(self) -> None:
        """Load state and register all webhooks before starting Cloud work."""
        pending = {
            subentry.subentry_id: subentry
            for subentry in self.entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_SOURCE
        }
        self.starting.update(pending)
        try:
            for subentry_id, subentry in tuple(pending.items()):
                await self._async_setup_source(subentry)
                del pending[subentry_id]
        except (Exception, asyncio.CancelledError):
            self._retire_sources()
            # A later source must not leave earlier webhooks/listeners/storage
            # runtimes active when the parent entry fails setup. Otherwise a
            # retry can immediately fail on duplicate webhook registration.
            started = {
                subentry_id: runtime.subentry
                for subentry_id, runtime in self.sources.items()
            }
            # Include sources deleted before their runtime could be built.
            for subentry_id, subentry in (started | pending).items():
                try:
                    if runtime := self.sources.get(subentry_id):
                        await self._async_shutdown_source(runtime)
                    else:
                        self.starting.discard(subentry_id)
                        await self._async_cleanup_removed_source(subentry)
                except Exception:
                    _LOGGER.exception(
                        "Error rolling back HTTP Data Bridge source %s", subentry_id
                    )
            raise

    async def _async_setup_source(
        self, subentry: ConfigSubentry, *, replacing: HttpDataBridgeRuntime | None = None
    ) -> None:
        self.starting.add(subentry.subentry_id)
        try:
            await self._async_start_source(subentry, replacing)
        finally:
            self.starting.discard(subentry.subentry_id)

    async def _async_start_source(
        self, subentry: ConfigSubentry, replacing: HttpDataBridgeRuntime | None
    ) -> None:
        subentry_id = subentry.subentry_id
        if self.entry.subentries.get(subentry_id) is not subentry:
            await self._async_cleanup_removed_source(subentry)
            return

        runtime = HttpDataBridgeRuntime(self.hass, self.entry, subentry)
        try:
            if replacing is None:
                await runtime.async_load()
            else:
                runtime.cloud_lock = replacing.cloud_lock
                runtime.inherit_snapshot(replacing)
            current = self.entry.subentries.get(subentry_id)
            if current is not subentry:
                runtime.retire()
                await self._async_cleanup_removed_source(subentry)
                return

            if replacing is not None and replacing.webhook_id == runtime.webhook_id:
                self._unregister(replacing)
            if runtime.enabled and runtime.matches_subentry(current):
                self._register(runtime)
        except (Exception, asyncio.CancelledError):
            runtime.retire()
            # If registration failed after releasing the old URL, put back
            # its fenced handler so a sender can retry during recovery.
            if replacing is not None and replacing.enabled and not replacing.webhook_registered:
                self._register(replacing)
            raise

        if replacing is not None:
            self._unregister(replacing)
            if replacing.last_received is not None:
                runtime._schedule_checkpoint()
        # Live edits publish the webhook before entity platform setup completes.
        runtime.entities_pending = bool(self._platforms)
        self.sources[subentry_id] = runtime

    @callback
    def _register(self, runtime: HttpDataBridgeRuntime) -> None:
        webhook.async_register(
            self.hass, DOMAIN, runtime.title, runtime.webhook_id, self._handler_for(runtime),
            local_only=runtime.local_only, allowed_methods={"POST"},
        )
        runtime.webhook_registered = True

    def _same_webhook(self, subentry: ConfigSubentry, webhook_id: str) -> bool:
        return (
            self.entry.subentries.get(subentry.subentry_id) is subentry
            and subentry.data.get(CONF_WEBHOOK_ID) == webhook_id
        )

    def _update_cloudhook_url(
        self, subentry: ConfigSubentry, webhook_id: str,
        expected_url: str | None, url: str | None,
    ) -> None:
        """Apply a Cloud result to the current source, without replacing other edits."""
        if (
            not self._same_webhook(subentry, webhook_id)
            or subentry.data.get(CONF_CLOUDHOOK_URL) != expected_url
            or expected_url == url
        ):
            return

        data = dict(subentry.data)
        if url is None:
            data.pop(CONF_CLOUDHOOK_URL, None)
        else:
            data[CONF_CLOUDHOOK_URL] = url
        self.hass.config_entries.async_update_subentry(self.entry, subentry, data=data)

    async def _async_reconcile_cloudhook(self, subentry: ConfigSubentry) -> None:
        """Align the endpoint with committed settings."""
        webhook_id = str(subentry.data[CONF_WEBHOOK_ID])
        while self._same_webhook(subentry, webhook_id):
            data = dict(subentry.data)
            previous_url = data.get(CONF_CLOUDHOOK_URL)
            local_only = bool(data.get(CONF_LOCAL_ONLY, False))
            if local_only:
                # Leave the cleanup marker on failure. If deletion succeeds,
                # clear the dead URL even if another save made the source remote.
                if previous_url and await async_delete_cloudhook(self.hass, webhook_id):
                    if self.entry.subentries.get(subentry.subentry_id) is not subentry:
                        return
                    self._update_cloudhook_url(subentry, webhook_id, previous_url, None)
            elif data.get(CONF_ENABLED, True):
                _, url, created = await async_resolve_webhook_url(self.hass, data)
                if not self._same_webhook(subentry, webhook_id):
                    # Normal removal waits for this lock, but a switch to local
                    # or rotation can leave the late result outside its scope.
                    removed = self.entry.subentries.get(subentry.subentry_id) is not subentry
                    if created and (
                        not removed or cleanup_hook_id(self.hass, subentry.data) != webhook_id
                    ):
                        await async_cleanup_cloudhook(self.hass, webhook_id)
                    return
                if url:
                    self._update_cloudhook_url(subentry, webhook_id, previous_url, url)

            if local_only == bool(subentry.data.get(CONF_LOCAL_ONLY, False)):
                break
            # The mode changed during Cloud I/O. Use the result as metadata for
            # the next pass so a deleted URL is never reused as if it were live.

    def matches_configured_sources(self) -> bool:
        """Check for source edits made while parent setup was awaiting I/O."""
        configured = {
            subentry_id: subentry
            for subentry_id, subentry in self.entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_TYPE_SOURCE
        }
        return self.sources.keys() == configured.keys() and all(
            runtime.matches_subentry(configured[subentry_id])
            and runtime.enabled == runtime.webhook_registered
            for subentry_id, runtime in self.sources.items()
        )

    def _handler_for(self, runtime: HttpDataBridgeRuntime):
        """Build the Home Assistant webhook handler for one source."""

        async def _handle_webhook(
            _hass: HomeAssistant, _webhook_id: str, request: Request
        ) -> Response:
            return await async_handle_payload_request(runtime, request)

        return _handle_webhook

    @callback
    def _retire_sources(self) -> None:
        """Fence all handlers before any rollback or shutdown I/O can block."""
        for runtime in self.sources.values():
            runtime.retire()
            self._unregister(runtime)

    async def async_shutdown(self) -> None:
        """Stop ingress, then flush each source independently."""
        self.closing = True
        if self._cancel_retry:
            self._cancel_retry()
            self._cancel_retry = None
        self._retire_sources()
        for runtime in tuple(self.sources.values()):
            try:
                await self._async_shutdown_source(runtime)
            except Exception:
                _LOGGER.exception("Error closing a bridge source")

    def _unregister(self, runtime: HttpDataBridgeRuntime) -> None:
        if runtime.webhook_registered:
            webhook.async_unregister(self.hass, runtime.webhook_id)
            runtime.webhook_registered = False

    async def _async_shutdown_source(self, runtime: HttpDataBridgeRuntime) -> None:
        self._unregister(runtime)
        try:
            await runtime.async_shutdown()
        finally:
            # The observer takes over any later removal, including while a
            # different source is still being flushed during entry unload.
            self.sources.pop(runtime.subentry.subentry_id, None)
            await self._async_cleanup_removed_source(runtime.subentry)

    async def _async_cleanup_removed_source(
        self, subentry: ConfigSubentry
    ) -> None:
        """Remove a deleted source's Cloud hook and storage, even without a runtime."""
        data = subentry.data
        source_id = str(data[CONF_SOURCE_ID])
        if self.entry.subentries.get(subentry.subentry_id) is subentry or any(
            current.subentry_type == SUBENTRY_TYPE_SOURCE
            and str(current.data.get(CONF_SOURCE_ID)) == source_id
            for current in self.entry.subentries.values()
        ):
            return

        await async_cleanup_source(self.hass, data)


class HttpDataBridgeRuntime:
    """Own one push source's selected values and availability state."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        subentry: ConfigSubentry,
    ) -> None:
        """Initialize runtime data."""
        self.hass = hass
        self.entry = entry
        self.subentry = subentry
        # HA mutates ConfigSubentry in place before notifying listeners. The
        # registered handler and its entities must use the same configuration.
        self.config = subentry.data
        self.title = subentry.title
        self.source_id = str(subentry.data[CONF_SOURCE_ID])
        self.field_versions = self.config.get(CONF_FIELD_VERSIONS, {})
        self.units = {
            field[FIELD_PATH]: field.get(FIELD_UNIT)
            for field in self.config.get(CONF_FIELDS, [])
        }
        self.values: dict[str, JsonValue] = {}
        self.started_at = dt_util.utcnow()
        self.field_times: dict[str, datetime] = {}
        self.changed_at: dict[str, datetime] = {}
        self.last_received: datetime | None = None
        self.last_request: dict[str, Any] | None = None
        self.entities_pending = False
        self.webhook_registered = False
        self.cloud_lock = asyncio.Lock()
        self.cloud_pending = self.enabled and not self.local_only
        self._fenced = False
        self._retired = False
        self._checkpoint_scheduled = False
        self._entities: set[HttpDataBridgeEntity] = set()

        self._listeners: set[UpdateListener] = set()
        self._cancel_stale_timer: Callable[[], None] | None = None
        self._store = source_store(hass, self.source_id)

    def matches_subentry(self, subentry: ConfigSubentry | None) -> bool:
        """Check whether the runtime reflects the current non-Cloud settings."""
        if self._fenced or subentry is not self.subentry or self.title != subentry.title:
            return False
        keys = (self.config.keys() | subentry.data.keys()) - {CONF_CLOUDHOOK_URL}
        return all(self.config.get(key) == subentry.data.get(key) for key in keys)

    @property
    def enabled(self) -> bool:
        """Return whether this source should accept pushes."""
        return bool(self.config.get(CONF_ENABLED, True))

    @property
    def webhook_id(self) -> str:
        """Return the stable secret webhook id."""
        return str(self.config[CONF_WEBHOOK_ID])

    @property
    def local_only(self) -> bool:
        """Return whether the webhook only accepts local requests."""
        return bool(self.config.get(CONF_LOCAL_ONLY, False))

    @property
    def stale_after(self) -> int:
        """Return stale timeout in seconds; zero disables expiry."""
        value = self.config.get(CONF_STALE_AFTER, 0)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    @property
    def available(self) -> bool:
        """Return whether the source currently has fresh data."""
        if not self.enabled or self.last_received is None:
            return False

        stale_after = self.stale_after
        if stale_after <= 0:
            return True

        age = (dt_util.utcnow() - self.last_received).total_seconds()
        return age < stale_after

    def field_fresh(self, path: str) -> bool:
        """Retaining a value must never renew its freshness."""
        if not self.available or path not in self.values:
            return False
        at = self.field_times.get(path, self.last_received)
        return not self.stale_after or (dt_util.utcnow() - at).total_seconds() < self.stale_after

    @property
    def overdue(self) -> bool | None:
        """Allow one full grace period before the first receipt."""
        if not self.enabled or not self.stale_after:
            return None
        if self.last_received:
            return not self.available
        if (dt_util.utcnow() - self.started_at).total_seconds() >= self.stale_after:
            return True
        return None

    @callback
    def inherit_snapshot(self, previous: HttpDataBridgeRuntime) -> None:
        """Transfer only compatible live data. The store may lag the sender."""
        if previous.enabled and self.enabled:
            self.started_at = previous.started_at
        self.last_received = previous.last_received
        for path, value in previous.values.items():
            if path not in self.units or self.units[path] != previous.units[path]:
                continue
            if self.field_versions.get(path) != previous.field_versions.get(path):
                continue
            self.values[path] = value
            if path in previous.field_times:
                self.field_times[path] = previous.field_times[path]
            if path in previous.changed_at:
                self.changed_at[path] = previous.changed_at[path]
        self._schedule_stale_timer()

    async def async_load(self) -> None:
        """Load the last selected values from storage."""
        try:
            stored = await self._store.async_load()
        except (OSError, HomeAssistantError) as err:
            raise ConfigEntryNotReady("Could not read the bridge snapshot") from err
        if not isinstance(stored, dict):
            self._schedule_stale_timer()
            return

        self.last_received = _snapshot_time(stored.get("last_received"))
        stored_values = stored.get("values")
        if isinstance(stored_values, dict) and self.last_received is not None:
            versions = stored.get(CONF_FIELD_VERSIONS, {})
            units = stored.get("units")
            invalidated = set(self.config.get(CONF_LEGACY_INVALIDATED, ()))
            field_times = stored.get("field_times")
            changes = stored.get("changed_at")
            for path, value in stored_values.items():
                if path not in self.units:
                    continue
                if not isinstance(versions, dict) or versions.get(path) != self.field_versions.get(path):
                    continue
                if "units" not in stored:
                    # Versioned snapshots always include units. Missing metadata
                    # here indicates damage, not a pre-upgrade snapshot.
                    if CONF_FIELD_VERSIONS in stored or path in invalidated:
                        continue
                elif not isinstance(units, dict) or path not in units or units[path] != self.units[path]:
                    continue

                # Only legacy snapshots lack per-field receipt times. Never
                # renew a damaged field's freshness from another field's POST.
                received = self.last_received
                if "field_times" in stored or "units" in stored:
                    if not isinstance(field_times, dict):
                        continue
                    received = _snapshot_time(field_times.get(path))
                    if received is None:
                        continue
                changed = _snapshot_time(changes.get(path)) if isinstance(changes, dict) else None
                self.values[path] = value
                self.field_times[path] = received
                self.changed_at[path] = changed or received

            if stored_values.keys() != self.values.keys():
                self._schedule_checkpoint()

        self._schedule_stale_timer()

    def evaluate_payload(
        self, payload: JsonValue
    ) -> tuple[dict[str, JsonValue], dict[str, str]]:
        """Evaluate a snapshot without changing any source state."""
        new_values: dict[str, JsonValue] = {}
        fields = self.config.get(CONF_FIELDS, [])
        unmatched: dict[str, str] = {}
        for index, field in enumerate(fields):
            path = str(field[FIELD_PATH])
            try:
                value = get_by_pointer(payload, path)
            except KeyError:
                if self.config.get("partial") and path in self.values:
                    new_values[path] = self.values[path]
                    unmatched[str(index)] = "retained"
                else:
                    unmatched[str(index)] = "missing"
                continue

            if problem := mapping_value_problem(field, value):
                unmatched[str(index)] = problem

            if isinstance(value, (dict, list)) and not bool(
                field.get(FIELD_STORE_IN_ATTRIBUTE, False)
            ):
                continue
            new_values[path] = value

        return new_values, unmatched

    async def async_accept_payload(self, payload: JsonValue) -> bool:
        """Commit a snapshot only if the handler still owns the source."""
        # Reading the body can span a removal, reload or configuration change.
        # Keep the ownership check and the in-memory commit in one loop turn.
        if not self.enabled or not self.matches_subentry(
            self.entry.subentries.get(self.subentry.subentry_id)
        ):
            return False
        fields = self.config.get(CONF_FIELDS, [])
        values, unmatched = self.evaluate_payload(payload)
        now = dt_util.utcnow()
        retained = {
            fields[int(i)][FIELD_PATH] for i, reason in unmatched.items() if reason == "retained"
        }
        self.field_times = {
            path: self.field_times.get(path, self.last_received or now) if path in retained else now
            for path in values
        }
        self.changed_at = {
            path: self.changed_at.get(path, now)
            if path in self.values and same_json(self.values[path], value) else now
            for path, value in values.items()
        }
        self.values = values
        self.last_received = now
        matched = len(fields) - len(unmatched)
        self.last_request = {
            "at": self.last_received.isoformat(),
            "result": "no_matches" if not matched else "partial" if unmatched else "applied",
            "applied": matched,
            "total": len(fields),
            "retained": len(retained),
            "unmatched": unmatched,
        }
        warnings = {
            str(i): warning
            for i, field in enumerate(fields)
            if str(i) not in unmatched
            and (warning := reserved_state_warning(field, values[field[FIELD_PATH]]))
        }
        if warnings:
            self.last_request["warnings"] = warnings
        self._schedule_checkpoint()
        self._schedule_stale_timer()
        self._notify_listeners()
        return True

    def _schedule_checkpoint(self) -> None:
        """Save the latest snapshot within one interval of the first dirty write."""
        if self._checkpoint_scheduled or self._fenced:
            return
        self._checkpoint_scheduled = True
        self._store.async_delay_save(self._checkpoint_payload, STORAGE_SAVE_DELAY)

    def _checkpoint_payload(self) -> dict[str, Any]:
        """Let the next push schedule another write as serialization begins."""
        self._checkpoint_scheduled = False
        return self._storage_payload()

    def record_rejection(self, reason: str) -> None:
        """Record only the timing and fixed validation reason of a rejection."""
        if self._fenced:
            return
        self.last_request = {
            "at": dt_util.utcnow().isoformat(),
            "result": "rejected",
            "reason": reason,
        }

    def _storage_payload(self) -> dict[str, Any]:
        """Return the minimal data persisted for this source."""
        return {
            "values": self.values,
            CONF_FIELD_VERSIONS: self.field_versions,
            "units": {path: self.units[path] for path in self.values},
            "field_times": {path: at.isoformat() for path, at in self.field_times.items()},
            "changed_at": {path: at.isoformat() for path, at in self.changed_at.items()},
            "last_received": (
                self.last_received.isoformat() if self.last_received is not None else None
            ),
        }

    @callback
    def async_add_listener(self, listener: UpdateListener) -> Callable[[], None]:
        """Subscribe to payload/availability changes."""
        self._listeners.add(listener)

        @callback
        def _remove() -> None:
            self._listeners.discard(listener)

        return _remove

    @callback
    def track_entity(self, entity: HttpDataBridgeEntity, listener: UpdateListener) -> Callable[[], None]:
        """Keep entity ownership and its subscription together."""
        self._entities.add(entity)
        unsubscribe = self.async_add_listener(listener)

        @callback
        def detach() -> None:
            unsubscribe()
            self._entities.discard(entity)

        return detach

    def new_entities(self, candidates: list[Entity]) -> list[Entity]:
        """Exclude entities transferred from a previous runtime."""
        active = {entity.unique_id for entity in self._entities}
        return [entity for entity in candidates if entity.unique_id not in active]

    async def async_remove_entities(self, replacement: HttpDataBridgeRuntime | None = None) -> None:
        """Keep unchanged entities live across source edits, including diagnostics."""
        fields = {}
        if replacement is not None:
            fields = {f[FIELD_PATH]: f for f in replacement.config.get(CONF_FIELDS, [])}
            if self.title != replacement.title:
                registry = dr.async_get(self.hass)
                for device in dr.async_entries_for_config_entry(registry, self.entry.entry_id):
                    if (DOMAIN, self.source_id) in device.identifiers:
                        registry.async_update_device(device.id, name=replacement.title)
        for entity in tuple(self._entities):
            if replacement is not None and entity.can_transfer(fields):
                entity.transfer(replacement, fields)
            else:
                await entity.async_remove(force_remove=True)

    @callback
    def retire(self) -> None:
        """Fence outstanding requests before yielding to a writer or cleanup."""
        self._fenced = True
        self._retired = True
        if self._cancel_stale_timer is not None:
            self._cancel_stale_timer()
            self._cancel_stale_timer = None

    async def async_shutdown(self) -> None:
        """Stop all timers and drain the store."""
        self.retire()
        await self.async_fence_and_flush()

    async def async_fence_and_flush(self) -> None:
        """Block writes but keep expiring live entities until handover succeeds."""
        self._fenced = True
        if self.last_received is not None or self.values or self._checkpoint_scheduled:
            await self._store.async_save(self._storage_payload())
            self._checkpoint_scheduled = False

    @callback
    def _notify_listeners(self) -> None:
        """Notify entity listeners."""
        for listener in tuple(self._listeners):
            listener()

    @callback
    def _schedule_stale_timer(self) -> None:
        """Schedule the exact point at which the source becomes stale."""
        if self._cancel_stale_timer is not None:
            self._cancel_stale_timer()
            self._cancel_stale_timer = None

        if not self.enabled or self.stale_after <= 0 or self._retired:
            return

        now = dt_util.utcnow()
        times = {self.last_received or self.started_at}
        # Retained values can still have earlier deadlines after partial mode is turned off.
        times.update(self.field_times.values())
        delays = (self.stale_after - (now - at).total_seconds() for at in times)
        remaining = min((delay for delay in delays if delay > 0), default=None)
        if remaining is None:
            return

        self._cancel_stale_timer = async_call_later(
            self.hass,
            remaining,
            self._async_stale,
        )

    @callback
    def _async_stale(self, _now: datetime) -> None:
        """Notify entities when the source becomes stale."""
        self._cancel_stale_timer = None
        if self._retired:
            return
        # The monotonic callback can fire before the wall-clock deadline.
        self._schedule_stale_timer()
        self._notify_listeners()
