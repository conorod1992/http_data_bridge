// Source summaries and readings. Keep private webhook URLs out of this markup.
import { escapeHtml as html, escapePath } from "./mapping-view.js";
import { durationLabel } from "./settings-view.js";

export function previewHelp(source) {
  if (source.preview_ready !== false) return source.fields?.length === 0 ? "Choose Edit entities to add fields before testing JSON." : "";
  if (source.integration_status === "disabled") return "Enable the integration to test JSON.";
  if (source.endpoint_failed || source.integration_status === "not_loaded") return "Load the integration to test JSON.";
  return "You can test JSON once Home Assistant finishes applying the settings.";
}

function badge(source, status) {
  const request = source.last_request;
  if (source.endpoint_ready && (source.status === "available" || source.status === "waiting")) {
    if (source.overdue) return ["Update overdue", "attention"];
    if (request?.result === "rejected") return ["Request rejected", "attention"];
    if (request?.result === "no_matches" && request.total !== 0) return ["Check fields", "attention"];
    if (request?.warnings || (request?.result === "partial" && request.applied + request.retained < request.total)) {
      return ["Check fields", "attention"];
    }
    if (source.status === "available") return [status, "healthy"];
  }
  return [status, source.status === "stale" || source.endpoint_failed ? "attention" : "neutral"];
}

function summary(source, view) {
  const request = source.last_request;
  const parts = [];
  if (source.last_received) {
    parts.push(`<time title="${view.time}">Last received ${html(view.elapsed)}</time>`);
  }
  if (request && request.result !== "rejected") {
    const matched = request.applied === request.total
      ? (["No fields", "1 field matched", "Both fields matched"][request.total] || `All ${request.total} fields matched`)
      : `${request.applied} of ${request.total} fields matched`;
    parts.push(matched);
    if (request.retained) parts.push(`${request.retained} kept`);
  }
  if (source.overdue && source.stale_after) parts.push(`Expected within ${durationLabel(source.stale_after)}`);
  parts.push(html(view.endpoint));
  return parts.map((part) => `<span>${part}</span>`).join(" ");
}

function reading(source, field, view) {
  const id = html(source.source_id);
  const name = html(field.name);
  if (field.disabled) {
    if (field.can_enable) {
      return `<button data-action="enable-entity" data-id="${id}" data-path="${escapePath(field.path)}"
        aria-label="Enable entity ${name} in ${html(source.name)}" ${view.offline ? "disabled" : ""}>Enable entity</button>`;
    }
    return '<span class="muted">Disabled in Home Assistant</span>';
  }
  if (!field.available) return '<span class="muted">Unavailable</span>';
  if (field.attribute_backed) {
    return `<button data-action="view" data-id="${id}" data-path="${escapePath(field.path)}"
      aria-label="View value for ${name} in ${html(source.name)}">View value</button>`;
  }
  if (field.value === null) return '<span class="muted">Unknown</span>';
  if (field.platform === "binary_sensor" && typeof field.value === "boolean") {
    return field.value ? "On" : "Off";
  }
  const value = typeof field.value === "string" ? field.value : JSON.stringify(field.value);
  const unit = field.unit ? `<span class="unit">${html(field.unit)}</span>` : "";
  return `<bdi>${html(value || '""')}</bdi>${unit}`;
}

function details(field, source, view) {
  const data = view.data;
  const type = field.attribute_backed ? "Sensor · value in attribute"
    : field.platform === "binary_sensor" ? "Binary sensor" : "Sensor";
  const preset = data?.presets?.[field.preset]?.label || field.preset;
  const conversion = data?.conversions?.[field.conversion] || field.conversion;
  const description = [type, preset, conversion].filter(Boolean).map(html).join(" · ");
  return `<small class="field-meta">
    <code>${escapePath(field.path || "Entire request")}</code>
    ${field.entity_id ? `<code>${html(field.entity_id)}</code>
      <button data-action="copy-id" class="quiet" data-id="${html(field.entity_id)}"
        data-feedback="copy-id:${html(field.entity_id)}" data-label="Copy ID"
        aria-label="Copy ID for ${html(field.name)} in ${html(source.name)}">${html(view.copyIdText(field.entity_id))}</button>` : ""}
    ${description}
  </small>`;
}

function fieldReason(source, index) {
  return source.last_request?.warnings?.[index] || source.last_request?.unmatched?.[index];
}

function row(source, field, index, view, reveal) {
  const name = html(field.name);
  const open = field.entity_id && !field.disabled;
  const unit = open && field.available && field.unit && view.entityUnit(field.entity_id);
  const reason = fieldReason(source, index);
  const info = field.disabled ? (field.can_enable ? "Disabled in Home Assistant" : "Check the device or integration settings.")
    : reason === "retained" ? (field.available ? "Last value kept" : "No fresh value")
    : reason ? view.unmatched(reason, field) : "";
  // A new reading can move the issue marker. Keep the focused row addressable
  // by source and path without adding extra stops to the normal Tab order.
  const focus = view.all ? ` tabindex="-1" data-id="${html(source.source_id)}" data-path="${escapePath(field.path)}"` : "";
  return `<tr${reveal ? " data-reveal" : ""}${focus}>
    <td>
      ${open ? `<button class="entity-link" data-action="entity-info" data-id="${html(field.entity_id)}"
        aria-label="${name} in ${html(source.name)}" title="${html(field.entity_id)}">${name}</button>` : name}
      ${info ? `<small class="field-note ${reason && reason !== "retained" ? "caution" : ""}">${info}</small>` : ""}
      ${unit && unit !== field.unit ? `<small class="field-note">Sent in ${html(field.unit)}. Home Assistant shows ${html(unit)}.</small>` : ""}
      ${view.details ? details(field, source, view) : ""}
    </td>
    <td>${reading(source, field, view)}${view.details && field.available && field.platform === "binary_sensor" ? `<small class="field-meta"><code>${html(field.value)}</code></small>` : ""}</td>
  </tr>`;
}

