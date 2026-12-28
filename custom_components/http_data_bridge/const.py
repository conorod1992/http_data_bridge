"""Constants for HTTP Data Bridge."""

DOMAIN = "http_data_bridge"
PARENT_TITLE = "HTTP Data Bridge"
SUBENTRY_TYPE_SOURCE = "source"

CONF_CLOUDHOOK_URL = "cloudhook_url"
CONF_ENABLED = "enabled"
CONF_FIELDS = "fields"
CONF_FIELD_VERSIONS = "field_versions"
CONF_FIELD_SHAPES = "field_shapes"
CONF_LEGACY_INVALIDATED = "legacy_invalidated_paths"
CONF_LOCAL_ONLY = "local_only"
CONF_SAMPLE_METHOD = "sample_method"
CONF_SAMPLE_PAYLOAD = "sample_payload"
CONF_SOURCE_ID = "source_id"
CONF_SOURCE_NAME = "source_name"
CONF_STALE_AFTER = "stale_after"
CONF_WEBHOOK_ID = "webhook_id"

SAMPLE_METHOD_KEEP = "keep"
SAMPLE_METHOD_LIVE = "live"
SAMPLE_METHOD_PASTE = "paste"

FIELD_NAME = "name"
FIELD_PATH = "path"
FIELD_PLATFORM = "platform"
FIELD_PRESET = "preset"
FIELD_STORE_IN_ATTRIBUTE = "store_in_attribute"
FIELD_UNIT = "unit"

ATTR_VALUE = "value"

PLATFORM_SENSOR = "sensor"
PLATFORM_BINARY_SENSOR = "binary_sensor"

DEFAULT_STALE_AFTER = 0
MAX_PAYLOAD_BYTES = 256 * 1024
STORAGE_SAVE_DELAY = 10
STORAGE_VERSION = 1

PANEL_URL_PATH = "http-data-bridge"
PANEL_STATIC_URL = "/http_data_bridge_static"
PANEL_WEBCOMPONENT = "http-data-bridge-panel"
