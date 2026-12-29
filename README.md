# HTTP Data Bridge

Turn JSON sent by an application, script or device into Home Assistant sensors. Each sender has its own **source** with a private webhook URL, field mappings and an optional timeout. One integration can manage many sources. Setup requires no YAML.

> **Version guide**
>
> This guide covers the development branch. The panel layout and labels have changed since [v1.3.1](https://github.com/conorod1992/http_data_bridge/tree/v1.3.1). For an installed release, check the instructions for [its tag](https://github.com/conorod1992/http_data_bridge/releases). The [release workflow](RELEASING.md) changes the manifest version at publication.

## Installation

Use Home Assistant **2026.8.0 or later**.

- In HACS, add `https://github.com/conorod1992/http_data_bridge` as a custom repository of type **Integration**, then install **HTTP Data Bridge**.
- For manual installation, copy the complete `custom_components/http_data_bridge` directory, including `frontend` and `translations`, into `/config/custom_components/http_data_bridge`.

Restart Home Assistant. If you have an older copy of the sidebar panel open after an update, reload the browser tab.

## Quick start

1. Open **Settings → Devices & services → Add integration**. Search for **HTTP Data Bridge** and complete setup once.
2. Home Assistant opens **Add source** automatically. You can finish there with a pasted example or test request, then open the **HTTP Data Bridge** sidebar and choose **Webhook & examples** on the existing card. To use the sidebar for the whole process, close the source form, open the panel as an administrator and choose **Add source**. Only create a source once per sender.
3. Give the source a name such as **Room A**. Use **Local network only** for a local sender. In the panel, open **Update settings** to set a timeout, or use the default of **Never**. **Never** in the panel corresponds to `0` seconds in the native form.
4. Leave **Paste JSON** selected, choose **Continue** in the panel and enter `{"temperature":18.2,"online":true}`. In the panel, choose **Use these fields**. You can also choose **Build an example** in the panel or [send a live test](#live-setup-and-drafts). [See the setup choices on a phone](docs/verification/setup-mobile.png).
5. Select **Temperature** as a Sensor in °C and **Online** as a Binary sensor. Choose **Review changes** in the panel. Check the paths, types and units, then choose **Save source**. [See the review on a phone](docs/verification/review-mobile.png).
6. In **Webhook & examples**, wait for the permanent endpoint, choose your language and use **Copy with URL**. Run the example from the sender’s network. The setup sample alone does not populate the entities. Change the example to match your actual readings before using it regularly.
7. Look for **Update received** and **Matched 2 of 2 fields**. The card shows the current values and links to the Home Assistant entities. You can also find them on the source’s device under **Settings → Devices & services → HTTP Data Bridge**.

![Room A after a complete update, with both mapped values and links to the entities](docs/verification/source-card.png)

## Reading the panel

Each source shows its status, when it last received an update and what matched. Select the source name to collapse or expand it. The panel remembers that choice while it refreshes. [See the phone layout](docs/verification/source-mobile.png).

- **Waiting for data** appears before the first update. Use **Copy webhook URL** once the address is ready. Open **Webhook & examples** for a sample request and [delivery feedback](docs/verification/first-update-feedback.png).
- Select an entity name to open its Home Assistant details. The panel shows readings in the sender’s units and flags any difference from Home Assistant’s display unit. Expand **JSON paths & entity IDs** to copy an ID or check the raw boolean behind On or Off.
- For more than six readings, use **Show all**. If a hidden field needs attention, this button takes you to the first affected reading. Check the message on the source if a request is rejected. **Update overdue** means the sender has missed the configured time limit.
- To restore an individually disabled entity, use **Enable entity** and confirm. Home Assistant may briefly reload the integration. A disabled device or integration must be enabled in Home Assistant.

## Sending data

**Sources expect a complete snapshot by default.** If the source above receives only `{"temperature":20.5}`, Temperature updates and Online becomes unavailable until the sender includes a boolean again. Use separate sources for data that arrives independently.

Send a UTF-8 JSON body by HTTP `POST` to the permanent URL. This example uses Bash, curl and Python 3 to check the response. Set `WEBHOOK_URL` privately in your shell.

```bash
(
  set -o pipefail
  curl --silent --show-error --max-time 30 --write-out '\n%{http_code}' \
    -H 'Content-Type: application/json' \
    --data-binary '{"temperature":18.2,"online":true}' \
    "${WEBHOOK_URL:?Set the permanent webhook URL}" |
  python3 -c '
import json, sys
body, _, status = sys.stdin.buffer.read().rpartition(b"\n")
try:
    result = json.loads(body)
except ValueError:
    result = None
if not (b"200" <= status < b"300" and isinstance(result, dict)
        and result.get("ok") is True and result.get("captured", False) is False):
    sys.exit("HTTP Data Bridge did not confirm the update. Check the URL and response.")
print("Snapshot accepted")
'
)
```

For a large message, use `--data-binary @payload.json` with a UTF-8 file. The panel also generates examples for PowerShell, Node.js 18+ and PHP CLI with the curl extension.

| Response | Meaning and next step |
| --- | --- |
| HTTP 200 and `{"ok":true}` | The bridge accepted the snapshot. Check the mapping count and entity statuses separately. |
| HTTP 200 with `"ok":true` and `"captured":true` | A temporary setup endpoint captured the sample. Switch to the permanent URL after saving. |
| Empty or HTML response, even with HTTP 200 | Delivery is unconfirmed. Verify the URL, source status, network and reverse proxy. |
| HTTP 400 | Check JSON syntax, UTF-8, numeric range and nesting. `integer_out_of_range` means a whole number needs quoting or correction. |
| HTTP 409 with `already_captured` | A previous valid sample won. Start a new setup URL to replace it. |
| HTTP 413 | The payload exceeds the size limit. |
| HTTP 503 with `source_changed` | The source changed while receiving data. Once it is ready, retry with the **current** complete snapshot. |

A permanent reply such as `{"ok":true,"matched":1,"retained":1,"total":2,"result":"partial"}` reports how many mappings matched this request and how many omitted readings were kept. The result is `applied`, `partial` or `no_matches`. Counts describe mapping compatibility, including explicit nulls. Check the source card for actual entity availability. Zero matches still accepts the snapshot. If a source has mappings, the panel warns **No configured fields matched this request** even when it retained every previous reading. If you removed the last mapping, **Edit entities** lets you add fields again. Disabled sources have no registered handler and Home Assistant may return an empty 200. Always check the JSON confirmation.

The bridge accepts up to **256 KiB (262,144 bytes)** inclusive and up to **128 levels** below the root. Use finite JSON numbers. Integer literals must be between `-9223372036854775808` and `18446744073709551615` inclusive anywhere in the document, including nested and unselected fields. Quote identifiers such as `"9007199254740993"` to preserve digits across senders and clients. An invalid document leaves the previous snapshot intact.

### Partial updates and timeouts

For senders that publish only changes, choose **Source settings → When a field is missing → Keep its last value**. In the native form, enable **Keep the last value for missing fields**. For example, send `{"temperature":20,"online":true}` followed by `{"temperature":21}`. Temperature becomes 21. Online stays on until its own timeout. Sending `{"online":null}` explicitly changes Online to unknown. An incompatible value makes that field unavailable. A missing field without a previous value stays unavailable.

Each field keeps its receive time across reloads. Older snapshots use the original source receive time. A timeout of zero keeps retained values indefinitely. Switching back to complete snapshots takes effect with the next POST.

**Update overdue** is an optional diagnostic binary sensor. Enable it from the source device’s entity list. With a timeout set it starts unknown, turns on after one timeout without a first message and turns off on a valid request. After that it tracks silence since the last accepted message, including a partial or zero-match message. Check individual field availability for stale values. The diagnostic is unavailable when the source or timeout is disabled.

### Test JSON before sending it

On a source card choose **Test JSON**, paste your proposed JSON and choose **Check JSON**. The panel explains which fields would update, stay unchanged, become unknown or become unavailable. It also flags disabled and unregistered entities. A repeated compatible reading refreshes its receive time, while a retained field keeps its deadline. A stale reading becomes fresh again when explicitly sent. Preview becomes available once Home Assistant has applied your saved settings and the source has at least one field. Timestamp comparisons use the whole seconds Home Assistant publishes, while the bridge keeps the full incoming timestamp. If the source configuration changes, the panel keeps your proposed JSON and clears the old results. Check the JSON again against the new settings. This check leaves stored values, timestamps and request feedback unchanged. Use a real POST to test connectivity.

![Preview showing that Temperature would update while the missing Online field would become unavailable](docs/verification/snapshot-preview.png)

### Live setup and drafts

Choose **Send a test request** for a temporary URL. Correct a rejected request and try again. The first valid POST supplies the sample. Choosing **Use these fields** in the setup URL’s request builder closes the temporary webhook and uses your example directly. **Back** returns to the builder. A second valid POST while that capture is still registered gets HTTP 409. Once the setup endpoint closes, use the permanent URL. Copying a URL or snippet sends nothing.

Panel setup URLs and draft samples have a 15-minute timer. If Home Assistant removes the panel while the tab is hidden, the same administrator can resume setup, edited example JSON or a **Test JSON** draft on the same page for up to 15 minutes. Drafts stay in memory. Run **Check JSON** again for current results. Explicit cancellation, leaving the page or a full reload ends that browser session. Choose **Keep editing** to extend an active draft. Use **Start a new setup URL** for an expired capture or **Replace sample** to restore an expired example. Review your selections again. Switching between simple fields and JSON preserves manual edits separately while the dialog is open.

Open **View or edit JSON** to adjust the request. [See the webhook screen on desktop](docs/verification/connection-screen.png) or [a phone in dark mode](docs/verification/connection-mobile-dark.png). The private URLs in these screenshots are masked.

**Copy shareable code** uses sample values and `WEBHOOK_URL`. **Copy with URL** includes the private endpoint and working JSON. If you opt into setup values, the working example includes only the selected paths. A selected group or entire request includes all its contents. Check inferred types on older mappings and any warnings about incompatible sample shapes. When another administrator changes the source, choose **Review updated mappings** before copying. Under **Previous working JSON**, you can copy your previous draft or swap it with the current one. The panel asks before replacing an earlier edit.

## Mapping values

The panel shows objects as **groups** and arrays as **lists**. Select individual leaves or store a whole group, list or request in a sensor attribute. Use search and **Show technical details** to distinguish similar fields. For example, the first temperature in a `rooms` list has the path `/rooms/0/temperature`. List positions start at zero in paths and at **Item 1** in the UI. Use stable object keys for items that change order.

| JSON value | Mapping |
| --- | --- |
| String or number | Sensor state or `value` attribute. A scalar body such as `7` appears as **Value**. |
| `true` or `false` | Binary sensor, Sensor state or `value` attribute. Binary sensors default to JSON booleans. |
| `null` | Scalar and binary sensors show unknown, including sensors with units. Attribute storage can keep the JSON null. |
| Object, array, entire structured request or text over 255 characters | Sensor with **Store value in an attribute**. |

A normal sensor that later receives a group, list or overlong state becomes unavailable. A numeric sensor with a unit needs a number or a configured conversion. The **Matched** count describes compatibility with the mappings. A repeated value may leave the Home Assistant state unchanged. A disabled entity can match a mapping and still be disabled in Home Assistant.

Home Assistant reserves the exact state strings `"unknown"` and `"unavailable"`. A text sensor still accepts them, but Home Assistant treats them as special states. Choose **Store value in an attribute** to keep them as ordinary text. The editor, preview and request feedback warn about these strings. For affected requests, the webhook reply includes a `warnings` object keyed by zero-based mapping index, such as `{"0":"reserved_unavailable"}`. JSON `null` remains a normal unknown reading.

### Input conversion

Strict JSON types remain the default. In the mapping editor choose an input conversion for a specific field. Native setup offers binary options at entity selection and numeric options at sensor storage.

- **Numeric text** accepts a string containing a finite JSON number such as `"21.4"`. Keep IDs as ordinary text.
- **ON / OFF** and **Text true / false** are case-insensitive. **Integer 1 / 0** accepts JSON integers. Each binary mode also accepts actual booleans.
- **ISO 8601 timestamp** needs a time zone, for example `"2026-12-27T18:00:00Z"`. Leave the unit blank.
- Binary device classes include connectivity, motion, occupancy, door, window, moisture, battery and problem. Choose a class whose on state matches your sender.

### Measurement presets

Generic sensors remain the default. For numeric states you can opt into a measurement preset and choose the unit sent in the JSON. Home Assistant can use the resulting metadata for long-term statistics.

| Preset | Incoming units | Home Assistant state class |
| --- | --- | --- |
| Temperature | °C or °F | `measurement` |
| Power | W or kW | `measurement` |
| Humidity or battery | % | `measurement` |
| Voltage, current or frequency | V or mV, A or mA, Hz | `measurement` |
| Pressure | hPa, bar or Pa | `measurement` |
| Illuminance | lx | `measurement` |
| Carbon dioxide or PM2.5 | ppm or µg/m³ respectively | `measurement` |
| Duration | s, min or h | `measurement` |
| Energy counter that increases and may reset to zero | kWh | `total_increasing` |

Choose the counter only for a non-negative, increasing meter. A decrease is treated as a reset. Use a generic sensor for a reading that can rise and fall, such as a net balance. The bridge never infers a counter from a field name or unit.

### Attribute storage and history

For this JSON you can map `/backup/progress` as a percentage and `/online` as a Binary sensor, or select `/backup` as a structured sensor.

```json
{"backup":{"status":"running","progress":73},"online":true}
```

An attribute-backed sensor uses the receive timestamp as its state. The selected JSON is available as `state_attr('sensor.backup', 'value')` in a Home Assistant template. **View value** fetches it on demand in the panel. When the panel detects a change, choose **Refresh value** to fetch the latest JSON. The `value_changed_at` attribute identifies the last change, including nested JSON type changes such as `true` to `1`. Recorder keeps timestamp history and excludes both `value` and `value_changed_at`. The bridge stores the latest selected values for restart recovery. Selecting the entire request retains every field.

In **Source settings**, choose **Last changed** under **Timestamp for values stored in attributes** to reduce history rows for repeated identical readings. This option also appears at review when adding an attribute sensor. This keeps the original change time even when a repeated reading renews its timeout. **Last received** remains precise. For high-frequency sources, consider excluding just the Last received entity from Recorder if its history is unnecessary.

The bridge schedules a disk checkpoint 10 seconds after the first unsaved change, even if updates keep arriving. A clean unload flushes the latest snapshot. Abrupt power loss can lose changes since the last completed write. Detailed request outcomes are in memory. After a reload the card shows the restored values and waits for a new request to report mapping results.

## Reconfiguring

- **Source settings** changes the name, timeout, local-only policy or enabled status. After changing **Local network only**, check the address in **Webhook & examples** and update your sender if it changed. Disabling a source preserves its mappings and webhook ID. If you create a source with **Enable source after setup** off, the bridge waits until you enable it to request a permanent Cloud endpoint.
- In **Edit entities**, expand an entity to change its name, unit or preset, or remove its mapping. For longer lists, search by name or JSON path. Use **Add fields from JSON** to add fields or change entity types. A field absent from that example stays mapped by default. Changing an input unit clears that field’s stored reading until the next compatible value arrives. This also applies if you edit an unloaded source before restoring a snapshot from v1.3.0. Update the sender to use the new unit. Other mappings retain their readings.
- **More → Delete source** asks you to confirm removal of the source, webhook, mappings and entities. To pause updates while keeping the configuration, clear **Enable source** in **Source settings**.
- In a search box, **Escape** clears the search first. **Close** or **Escape** asks before discarding edited settings, JSON or a temporary URL. Choose **Keep editing** to return to the draft.
- **Back** keeps pending additions visible. Choose **Review discovered fields** to revisit them. Check the [list of changes](docs/verification/mapping-change-review.png) before saving. Changing between Sensor and Binary sensor creates a different entity ID.
- If someone else saves first, use **Review against latest** to reconcile edits. Review clears pending URL regeneration. Select it again if you still need a new URL. Review the current source again before confirming a deletion.

Live discovery uses a separate temporary webhook. Renaming a source, rotating its URL or editing another mapping keeps unchanged entities live. Changing a binary sensor class or input conversion preserves the entity and only changes its state if the resulting reading changes. Edits carry the latest compatible readings forward in memory, even if a disk checkpoint failed. A restart can only restore the last successful checkpoint. If a snapshot contains an invalid receipt time or inconsistent unit metadata, affected readings stay unavailable until the sender supplies fresh data. Changing a unit or removing and re-adding a mapping clears its previous reading, even if you restore the original unit or path before the integration reloads. Other mappings keep their readings. A source waiting for its first message keeps its timeout deadline across edits while enabled. Native Home Assistant reconfiguration also supports settings and discovery.

### Replace a private URL

In **Source settings**, select **Replace webhook URL**, tick **Replace the URL when I save** and confirm the change. This retires the old endpoint. Wait for the Cloud URL check to finish. Copy the replacement from **Webhook & examples**, update every sender and verify a fresh reading. Native reconfiguration offers the same option. Source identity, retained entities, history and stored readings survive. Old Cloud endpoint cleanup retries if the provider is offline. An unregistered URL can still return an empty HTTP 200.

## Local and remote URLs

Keep **Local network only** enabled for local senders. Use a host and port the sender can reach. If Home Assistant supplies only a path such as `/api/webhook/…`, the panel uses the browser address to complete it. A remote browser address may be unsuitable for a local device. Configure the internal Home Assistant URL or use your reachable local base address with that same path.

On startup, the bridge registers webhooks before checking Cloud endpoints and retrying cleanup. Cloud reconciliation runs independently of unrelated local edits. Failed endpoint handovers retry automatically after 10 seconds. A save response can contain a provisional URL. WebSocket clients should refresh `http_data_bridge/sources` and wait for `endpoint_ready` before copying the URL.

With local-only disabled, the bridge uses a Nabu Casa cloudhook when Home Assistant Cloud is connected with an active subscription. It reuses the stored cloudhook when available. If Cloud is unavailable or times out, the bridge offers the regular Home Assistant webhook, preferring the configured external address. Check reachability before switching a sender. It retries Cloud reconciliation on reconnection and periodically. Recheck **Webhook & examples** after recovery.

## Privacy and troubleshooting

- Treat webhook and cloudhook URLs as secrets. Anyone who can reach the endpoint and knows its URL can send values. Keep private snippets and real payloads out of public issues.
- Management, preview and on-demand attribute access in the panel require an administrator. Home Assistant entities are available through normal Home Assistant permissions.
- Setup samples stay in the active flow or draft. The configuration stores selected paths and type information. The snapshot store keeps selected values. A private cleanup queue can retain source or webhook IDs while removal is pending.
- Check **Last received**, the source card and the last request details first. Requests stopped by the network, a proxy or Home Assistant before reaching the handler may leave the panel waiting.
- From the HTTP Data Bridge integration entry in **Settings → Devices & services**, choose **Download diagnostics**. The bridge summary includes versions, mapping counts, endpoint status, time since acceptance, rejection codes and pending cleanup counts. It excludes names, IDs, paths, URLs, samples and readings. Review the full Home Assistant download before sharing it.
- Pending removals retry while the integration is running and when it next loads. Check for pending cleanup before uninstalling the integration entirely.

## Upgrading from v0.1.x

v0.1.x stored each push source as a separate Home Assistant config entry. v0.2 automatically consolidates those entries beneath one **HTTP Data Bridge** parent entry.

The migration deliberately preserves each source's previous config-entry ID as its stable source ID. This allows existing webhook IDs, entity unique IDs, device identifiers, entity history, and persisted last values to remain associated with the same logical source.

A previously disabled v0.1 source remains disabled after migration.

Existing pre-v0.4 Sensor mappings continue using state storage unless you enable attribute storage.

## Scope and contributing

This integration is for senders that can push JSON over HTTP. It creates mapped entities and a **Last received** timestamp per source. It does not poll REST APIs, handle form-encoded data, evaluate arbitrary expressions, discover unmapped fields automatically, or add authentication beyond the private URL. Use a Home Assistant webhook automation when you only need a trigger. MQTT is also an option for installations that already have a broker.

For local verification see [Running the bridge checks](tests_core/README.md). For versioning and publication see [Releasing HTTP Data Bridge](RELEASING.md).

## License

MIT
