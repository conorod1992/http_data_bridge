// Draft transitions are independent of the DOM and the HA connection.
import { builderPayload } from "./senders.js";

export function newBuilder(counter, url = "") {
  return {
    id: `builder-${counter}`,
    url,
    open: false,
    mode: "fields",
    tab: "powershell",
    rows: [
      {
        id: crypto.randomUUID?.() ?? `${Date.now()}-${counter}`,
        name: "",
        type: "text",
        value: "",
      },
    ],
    json: '{\n  "example": "value"\n}',
    manualJson: false,
    generatedJson: null,
    generationError: "",
  };
}

export function newEditor(source, step, builder) {
  const existing = (source?.fields || []).map((field) => ({
    path: field.path,
    name: field.name,
    platform: field.platform,
    store_in_attribute: !!field.attribute_backed,
    unit: field.unit || "",
    conversion: field.conversion || "",
    preset: field.preset || "",
    exampleKind: field.example_kind,
  }));
  return {
    mode: source ? "edit" : "add",
    sourceId: source?.source_id || null,
    revision: source?.revision,
    baseline: source,
    step,
    name: source?.name || "",
    partial: !!source?.partial,
    changesOnly: !!source?.changes_only,
    rotate: false,
    enabled: source?.enabled ?? true,
    localOnly: source?.local_only ?? false,
    staleMode: source?.stale_after ? "duration" : "never",
    staleDuration: String(source?.stale_after || 300),
    durationError: "",
    method: "paste",
    sample: "",
    draftId: null,
    expiresAt: null,
    expired: false,
    captureId: null,
    captureExpiresAt: null,
    retryDelay: 1800,
    captureUrl: null,
    captureKind: "",
    captureRejection: "",
    captureExpired: false,
    useSampleValues: false,
    nodes: [],
    visibleCounts: new Map(),
    search: "",
    existing,
    openFields: new Set(existing.length === 1 ? [existing[0].path] : []),
    entitySearch: "",
    mappings: new Map(existing.map((field) => [field.path, { ...field }])),
    builder,
  };
}

export function changeBuilderMode(builder, mode) {
  if (mode === "json" && builder.mode !== "json" && !builder.manualJson) {
    const parsed = builderPayload(builder);
    builder.json = parsed.json ?? "";
    if (parsed.error && builder.rows.some(row => row.name || row.value)) {
      builder.generationError = `${parsed.error} Fix the simple values or enter JSON here.`;
    }
  }
  builder.mode = mode === "json" ? "json" : "fields";
}


export function acceptSample(editor, result) {
  editor.draftId = result.draft_id;
  editor.expiresAt = draftDeadline(result);
  editor.expired = false;
  editor.renewError = "";
  editor.renewing = false;
  editor.retryRenewalAt = 0;
  editor.nodes = result.nodes;
  editor.visibleCounts = new Map();
  editor.search = "";
  editor.expandedPreview = null;
  editor.step = "mappings";
}

const savedIndexes = new WeakMap();

// Each edit starts from an immutable snapshot, replaced on conflict review.
export function savedMappings(editor) {
  const { existing } = editor;
  if (!savedIndexes.has(existing)) {
    savedIndexes.set(existing, new Map(existing.map((field) => [field.path, field])));
  }
  return savedIndexes.get(existing);
}

export function visibleMappings(editor) {
  const saved = savedMappings(editor);
  return [
    ...editor.existing,
    ...[...editor.mappings.values()].filter((item) => !saved.has(item.path)),
  ];
}

export function backStep(editor) {
  if (editor.step === "review") return editor.reviewBack;
  if (editor.step === "mappings") {
    if (editor.method === "paste") return "sample";
    if (editor.method === "build") return "build";
  }
  if (editor.step === "discover") return "entities";
  return editor.mode === "edit" ? "discover" : "settings";
}

// Compare elapsed time on the same clock. Older servers only supply an ISO date.
export function draftDeadline(result) {
  return Number.isFinite(result.expires_in)
    ? performance.now() + result.expires_in * 1000 : result.expires_at;
}

export function draftTimeLeft(expiresAt, now) {
  if (expiresAt == null) return null;
  const ms = typeof expiresAt === "number"
    ? expiresAt - (now ?? performance.now()) : Date.parse(expiresAt) - (now ?? Date.now());
  return Math.max(0, Math.ceil(ms / 1000));
}

// Compare and review the same text that Save sends, without changing the draft.
export function normalizedMapping(field) {
  return { ...field, name: field.name.trim(), unit: (field.unit || "").trim() };
}

export function typeChanged(mapping, old) {
  return mapping.platform !== old.platform || mapping.store_in_attribute !== old.store_in_attribute;
}

export function technicalType(node) {
  return ({
    object: "JSON object",
    array: "JSON array",
    boolean: "Boolean",
    number: "Number",
    string: "Text",
    null: "Null",
  })[node?.kind] || node?.kind || "Value";
}

export function exampleWarning(mapping, node) {
  const problem = exampleProblem(mapping, node);
  if (problem) return problem;
  return node?.reserved_state && !mapping.store_in_attribute
    ? "Home Assistant reserves this state. Use attribute storage to preserve the literal text."
    : "";
}

export function exampleProblem(mapping, node) {
  if (!node) return "Missing from this example";
  if (node.kind === "null") return "";
  if (mapping.preset === "timestamp") return node.timestamp ? "" : "Incompatible example. Send an ISO 8601 timestamp with a time zone.";
  if (mapping.preset === "energy_increasing" && (node.negative_number || (!node.truncated && Number(node.preview) < 0))) {
    return "Incompatible example. An increasing energy meter needs a non-negative reading.";
  }
  if (mapping.conversion && node.validConversions?.includes(mapping.conversion)) return "";
  if (mapping.conversion === "number" && !node.is_number) return "Incompatible example. Send a number or a numeric string.";
  if (mapping.platform === "binary_sensor" && !node.is_boolean) return "Incompatible example. This entity needs true or false.";
  if (node.requires_attribute && !mapping.store_in_attribute) {
    if (node.validConversions?.includes("number")) return "Choose Numeric text or store the full text in an attribute.";
    if (node.timestamp) return "Choose the ISO 8601 time format or store the full text in an attribute.";
    return "Incompatible example. This value needs attribute storage.";
  }
  if (mapping.unit && !node.is_number) return "Incompatible example. A sensor with a unit needs a number.";
  if (mapping.exampleKind && mapping.exampleKind !== node.kind) return `Example type changed to ${technicalType(node)}.`;
  return "";
}
