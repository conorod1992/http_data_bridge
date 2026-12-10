import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const registry = new Map();

globalThis.HTMLElement = class {
  attachShadow() {
    this.shadowRoot = {
      addEventListener() {},
      innerHTML: "",
    };
  }
};
globalThis.customElements = {
  define(name, constructor) {
    registry.set(name, constructor);
  },
  get(name) {
    return registry.get(name);
  },
};
globalThis.HTMLInputElement = class {};
globalThis.HTMLTextAreaElement = class {};
globalThis.HTMLSelectElement = class {};
globalThis.Element = class {};
globalThis.document = { visibilityState: "visible" };

const panelPath = "custom_components/http_data_bridge/frontend/http-data-bridge-panel.js";
vm.runInThisContext(fs.readFileSync(panelPath, "utf8"), { filename: panelPath });

const Panel = customElements.get("http-data-bridge-panel");
assert.ok(Panel, "panel custom element should register");
const panel = new Panel();

panel._editor = {
  existing: [],
  mappings: new Map(),
  nodes: [
    { path: "", label: "$", kind: "object", preview: "object (3 keys)", suggested_name: "Payload", is_boolean: false, is_number: false, requires_attribute: true },
    { path: "/details", label: "details", kind: "object", preview: "object (1 key)", suggested_name: "Details", is_boolean: false, is_number: false, requires_attribute: true },
    { path: "/details/room", label: "details.room", kind: "string", preview: "kitchen", suggested_name: "Room", is_boolean: false, is_number: false, requires_attribute: false },
    { path: "/items", label: "items", kind: "array", preview: "array (1 item)", suggested_name: "Items", is_boolean: false, is_number: false, requires_attribute: true },
    { path: "/items/0", label: "items[0]", kind: "object", preview: "object (1 key)", suggested_name: "Item 0", is_boolean: false, is_number: false, requires_attribute: true },
    { path: "/items/0/name", label: "items[0].name", kind: "string", preview: "Alpha", suggested_name: "Name", is_boolean: false, is_number: false, requires_attribute: false },
    { path: "/online", label: "online", kind: "boolean", preview: "true", suggested_name: "Online", is_boolean: true, is_number: false, requires_attribute: false },
  ],
};

const byPath = new Map(panel._editor.nodes.map((node) => [node.path, node]));
assert.equal(panel._friendlyName(byPath.get("")), "Entire request");
assert.equal(panel._friendlyName(byPath.get("/details")), "Details");
assert.equal(panel._friendlyPreview(byPath.get("/details")), "Group containing 1 value");
assert.equal(panel._friendlyPreview(byPath.get("/items")), "List containing 1 item");
assert.equal(panel._friendlyName(byPath.get("/items/0")), "Item 1");
assert.equal(panel._friendlyPreview(byPath.get("/online")), "Yes");
assert.deepEqual(panel._children("/details").map((node) => node.path), ["/details/room"]);

const mappingHtml = panel._mappingsStep();
assert.match(mappingHtml, /Choose what you want in Home Assistant/);
assert.match(mappingHtml, /Group containing 1 value/);
assert.match(mappingHtml, /List containing 1 item/);
assert.match(mappingHtml, /Advanced options/);
assert.match(mappingHtml, /Use the entire request as one sensor/);
assert.doesNotMatch(mappingHtml, />\$</);
assert.doesNotMatch(mappingHtml, /object \(1 key\)/);

const containerMapping = panel._defaultMap(byPath.get("/details"));
assert.equal(containerMapping.platform, "sensor");
assert.equal(containerMapping.store_in_attribute, true);

const blankBuilder = panel._newBuilder("https://example.test/webhook");
blankBuilder.open = true;
const beforeGenerateHtml = panel._builderHtml(blankBuilder);
assert.match(beforeGenerateHtml, /\+ Add value<\/button><button class="primary"[^>]*>Generate<\/button>/);
assert.doesNotMatch(beforeGenerateHtml, /Give every example value a name/);
assert.doesNotMatch(beforeGenerateHtml, /Ready-to-use code/);
assert.doesNotMatch(beforeGenerateHtml, /JSON request preview/);

