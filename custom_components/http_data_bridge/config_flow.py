"""Config and source-subentry flows for HTTP Data Bridge."""

from __future__ import annotations

import asyncio
import json
from typing import Any, override
from uuid import uuid4

from aiohttp.web import Request, Response, json_response
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import webhook
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntry,
    ConfigFlowResult,
    ConfigSubentryFlow,
    FlowType,
    SubentryFlowContext,
    SubentryFlowResult,
)
from homeassistant.const import MAX_LENGTH_STATE_STATE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .cleanup import async_cleanup_cloudhook
from .const import (
    CONF_CLOUDHOOK_URL,
    CONF_ENABLED,
    CONF_FIELD_SHAPES,
    CONF_FIELDS,
    CONF_LOCAL_ONLY,
    CONF_SAMPLE_METHOD,
    CONF_SAMPLE_PAYLOAD,
    CONF_SOURCE_ID,
    CONF_SOURCE_NAME,
    CONF_STALE_AFTER,
    CONF_WEBHOOK_ID,
    DEFAULT_STALE_AFTER,
    DOMAIN,
    FIELD_NAME,
    FIELD_PATH,
    FIELD_PLATFORM,
    FIELD_PRESET,
    FIELD_STORE_IN_ATTRIBUTE,
    FIELD_UNIT,
    MAX_PAYLOAD_BYTES,
    PARENT_TITLE,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
    SAMPLE_METHOD_KEEP,
    SAMPLE_METHOD_LIVE,
    SAMPLE_METHOD_PASTE,
    SUBENTRY_TYPE_SOURCE,
)
from .examples import field_shape, sender_example
from .helpers import (
    IntegerOutOfRange,
    JsonValue,
    iter_json_nodes,
    mapping_value_problem,
    parse_json,
    pointer_to_label,
    reserved_state_warning,
    sample_display,
    source_revision,
    suggested_names,
    update_field_versions,
    validate_stale_after,
)
from .presets import BINARY_CLASSES, CONVERSIONS, PRESETS, apply_conversion, apply_preset
from .senders import sender_examples
from .webhooks import (
    PayloadValidationError,
    async_read_json_payload,
    async_resolve_webhook_url,
    payload_error_response,
)

_JSON_TEXT_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(multiline=True)
)
_TEXT_SELECTOR = selector.TextSelector(selector.TextSelectorConfig())
_STALE_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0,
        step=1,
        mode=selector.NumberSelectorMode.BOX,
        unit_of_measurement="s",
    )
)
_NEW_SAMPLE_METHOD_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[
            selector.SelectOptionDict(
                value=SAMPLE_METHOD_PASTE,
                label="Paste JSON",
            ),
            selector.SelectOptionDict(
                value=SAMPLE_METHOD_LIVE,
                label="Send a test request",
            ),
        ]
    )
)
_RECONFIGURE_SAMPLE_METHOD_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[
            selector.SelectOptionDict(
                value=SAMPLE_METHOD_KEEP,
                label="Keep existing mappings",
            ),
            selector.SelectOptionDict(
                value=SAMPLE_METHOD_LIVE,
                label="Send a test request to add fields",
            ),
            selector.SelectOptionDict(
                value=SAMPLE_METHOD_PASTE,
                label="Paste JSON to add fields",
            ),
        ]
    )
)


