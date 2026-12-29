// Stateless HTML for mapping, discovery and review. User data is escaped here.
import { exampleWarning, normalizedMapping, savedMappings, technicalType, typeChanged, visibleMappings } from "./editor.js";
import { parentPath, searchNodes, treeIndex, visibleGroup } from "./mapping-tree.js";

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

// HTML parsing replaces NUL and normalizes line endings. Preserve those keys
// as JSON strings. A normal JSON pointer is empty or begins with a slash.
export function escapePath(path) {
  return escapeHtml(/[\0\r\n]/.test(path) ? JSON.stringify(path) : path);
}

export function controlPath(element) {
  const path = element.dataset.path;
  return path?.startsWith('"') ? JSON.parse(path) : path;
}

export class MappingView {
  constructor(editor, expanded = new Set(), technical = false, presets = {}, options = {}) {
    this._editor = editor;
    this._expanded = expanded;
    this._technical = technical;
    this._presets = presets;
    this._options = options || {};
    this._index = treeIndex(editor.nodes);
  }

  _children(path) {
    return this._index.children.get(path) || [];
  }

  _decodePointerSegment(segment) {
    return segment.replaceAll("~1", "/").replaceAll("~0", "~");
  }

  _friendlyKey(value) {
    const spaced = String(value).replace(/[_-]+/g, " ").trim();
    if (!spaced) return "Value";
    return spaced.charAt(0).toUpperCase() + spaced.slice(1);
  }

  _friendlyName(node) {
    if (!node) return "Value";
    if (node.path === "") return this._structured(node) ? "Entire request" : "Value";
    const rawSegment = node.path.slice(node.path.lastIndexOf("/") + 1);
    const segment = this._decodePointerSegment(rawSegment);
    const parent = this._index.byPath.get(parentPath(node.path));
    if (parent?.kind === "array" && /^\d+$/.test(segment)) {
      return `Item ${Number(segment) + 1}`;
    }
    return this._friendlyKey(segment);
  }

  _friendlyPreview(node) {
    if (!node) return "";
    if (node.kind === "object") {
      const count = this._children(node.path).length;
      return `Group containing ${count} ${count === 1 ? "value" : "values"}`;
    }
    if (node.kind === "array") {
      const count = this._children(node.path).length;
      return `List containing ${count} ${count === 1 ? "item" : "items"}`;
    }
    if (node.kind === "boolean") return node.preview === "true" ? "Yes" : "No";
    if (node.kind === "null") return "Empty value";
    return node.preview;
  }

  _leafCount() {
    return this._index.leaves;
  }

  _containerCount() {
    return this._index.groups;
  }

  _structured(node) {
    return node.kind === "object" || node.kind === "array";
  }

  _mappingEditor(node, mapping) {
    const structured = this._structured(node);
    const friendly = this._friendlyName(node);
    const warning = exampleWarning(mapping, node);
    if (structured && mapping.store_in_attribute) {
      return `<div class="mapping-editor structured-editor">
        <label>Entity name
          <input data-path="${escapePath(node.path)}" data-field="name" value="${escapeHtml(mapping.name)}">
        </label>
        <div class="info-box"><b>Store JSON in an attribute</b><span>The selected ${node.path === "" ? "request" : node.kind === "array" ? "list" : "group"} is stored in the sensor's <code>value</code> attribute. Choose the sensor timestamp at review.</span></div>
        ${warning ? `<small class="problem">${escapeHtml(warning)}</small>` : ""}
        ${this._technical ? `<small>JSON path: <code>${escapePath(node.path || "$")}</code> · ${escapeHtml(technicalType(node))}</small>` : ""}
      </div>`;
    }

    const sensor = mapping.platform === "sensor";
    const requiredAttribute = node.requires_attribute && !node.timestamp && !node.validConversions?.includes("number");
    return `<div class="mapping-editor">
      <label>Entity name
        <input data-path="${escapePath(node.path)}" data-field="name" value="${escapeHtml(mapping.name)}">
      </label>
      <label>Entity type
        <select data-path="${escapePath(node.path)}" data-field="platform">
          <option value="sensor" ${sensor ? "selected" : ""}>Sensor</option>
          ${node.is_boolean || !sensor || node.kind === "null" || node.validConversions?.some(key => key !== "number") ? `<option value="binary_sensor" ${!sensor ? "selected" : ""}>Binary sensor</option>` : ""}
        </select>
      </label>
      ${sensor ? `<label class="check attribute-option"><input data-path="${escapePath(node.path)}" data-field="store" type="checkbox" ${mapping.store_in_attribute ? "checked" : ""} ${requiredAttribute && mapping.store_in_attribute ? "disabled" : ""}><span><b>Store value in an attribute</b><small>${requiredAttribute ? `Required for ${escapeHtml(friendly)}. Sensor states are limited to 255 characters.` : "For long text or JSON. The sensor state becomes a timestamp."}</small></span></label>` : ""}
      ${structured ? `<button data-action="remove-mapping" data-path="${escapePath(node.path)}">Remove mapping</button>` : ""}
      ${this._formatControls(mapping, node)}
      ${warning ? `<small class="problem">${escapeHtml(warning)}</small>` : ""}
      ${this._technical ? `<small>JSON path: <code>${escapePath(node.path || "$")}</code> · ${escapeHtml(technicalType(node))}</small>` : ""}
    </div>`;
  }