assert.equal(panel._generateBuilder(blankBuilder), false);
assert.equal(blankBuilder.generated, false);
assert.equal(blankBuilder.generationError, "Give every example value a name.");
assert.match(panel._builderHtml(blankBuilder), /Give every example value a name/);

const builder = panel._newBuilder("https://example.test/webhook");
builder.rows = [
  { id: "1", name: "temperature", type: "number", value: "21.5" },
  { id: "2", name: "online", type: "boolean", value: "true" },
  { id: "3", name: "status", type: "text", value: "running" },
];
assert.deepEqual(panel._builderPayload(builder), {
  value: { temperature: 21.5, online: true, status: "running" },
  error: "",
});
assert.equal(builder.generated, false);
assert.equal(panel._builderCode(builder).error, "Generate the request first.");

assert.equal(panel._generateBuilder(builder), true);
assert.equal(builder.generated, true);
assert.deepEqual(builder.generatedValue, {
  temperature: 21.5,
  online: true,
  status: "running",
});
const generatedHtml = panel._builderHtml(builder);
assert.match(generatedHtml, /JSON request preview/);
assert.match(generatedHtml, /Ready-to-use code/);
assert.match(generatedHtml, /Generate again/);

const codeExpectations = {
  powershell: "Invoke-RestMethod",
  curl: "curl -X POST",
  javascript: "fetch(",
  php: "curl_init",
};
for (const [tab, expected] of Object.entries(codeExpectations)) {
  builder.tab = tab;
  const generated = panel._builderCode(builder);
  assert.equal(generated.error, "");
  assert.match(generated.code, /https:\/\/example\.test\/webhook/);
  assert.match(generated.code, /temperature/);
  assert.match(generated.code, /21\.5/);
  assert.ok(generated.code.includes(expected), `${tab} should contain ${expected}`);
}

builder.rows[0].value = "23.0";
panel._invalidateBuilder(builder);
assert.equal(builder.generated, false);
assert.equal(builder.generatedValue, null);
assert.equal(builder.generationError, "");
assert.doesNotMatch(panel._builderHtml(builder), /Ready-to-use code/);
assert.equal(panel._builderCode(builder).error, "Generate the request first.");

builder.mode = "json";
builder.json = '{"nested":{"value":42},"items":[1,2]}';
assert.deepEqual(panel._builderPayload(builder), {
  value: { nested: { value: 42 }, items: [1, 2] },
  error: "",
});
assert.equal(panel._generateBuilder(builder), true);
assert.deepEqual(builder.generatedValue, {
  nested: { value: 42 },
  items: [1, 2],
});

builder.json = "{invalid";
panel._invalidateBuilder(builder);
assert.equal(builder.generationError, "");
assert.doesNotMatch(panel._builderHtml(builder), /Enter valid JSON to generate code/);
assert.equal(panel._generateBuilder(builder), false);
assert.equal(builder.generationError, "Enter valid JSON to generate code.");
assert.match(panel._builderHtml(builder), /Enter valid JSON to generate code/);

// Builder field edits must not rebuild the whole panel. A full render resets the
// modal's scroll/focus and was what made adding/editing rows feel unreliable.
const stableBuilder = panel._newBuilder("https://example.test/webhook");
stableBuilder.rows = [{ id: "stable", name: "status", type: "text", value: "running" }];
panel._sender = { source: {}, builder: stableBuilder };
let renderCount = 0;
panel._render = () => { renderCount += 1; };

const nameInput = new HTMLInputElement();
nameInput.dataset = {
  builder: stableBuilder.id,
  builderIndex: "0",
  builderField: "name",
};
nameInput.value = "state";
panel._change({ target: nameInput });
assert.equal(renderCount, 0, "leaving a builder text input must not rerender the panel");
assert.equal(stableBuilder.rows[0].name, "state");

