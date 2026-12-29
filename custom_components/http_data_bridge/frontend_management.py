"""In-panel source management for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
import json
from time import monotonic
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from aiohttp.web import Request, Response, json_response
import voluptuous as vol

from homeassistant.components import webhook, websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .cleanup import async_cleanup_cloudhook
from .const import (
    CONF_CLOUDHOOK_URL,
    CONF_ENABLED,
    CONF_FIELD_SHAPES,
    CONF_FIELDS,
    CONF_LOCAL_ONLY,
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_STALE_AFTER,
    CONF_WEBHOOK_ID,
    DOMAIN,
    FIELD_NAME,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_PRESET,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    MAX_PAYLOAD_BYTES,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
    SUBENTRY_TYPE_SOURCE,
)
from .examples import field_shape, mapped_sample_json, sender_example
from .helpers import (
    IntegerOutOfRange,
    JsonValue,
    converted_value,
    get_by_pointer,
    iter_json_nodes,
    json_kind,
    mapping_value_is_available,
    mapping_value_problem,
    parse_json,
    pointer_to_label,
    reserved_state_warning,
    sample_display,
    source_revision,
    suggested_names,
    timestamp_value,
    update_field_versions,
    validate_stale_after,
)
from .presets import apply_conversion, apply_preset
from .webhooks import (
    PayloadValidationError,
    async_read_json_payload,
    async_resolve_webhook_url,
    payload_error_response,
)

_DRAFTS_KEY = "frontend_management_drafts"
_DRAFT_TTL_SECONDS = 15 * 60
_UNSET = object()
_SOURCE_CHANGED = "This source changed in another session. Review your edits against the current configuration."
_SAVE_FAILED = "Could not save this source. Check the settings and retry."


@dataclass
class FrontendDraft:
    """Transient sample/capture state used by the management panel."""

    draft_id: str
    sample: JsonValue | None = None
    sample_available: bool = False
    capture_webhook_id: str | None = None
    capture_cloudhook_url: str | None = None
    capture_url: str | None = None
    capture_registered: bool = False
    capture_error: str | None = None
    cancel_expiry: Callable[[], None] | None = None
    expires_at: str = ""
    deadline: float = 0
    nodes: list[dict[str, Any]] | None = None
    save_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def expiry(self) -> dict[str, str | float]:
        """Keep the original timestamp and a countdown independent of wall clocks."""
        return {"expires_at": self.expires_at, "expires_in": max(0.0, self.deadline - monotonic())}

    def metadata(self) -> dict[str, Any]:
        """Build the mapping tree only once, regardless of polling or retries."""
        if self.nodes is None:
            self.nodes = _sample_nodes(self.sample)
        return {
            "draft_id": self.draft_id, **self.expiry(), "nodes": self.nodes,
        }


@dataclass(frozen=True)
class SaveReceipt:
    """Short-lived proof of a commit, with no sample, fields or URL."""

    fingerprint: str
    source_id: str
    revision: str
    expires: float


def _receipts(hass: HomeAssistant) -> dict[str, SaveReceipt]:
    receipts: dict[str, SaveReceipt] = hass.data.setdefault(DOMAIN, {}).setdefault(
        "save_receipts", {}
    )
    now = hass.loop.time()
    for key in list(receipts):
        if receipts[key].expires <= now:
            del receipts[key]
    return receipts


def _save_fingerprint(msg: dict[str, Any]) -> str:
    return source_revision("save", {k: v for k, v in msg.items() if k != "id"})


def _parent_entry(hass: HomeAssistant) -> ConfigEntry | None:
    """Return the single configured parent entry defensively."""
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        return None
    return next((item for item in entries if item.version >= 2), entries[0])


def _drafts(hass: HomeAssistant) -> dict[str, FrontendDraft]:
    """Return the in-memory management draft registry."""
    return hass.data.setdefault(DOMAIN, {}).setdefault(_DRAFTS_KEY, {})


def _source_by_id(entry: ConfigEntry, source_id: str) -> ConfigSubentry | None:
    """Find one push-source subentry by its stable source id."""
    return next(
        (
            subentry
            for subentry in entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_TYPE_SOURCE
            and str(subentry.data.get(CONF_SOURCE_ID, "")) == source_id
        ),
        None,
    )


def _requires_attribute_storage(value: JsonValue) -> bool:
    """Return whether a value cannot be represented as a normal sensor state."""
    return not mapping_value_is_available({FIELD_PLATFORM: PLATFORM_SENSOR}, value)


def _sample_nodes(sample: JsonValue) -> list[dict[str, Any]]:
    """Serialize sample-node metadata without duplicating large container values."""
    nodes: list[dict[str, Any]] = []
    fields = dict(iter_json_nodes(sample))
    names = suggested_names(fields)
    for path, value in fields.items():
        is_boolean = isinstance(value, bool)
        is_number = isinstance(value, (int, float)) and not is_boolean
        formats = []
        negative_text = False
        if isinstance(value, str):
            if value.casefold() in ("on", "off"):
                formats.append("on_off")
            elif value.casefold() in ("true", "false"):
                formats.append("true_false")
            else:
                # The preview may be shortened. Check the original text with
                # the same conversion that will run on incoming requests.
                number = converted_value({"conversion": "number"}, value)
                if isinstance(number, (int, float)):
                    formats.append("number")
                    negative_text = number < 0
        elif isinstance(value, int) and not is_boolean and value in (0, 1):
            formats.append("zero_one")
        nodes.append(
            {
                "path": path,
                "label": pointer_to_label(path),
                "preview": sample_display(value),
                "suggested_name": names[path],
                **({"truncated": True} if isinstance(value, str) and len(value) > 80 else {}),
                "kind": json_kind(value),
                "is_boolean": is_boolean,
                **({"validConversions": formats} if formats else {}),
                **({"negative_number": True} if negative_text else {}),
                **({"timestamp": True} if timestamp_value(value) else {}),
                **({"reserved_state": True} if reserved_state_warning({FIELD_PLATFORM: PLATFORM_SENSOR}, value) else {}),
                "is_number": is_number,
                "requires_attribute": _requires_attribute_storage(value),
            }
        )
    return nodes


@asynccontextmanager
async def _new_draft(
    hass: HomeAssistant, sample: JsonValue | object = _UNSET
) -> AsyncIterator[FrontendDraft]:
    """Keep the draft only if setup and the initial reply both succeed."""
    draft_id = uuid4().hex
    draft = FrontendDraft(
        draft_id=draft_id,
        sample=None if sample is _UNSET else sample,
        sample_available=sample is not _UNSET,
    )
    _drafts(hass)[draft_id] = draft
    try:
        _renew_draft(hass, draft)
        yield draft
    except (Exception, asyncio.CancelledError):
        await async_delete_management_draft(hass, draft_id)
        raise


def _renew_draft(hass: HomeAssistant, draft: FrontendDraft) -> None:
    """Only explicit admin activity extends a mapping session."""
    if draft.cancel_expiry:
        draft.cancel_expiry()
    draft.deadline = monotonic() + _DRAFT_TTL_SECONDS
    draft.expires_at = (
        dt_util.utcnow() + timedelta(seconds=_DRAFT_TTL_SECONDS)
    ).isoformat()

    @callback
    def _expire(_now: Any) -> None:
        if _drafts(hass).get(draft.draft_id) is not draft:
            return
        draft.cancel_expiry = None
        hass.async_create_task(
            async_delete_management_draft(hass, draft.draft_id),
            "expire HTTP Data Bridge frontend draft",
        )

    draft.cancel_expiry = async_call_later(hass, _DRAFT_TTL_SECONDS, _expire)


async def async_delete_management_draft(hass: HomeAssistant, draft_id: str) -> None:
    """Remove one temporary draft and any capture endpoints it owns."""
    draft = _drafts(hass).pop(draft_id, None)
    if draft is None:
        return

    if draft.cancel_expiry is not None:
        draft.cancel_expiry()
        draft.cancel_expiry = None

    if draft.capture_registered and draft.capture_webhook_id:
        webhook.async_unregister(hass, draft.capture_webhook_id)
        draft.capture_registered = False

    if draft.capture_cloudhook_url and draft.capture_webhook_id:
        await async_cleanup_cloudhook(hass, draft.capture_webhook_id)


async def async_cleanup_management_drafts(hass: HomeAssistant) -> None:
    """Clean all temporary panel drafts, for example when the integration is removed."""
    _receipts(hass).clear()
    for draft_id in tuple(_drafts(hass)):
        await async_delete_management_draft(hass, draft_id)


def _validate_name(value: Any) -> str:
    """Validate and normalize a source/entity name."""
    name = str(value).strip()
    if not name:
        raise ValueError("A name is required")
    return name


def _update_mappings(
    old_fields: list[dict[str, Any]],
    old_shapes: dict[str, list[str]],
    raw_fields: list[Any],
    removed: list[str],
    sample: JsonValue | object = _UNSET,
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Apply explicit edits, keeping all other mappings even if absent in a draft."""
    fields = {field[FIELD_PATH]: field for field in old_fields}
    shapes = dict(old_shapes)
    if not set(removed) <= fields.keys():
        raise ValueError("A mapping selected for removal is no longer configured")
    for path in removed:
        fields.pop(path, None)
        shapes.pop(path, None)
    seen_paths: set[str] = set()
    for raw_field in raw_fields:
        if not isinstance(raw_field, dict):
            raise TypeError("Invalid field mapping")

        path = str(raw_field.get(FIELD_PATH, ""))
        if path in seen_paths or path in removed:
            raise ValueError(
                f"The JSON path {pointer_to_label(path)} is selected more than once"
            )
        seen_paths.add(path)

        old = fields.get(path)
        value = _UNSET
        if sample is not _UNSET:
            try:
                value = get_by_pointer(sample, path)
            except KeyError:
                pass

        name = _validate_name(raw_field.get(FIELD_NAME, ""))
        platform = str(raw_field.get(FIELD_PLATFORM, ""))
        if platform not in (PLATFORM_SENSOR, PLATFORM_BINARY_SENSOR):
            raise ValueError(f"Unsupported entity type for {pointer_to_label(path)}")

        field: dict[str, Any] = {
            FIELD_PATH: path,
            FIELD_NAME: name,
            FIELD_PLATFORM: platform,
        }

        if platform == PLATFORM_SENSOR:
            store_in_attribute = bool(raw_field.get(FIELD_STORE_IN_ATTRIBUTE, False))
            unit = str(raw_field.get(FIELD_UNIT, "")).strip()
            if store_in_attribute:
                field[FIELD_STORE_IN_ATTRIBUTE] = True
            if unit:
                if store_in_attribute:
                    raise ValueError("Attribute-backed sensors cannot have a unit of measurement")
                field[FIELD_UNIT] = unit

        apply_preset(field, str(raw_field.get(FIELD_PRESET, "")))
        apply_conversion(field, str(raw_field.get("conversion", "")))
        same_type = bool(old) and (
            (old[FIELD_PLATFORM], bool(old.get(FIELD_STORE_IN_ATTRIBUTE)))
            == (platform, bool(field.get(FIELD_STORE_IN_ATTRIBUTE)))
        )
        unit_changed = any(
            field.get(key) != (old or {}).get(key) for key in (FIELD_UNIT, FIELD_PRESET)
        )
        problem = mapping_value_problem(field, value) if value is not _UNSET else None
        if not same_type and value is _UNSET:
            raise ValueError(f"Provide an example containing {pointer_to_label(path)} to add it or change its type")
        if problem and (
            not same_type or (unit_changed and field.get(FIELD_UNIT))
            or field.get("conversion") != (old or {}).get("conversion")
            or field.get(FIELD_PRESET) == "timestamp" and unit_changed
        ):
            raise ValueError(f"The example value at {pointer_to_label(path)} cannot be used with this entity type or unit")
        if unit_changed and field.get(FIELD_UNIT) and value is _UNSET:
            known_number = shapes.get(path, [None])[-1] == "number" or bool(old and old.get(FIELD_UNIT))
            if not known_number and field.get("conversion") != "number":
                raise ValueError("Provide a numeric example before adding a unit to this sensor")

        fields[path] = field
        if value is not _UNSET and not problem:
            shapes[path] = field_shape(sample, path)

    return list(fields.values()), shapes