  _nodeGroup(key, nodes, depth = 0) {
    const { visible, more } = visibleGroup(this._editor, key, nodes);
    const rows = visible.map((node) => this._nodeHtml(node, depth)).join("");
    return rows + (more > 0 ? `<button data-action="show-more" data-path="${escapePath(key)}">Show more (${more} remaining)</button>` : "");
  }

  _nodeHtml(node, depth = 0) {
    const mapping = this._editor.mappings.get(node.path);
    const selected = !!mapping;
    const structured = this._structured(node);
    const name = this._friendlyName(node);
    const full = this._editor.expandedPreview;
    const expandedText = full?.path === node.path;
    const preview = expandedText ? full.value : this._friendlyPreview(node);
    const technical = this._technical || this._editor.search?.trim()
      ? `<small class="technical">Path: <code>${escapePath(node.path || "$")}</code> · ${escapeHtml(technicalType(node))}</small>`
      : "";

    if (structured) {
      const expanded = this._expanded.has(node.path);
      const noun = node.kind === "array" ? "list" : "group";
      const children = expanded
        ? this._nodeGroup(node.path, this._children(node.path), depth + 1)
        : "";
      return `<div class="tree-node container-node depth-${Math.min(depth, 5)}">
        <div class="container-head">
          <button class="container-title" data-action="toggle-node" data-path="${escapePath(node.path)}" aria-expanded="${expanded}">
            <span aria-hidden="true">${expanded ? "▾" : "▸"}</span><span><b>${escapeHtml(name)}</b><small>${escapeHtml(preview)}</small>${technical}</span>
          </button>
          <button class="secondary ${mapping?.store_in_attribute ? "selected" : ""}" data-action="select-whole" data-path="${escapePath(node.path)}">${mapping?.store_in_attribute ? `Remove whole ${noun} sensor` : `Use entire ${noun} as one sensor`}</button>
        </div>
        ${selected ? this._mappingEditor(node, mapping) : ""}
        ${expanded ? `<div class="children">${children || '<div class="empty-child">This group is empty.</div>'}</div>` : ""}
      </div>`;
    }

    return `<div class="tree-node leaf-node depth-${Math.min(depth, 5)} ${selected ? "selected-node" : ""}">
      <label class="leaf-select">
        <input type="checkbox" data-path="${escapePath(node.path)}" data-field="selected" ${selected ? "checked" : ""}>
        <span><b>${escapeHtml(name)}</b><small>Example value · ${escapeHtml(preview)}</small>${technical}</span>
      </label>
      ${node.truncated ? `<button data-action="expand-value" data-path="${escapePath(node.path)}">${expandedText ? "Shorten preview" : "Show full value"}</button>` : ""}
      ${selected ? this._mappingEditor(node, mapping) : ""}
    </div>`;
  }

