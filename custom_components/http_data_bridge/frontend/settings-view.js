// The editor stores exact seconds, including durations outside the common choices.
import { escapeHtml } from "./mapping-view.js";

const durations = [60, 300, 900, 1800, 3600, 21600, 86400];

export function durationLabel(seconds) {
  if (!seconds) return "Never";
  for (const [size, unit] of [[86400, "day"], [3600, "hour"], [60, "minute"], [1, "second"]]) {
    if (seconds % size === 0) {
      const count = seconds / size;
      return `${count} ${unit}${count === 1 ? "" : "s"}`;
    }
  }
}

export function updateHint(editor) {
  const never = editor.staleMode === "never";
  const seconds = Number(editor.staleDuration);
  if (!never && (!Number.isSafeInteger(seconds) || seconds <= 0)) return "Enter a positive whole number of seconds.";
  if (!editor.partial) {
    return never ? "Include every field in each request. Readings do not expire between requests."
      : `Include every field in each request. Readings expire after ${durationLabel(seconds)} without an update.`;
  }
  return never ? "Each field keeps its last value until you send it again."
    : `Each field expires ${durationLabel(seconds)} after its own last update. Sending other fields won’t extend that time.`;
}

export function sampleMethods(editor) {
  const methods = [["paste", "Paste JSON"], ["live", "Send a test request"], ["build", "Build an example"]];
  return `<fieldset class="options"><legend>Where should the example come from?</legend>
    ${methods.map(([key, title]) => `<label class="choice">
      <input data-key="method" type="radio" name="method" value="${key}" ${editor.method === key ? "checked" : ""}>${title}
    </label>`).join("")}
  </fieldset>`;
}

function updateSettings(editor) {
  const seconds = Number(editor.staleDuration);
  const choice = editor.staleMode === "never" ? "never"
    : editor.customDuration || !durations.includes(seconds) ? "duration" : String(seconds);
  return `<div class="form">
    <label>Mark readings unavailable after
      <select data-key="stale-mode">
        <option value="never" ${choice === "never" ? "selected" : ""}>Never</option>
        ${durations.map((value) => `<option value="${value}" ${choice === String(value) ? "selected" : ""}>${durationLabel(value)}</option>`).join("")}
        <option value="duration" ${choice === "duration" ? "selected" : ""}>Custom</option>
      </select>
    </label>
    ${choice === "duration" ? `<label>Duration in seconds
      <input data-key="stale" type="number" inputmode="numeric" min="1" step="1" value="${escapeHtml(editor.staleDuration)}"
        aria-describedby="update-hint" ${editor.durationError ? 'aria-invalid="true"' : ""}>
    </label>` : ""}
    <fieldset class="options" aria-describedby="update-hint null-hint">
      <legend>When a field is missing</legend>
      <label class="choice"><input data-key="partial" type="radio" name="missing" value="clear" ${editor.partial ? "" : "checked"}>Mark it unavailable</label>
      <label class="choice"><input data-key="partial" type="radio" name="missing" value="keep" ${editor.partial ? "checked" : ""}>Keep its last value</label>
      <small id="update-hint" aria-live="polite" class="${editor.durationError ? "problem" : ""}">${updateHint(editor)}</small>
      <small id="null-hint">Sending <code>null</code> sets a regular or binary sensor to Unknown. Attributes keep the JSON value.</small>
    </fieldset>
  </div>`;
}

export function historySetting(editor) {
  if (![...editor.mappings.values()].some((field) => field.store_in_attribute)) return "";
  return `<div class="field-help">
    <label for="attribute-time">Timestamp for values stored in attributes</label>
    <select id="attribute-time" data-key="changesOnly" aria-describedby="history-hint">
      <option value="received" ${editor.changesOnly ? "" : "selected"}>Last received</option>
      <option value="changed" ${editor.changesOnly ? "selected" : ""}>Last changed</option>
    </select>
    <small id="history-hint">Choose Last changed to skip repeat readings in history. The source still shows when it last received an update.</small>
  </div>`;
}

export function settingsView(editor) {
  const add = editor.mode === "add";
  const accessChanged = !add && editor.localOnly !== !!editor.baseline?.local_only;
  return `<div class="form">
    <label>Source name
      <input data-key="name" required value="${escapeHtml(editor.name)}" placeholder="e.g. Garden weather station">
    </label>
    ${add ? sampleMethods(editor) : ""}
    <div class="options">
      ${add ? "" : `<label class="check"><input data-key="enabled" type="checkbox" ${editor.enabled ? "checked" : ""}>Enable source</label>`}
      <label class="check"><input data-key="local" type="checkbox" aria-describedby="access-hint" ${editor.localOnly ? "checked" : ""}>Local network only</label>
      <small id="access-hint" class="indented">${editor.localOnly ? "Only senders on your local network can use this URL." : "Anyone who can reach the webhook and knows the URL can send updates. Keep the URL private."}${accessChanged ? " The webhook URL may change. Check Webhook &amp; examples after saving." : ""}</small>
    </div>
    ${add ? `<details data-section="updates" class="settings-section" ${editor.durationError ? "open" : ""}>
      <summary>Update settings</summary>
      ${updateSettings(editor)}
      <label class="check"><input data-key="enabled" type="checkbox" ${editor.enabled ? "checked" : ""}>Enable source after setup</label>
    </details>` : `${updateSettings(editor)}${historySetting(editor)}
      <details class="settings-section" data-section="rotation">
        <summary>Replace webhook URL</summary>
        <label class="check"><input data-key="rotate" type="checkbox" aria-describedby="rotate-hint" ${editor.rotate ? "checked" : ""}>Replace the URL when I save</label>
        <small id="rotate-hint" class="indented">The old URL will stop working. Update every sender that uses it.</small>
      </details>`}
  </div>`;
}

export function reviewSettings(editor) {
  const seconds = editor.staleMode === "never" ? 0 : Number(editor.staleDuration);
  return `<div class="form review-settings">
    <div><b>${editor.enabled ? "Enabled" : "Disabled"} · ${editor.localOnly ? "Local network only" : "Local and remote"}</b>
      <small>${editor.partial ? "Keep missing values" : "Mark missing fields unavailable"} · ${seconds ? "Expires after " + durationLabel(seconds) : "No expiry"}</small>
    </div>
    ${historySetting(editor)}
  </div>`;
}
