# HTTP Data Bridge

Turn JSON sent by an application, script or device into Home Assistant sensors. Each sender has its own **source** with a private webhook URL, field mappings and an optional timeout. One integration can manage many sources. Setup requires no YAML.

> **Version guide**
>
> This page describes the development branch. The guided sender, mapping review, snapshot preview, measurement presets and diagnostics described below are newer than [v1.1.2](https://github.com/conorod1992/http_data_bridge/tree/v1.1.2). For an installed release, check the instructions for [its tag](https://github.com/conorod1992/http_data_bridge/releases). The [release workflow](RELEASING.md) changes the manifest version at publication.

## Installation

Use Home Assistant **2026.8.0 or later**.

- In HACS, add `https://github.com/conorod1992/http_data_bridge` as a custom repository of type **Integration**, then install **HTTP Data Bridge**.
- For manual installation, copy the complete `custom_components/http_data_bridge` directory, including `frontend` and `translations`, into `/config/custom_components/http_data_bridge`.

Restart Home Assistant. If you have an older copy of the sidebar panel open after an update, reload the browser tab.

## Quick start

1. Open **Settings → Devices & services → Add integration**. Search for **HTTP Data Bridge** and complete setup once.
2. Home Assistant opens **Create a push source** automatically. You can finish there with a pasted example or test request, then open the **HTTP Data Bridge** sidebar and choose **Connect your sender** on the existing card. To use the sidebar for the whole process, close the source form, open the panel as an administrator and choose **Add source**. Only create a source once per sender.
3. Give the source a name such as **Room A**. Use **Only allow local network requests** for a local sender. Set a timeout if the readings should become unavailable when updates stop. **Never** in the panel corresponds to `0` seconds in the native form.
4. Choose **Paste example JSON** and enter `{"temperature":18.2,"online":true}`. In the panel, choose **Use these fields**. You can also build an example in the panel or [send a live test](#live-setup-and-drafts).
5. Select **Temperature** as a Sensor in °C and **Online** as a Binary sensor. Review the paths, types and units. Choose **Save source** in the panel. [See the review on a phone](docs/verification/review-mobile.png).
6. In **Connect your sender**, wait for the permanent endpoint, choose your language and use **Copy with URL**. Run the example from the sender’s network. The setup sample alone does not populate the entities. Change the example to match your actual readings before using it regularly.
7. Look for **Valid request received** and **Matched 2 of 2 mappings**. The card shows the current values and links to the Home Assistant entities. You can also find them on the source’s device under **Settings → Devices & services → HTTP Data Bridge**.

![Room A after a complete update, with both mapped values and links to the entities](docs/verification/source-card.png)

## Sending data

**Send a complete snapshot every time.** If the source above receives only `{"temperature":20.5}`, Temperature updates and Online becomes unavailable until the sender includes a boolean again. Use separate sources for data that arrives independently.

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

The permanent reply also reports `matched`, `total` and `result` (applied, partial or no_matches). Zero matches still accepts the snapshot. Disabled sources have no registered handler and Home Assistant may return an empty 200. Always check the JSON confirmation.

The bridge accepts up to **256 KiB (262,144 bytes)** inclusive and up to **128 levels** below the root. Use finite JSON numbers. Integer literals must be between `-9223372036854775808` and `18446744073709551615` inclusive anywhere in the document, including nested and unselected fields. Quote identifiers such as `"9007199254740993"` to preserve digits across senders and clients. An invalid document leaves the previous snapshot intact.

### Check a snapshot before sending it

On a source card choose **Preview an update**, paste your proposed JSON and choose **Check snapshot**. The panel explains which fields would update, become unknown or become unavailable. It also flags disabled and unregistered entities. This check leaves stored values, timestamps and request feedback unchanged. Use a real POST to test connectivity.

![Preview showing that Temperature would update while the missing Online field would become unavailable](docs/verification/snapshot-preview.png)

### Live setup and drafts

Choose **Send a test from your app** for a temporary URL. Correct a rejected request and try again. The first valid POST supplies the sample. A second valid POST while that capture is still registered gets HTTP 409. Once the setup endpoint closes, use the permanent URL. Copying a URL or snippet sends nothing.

Panel setup URLs and draft samples have a 15-minute timer. Choose **Keep editing** to extend an active draft. Use **Start a new setup URL** for an expired capture or **Replace sample** to restore an expired example. Review your selections again. Switching between simple fields and JSON preserves manual edits separately while the dialog is open.

**Copy shareable code** uses synthetic values and `WEBHOOK_URL`. **Copy with URL** includes the private endpoint and working JSON. If you opt into setup values, the working example includes only the selected paths. A selected group or entire request includes all its contents. Check inferred types on older mappings and any warnings about incompatible sample shapes. When another administrator changes the source, choose **Review updated mappings** before copying. You can retrieve a manual edit under **Previous working JSON**.

## Mapping values

The panel shows objects as **groups** and arrays as **lists**. Select individual leaves or store a whole group, list or request in a sensor attribute. Use search and **Show technical details** to distinguish similar fields. For example, the first temperature in a `rooms` list has the path `/rooms/0/temperature`. List positions start at zero in paths and at **Item 1** in the UI. Use stable object keys for items that change order.

| JSON value | Mapping |
| --- | --- |
| String or number | Sensor state or `value` attribute. A scalar body such as `7` appears as **Value**. |
| `true` or `false` | Binary sensor, Sensor state or `value` attribute. A Binary sensor needs a real JSON boolean. |
| `null` | A generic Sensor shows unknown. Attribute storage can keep the JSON null. |
| Object, array, entire structured request or text over 255 characters | Sensor with **Store value in an attribute**. |

A normal sensor that later receives a group, list or overlong state becomes unavailable. A numeric sensor with a unit needs a number. The **Matched** count describes compatibility with the mappings. A repeated value may leave the Home Assistant state unchanged. A disabled entity can match a mapping and still be disabled in Home Assistant.

### Measurement presets

Generic sensors remain the default. For numeric states you can opt into a measurement preset and choose the unit sent in the JSON. Home Assistant can use the resulting metadata for long-term statistics.

| Preset | Incoming units | Home Assistant state class |
| --- | --- | --- |
| Temperature | °C or °F | `measurement` |
| Power | W or kW | `measurement` |
| Energy counter that increases and may reset to zero | kWh | `total_increasing` |

Choose the counter only for a non-negative, increasing meter. A decrease is treated as a reset. Use a generic sensor for a reading that can rise and fall, such as a net balance. The bridge never infers a counter from a field name or unit.

### Attribute storage and history

For this JSON you can map `/backup/progress` as a percentage and `/online` as a Binary sensor, or select `/backup` as a structured sensor.

```json
{"backup":{"status":"running","progress":73},"online":true}
```

An attribute-backed sensor uses the receive timestamp as its state. The selected JSON is available as `state_attr('sensor.backup', 'value')` in a Home Assistant template. **View value** fetches it on demand in the panel. Recorder keeps timestamp history and excludes the `value` attribute. The bridge stores the latest selected values for restart recovery. Selecting the entire request retains every field.

The bridge schedules a disk checkpoint 10 seconds after the first unsaved change, even if updates keep arriving. A clean unload flushes the latest snapshot. Abrupt power loss can lose changes since the last completed write. Detailed request outcomes are in memory. After a reload the card shows the restored values and waits for a new request to report mapping results.

## Reconfiguring

- **Source settings** changes the name, timeout, local-only policy or enabled status. Disabling a source preserves its mappings and webhook ID.
- **Edit entities** lets you rename, adjust known numeric units and presets, or explicitly remove a mapping. Go to **Discover fields** to supply a new example. A field absent from that example stays mapped by default. This is different from omitting a field in a live snapshot, which makes the value unavailable.
- **Back** keeps pending additions visible. Choose **Review discovered fields** to revisit them. Check the final add, keep, change and remove list before saving. Changing between Sensor and Binary sensor creates a different entity ID.
- If someone else saves first, use **Review against latest** to reconcile edits. Review the current source again before confirming a deletion.

Live discovery uses a separate temporary webhook. Source edits preserve the permanent webhook ID and leave unrelated sources running. Native Home Assistant reconfiguration also supports settings and discovery.

## Local and remote URLs

Keep **Only allow local network requests** enabled for local senders. Use a host and port the sender can reach. If Home Assistant supplies only a path such as `/api/webhook/…`, the panel uses the browser address to complete it. A remote browser address may be unsuitable for a local device. Configure the internal Home Assistant URL or use your reachable local base address with that same path.

With local-only disabled, the bridge uses a Nabu Casa cloudhook when Home Assistant Cloud is connected with an active subscription. It reuses the stored cloudhook when available. If Cloud is unavailable or times out, the bridge offers the regular Home Assistant webhook, preferring the configured external address. Check reachability before switching a sender. It retries Cloud reconciliation on reconnection and periodically. Recheck **Connect your sender** after recovery.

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

This integration is for senders that can push JSON over HTTP. It creates mapped entities and a **Last received** timestamp per source. It does not poll REST APIs, handle form-encoded data, apply custom transformations, discover unmapped fields automatically, or add authentication beyond the private URL. Use a Home Assistant webhook automation when you only need a trigger. MQTT is also an option for installations that already have a broker.

For local verification see [Running the bridge checks](tests_core/README.md). For versioning and publication see [Releasing HTTP Data Bridge](RELEASING.md).

## License

MIT