  _advancedRootHtml() {
    const root = this._index.byPath.get("");
    if (!root || !this._structured(root)) return "";
    const selected = this._editor.mappings.has("");
    const mapping = this._editor.mappings.get("");
    return `<details class="advanced" data-section="root" ${selected ? "open" : ""}>
      <summary>Advanced options</summary>
      <div class="advanced-body">
        <p>Keep the entire JSON request in a single sensor’s <code>value</code> attribute.</p>
        <button class="secondary ${mapping?.store_in_attribute ? "selected" : ""}" data-action="select-whole" data-path="">${mapping?.store_in_attribute ? "Remove entire-request sensor" : "Use the entire request as one sensor"}</button>
        ${selected ? this._mappingEditor(root, mapping) : ""}
        ${this._technical ? `<small>JSON path: <code>$</code></small>` : ""}
      </div>
    </details>`;
  }

  fieldResults() {
    const root = this._index.byPath.get("");
    const topLevel = root && !this._structured(root) ? [root] : this._children("");
    const query = this._editor.search?.trim();
    const matches = query ? searchNodes(this._editor.nodes, this._editor.search, this._expanded) : topLevel;
    return this._nodeGroup(query ? "search" : "", matches) || '<div class="empty">No matching fields.</div>';
  }

  selection() {
    const leafCount = this._leafCount();
    const containerCount = this._containerCount();
    const selectedCount = this._editor.mappings.size;
    return `<div class="mapping-step">
      <div class="mapping-intro">
        <div>
          <p class="lead">Select fields or keep a whole group or list as one sensor.</p>
          <small>Found ${leafCount} individual ${leafCount === 1 ? "value" : "values"}${containerCount ? ` and ${containerCount} ${containerCount === 1 ? "group/list" : "groups/lists"}` : ""}.</small>
        </div>
        <button class="secondary" data-action="technical">${this._technical ? "Hide technical details" : "Show technical details"}</button>
      </div>
      <div class="selection-summary"><b>${selectedCount}</b> ${selectedCount === 1 ? "Home Assistant entity" : "Home Assistant entities"} selected</div>
      <label>Find a field<input data-key="search" type="search" placeholder="Name or JSON path" value="${escapeHtml(this._editor.search || "")}"></label>
      <div class="tree">${this.fieldResults()}</div>
      ${this._advancedRootHtml()}
      ${this._missingMappings()}
      ${this._editor.mode === "add" ? `<label class="check"><input data-key="use-sample" type="checkbox" ${this._editor.useSampleValues ? "checked" : ""}>Use the selected example values in my private working code</label>` : ""}
    </div>`;
  }

  _missingMappings() {
    const { mappings } = this._editor;
    const savedPaths = savedMappings(this._editor);
    const nodes = this._index.byPath;
    const missing = visibleMappings(this._editor).filter((field) => !nodes.has(field.path));
    if (!missing.length) return "";
    return `<section class="mapping-list"><h3>Missing from this example</h3>
      <p class="lead">${savedPaths.size ? "Existing mappings are kept. " : ""}Include new fields in the example or deselect them before saving.</p>
      ${missing.map((field) => {
        const kept = mappings.has(field.path);
        const action = kept ? "remove-mapping" : "restore-mapping";
        const label = kept ? (savedPaths.has(field.path) ? "Remove mapping" : "Deselect field") : "Keep mapping";
        return `<div class="row"><span><b>${escapeHtml(field.name)}</b> <code>${escapePath(field.path || "$")}</code>${kept ? "" : " · Will be removed"}</span>
          <button data-action="${action}" data-path="${escapePath(field.path)}">${label}</button></div>`;
      }).join("")}
    </section>`;
  }