let replacedRow = "";
const typeSelect = new HTMLSelectElement();
typeSelect.dataset = {
  builder: stableBuilder.id,
  builderIndex: "0",
  builderField: "type",
};
typeSelect.value = "boolean";
typeSelect.closest = () => ({
  set outerHTML(value) {
    replacedRow = value;
  },
});
panel._change({ target: typeSelect });
assert.equal(renderCount, 0, "changing builder type must not rerender the panel");
assert.equal(stableBuilder.rows[0].type, "boolean");
assert.match(replacedRow, />Yes<\/option>/, "only the changed row should switch to a Yes/No control");

const jsonInput = new HTMLTextAreaElement();
jsonInput.dataset = { builder: stableBuilder.id, builderJson: "" };
jsonInput.value = '{"status":"ok"}';
panel._change({ target: jsonInput });
assert.equal(renderCount, 0, "leaving the JSON editor must not rerender the panel");

for (const [kind, example, platform] of [
  ["number", "7", "sensor"],
  ["boolean", "true", "binary_sensor"],
  ["string", "ready", "sensor"],
]) {
  const scalar = new Panel();
  scalar._editor = scalar._newEditor();
  const node = {
    path: "", kind, preview: example, is_number: kind === "number", is_boolean: kind === "boolean",
  };
  scalar._editor.nodes = [node];
  assert.match(scalar._mappingsStep(), />Value<\/b>/);
  assert.doesNotMatch(scalar._mappingsStep(), /Advanced options|No values were found/);
  const mapping = scalar._defaultMap(node);
  assert.equal(mapping.name, "Value");
  assert.equal(mapping.platform, platform);
  assert.equal(mapping.store_in_attribute, false);
}

const source = {
  source_id: "lesson", name: "Lessons", webhook_url: "https://example.test/WEBHOOK_PLACEHOLDER",
  fields: [
    { path: "/lesson/start", name: "Next lesson", platform: "sensor" },
    { path: "/online", name: "Online", platform: "binary_sensor" },
  ],
};
const edits = new Panel();
edits._editor = edits._newEditor(source, "mappings");
edits._editor.nodes = [{ path: "/online", kind: "string", preview: "yes" }];
edits._primeMappings();
assert.equal(edits._editor.mappings.size, 2, "sparse samples must retain existing mappings");
assert.equal(edits._editor.mappings.get("/online").platform, "binary_sensor");
assert.equal(edits._mappingError(), "", "an incompatible example does not invalidate a retained mapping");
edits._editor.reviewBack = "mappings";
assert.match(edits._reviewStep(), /Missing from this example/);
assert.match(edits._reviewStep(), /Incompatible example/);
edits._editor.mappings.delete("/online");
assert.match(edits._reviewStep(), /Remove<\/b>/);

const generated = {
  ...source, enabled: true, endpoint_ready: true,
  example: { body: { lesson: { start: "example" } } },
};
edits._openSender(generated);
assert.equal(edits._sender.builder.generated, true);
const shareable = edits._builderCode(edits._sender.builder, "WEBHOOK_URL");
assert.match(shareable.code, /"start": "example"/);
assert.doesNotMatch(shareable.code, /Next lesson|WEBHOOK_PLACEHOLDER/);
assert.match(edits._builderCode(edits._sender.builder, generated.webhook_url).code, /WEBHOOK_PLACEHOLDER/);
edits._openSender({ ...generated, example: { body: null, inferred: true } });
assert.equal(edits._sender.builder.json, "null");
assert.match(edits._senderModal(), /shapes or types were inferred/);

const write = new Panel();
write._hass = {};
write._editor = write._newEditor(source, "settings");
write._data = { sources: [source] };
const requests = [];
write._ws = async (type) => {
  requests.push(type);
  if (type === "source/save") return { source_id: source.source_id, created: false, example: generated.example };
  if (type === "sources") return { sources: requests.includes("source/delete") ? [] : [generated] };
};
await write._save();
assert.deepEqual(requests, ["source/save", "sources"]);
assert.equal(write._data.sources[0].endpoint_ready, true);
assert.equal(write._notice, "Changes saved.");
write._delete = source;
await write._deleteSource();
assert.deepEqual(requests, ["source/save", "sources", "source/delete", "sources"]);
assert.deepEqual(write._data.sources, []);
assert.equal(write._notice, "Source deleted.");

console.log("HTTP Data Bridge panel helper tests passed");
