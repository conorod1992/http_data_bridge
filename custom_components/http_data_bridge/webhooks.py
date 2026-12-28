"""Webhook helpers for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
import json
from typing import Any

from aiohttp import ClientError
from aiohttp.web import Request, Response, json_response

from homeassistant.components import webhook
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError

from .const import CONF_CLOUDHOOK_URL, CONF_LOCAL_ONLY, CONF_WEBHOOK_ID, MAX_PAYLOAD_BYTES
from .helpers import IntegerOutOfRange, JsonValue, parse_json

_CLOUD_TIMEOUT = 10


class PayloadValidationError(Exception):
    """A webhook request did not contain an acceptable JSON payload."""

    def __init__(self, error: str, status: HTTPStatus) -> None:
        super().__init__(error)
        self.error = error
        self.status = status


def _get_cloud_component() -> Any:
    """Return Home Assistant Cloud without importing it during integration import.

    Home Assistant Cloud pulls in a broad optional dependency graph. HTTP Data
    Bridge only needs it when Cloud is already loaded and a source can use a
    cloudhook, so keep that import behind the runtime availability check.
    """
    from homeassistant.components import cloud

    return cloud


def _cloud_errors(cloud: Any) -> tuple[type[Exception], ...]:
    """Include the optional provider's transport errors only when Cloud is loaded."""
    from hass_nabucasa.cloudhooks import CloudhookApiError

    return (cloud.CloudNotAvailable, CloudhookApiError, ClientError, OSError, TimeoutError)


def cloud_connected(hass: HomeAssistant) -> bool:
    """Check connectivity without importing optional dependencies on local installs."""
    if "cloud" not in hass.config.components:
        return False
    cloud = _get_cloud_component()
    return cloud.async_active_subscription(hass) and cloud.async_is_connected(hass)


async def async_resolve_webhook_url(
    hass: HomeAssistant,
    source_data: dict[str, Any],
    *,
    create_cloudhook: bool = True,
) -> tuple[str, str | None, bool]:
    """Resolve the best URL for a source.

    Return ``(url, cloudhook_url, created_cloudhook)``. A stored cloudhook is only
    used when the source is not local-only and Home Assistant Cloud has an active
    subscription. If Cloud is unavailable, fall back to Home Assistant's normal
    webhook URL without failing source setup.
    """
    webhook_id = str(source_data[CONF_WEBHOOK_ID])
    local_only = bool(source_data.get(CONF_LOCAL_ONLY, False))

    if local_only:
        return _generate_ha_url(hass, webhook_id, local_only=True), None, False

    if not cloud_connected(hass):
        return _generate_ha_url(hass, webhook_id, local_only=False), None, False

    cloud = _get_cloud_component()
    stored_cloudhook = source_data.get(CONF_CLOUDHOOK_URL)

    if isinstance(stored_cloudhook, str) and stored_cloudhook:
        return stored_cloudhook, stored_cloudhook, False

    if create_cloudhook:
        try:
            async with asyncio.timeout(_CLOUD_TIMEOUT):
                cloudhook_url = await cloud.async_get_or_create_cloudhook(hass, webhook_id)
        except (*_cloud_errors(cloud), ValueError):
            pass
        else:
            return cloudhook_url, cloudhook_url, True

    return _generate_ha_url(hass, webhook_id, local_only=False), None, False


def _generate_ha_url(hass: HomeAssistant, webhook_id: str, *, local_only: bool) -> str:
    """Generate a normal Home Assistant webhook URL with a safe path fallback."""
    try:
        if local_only:
            return webhook.async_generate_url(
                hass,
                webhook_id,
                allow_external=False,
                prefer_external=False,
            )
        return webhook.async_generate_url(hass, webhook_id, prefer_external=True)
    except NoURLAvailableError:
        return webhook.async_generate_path(webhook_id)


async def async_delete_cloudhook(hass: HomeAssistant, webhook_id: str) -> bool:
    """Best-effort deletion of a Home Assistant Cloud cloudhook.

    Return True when the desired end state is reached. Home Assistant Cloud can
    raise ValueError when the hook is already absent; that is also a successful
    cleanup from HTTP Data Bridge's perspective. Cloud unavailability returns
    False so callers can retain a durable cleanup marker and retry later.
    """
    if "cloud" not in hass.config.components:
        return False

    cloud = _get_cloud_component()
    try:
        async with asyncio.timeout(_CLOUD_TIMEOUT):
            await cloud.async_delete_cloudhook(hass, webhook_id)
    except _cloud_errors(cloud):
        return False
    except ValueError:
        return True
    return True


async def async_read_json_payload(
    request: Any, *, preserve_numbers: bool = False
) -> JsonValue:
    """Read and strictly validate a bounded JSON webhook body.

    Home Assistant Cloud forwards cloudhooks through ``MockRequest`` rather than
    a normal aiohttp ``Request``. ``MockRequest`` intentionally lacks both
    ``content_length`` and ``iter_chunked()``, but its body stream supports
    ``read(size)``. Reading through that common interface keeps the same 256 KiB
    limit for local webhooks and Nabu Casa cloudhooks.
    """
    content_length = getattr(request, "content_length", None)
    if content_length is not None and content_length > MAX_PAYLOAD_BYTES:
        raise PayloadValidationError(
            "payload_too_large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        )

    raw = bytearray()
    content = request.content
    while chunk := await content.read(64 * 1024):
        raw.extend(chunk)
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise PayloadValidationError(
                "payload_too_large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE
            )

    try:
        return parse_json(raw.decode("utf-8"), preserve_numbers=preserve_numbers)
    except IntegerOutOfRange as err:
        raise PayloadValidationError("integer_out_of_range", HTTPStatus.BAD_REQUEST) from err
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as err:
        raise PayloadValidationError("invalid_json", HTTPStatus.BAD_REQUEST) from err


def payload_error_response(err: PayloadValidationError) -> Response:
    """Convert a payload validation failure into the public webhook response."""
    return json_response({"ok": False, "error": err.error}, status=err.status)


async def async_handle_payload_request(runtime: Any, request: Request) -> Response:
    """Validate one webhook request and pass its JSON payload to a source runtime."""
    try:
        payload = await async_read_json_payload(request)
    except PayloadValidationError as err:
        runtime.record_rejection(err.error)
        return payload_error_response(err)

    if not await runtime.async_accept_payload(payload):
        return json_response({"ok": False, "error": "source_changed"}, status=503)
    outcome = runtime.last_request
    matched, total = outcome["applied"], outcome["total"]
    return json_response({
        "ok": True, "matched": matched, "total": total,
        "retained": outcome["retained"],
        "result": outcome["result"],
        **({"warnings": outcome["warnings"]} if outcome.get("warnings") else {}),
    })