  _formatControls(field, node, savedKind) {
    if (field.store_in_attribute) return "";
    const path = escapePath(field.path);
    const binary = field.platform === "binary_sensor";
    const choices = Object.entries(this._options.conversions || {}).filter(([key]) =>
      binary === (key !== "number") && (!node || node.validConversions?.includes(key) || key === field.conversion)
    );
    const options = (pairs, selected) => pairs.map(([key, label]) =>
      `<option value="${escapeHtml(key)}" ${key === selected ? "selected" : ""}>${escapeHtml(label)}</option>`
    ).join("");
    const conversion = choices.length ? `<label>Input conversion<select data-path="${path}" data-field="conversion">
      <option value="">Strict JSON types</option>${options(choices, field.conversion)}</select></label>` : "";
    if (binary) return conversion + `<label>Binary sensor type<select data-field="preset" data-path="${path}">
      <option value="">Generic</option>${options((this._options.binary_classes || []).map(k => [k, k.charAt(0).toUpperCase()+k.slice(1)]), field.preset)}</select></label>`;
    const timestamp = field.preset === "timestamp" || (!field.conversion && !field.unit &&
      (node?.timestamp || (!node && field.exampleKind === "string")));
    // A replacement example can differ from the saved type. Only one control
    // should own the preset, even when both types would normally offer one.
    if (timestamp) return conversion + `<label>Time format<select data-field="preset" data-path="${path}">
      <option value="">${node?.is_number ? "Generic sensor" : "Plain text"}</option>${options([["timestamp", "ISO 8601 with time zone"]], field.preset)}</select></label>`;
    const numeric = node?.is_number || savedKind === "number" || field.conversion === "number" || field.unit;
    return conversion + (numeric ? this._measurementControls(field) : "");
  }

  _measurementControls(field) {
    const path = escapePath(field.path);
    const presets = this._presets;
    const preset = presets[field.preset];
    const suggestions = Object.entries(presets).filter(([key, item]) =>
      (!field.unit || item.units.includes(field.unit)) && (field.name.toLowerCase().includes(key) ||
        (field.unit && Object.values(presets).filter(p => p.units.includes(field.unit)).length === 1)));
    const hint = !preset && suggestions.length === 1 ? `Suggested: ${escapeHtml(suggestions[0][1].label)}. ` : "";
    return `<label>Measurement preset
      <select data-path="${path}" data-field="preset">
        <option value="">Generic sensor</option>
        ${Object.entries(presets).map(([key, item]) => `<option value="${escapeHtml(key)}" ${field.preset === key ? "selected" : ""}>${escapeHtml(item.label)}</option>`).join("")}
      </select>
      <small>${hint}${field.preset === "energy_increasing" ? "Use only for an increasing meter. Home Assistant treats a decrease as a reset." : "Choose a preset to enable long-term statistics for this measurement."}</small>
    </label>
    <label>Unit of measurement
      ${preset
        ? `<select data-path="${path}" data-field="unit">${preset.units.map((unit) => `<option ${unit === field.unit ? "selected" : ""}>${escapeHtml(unit)}</option>`).join("")}</select>`
        : `<input data-path="${path}" data-field="unit" value="${escapeHtml(field.unit || "")}" placeholder="Optional, e.g. °C, %, W">`}
      <small>${savedMappings(this._editor).has(field.path) ? "Changing the unit clears the old reading until the next compatible update." : "Use the unit in your JSON."}</small>
    </label>`;
  }

  entityResults(all = visibleMappings(this._editor)) {
    const editor = this._editor;
    const query = editor.entitySearch?.trim().toLowerCase();
    const matches = query ? all.filter((old) =>
      [old.path, old.name, editor.mappings.get(old.path)?.name].some((text) => text?.toLowerCase().includes(query))
    ) : all;
    return matches.map((old) => this._entityRow(old)).join("") || (query ? "No matching entities." : "No entities yet.");
  }

  entities() {
    const editor = this._editor;
    const all = visibleMappings(editor);
    return `<div class="mapping-step">
      <div class="actions"><button data-action="discover">Add fields from JSON</button>
        ${editor.draftId ? '<button data-action="resume-mappings">Review discovered fields</button>' : ""}
      </div>
      <small>Expand an entity to edit it. To change the entity type or check a new format, supply an example with Add fields from JSON.</small>
      ${all.length > 6 || editor.entitySearch ? `<label>Find an entity<input type="search" data-key="entity-search"
        value="${escapeHtml(editor.entitySearch || "")}" placeholder="Name or JSON path"></label>` : ""}
      <div class="tree">${this.entityResults(all)}</div>
    </div>`;
  }