def _cleanup_removed_entities(
    hass: HomeAssistant,
    source_id: str,
    old_fields: list[dict[str, Any]],
    new_fields: list[dict[str, Any]],
) -> None:
    """Remove registry entries for mappings deleted or moved to another platform."""
    registry = er.async_get(hass)
    new_by_path = {
        str(field[FIELD_PATH]): str(field[FIELD_PLATFORM]) for field in new_fields
    }

    for old_field in old_fields:
        path = str(old_field[FIELD_PATH])
        old_platform = str(old_field[FIELD_PLATFORM])
        if new_by_path.get(path) == old_platform:
            continue

        unique_id = f"{source_id}:{path}"
        if entity_id := registry.async_get_entity_id(old_platform, DOMAIN, unique_id):
            registry.async_remove(entity_id)


async def _prepare_endpoint(
    hass: HomeAssistant,
    data: dict[str, Any],
) -> tuple[str, bool]:
    """Resolve the initial URL and remember any newly created cloudhook."""
    url, cloudhook_url, created = await async_resolve_webhook_url(
        hass, data, create_cloudhook=data.get(CONF_ENABLED, True)
    )
    if cloudhook_url:
        data[CONF_CLOUDHOOK_URL] = cloudhook_url
    return url, created


async def _capture_handler(
    hass: HomeAssistant, draft_id: str, request: Request
) -> Response:
    """Capture the first valid JSON request into a frontend draft."""
    draft = _drafts(hass).get(draft_id)
    if draft is None:
        return json_response({"ok": False, "error": "capture_expired"}, status=410)

    try:
        sample = await async_read_json_payload(request, preserve_numbers=True)
    except PayloadValidationError as err:
        if not draft.sample_available:
            draft.capture_error = err.error
        return payload_error_response(err)

    if _drafts(hass).get(draft_id) is not draft:
        return json_response({"ok": False, "error": "capture_expired"}, status=410)
    if draft.sample_available:
        return json_response({"ok": False, "error": "already_captured"}, status=409)
    draft.sample = sample
    draft.sample_available = True
    _renew_draft(hass, draft)
    return json_response(
        {"ok": True, "captured": True, "fields": len(draft.metadata()["nodes"])}
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/prepare_sample",
        vol.Required("sample_payload"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_prepare_sample(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Parse pasted JSON and create a short-lived mapping draft."""
    raw = str(msg["sample_payload"])
    try:
        if len(raw.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            connection.send_error(msg["id"], "payload_too_large", "Payload exceeds 256 KiB")
            return
        sample = parse_json(raw, preserve_numbers=True)
    except IntegerOutOfRange as err:
        connection.send_error(msg["id"], "integer_out_of_range", str(err))
        return
    except (json.JSONDecodeError, ValueError, UnicodeDecodeError, RecursionError):
        connection.send_error(msg["id"], "invalid_json", "Enter valid JSON")
        return

    async with _new_draft(hass, sample) as draft:
        connection.send_result(msg["id"], draft.metadata())


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/capture/start",
        vol.Required("local_only"): bool,
        vol.Optional("source_name", default="Push source"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_capture_start(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create a temporary endpoint that captures one real JSON request."""
    capture_webhook_id = webhook.async_generate_id()
    local_only = bool(msg["local_only"])
    source_name = str(msg.get("source_name", "Push source")).strip() or "Push source"

    async def _handle(
        _hass: HomeAssistant, _webhook_id: str, request: Request
    ) -> Response:
        return await _capture_handler(hass, draft.draft_id, request)

    async with _new_draft(hass) as draft:
        draft.capture_webhook_id = capture_webhook_id
        webhook.async_register(
            hass,
            DOMAIN,
            f"{source_name} panel setup capture",
            capture_webhook_id,
            _handle,
            local_only=local_only,
            allowed_methods={"POST"},
        )
        draft.capture_registered = True

        url, cloudhook_url, _created = await async_resolve_webhook_url(
            hass,
            {
                CONF_WEBHOOK_ID: capture_webhook_id,
                CONF_LOCAL_ONLY: local_only,
            },
        )
        if _drafts(hass).get(draft.draft_id) is not draft:
            if cloudhook_url:
                await async_cleanup_cloudhook(hass, capture_webhook_id)
            connection.send_error(msg["id"], "not_found", "Capture session expired")
            return
        draft.capture_url = url
        draft.capture_cloudhook_url = cloudhook_url
        connection.send_result(
            msg["id"],
            {
                "draft_id": draft.draft_id,
                **draft.expiry(),
                "capture_url": url,
                "endpoint_kind": "local" if local_only else "cloud" if cloudhook_url else "home_assistant",
            },
        )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/capture/status",
        vol.Required("draft_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_capture_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return whether a live-capture draft has received valid JSON."""
    draft = _drafts(hass).get(str(msg["draft_id"]))
    if draft is None:
        connection.send_error(msg["id"], "not_found", "Capture session expired")
        return

    if not draft.sample_available:
        connection.send_result(
            msg["id"], {
                "captured": False, "rejection": draft.capture_error,
                **draft.expiry(),
            }
        )
        return

    connection.send_result(
        msg["id"],
        {"captured": True, **draft.metadata()},
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/draft/value",
        vol.Required("draft_id"): str,
        vol.Required("path"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_draft_value(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Expand one text preview on demand, while the example still exists."""
    draft = _drafts(hass).get(msg["draft_id"])
    if draft is None or not draft.sample_available:
        connection.send_error(msg["id"], "not_found", "Example expired")
        return
    try:
        value = get_by_pointer(draft.sample, msg["path"])
    except KeyError:
        value = None
    if not isinstance(value, str):
        connection.send_error(msg["id"], "not_found", "Text field not found")
        return
    connection.send_result(msg["id"], {"value": value})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/draft/renew",
        vol.Required("draft_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_draft_renew(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Give an active editor more time without keeping idle captures alive."""
    draft = _drafts(hass).get(msg["draft_id"])
    if draft is None or not draft.sample_available:
        connection.send_error(msg["id"], "not_found", "Example expired")
        return
    _renew_draft(hass, draft)
    connection.send_result(msg["id"], draft.expiry())


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/draft/cancel",
        vol.Required("draft_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_draft_cancel(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Cancel a pasted/live setup draft and clean its temporary endpoints."""
    await async_delete_management_draft(hass, str(msg["draft_id"]))
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/save",
        vol.Optional("source_id"): str,
        vol.Optional("revision"): str,
        vol.Required("name"): str,
        vol.Required("enabled"): bool,
        vol.Required("local_only"): bool,
        vol.Required("stale_after"): vol.Any(int, str),
        vol.Optional("partial"): bool,
        vol.Optional("changes_only"): bool,
        vol.Optional("rotate"): bool,
        vol.Required("replace_mappings"): bool,
        vol.Optional("draft_id"): str,
        vol.Optional("fields", default=[]): list,
        vol.Optional("remove_paths", default=[]): [str],
        vol.Optional("use_sample_values", default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_source_save(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create or edit a push source directly from the management panel."""
    draft_id = msg.get("draft_id")
    if not draft_id:
        await _async_save(hass, connection, msg)
        return

    # Reserve the draft before any endpoint I/O. A retry that waited for the
    # first commit can acknowledge it without creating another webhook.
    if draft := _drafts(hass).get(draft_id):
        async with draft.save_lock:
            if _drafts(hass).get(draft_id) is draft:
                await _async_save(hass, connection, msg)
                return

    receipt = _receipts(hass).get(draft_id)
    if not receipt:
        connection.send_error(
            msg["id"], "sample_required", "Example expired. Provide another to continue."
        )
        return
    entry = _parent_entry(hass)
    source = _source_by_id(entry, receipt.source_id) if entry else None
    if (
        source is None or receipt.fingerprint != _save_fingerprint(msg)
        or receipt.revision != source_revision(source.title, source.data)
    ):
        connection.send_error(msg["id"], "source_changed", _SOURCE_CHANGED)
        return
    data = dict(source.data)
    url, _, _ = await async_resolve_webhook_url(hass, data, create_cloudhook=False)
    result = {
        "source_id": receipt.source_id, "webhook_url": url,
        "url_provisional": not data.get(CONF_LOCAL_ONLY) and not data.get(CONF_CLOUDHOOK_URL),
        "created": not msg.get("source_id"), "revision": receipt.revision,
        "example": sender_example(data[CONF_FIELDS], data.get(CONF_FIELD_SHAPES, {})),
    }
    if msg["use_sample_values"]:
        result["sample_warning"] = "Already saved. Private setup values have been discarded."
    connection.send_result(msg["id"], result)


async def _async_save(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Validate and commit once. Check all ownership again after awaited work."""
    entry = _parent_entry(hass)
    if entry is None:
        connection.send_error(
            msg["id"], "not_found", "HTTP Data Bridge is not configured"
        )
        return

    try:
        name = _validate_name(msg["name"])
        stale_after = validate_stale_after(msg["stale_after"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
        return

    source_id_arg = str(msg.get("source_id", "")).strip()
    old_subentry = _source_by_id(entry, source_id_arg) if source_id_arg else None
    if source_id_arg and old_subentry is None:
        connection.send_error(msg["id"], "not_found", "Source not found")
        return
    expected_revision = msg.get("revision")
    if old_subentry and expected_revision != source_revision(old_subentry.title, old_subentry.data):
        connection.send_error(msg["id"], "source_changed", _SOURCE_CHANGED)
        return

    old_fields = list(old_subentry.data.get(CONF_FIELDS, [])) if old_subentry else []
    old_shapes = dict(old_subentry.data.get(CONF_FIELD_SHAPES, {})) if old_subentry else {}
    draft: FrontendDraft | None = None
    if old_subentry is None or msg["replace_mappings"]:
        draft_id = str(msg.get("draft_id", ""))
        draft = _drafts(hass).get(draft_id)
        if draft is None or not draft.sample_available:
            connection.send_error(
                msg["id"],
                "sample_required",
                "The setup example is missing or expired. Use another example to continue.",
            )
            return
    try:
        fields, shapes = _update_mappings(
            old_fields, old_shapes, msg["fields"], msg["remove_paths"],
            draft.sample if draft is not None else _UNSET,
        )
        if old_subentry is None and not fields:
            raise ValueError("Select at least one value")
    except (TypeError, ValueError) as err:
        connection.send_error(msg["id"], "invalid_mapping", str(err))
        return

    enabled = bool(msg["enabled"])
    local_only = bool(msg["local_only"])
    created_cloudhook = False
    sample_fields = {}
    if draft is not None and msg["use_sample_values"]:
        private_json = mapped_sample_json(draft.sample, fields)
        sample_fields = (
            {"sample_json": private_json} if private_json is not None
            else {"sample_warning": "The selected values did not fit. This example uses sample values instead."}
        )

    options = {key: msg[key] for key in ("partial", "changes_only") if key in msg}
    if old_subentry is None:
        source_id = uuid4().hex
        webhook_id = webhook.async_generate_id()
        data: dict[str, Any] = {
            **options,
            CONF_SOURCE_NAME: name,
            CONF_SOURCE_ID: source_id,
            CONF_WEBHOOK_ID: webhook_id,
            CONF_STALE_AFTER: stale_after,
            CONF_LOCAL_ONLY: local_only,
            CONF_ENABLED: enabled,
            CONF_FIELDS: fields,
            CONF_FIELD_SHAPES: shapes,
        }
        try:
            webhook_url, created_cloudhook = await _prepare_endpoint(hass, data)
            if (
                _parent_entry(hass) is not entry or draft is None
                or _drafts(hass).get(draft.draft_id) is not draft
            ):
                if created_cloudhook:
                    await async_cleanup_cloudhook(hass, webhook_id)
                connection.send_error(msg["id"], "sample_required", "Example expired")
                return
            subentry = ConfigSubentry(
                data=MappingProxyType(data),
                subentry_type=SUBENTRY_TYPE_SOURCE,
                title=name,
                unique_id=None,
            )
            if not hass.config_entries.async_add_subentry(entry, subentry):
                raise ValueError("Home Assistant rejected the new source")
        except Exception:  # noqa: BLE001 - undo any creation without exposing provider URLs
            if created_cloudhook:
                await async_cleanup_cloudhook(hass, webhook_id)
            connection.send_error(msg["id"], "save_failed", _SAVE_FAILED)
            return
    else:
        source_id = str(old_subentry.data[CONF_SOURCE_ID])
        webhook_id = str(old_subentry.data[CONF_WEBHOOK_ID])
        data = dict(old_subentry.data)
        data.update(options)
        if msg.get("rotate"):
            webhook_id = webhook.async_generate_id()
            data.pop(CONF_CLOUDHOOK_URL, None)
        data.update(
            {
                CONF_SOURCE_NAME: name,
                CONF_SOURCE_ID: source_id,
                CONF_WEBHOOK_ID: webhook_id,
                CONF_STALE_AFTER: stale_after,
                CONF_LOCAL_ONLY: local_only,
                CONF_ENABLED: enabled,
                CONF_FIELDS: fields,
                CONF_FIELD_SHAPES: shapes,
            }
        )
        update_field_versions(old_subentry.data, data)
        try:
            # The manager owns endpoint transitions for an existing source. Do not
            # delete or create a Cloud endpoint while its old handler is serving.
            webhook_url, _cloudhook_url, _created = await async_resolve_webhook_url(
                hass, data, create_cloudhook=False
            )
            # Compare immediately before the write, with no await in between.
            if (
                _parent_entry(hass) is not entry
                or entry.subentries.get(old_subentry.subentry_id) is not old_subentry
            ):
                connection.send_error(msg["id"], "not_found", "Source not found")
                return
            if draft is not None and _drafts(hass).get(draft.draft_id) is not draft:
                connection.send_error(msg["id"], "sample_required", "Example expired")
                return
            if expected_revision != source_revision(old_subentry.title, old_subentry.data):
                connection.send_error(msg["id"], "source_changed", _SOURCE_CHANGED)
                return
            # Cloud metadata does not change the edit revision.
            if not msg.get("rotate") and (current_url := old_subentry.data.get(CONF_CLOUDHOOK_URL)):
                data[CONF_CLOUDHOOK_URL] = current_url
            else:
                data.pop(CONF_CLOUDHOOK_URL, None)
            hass.config_entries.async_update_subentry(
                entry,
                old_subentry,
                title=name,
                data=data,
            )
        except Exception:  # noqa: BLE001 - omit provider and registry details from replies
            connection.send_error(msg["id"], "save_failed", _SAVE_FAILED)
            return

        _cleanup_removed_entities(hass, source_id, old_fields, fields)

    revision = source_revision(name, data)
    if draft is not None:
        receipts = _receipts(hass)
        if len(receipts) >= 100:
            del receipts[next(iter(receipts))]
        receipts[draft.draft_id] = SaveReceipt(
            _save_fingerprint(msg), source_id, revision, hass.loop.time() + _DRAFT_TTL_SECONDS
        )
    try:
        connection.send_result(
            msg["id"],
            {
                "source_id": source_id,
                "webhook_url": webhook_url,
                "url_provisional": not local_only and not data.get(CONF_CLOUDHOOK_URL),
                "created": old_subentry is None,
                "revision": revision,
                "example": sender_example(fields, shapes),
                **sample_fields,
            },
        )
    finally:
        # A disconnected client must not leave the committed draft reusable.
        if draft is not None:
            await async_delete_management_draft(hass, draft.draft_id)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/source/delete",
        vol.Required("source_id"): str,
        vol.Required("revision"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_source_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a push source through Home Assistant's canonical subentry API."""
    entry = _parent_entry(hass)
    if entry is None:
        connection.send_error(
            msg["id"], "not_found", "HTTP Data Bridge is not configured"
        )
        return

    subentry = _source_by_id(entry, str(msg["source_id"]))
    if subentry is None:
        connection.send_error(msg["id"], "not_found", "Source not found")
        return

    if msg["revision"] != source_revision(subentry.title, subentry.data):
        connection.send_error(
            msg["id"], "source_changed",
            "The source changed. Review the current source before confirming deletion again.",
        )
        return
    if not hass.config_entries.async_remove_subentry(entry, subentry.subentry_id):
        connection.send_error(
            msg["id"], "delete_failed", "Home Assistant rejected source deletion"
        )
        return

    connection.send_result(msg["id"])


def async_register_management_commands(hass: HomeAssistant) -> None:
    """Register all admin-only source management WebSocket commands."""
    websocket_api.async_register_command(hass, websocket_prepare_sample)
    websocket_api.async_register_command(hass, websocket_capture_start)
    websocket_api.async_register_command(hass, websocket_capture_status)
    websocket_api.async_register_command(hass, websocket_draft_renew)
    websocket_api.async_register_command(hass, websocket_draft_value)
    websocket_api.async_register_command(hass, websocket_draft_cancel)
    websocket_api.async_register_command(hass, websocket_source_save)
    websocket_api.async_register_command(hass, websocket_source_delete)