def _parse_sample(raw: str) -> JsonValue:
    """Parse and validate a sample JSON payload."""
    if len(raw.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise OverflowError
    return parse_json(raw)


def _selectable_fields(sample: JsonValue) -> dict[str, JsonValue]:
    """Return every selectable JSON node, including root and containers."""
    return dict(iter_json_nodes(sample))


def _choices(items: dict[str, str]) -> selector.SelectSelector:
    return selector.SelectSelector(selector.SelectSelectorConfig(options=[
        selector.SelectOptionDict(value=key, label=label) for key, label in items.items()
    ]))


def _requires_attribute_storage(value: JsonValue) -> bool:
    """Return whether the sample cannot be represented safely as sensor state."""
    if isinstance(value, (dict, list)):
        return True
    if isinstance(value, bool) or value is None:
        return False
    return len(str(value)) > MAX_LENGTH_STATE_STATE


def _storage_guidance(value: JsonValue) -> str:
    """Explain storage constraints for the selected value."""
    if isinstance(value, dict):
        return "Store this object in the value attribute."
    if isinstance(value, list):
        return "Store this array in the value attribute."
    if reserved_state_warning({FIELD_PLATFORM: PLATFORM_SENSOR}, value):
        return (
            f"Home Assistant reserves the state `{value}`. "
            "Enable attribute storage to preserve it as ordinary text."
        )
    rendered_length = 0 if value is None else len(str(value))
    if rendered_length > MAX_LENGTH_STATE_STATE:
        return (
            f"This example is {rendered_length} characters long. Home Assistant "
            f"sensor states are limited to {MAX_LENGTH_STATE_STATE} characters, "
            "so attribute storage is required."
        )
    return "Leave attribute storage off to use the value as the sensor state."


class HttpDataBridgeConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create the single HTTP Data Bridge parent entry."""

    VERSION = 2

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, _config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return supported source subentry types."""
        return {SUBENTRY_TYPE_SOURCE: HttpDataBridgeSourceFlow}

    @override
    async def async_step_user(
        self, _user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the one parent entry; source setup immediately follows."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        return self.async_create_entry(title=PARENT_TITLE, data={})

    @override
    async def async_on_create_entry(self, result: ConfigFlowResult) -> ConfigFlowResult:
        """Start the first push-source subentry flow after parent creation."""
        subentry_result = await self.hass.config_entries.subentries.async_init(
            (result["result"].entry_id, SUBENTRY_TYPE_SOURCE),
            context=SubentryFlowContext(source=SOURCE_USER),
        )
        result["next_flow"] = (
            FlowType.CONFIG_SUBENTRIES_FLOW,
            subentry_result["flow_id"],
        )
        return result


class HttpDataBridgeSourceFlow(ConfigSubentryFlow):
    """Create and reconfigure one HTTP push source."""

    def __init__(self) -> None:
        """Initialize flow state."""
        self._source_name = ""
        self._source_id = ""
        self._options = {}
        self._rotate = False
        self._stale_after = DEFAULT_STALE_AFTER
        self._local_only = False
        self._enabled = True
        self._webhook_id = ""
        self._cloudhook_url: str | None = None
        self._sample_payload: JsonValue = None
        self._sample_available = False
        self._sample_fields: dict[str, JsonValue] = {}
        self._sample_names: dict[str, str] = {}
        self._selected_paths: list[str] = []
        self._field_configs: list[dict[str, Any]] = []
        self._field_index = 0
        self._pending_field: dict[str, Any] | None = None
        self._reconfiguring = False
        self._source_revision: str | None = None
        self._original_data: dict[str, Any] = {}
        self._created_cloudhook = False
        self._committed = False
        self._removed = False

        # Live discovery deliberately uses a separate temporary webhook. This is
        # required for reconfiguration because the source's real webhook may
        # already be registered by its active runtime.
        self._capture_webhook_id = ""
        self._capture_registered = False
        self._capture_cloudhook_url: str | None = None
        self._capture_url = ""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Start a new push source."""
        errors: dict[str, str] = {}

        if user_input is not None:
            source_name = str(user_input[CONF_SOURCE_NAME]).strip()
            if not source_name:
                errors[CONF_SOURCE_NAME] = "empty_name"

            try:
                stale_after = validate_stale_after(user_input[CONF_STALE_AFTER])
            except ValueError:
                errors[CONF_STALE_AFTER] = "invalid_timeout"

            if not errors:
                self._source_name = source_name
                self._options = {
                    key: user_input.get(key, self._original_data.get(key, False))
                    for key in ("partial", "changes_only")
                }
                self._stale_after = stale_after
                self._local_only = bool(user_input[CONF_LOCAL_ONLY])
                self._enabled = bool(user_input[CONF_ENABLED])
                self._ensure_source_identity()

                method = str(user_input[CONF_SAMPLE_METHOD])
                if method == SAMPLE_METHOD_LIVE:
                    return await self.async_step_capture()
                return await self.async_step_sample()

        return self.async_show_form(
            step_id="user",
            data_schema=self._source_schema(user_input or {}, reconfigure=False),
            errors=errors,
        )

    @override
    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure an existing source."""
        try:
            subentry = self._get_reconfigure_subentry()
        except (config_entries.UnknownEntry, config_entries.UnknownSubEntry):
            return self.async_abort(reason="source_removed")
        self._reconfiguring = True
        errors: dict[str, str] = {}

        if not self._source_id:
            self._source_id = str(subentry.data[CONF_SOURCE_ID])
            self._original_data = dict(subentry.data)
            self._source_revision = source_revision(subentry.title, subentry.data)
            self._webhook_id = str(subentry.data[CONF_WEBHOOK_ID])
            cloudhook = subentry.data.get(CONF_CLOUDHOOK_URL)
            self._cloudhook_url = str(cloudhook) if cloudhook else None

        if user_input is not None:
            source_name = str(user_input[CONF_SOURCE_NAME]).strip()
            if not source_name:
                errors[CONF_SOURCE_NAME] = "empty_name"

            try:
                stale_after = validate_stale_after(user_input[CONF_STALE_AFTER])
            except ValueError:
                errors[CONF_STALE_AFTER] = "invalid_timeout"

            if not errors:
                self._source_name = source_name
                self._options = {
                    key: user_input.get(key, self._original_data.get(key, False))
                    for key in ("partial", "changes_only")
                }
                self._stale_after = stale_after
                self._local_only = bool(user_input[CONF_LOCAL_ONLY])
                self._enabled = bool(user_input[CONF_ENABLED])

                method = str(user_input[CONF_SAMPLE_METHOD])
                self._rotate = bool(user_input.get("rotate"))
                if self._rotate:
                    self._webhook_id = webhook.async_generate_id()
                    self._cloudhook_url = None
                if method == SAMPLE_METHOD_KEEP:
                    return await self.async_step_confirm_existing()
                if method == SAMPLE_METHOD_LIVE:
                    return await self.async_step_capture()
                return await self.async_step_sample()

        defaults = dict(subentry.data)
        defaults[CONF_SAMPLE_METHOD] = SAMPLE_METHOD_KEEP
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._source_schema(
                defaults if user_input is None else user_input,
                reconfigure=True,
            ),
            errors=errors,
        )

    @staticmethod
    def _uses_attributes(fields: list[dict[str, Any]]) -> bool:
        """Only attribute sensors use a timestamp as the state."""
        return any(field.get(FIELD_STORE_IN_ATTRIBUTE) for field in fields)

    @staticmethod
    def _history_option(values: dict[str, Any]) -> dict:
        key = vol.Optional("changes_only", default=values.get("changes_only", False))
        return {key: selector.BooleanSelector()}

    def _source_schema(
        self, values: dict[str, Any], *, reconfigure: bool
    ) -> vol.Schema:
        """Build source settings schema."""
        method_default = SAMPLE_METHOD_KEEP if reconfigure else SAMPLE_METHOD_PASTE
        method_selector = (
            _RECONFIGURE_SAMPLE_METHOD_SELECTOR
            if reconfigure
            else _NEW_SAMPLE_METHOD_SELECTOR
        )

        return vol.Schema(
            {
                vol.Required(
                    CONF_SOURCE_NAME,
                    default=values.get(CONF_SOURCE_NAME, ""),
                ): _TEXT_SELECTOR,
                vol.Required(
                    CONF_SAMPLE_METHOD,
                    default=values.get(CONF_SAMPLE_METHOD, method_default),
                ): method_selector,
                vol.Required(
                    CONF_STALE_AFTER,
                    default=values.get(CONF_STALE_AFTER, DEFAULT_STALE_AFTER),
                ): _STALE_SELECTOR,
                vol.Optional("partial", default=values.get("partial", False)): selector.BooleanSelector(),
                **(self._history_option(values) if self._uses_attributes(self._existing_fields()) else {}),
                **({vol.Optional("rotate", default=values.get("rotate", False)): selector.BooleanSelector()} if reconfigure else {}),
                vol.Required(
                    CONF_LOCAL_ONLY,
                    default=values.get(CONF_LOCAL_ONLY, False),
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_ENABLED,
                    default=values.get(CONF_ENABLED, True),
                ): selector.BooleanSelector(),
            }
        )

    async def async_step_sample(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Accept a pasted example JSON payload."""
        errors: dict[str, str] = {}
        raw_sample = (
            str(user_input.get(CONF_SAMPLE_PAYLOAD, ""))
            if user_input is not None
            else ""
        )

        if user_input is not None:
            try:
                sample = _parse_sample(raw_sample)
            except IntegerOutOfRange:
                errors[CONF_SAMPLE_PAYLOAD] = "integer_out_of_range"
            except OverflowError:
                errors[CONF_SAMPLE_PAYLOAD] = "payload_too_large"
            except (json.JSONDecodeError, ValueError, UnicodeDecodeError, RecursionError):
                errors[CONF_SAMPLE_PAYLOAD] = "invalid_json"
            else:
                self._set_sample(sample, _selectable_fields(sample))
                return await self.async_step_select_fields()

        return self.async_show_form(
            step_id="sample",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SAMPLE_PAYLOAD,
                        default=(
                            raw_sample
                            if raw_sample
                            else '{\n  "temperature": 21.4,\n  "online": true\n}'
                        ),
                    ): _JSON_TEXT_SELECTOR
                }
            ),
            errors=errors,
        )

    async def async_step_capture(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Capture one real request through a temporary webhook."""
        capture_url = await self._ensure_capture_endpoint()

        if user_input is not None and self._sample_available:
            await self._async_cleanup_capture()
            return await self.async_step_select_fields()

        errors = {"base": "no_payload_received"} if user_input is not None else {}
        return self.async_show_form(
            step_id="capture",
            data_schema=vol.Schema({}),
            description_placeholders={"capture_url": capture_url},
            errors=errors,
        )

    async def async_step_select_fields(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose JSON values that should become Home Assistant entities."""
        errors: dict[str, str] = {}
        existing_paths = {field[FIELD_PATH] for field in self._existing_fields()}

        if user_input is not None:
            selected = [
                path for path in user_input.get(CONF_FIELDS, [])
                if path in self._sample_fields and path not in existing_paths
            ]
            if not selected and not self._reconfiguring:
                errors[CONF_FIELDS] = "select_at_least_one"
            else:
                self._selected_paths = list(dict.fromkeys(selected))
                self._field_configs = []
                self._field_index = 0
                self._pending_field = None
                if selected:
                    return await self.async_step_configure_field()
                return await self.async_step_confirm()

        options = [
            selector.SelectOptionDict(
                value=path,
                label=f"{self._sample_label(path, value)} — {sample_display(value)}",
            )
            for path, value in self._sample_fields.items()
            if path not in existing_paths
        ]

        return self.async_show_form(
            step_id="select_fields",
            data_schema=vol.Schema(
                {
                    (vol.Optional if self._reconfiguring else vol.Required)(CONF_FIELDS): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            multiple=True,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )

    @staticmethod
    def _sample_label(path: str, value: JsonValue) -> str:
        if not path:
            return "$" if isinstance(value, (dict, list)) else "Value"
        return f"{pointer_to_label(path)} ({path})"

    def _existing_fields(self) -> list[dict[str, Any]]:
        if self._reconfiguring:
            return list(self._original_data.get(CONF_FIELDS, []))
        return []

    async def async_step_configure_field(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure name and entity type for one selected JSON value."""
        path = self._selected_paths[self._field_index]
        sample = self._sample_fields[path]
        default_name = self._sample_names[path]
        is_boolean = isinstance(sample, bool)
        default_platform = PLATFORM_BINARY_SENSOR if is_boolean else PLATFORM_SENSOR
        errors: dict[str, str] = {}

        if user_input is not None:
            entity_name = str(user_input[FIELD_NAME]).strip()
            platform = str(user_input[FIELD_PLATFORM])

            if not entity_name:
                errors[FIELD_NAME] = "empty_name"
            if platform == PLATFORM_BINARY_SENSOR:
                candidate = {FIELD_PLATFORM: platform}
                try:
                    apply_conversion(candidate, user_input.get("conversion", ""))
                    apply_preset(candidate, user_input.get("binary_class", ""))
                    if mapping_value_problem(candidate, sample):
                        errors[FIELD_PLATFORM] = "binary_requires_boolean"
                except ValueError:
                    errors[FIELD_PLATFORM] = "binary_requires_boolean"

            if not errors:
                field: dict[str, Any] = {
                    FIELD_PATH: path,
                    FIELD_NAME: entity_name,
                    FIELD_PLATFORM: platform,
                }
                if platform == PLATFORM_SENSOR:
                    self._pending_field = field
                    return await self.async_step_configure_sensor()

                field.update(candidate)
                self._field_configs.append(field)
                return await self._advance_field()

        platform_options = [
            selector.SelectOptionDict(value=PLATFORM_SENSOR, label="Sensor")
        ]
        if not isinstance(sample, (list, dict)):
            platform_options.insert(
                0,
                selector.SelectOptionDict(
                    value=PLATFORM_BINARY_SENSOR,
                    label="Binary sensor",
                ),
            )

        schema: dict[vol.Marker, Any] = {
            vol.Required(
                FIELD_NAME,
                default=(
                    user_input.get(FIELD_NAME, default_name)
                    if user_input
                    else default_name
                ),
            ): _TEXT_SELECTOR,
            vol.Required(
                FIELD_PLATFORM,
                default=(
                    user_input.get(FIELD_PLATFORM, default_platform)
                    if user_input
                    else default_platform
                ),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(options=platform_options)
            ),
        }

        if not isinstance(sample, (list, dict)):
            schema[vol.Optional("conversion", default=(user_input or {}).get("conversion", ""))] = _choices(
                {"": "Strict boolean", **{k: v for k, v in CONVERSIONS.items() if k != "number"}}
            )
            schema[vol.Optional("binary_class", default=(user_input or {}).get("binary_class", ""))] = _choices(
                {"": "Generic", **{key: key.capitalize() for key in BINARY_CLASSES}}
            )

        type_guidance = (
            "Choose Binary sensor to display this as on or off."
            if is_boolean else ""
        )

        return self.async_show_form(
            step_id="configure_field",
            data_schema=vol.Schema(schema),
            description_placeholders={
                "field_path": self._sample_label(path, sample),
                "sample_value": sample_display(sample),
                "current": str(self._field_index + 1),
                "total": str(len(self._selected_paths)),
                "type_guidance": type_guidance,
            },
            errors=errors,
        )

    async def async_step_configure_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure normal-state versus attribute storage for a sensor."""
        assert self._pending_field is not None
        path = str(self._pending_field[FIELD_PATH])
        sample = self._sample_fields[path]
        is_number = isinstance(sample, (int, float)) and not isinstance(sample, bool)
        requires_attribute = _requires_attribute_storage(sample)
        errors: dict[str, str] = {}

        if user_input is not None:
            store_in_attribute = bool(user_input[FIELD_STORE_IN_ATTRIBUTE])
            unit = str(user_input.get(FIELD_UNIT, "")).strip()

            if requires_attribute and not store_in_attribute:
                errors[FIELD_STORE_IN_ATTRIBUTE] = "attribute_required"
            if store_in_attribute and unit:
                errors[FIELD_UNIT] = "attribute_cannot_have_unit"

            if not errors:
                field = dict(self._pending_field)
                if store_in_attribute:
                    field[FIELD_STORE_IN_ATTRIBUTE] = True
                elif unit:
                    field[FIELD_UNIT] = unit
                try:
                    apply_preset(field, str(user_input.get(FIELD_PRESET, "")))
                    apply_conversion(field, user_input.get("conversion", ""))
                except ValueError:
                    errors[FIELD_PRESET] = "invalid_preset"
                if mapping_value_problem(field, sample):
                    errors[FIELD_PRESET] = "invalid_preset"
                if not errors:
                    self._field_configs.append(field)
                    self._pending_field = None
                    return await self._advance_field()

        schema: dict[vol.Marker, Any] = {
            vol.Required(
                FIELD_STORE_IN_ATTRIBUTE,
                default=(
                    bool(user_input[FIELD_STORE_IN_ATTRIBUTE])
                    if user_input is not None
                    else requires_attribute
                ),
            ): selector.BooleanSelector(),
        }
        if isinstance(sample, str) and not requires_attribute:
            schema[vol.Optional("conversion", default=(user_input or {}).get("conversion", ""))] = _choices(
                {"": "Strict", "number": CONVERSIONS["number"]}
            )
        if is_number or isinstance(sample, str) and not requires_attribute:
            options = [selector.SelectOptionDict(value="", label="Generic sensor")]
            if isinstance(sample, str):
                options.append(selector.SelectOptionDict(value="timestamp", label="ISO 8601 timestamp"))
            options.extend(
                selector.SelectOptionDict(
                    value=key, label=f"{preset.label} ({', '.join(preset.units)})"
                )
                for key, preset in PRESETS.items()
            )
            schema[vol.Optional(
                FIELD_PRESET, default=user_input.get(FIELD_PRESET, "") if user_input else ""
            )] = selector.SelectSelector(selector.SelectSelectorConfig(options=options))
            schema[
                vol.Optional(
                    FIELD_UNIT,
                    default=user_input.get(FIELD_UNIT, "") if user_input else "",
                )
            ] = _TEXT_SELECTOR

        return self.async_show_form(
            step_id="configure_sensor",
            data_schema=vol.Schema(schema),
            description_placeholders={
                "field_path": pointer_to_label(path),
                "storage_guidance": _storage_guidance(sample),
                "state_limit": str(MAX_LENGTH_STATE_STATE),
            },
            errors=errors,
        )

    async def _advance_field(self) -> SubentryFlowResult:
        """Advance to the next selected value or final confirmation."""
        self._field_index += 1
        if self._field_index < len(self._selected_paths):
            return await self.async_step_configure_field()
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Show sender examples before saving a mapped source."""
        if user_input is not None:
            if "changes_only" in user_input:
                self._options["changes_only"] = user_input["changes_only"]
            return await self._finish_flow()

        assert self._sample_available
        fields, shapes = self._mappings_for_save()
        example = sender_example(fields, shapes)
        sample = example["body"]
        url = await self._webhook_url()
        payload = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
        # A native flow has no browser origin. Never generate a runnable
        # snippet with a bare path when HA has no suitable base URL.
        example_url = "WEBHOOK_URL" if url.startswith("/") else url

        return self.async_show_form(
            step_id="confirm",
            # Existing attribute sources already saw this on the settings step.
            data_schema=vol.Schema(
                self._history_option(self._options)
                if self._uses_attributes(fields) and not self._uses_attributes(self._existing_fields())
                else {}
            ),
            description_placeholders={
                "webhook_url": url,
                **await self.hass.async_add_executor_job(sender_examples, example_url, payload),
                "mapping_review": self._mapping_review(),
                "example_note": (
                    "Replace WEBHOOK_URL with the reachable Home Assistant address followed by the path above. "
                    if url.startswith("/") else ""
                ) + (
                    "No single example can match all configured shapes. Check the conflicting paths in the panel."
                    if example.get("conflicts")
                    else "Check the inferred keys and types, group contents, and array positions against your sender."
                    if any(example[key] for key in ("inferred", "illustrative", "omitted")) else ""
                ),
            },
        )

    def _mappings_for_save(self) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
        existing = self._existing_fields()
        paths = {field[FIELD_PATH] for field in existing}
        fields = existing + [field for field in self._field_configs if field[FIELD_PATH] not in paths]
        shapes = dict(self._original_data.get(CONF_FIELD_SHAPES, {})) if self._reconfiguring else {}
        if self._sample_available:
            for field in fields:
                path = field[FIELD_PATH]
                if path in self._sample_fields and not mapping_value_problem(field, self._sample_fields[path]):
                    shapes[path] = field_shape(self._sample_payload, path)
        return fields, shapes

    def _mapping_review(self) -> str:
        def details(field: dict[str, Any]) -> str:
            preset = PRESETS.get(field.get(FIELD_PRESET))
            label = preset.label if preset else field.get(FIELD_PRESET) or (
                "Attribute" if field.get(FIELD_STORE_IN_ATTRIBUTE) else field[FIELD_PLATFORM]
            )
            if conversion := field.get("conversion"):
                label += f" · {CONVERSIONS[conversion]}"
            unit = f" · {field[FIELD_UNIT]}" if field.get(FIELD_UNIT) else ""
            value = self._sample_fields.get(field[FIELD_PATH])
            if reserved_state_warning(field, value):
                label += f" (`{value}` is a reserved state in Home Assistant)"
            return f" · `{field[FIELD_PATH] or '$'}` · {label}{unit}"

        lines = [f"- Add {field[FIELD_NAME]}{details(field)}" for field in self._field_configs]
        for field in self._existing_fields():
            path = field[FIELD_PATH]
            note = ""
            if path not in self._sample_fields:
                note = " (missing from this example)"
            elif mapping_value_problem(field, self._sample_fields[path]):
                note = " (example is incompatible with the current entity)"
            lines.append(f"- Keep {field[FIELD_NAME]}{note}{details(field)}")
        return "\n".join(lines)

    async def async_step_confirm_existing(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Confirm settings-only source reconfiguration."""
        if user_input is not None:
            return await self._finish_flow()

        return self.async_show_form(
            step_id="confirm_existing",
            description_placeholders={"webhook_url": await self._webhook_url()},
        )

    def _ensure_source_identity(self) -> None:
        """Allocate stable source identity once for a new source flow."""
        if not self._source_id:
            self._source_id = uuid4().hex
        if not self._webhook_id:
            self._webhook_id = webhook.async_generate_id()

    def _set_sample(
        self, sample: JsonValue, sample_fields: dict[str, JsonValue]
    ) -> None:
        """Store one setup-only sample in flow memory."""
        self._sample_payload = sample
        self._sample_fields = sample_fields
        self._sample_names = suggested_names(sample_fields)
        self._sample_available = True

    async def _ensure_capture_endpoint(self) -> str:
        """Register and resolve the temporary live-capture endpoint."""
        if self._capture_registered:
            return self._capture_url

        self._capture_webhook_id = webhook.async_generate_id()
        webhook.async_register(
            self.hass,
            DOMAIN,
            f"{self._source_name} setup capture",
            self._capture_webhook_id,
            self._async_handle_capture,
            local_only=self._local_only,
            allowed_methods={"POST"},
        )
        self._capture_registered = True

        try:
            url, cloudhook_url, _created = await async_resolve_webhook_url(
                self.hass,
                {
                    CONF_WEBHOOK_ID: self._capture_webhook_id,
                    CONF_LOCAL_ONLY: self._local_only,
                },
            )
        except (Exception, asyncio.CancelledError):
            await self._async_cleanup_capture()
            raise

        if self._removed or not self._capture_registered:
            if cloudhook_url:
                await async_cleanup_cloudhook(self.hass, self._capture_webhook_id)
            return ""
        self._capture_url = url
        self._capture_cloudhook_url = cloudhook_url
        return url

    async def _async_handle_capture(
        self, _hass: HomeAssistant, _webhook_id: str, request: Request
    ) -> Response:
        """Capture the first valid JSON request without persisting it."""
        try:
            sample = await async_read_json_payload(request)
        except PayloadValidationError as err:
            return payload_error_response(err)

        if not self._capture_registered or self._capture_webhook_id != _webhook_id:
            return json_response({"ok": False, "error": "capture_expired"}, status=410)
        if self._sample_available:
            return json_response({"ok": False, "error": "already_captured"}, status=409)
        sample_fields = _selectable_fields(sample)
        self._set_sample(sample, sample_fields)
        return json_response(
            {"ok": True, "captured": True, "fields": len(sample_fields)}
        )

    async def _async_cleanup_capture(self) -> None:
        """Remove a temporary capture webhook/cloudhook."""
        capture_webhook_id = self._capture_webhook_id
        if self._capture_registered and capture_webhook_id:
            webhook.async_unregister(self.hass, capture_webhook_id)
            self._capture_registered = False

        if self._capture_cloudhook_url and capture_webhook_id:
            await async_cleanup_cloudhook(self.hass, capture_webhook_id)

        self._capture_webhook_id = ""
        self._capture_cloudhook_url = None
        self._capture_url = ""

    async def _finish_flow(self) -> SubentryFlowResult:
        """Create or update the source subentry."""
        await self._async_cleanup_capture()

        subentry = None
        if self._reconfiguring:
            try:
                subentry = self._get_reconfigure_subentry()
            except (config_entries.UnknownEntry, config_entries.UnknownSubEntry):
                return self.async_abort(reason="source_removed")
            if self._source_revision != source_revision(subentry.title, subentry.data):
                return self.async_abort(reason="source_changed")

        fields, shapes = self._mappings_for_save()
        data: dict[str, Any] = {
            **self._options,
            CONF_SOURCE_NAME: self._source_name,
            CONF_SOURCE_ID: self._source_id,
            CONF_WEBHOOK_ID: self._webhook_id,
            CONF_STALE_AFTER: self._stale_after,
            CONF_LOCAL_ONLY: self._local_only,
            CONF_ENABLED: self._enabled,
            CONF_FIELDS: fields,
        }
        if shapes:
            data[CONF_FIELD_SHAPES] = shapes

        if subentry is not None:
            update_field_versions(subentry.data, data)
            # Keep current Cloud metadata through the commit. The runtime
            # decides whether to reuse the URL or clean it up after the reload.
            if not self._rotate and (cloudhook_url := subentry.data.get(CONF_CLOUDHOOK_URL)):
                data[CONF_CLOUDHOOK_URL] = cloudhook_url
            self._committed = True
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=self._source_name,
                data=data,
            )

        if self._cloudhook_url and not self._local_only:
            data[CONF_CLOUDHOOK_URL] = self._cloudhook_url
        self._committed = True
        return self.async_create_entry(title=self._source_name, data=data)

    async def _webhook_url(self) -> str:
        """Resolve a useful local/external/cloudhook URL for the pending source."""
        pending: dict[str, Any] = {
            CONF_WEBHOOK_ID: self._webhook_id,
            CONF_LOCAL_ONLY: self._local_only,
        }
        if self._cloudhook_url:
            pending[CONF_CLOUDHOOK_URL] = self._cloudhook_url

        url, cloudhook_url, created = await async_resolve_webhook_url(
            self.hass, pending, create_cloudhook=self._enabled and not self._reconfiguring
        )
        if self._removed and created:
            await async_cleanup_cloudhook(self.hass, self._webhook_id)
            return ""
        if self._local_only:
            self._cloudhook_url = None
        elif cloudhook_url:
            self._cloudhook_url = cloudhook_url
            # Only a brand-new source owns cleanup of a cloudhook created during
            # a flow. A reconfigure must not delete an existing live endpoint if
            # the user backs out.
            if created and not self._reconfiguring:
                self._created_cloudhook = True
        return url

    @callback
    @override
    def async_remove(self) -> None:
        """Clean up temporary endpoints created by an abandoned flow."""
        self._removed = True
        capture_webhook_id = self._capture_webhook_id
        if self._capture_registered and capture_webhook_id:
            webhook.async_unregister(self.hass, capture_webhook_id)
            self._capture_registered = False

        if self._capture_cloudhook_url and capture_webhook_id:
            self.hass.async_create_task(
                async_cleanup_cloudhook(self.hass, capture_webhook_id),
                "clean abandoned HTTP Data Bridge capture cloudhook",
            )

        if (
            self._created_cloudhook
            and not self._committed
            and self._webhook_id
        ):
            self.hass.async_create_task(
                async_cleanup_cloudhook(self.hass, self._webhook_id),
                "clean abandoned HTTP Data Bridge cloudhook",
            )