  _entityRow(old) {
    const editor = this._editor;
    const path = escapePath(old.path);
    const field = editor.mappings.get(old.path);
    if (!field) return `<div class="info-box"><b>${escapeHtml(old.name)} will be removed</b>
      <div><button data-action="restore-mapping" data-path="${path}">Keep mapping</button></div></div>`;
    const pending = !savedMappings(editor).has(old.path);
    const expanded = editor.openFields.has(old.path);
    const node = this._index.byPath.get(old.path);
    const title = escapeHtml(field.name.trim() || old.name.trim() || old.path || "Entire request");
    return `<section class="tree-node">
      <button class="entity-heading" data-action="toggle-entity" data-path="${path}" aria-expanded="${expanded}">
        <span aria-hidden="true">${expanded ? "▾" : "▸"}</span>
        <span><b>${title}${pending ? " · Pending addition" : ""}</b>
          <small>${escapePath(field.path || "Entire request")} · ${this._entityType(field)}${field.unit ? ` · ${escapeHtml(field.unit)}` : ""}</small>
        </span>
      </button>
      ${expanded ? `<div class="mapping-editor">
        <label>Entity name<input data-path="${path}" data-field="name" value="${escapeHtml(field.name)}"></label>
        ${this._formatControls(field, node, old.exampleKind)}
        <div><button class="dangerText" data-action="remove-mapping" data-path="${path}"
          aria-label="${pending ? "Deselect field" : "Remove mapping"} for ${title}">${pending ? "Deselect field" : "Remove mapping"}</button></div>
      </div>` : ""}
    </section>`;
  }

  _entityType(field) {
    return field.platform === "binary_sensor" ? "Binary sensor" : field.store_in_attribute ? "Sensor with attribute storage" : "Sensor";
  }

  review() {
    const editor = this._editor;
    const saved = savedMappings(editor);
    const rows = [...new Set([...saved.keys(), ...editor.mappings.keys()])].map((path) => {
      const before = saved.get(path);
      const pending = editor.mappings.get(path);
      const after = pending && normalizedMapping(pending);
      const field = after || before;
      const changedType = before && after && typeChanged(after, before);
      const details = [];
      const presetLabel = (item) => this._presets?.[item?.preset]?.label || item?.preset || "Generic sensor";
      if (before && after && before.conversion !== after.conversion) details.push("Input conversion changed");
      if (before && after && before.preset !== after.preset) details.push(`Preset from ${presetLabel(before)} to ${presetLabel(after)}`);
      if (before && after && before.name !== after.name) details.push(`Name from ${before.name} to ${after.name}`);
      if (before && after && before.unit !== after.unit) details.push(`Unit from ${before.unit || "none"} to ${after.unit || "none"}. This reading will be unavailable until the next compatible update.`);
      if (changedType) details.push(`Type from ${this._entityType(before)} to ${this._entityType(after)}`);
      if (before && !after) details.push("The mapped entity will be removed from Home Assistant.");
      if (changedType && before.platform !== after.platform) details.push("A different entity ID will be created.");
      const action = !before ? "Add" : !after ? "Remove" : details.length ? "Change" : "Keep";
      const warning = (editor.draftId || editor.reviewBack === "mappings") && after && exampleWarning(after, this._index.byPath.get(path));
      return `<li><b>${action}</b><div><strong>${escapeHtml(field.name)}</strong><small><code>${escapePath(path || "$")}</code> · ${this._entityType(field)}${field.conversion ? ` · ${escapeHtml(this._options.conversions?.[field.conversion] || field.conversion)}` : ""}${field.preset ? ` · ${escapeHtml(presetLabel(field))}` : ""}${field.unit ? ` · ${escapeHtml(field.unit)}` : ""}</small>
        ${details.map((detail) => `<small>${escapeHtml(detail)}</small>`).join("")}
        ${warning ? `<small class="problem">${escapeHtml(warning)}</small>` : ""}</div></li>`;
    });
    return `<div class="mapping-step"><h3>Entities</h3>
      <ul class="review-list">${rows.join("")}</ul></div>`;
  }
}