function guidance(source, view) {
  const request = source.last_request;
  if (source.integration_status === "disabled" || source.integration_status === "not_loaded" || source.endpoint_failed) {
    return `<div class="warning">${source.integration_status === "disabled" ? "Enable HTTP Data Bridge to receive updates." : "Check the integration for setup errors."}
      <button data-action="settings" data-id="${html(source.source_id)}">Open integration in Home Assistant ↗</button></div>`;
  }
  if (!source.enabled) return '<p class="muted">Turn this source back on in Source settings.</p>';
  if (!source.endpoint_ready) {
    return `<p class="muted">${source.url_provisional ? "Checking the Cloud URL. Copying will be available when it’s ready."
      : source.integration_status === "setup_retry" ? "Home Assistant will retry setup automatically."
      : "Waiting for Home Assistant to register the webhook."}</p>`;
  }
  let message = "";
  if (request?.result === "rejected") {
    message = `${source.overdue ? "Latest request rejected. " : ""}${view.rejection}`;
  } else if (request?.result === "no_matches" && request.total !== 0) {
    message = "No configured fields matched this request. Check the JSON paths and value types.";
  } else if (source.overdue && source.last_received) {
    message = "Check that your sender is using the URL in Webhook &amp; examples.";
  }
  if (source.last_received) return message ? `<p class="caution">${message}</p>` : "";
  const key = `source-copy:${source.source_id}`;
  return `<div class="waiting"><span>${message || "Send a JSON POST to start receiving readings."}</span>
    <button data-action="copy" data-id="${html(source.source_id)}" data-feedback="${html(key)}"
      data-label="Copy webhook URL" aria-label="Copy webhook URL for ${html(source.name)}"
      ${view.copyReady ? "" : "disabled"}>${html(view.copyText)}</button></div>`;
}

export function sourceCard(source, view) {
  const id = html(source.source_id);
  const name = html(source.name);
  if (source.awaitingRefresh) {
    return `<section class="card" aria-label="${name}">
      <h2>${name}</h2>
      <p>Changes saved. Refresh to see the latest readings and settings.</p>
      <button data-action="refresh" data-id="${id}" aria-label="Refresh ${name}">Refresh</button>
    </section>`;
  }
  const [status, tone] = badge(source, view.status);
  const preview = previewHelp(source);
  const button = (action, label, extra = "") => `<button data-action="${action}" data-id="${id}"
    aria-label="${label} for ${name}" ${extra}>${label}</button>`;
  const fields = source.fields;
  const limit = 6;
  const visible = view.all ? fields : fields.slice(0, limit);
  let firstIssue = -1;
  let issueCount = 0;
  for (let i = limit; i < fields.length; i++) {
    const reason = fieldReason(source, i);
    if (!reason || reason === "retained") continue;
    if (firstIssue === -1) firstIssue = i;
    issueCount++;
  }
  const hint = issueCount > 1 ? ` · ${issueCount} more to check`
    : issueCount ? ` · Check ${html(fields[firstIssue].name)}` : "";
  const reveal = firstIssue === -1 ? limit : firstIssue;
  const rows = visible.map((field, index) => row(source, field, index, view, index === reveal)).join("");
  return `<section class="card" aria-label="${name}">
    <div class="card-head">
      <h2><button class="source-toggle" data-action="collapse" data-id="${id}" aria-expanded="${!view.collapsed}">
        <span aria-hidden="true">${view.collapsed ? "▸" : "▾"}</span><span>${name}</span>
      </button></h2>
      <span class="status ${tone}">${html(status)}</span>
    </div>
    <p class="source-meta">${summary(source, view)}</p>
    ${view.collapsed ? "" : `<div class="card-body">
      ${guidance(source, view)}
      ${source.cloud_fallback ? '<p class="warning">Cloud is unavailable. Check that the sender can reach the Home Assistant URL. Cloud will retry automatically.</p>' : ""}
      ${fields.length ? `<table class="readings">
        <caption class="sr-only">${name} · Latest readings in the sender’s units</caption>
        <thead class="sr-only"><tr><th>Entity</th><th>Latest reading</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>` : '<p>No entities yet.</p>'}
      ${fields.length > limit ? button("all-readings", view.all ? "Show fewer readings" : `Show all ${fields.length} readings${hint}`, `aria-expanded="${view.all}" class="quiet"`) : ""}
      <div class="source-actions">
        ${button("edit", "Source settings")}
        ${button("entities", "Edit entities")}
        ${button("sender", "Webhook &amp; examples")}
        ${button("preview", "Test JSON", preview ? `disabled aria-describedby="hint-${id}"` : "")}
      </div>
      ${preview ? `<small id="hint-${id}">${preview}</small>` : ""}
      <div class="source-extra">
        ${fields.length ? button("details", view.details ? "Hide paths &amp; IDs" : "JSON paths &amp; entity IDs", `class="quiet" aria-pressed="${view.details}"`) : ""}
        ${button("more", "More", `class="quiet" aria-expanded="${view.more}"`)}
      </div>
      ${view.more ? `<div class="more-actions">
        <small>${fields.length} ${fields.length === 1 ? "entity" : "entities"} · ${source.partial ? "Keep missing values" : "Mark missing fields unavailable"} · ${source.stale_after ? "Expires after " + durationLabel(source.stale_after) : "No expiry"}</small>
        ${button("delete", "Delete source", 'class="dangerText"')}
      </div>` : ""}
    </div>`}
  </section>`;
}
