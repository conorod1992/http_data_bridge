// Stateless HTML for mapping, discovery and review. User data is escaped here.
import { exampleWarning, savedMappings, technicalType, typeChanged, visibleMappings } from "./editor.js";
import { parentPath, searchNodes, treeIndex, visibleGroup } from "./mapping-tree.js";

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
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
        <label>Home Assistant entity name
          <input data-path="${escapeHtml(node.path)}" data-field="name" value="${escapeHtml(mapping.name)}">
        </label>
        <div class="info-box"><b>Creates a Sensor</b><span>The selected ${node.path === "" ? "request" : node.kind === "array" ? "list" : "group"} is stored in the sensor's <code>value</code> attribute. The sensor state shows when the data was last received.</span></div>
        ${warning ? `<small class="problem">${escapeHtml(warning)}</small>` : ""}
        ${this._technical ? `<small>Technical path: <code>${escapeHtml(node.path || "$")}</code> · ${escapeHtml(technicalType(node))}</small>` : ""}
      </div>`;
    }

    const sensor = mapping.platform === "sensor";
    const requiredAttribute = !!node.requires_attribute;
    const canHaveUnit = sensor && !mapping.store_in_attribute && (node.is_number || !!mapping.unit || mapping.conversion === "number");
    return `<div class="mapping-editor">
      <label>Home Assistant entity name
        <input data-path="${escapeHtml(node.path)}" data-field="name" value="${escapeHtml(mapping.name)}">
      </label>
      <label>Entity type
        <select data-path="${escapeHtml(node.path)}" data-field="platform">
          <option value="sensor" ${sensor ? "selected" : ""}>Sensor</option>
          ${node.is_boolean || !sensor || node.kind === "null" || node.validConversions?.some(key => key !== "number") ? `<option value="binary_sensor" ${!sensor ? "selected" : ""}>Binary sensor</option>` : ""}
        </select>
        <small>${mapping.platform === "binary_sensor" ? "Binary sensors are designed for simple Yes/No or On/Off values." : "Sensors hold a value such as text, a number, or a timestamp."}</small>
      </label>
      ${sensor ? `<label class="check attribute-option"><input data-path="${escapeHtml(node.path)}" data-field="store" type="checkbox" ${mapping.store_in_attribute ? "checked" : ""} ${requiredAttribute && mapping.store_in_attribute ? "disabled" : ""}><span><b>Store value in an attribute instead of the sensor state</b><small>Home Assistant sensor states are limited to 255 characters. Use this for long text or structured data.${requiredAttribute ? ` Required for this example (${escapeHtml(friendly)} cannot fit in a normal sensor state).` : ""}</small></span></label>` : ""}
      ${structured ? `<button data-action="remove-mapping" data-path="${escapeHtml(node.path)}">Remove mapping</button>` : ""}
      ${this._formatControls(mapping, node)}
      ${canHaveUnit ? this._measurementControls(mapping) : ""}
      ${warning ? `<small class="problem">${escapeHtml(warning)}</small>` : ""}
      ${this._technical ? `<small>Technical path: <code>${escapeHtml(node.path || "$")}</code> · ${escapeHtml(technicalType(node))}</small>` : ""}
    </div>`;
  }

  _nodeGroup(key, nodes, depth = 0) {
    const { visible, more } = visibleGroup(this._editor, key, nodes);
    const rows = visible.map((node) => this._nodeHtml(node, depth)).join("");
    return rows + (more > 0 ? `<button data-action="show-more" data-path="${escapeHtml(key)}">Show more (${more} remaining)</button>` : "");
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
      ? `<small class="technical">Path: <code>${escapeHtml(node.path || "$")}</code> · ${escapeHtml(technicalType(node))}</small>`
      : "";

    if (structured) {
      const expanded = this._expanded.has(node.path);
      const noun = node.kind === "array" ? "list" : "group";
      const children = expanded
        ? this._nodeGroup(node.path, this._children(node.path), depth + 1)
        : "";
      return `<div class="tree-node container-node depth-${Math.min(depth, 5)}">
        <div class="container-head">
          <button class="container-title" data-action="toggle-node" data-path="${escapeHtml(node.path)}" aria-expanded="${expanded}">
            <span aria-hidden="true">${expanded ? "▾" : "▸"}</span><span><b>${escapeHtml(name)}</b><small>${escapeHtml(preview)}</small>${technical}</span>
          </button>
          <button class="secondary ${mapping?.store_in_attribute ? "selected" : ""}" data-action="select-whole" data-path="${escapeHtml(node.path)}">${mapping?.store_in_attribute ? `Remove whole ${noun} sensor` : `Use entire ${noun} as one sensor`}</button>
        </div>
        ${selected ? this._mappingEditor(node, mapping) : ""}
        ${expanded ? `<div class="children">${children || '<div class="empty-child">This group is empty.</div>'}</div>` : ""}
      </div>`;
    }

    return `<div class="tree-node leaf-node depth-${Math.min(depth, 5)} ${selected ? "selected-node" : ""}">
      <label class="leaf-select">
        <input type="checkbox" data-path="${escapeHtml(node.path)}" data-field="selected" ${selected ? "checked" : ""}>
        <span><b>${escapeHtml(name)}</b><small>Example value · ${escapeHtml(preview)}</small>${technical}</span>
      </label>
      ${node.truncated ? `<button data-action="expand-value" data-path="${escapeHtml(node.path)}">${expandedText ? "Shorten preview" : "Show full value"}</button>` : ""}
      ${selected ? this._mappingEditor(node, mapping) : ""}
    </div>`;
  }

  _advancedRootHtml() {
    const root = this._index.byPath.get("");
    if (!root || !this._structured(root)) return "";
    const selected = this._editor.mappings.has("");
    const mapping = this._editor.mappings.get("");
    return `<details class="advanced" ${selected ? "open" : ""}>
      <summary>Advanced options</summary>
      <div class="advanced-body">
        <p>Most people should choose individual values above. You can instead keep the complete JSON request as one sensor.</p>
        <button class="secondary ${mapping?.store_in_attribute ? "selected" : ""}" data-action="select-whole" data-path="">${mapping?.store_in_attribute ? "Remove entire-request sensor" : "Use the entire request as one sensor"}</button>
        ${selected ? this._mappingEditor(root, mapping) : ""}
        ${this._technical ? `<small>Technical JSON Pointer for the entire document: <code>$</code> (internally an empty pointer).</small>` : ""}
      </div>
    </details>`;
  }

  selection() {
    const root = this._index.byPath.get("");
    const topLevel = root && !this._structured(root) ? [root] : this._children("");
    const query = this._editor.search?.trim();
    const matches = query ? searchNodes(this._editor.nodes, query, this._expanded) : topLevel;
    const leafCount = this._leafCount();
    const containerCount = this._containerCount();
    const selectedCount = this._editor.mappings.size;
    return `<div class="mapping-step">
      <div class="mapping-intro">
        <div>
          <h3>Choose what you want in Home Assistant</h3>
          <p class="lead">Select individual values below. Groups and lists can also be kept whole when you need the complete structured data.</p>
          <small>Found ${leafCount} individual ${leafCount === 1 ? "value" : "values"}${containerCount ? ` and ${containerCount} ${containerCount === 1 ? "group/list" : "groups/lists"}` : ""}.</small>
        </div>
        <button class="secondary" data-action="technical">${this._technical ? "Hide technical details" : "Show technical details"}</button>
      </div>
      <div class="selection-summary"><b>${selectedCount}</b> ${selectedCount === 1 ? "Home Assistant entity" : "Home Assistant entities"} selected</div>
      <label>Find a field<input data-key="search" type="search" placeholder="Name or JSON path" value="${escapeHtml(this._editor.search || "")}"></label>
      <div class="tree">${this._nodeGroup(query ? "search" : "", matches) || '<div class="empty">No matching fields.</div>'}</div>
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
      <p class="lead">Existing mappings are kept. Provide another sample to check these fields or deselect new fields before saving.</p>
      ${missing.map((field) => {
        const kept = mappings.has(field.path);
        const action = kept ? "remove-mapping" : "restore-mapping";
        const label = kept ? (savedPaths.has(field.path) ? "Remove mapping" : "Deselect field") : "Keep mapping";
        return `<div class="row"><span><b>${escapeHtml(field.name)}</b> <code>${escapeHtml(field.path || "$")}</code>${kept ? "" : " · Will be removed"}</span>
          <button data-action="${action}" data-path="${escapeHtml(field.path)}">${label}</button></div>`;
      }).join("")}
    </section>`;
  }

  _formatControls(field, node) {
    if (field.store_in_attribute) return "";
    const path = escapeHtml(field.path);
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
    return conversion + (timestamp ? `<label>Time format<select data-field="preset" data-path="${path}">
      <option value="">Plain text</option>${options([["timestamp", "ISO 8601 with time zone"]], field.preset)}</select></label>` : "");
  }

  _measurementControls(field) {
    const path = escapeHtml(field.path);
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
      <small>Use the unit sent in your JSON.</small>
    </label>`;
  }

  entities() {
    const editor = this._editor;
    return `<div class="mapping-step">
      <p class="lead">Rename entities, edit known numeric units, or remove mappings. To discover fields or check a new format, provide an example.</p>
      <div><button data-action="discover">Discover fields</button>${editor.draftId ? '<button data-action="resume-mappings">Review discovered fields</button>' : ""}</div>
      ${visibleMappings(editor).map((old) => {
        const path = escapeHtml(old.path);
        const field = editor.mappings.get(old.path);
        if (!field) return `<div class="info-box"><b>${escapeHtml(old.name)} will be removed</b><div><button data-action="restore-mapping" data-path="${path}">Keep mapping</button></div></div>`;
        const pending = !savedMappings(editor).has(old.path);
        const numeric = field.platform === "sensor" && !field.store_in_attribute && (this._index.byPath.get(old.path)?.is_number || old.exampleKind === "number" || field.conversion === "number" || field.unit);
        return `<section class="tree-node">
          <div class="entity-heading"><b>${escapeHtml(field.name)}${pending ? " · Pending addition" : ""}</b><small>${escapeHtml(field.path || "$")} · ${this._entityType(field)}</small></div>
          <div class="mapping-editor">
            <label>Home Assistant entity name<input data-path="${path}" data-field="name" value="${escapeHtml(field.name)}"></label>
            ${this._formatControls(field, this._index.byPath.get(old.path))}
            ${numeric ? this._measurementControls(field) : ""}
            <div><button data-action="remove-mapping" data-path="${path}">Remove mapping</button></div>
          </div>
        </section>`;
      }).join("") || '<p class="lead">No entities mapped yet.</p>'}
    </div>`;
  }

  _entityType(field) {
    return field.platform === "binary_sensor" ? "Binary sensor" : field.store_in_attribute ? "Sensor with attribute storage" : "Sensor";
  }

  review() {
    const editor = this._editor;
    const saved = savedMappings(editor);
    const rows = [...new Set([...saved.keys(), ...editor.mappings.keys()])].map((path) => {
      const before = saved.get(path);
      const after = editor.mappings.get(path);
      const field = after || before;
      const changedType = before && after && typeChanged(after, before);
      const details = [];
      const presetLabel = (item) => this._presets?.[item?.preset]?.label || item?.preset || "Generic sensor";
      if (before && after && before.conversion !== after.conversion) details.push("Input conversion changed");
      if (before && after && before.preset !== after.preset) details.push(`Preset from ${presetLabel(before)} to ${presetLabel(after)}`);
      if (before && after && before.name !== after.name) details.push(`Name from ${before.name} to ${after.name}`);
      if (before && after && before.unit !== after.unit) details.push(`Unit from ${before.unit || "none"} to ${after.unit || "none"}`);
      if (changedType) details.push(`Type from ${this._entityType(before)} to ${this._entityType(after)}`);
      if (before && !after) details.push("The mapped entity will be removed from Home Assistant.");
      if (changedType && before.platform !== after.platform) details.push("A different entity ID will be created.");
      const action = !before ? "Add" : !after ? "Remove" : details.length ? "Change" : "Keep";
      const warning = (editor.draftId || editor.reviewBack === "mappings") && after && exampleWarning(after, this._index.byPath.get(path));
      return `<li><b>${action}</b><div><strong>${escapeHtml(field.name)}</strong><small><code>${escapeHtml(path || "$")}</code> · ${this._entityType(field)}${field.conversion ? ` · ${escapeHtml(this._options.conversions?.[field.conversion] || field.conversion)}` : ""}${field.preset ? ` · ${escapeHtml(presetLabel(field))}` : ""}${field.unit ? ` · ${escapeHtml(field.unit)}` : ""}</small>
        ${details.map((detail) => `<small>${escapeHtml(detail)}</small>`).join("")}
        ${warning ? `<small class="problem">${escapeHtml(warning)}</small>` : ""}</div></li>`;
    });
    return `<div class="mapping-step"><p class="lead">Review what Home Assistant will add, keep, change or remove before saving.</p>
      <ul class="review-list">${rows.join("")}</ul></div>`;
  }
}
