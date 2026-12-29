import assert from "node:assert/strict";
import contracts from "../tests_shared/contracts.json" with { type: "json" };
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
    assert.equal(registry.has(name), false, "custom elements may only be registered once");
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

const panelPath = "../custom_components/http_data_bridge/frontend/http-data-bridge-panel.js";
await import(panelPath);

const Panel = customElements.get("http-data-bridge-panel");
assert.ok(Panel, "panel custom element should register");
const panel = new Panel();
assert.equal(panel._cleanupNotice(), "");
panel._data = { pending_cleanup: { cloudhooks: 1, stores: 2 } };
assert.match(panel._cleanupNotice(), /2 stored snapshots and 1 Cloud webhook/);
panel._data = { pending_cleanup: { cloudhooks: 0, stores: 0 } };
assert.equal(panel._cleanupNotice(), "");
panel._data = null;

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
assert.equal(panel._mappingView()._friendlyName(byPath.get("")), "Entire request");
assert.equal(panel._mappingView()._friendlyName(byPath.get("/details")), "Details");
assert.equal(panel._mappingView()._friendlyPreview(byPath.get("/details")), "Group containing 1 value");
assert.equal(panel._mappingView()._friendlyPreview(byPath.get("/items")), "List containing 1 item");
assert.equal(panel._mappingView()._friendlyName(byPath.get("/items/0")), "Item 1");
assert.equal(panel._mappingView()._friendlyPreview(byPath.get("/online")), "Yes");
assert.deepEqual(panel._mappingView()._children("/details").map((node) => node.path), ["/details/room"]);

const mappingHtml = panel._mappingsStep();
assert.match(mappingHtml, /Select fields or keep a whole group or list/);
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
assert.equal(blankBuilder.generatedJson, null);
assert.equal(blankBuilder.generationError, "Give every example value a name.");
assert.match(panel._builderHtml(blankBuilder), /Give every example value a name/);

const builder = panel._newBuilder("https://example.test/webhook");
builder.rows = [
  { id: "1", name: "temperature", type: "number", value: "21.5" },
  { id: "2", name: "online", type: "boolean", value: "true" },
  { id: "3", name: "status", type: "text", value: "running" },
];
assert.deepEqual(JSON.parse(panel._builderPayload(builder).json), {
  temperature: 21.5, online: true, status: "running",
});
assert.equal(builder.generatedJson, null);
assert.equal(panel._builderCode(builder).error, "Generate the request first.");

assert.equal(panel._generateBuilder(builder), true);
assert.deepEqual(JSON.parse(builder.generatedJson), {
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
assert.equal(builder.generatedJson, null);
assert.equal(builder.generationError, "");
assert.doesNotMatch(panel._builderHtml(builder), /Ready-to-use code/);
assert.equal(panel._builderCode(builder).error, "Generate the request first.");

builder.mode = "json";
builder.json = '{"nested":{"value":42},"items":[1,2]}';
assert.deepEqual(panel._builderPayload(builder), {
  json: builder.json,
  error: "",
});
assert.equal(panel._generateBuilder(builder), true);
assert.deepEqual(JSON.parse(builder.generatedJson), {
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

let replacedValue = "";
const typeSelect = new HTMLSelectElement();
typeSelect.dataset = {
  builder: stableBuilder.id,
  builderIndex: "0",
  builderField: "type",
};
typeSelect.value = "boolean";
typeSelect.closest = () => ({
  querySelector() {
    return {
      set outerHTML(value) { replacedValue = value; },
    };
  },
});
panel._change({ target: typeSelect });
assert.equal(renderCount, 0, "changing builder type must not rerender the panel");
assert.equal(stableBuilder.rows[0].type, "boolean");
assert.match(replacedValue, />Yes<\/option>/, "only the value control should switch to Yes/No");
assert.doesNotMatch(replacedValue, /Value type/);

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
  revision: "initial", enabled: true, local_only: true, stale_after: 90,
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
assert.equal(edits._mappingIssue(), null, "an incompatible example does not invalidate a retained mapping");
edits._editor.reviewBack = "mappings";
assert.match(edits._reviewStep(), /Missing from this example/);
assert.match(edits._reviewStep(), /Incompatible example/);
edits._editor.mappings.delete("/online");
assert.match(edits._reviewStep(), /Remove<\/b>/);

// Review and conflict detection should describe what is actually saved.
{
  const review = new Panel();
  const field = { path: "/room", name: "Room temperature", platform: "sensor", unit: "°C" };
  const editor = review._editor = review._newEditor({ ...source, fields: [field] }, "review");
  const pending = editor.mappings.get(field.path);
  pending.unit = " °C ";
  pending.name = " Room temperature ";
  assert.doesNotMatch(review._reviewStep(), /Unit from|Name from|will be unavailable/);
  assert.match(review._reviewStep(), /<b>Keep<\/b>/);
  assert.equal(review._hasEdits(editor), false);
  assert.equal(pending.unit, " °C ", "review must not rewrite the editable draft");
  pending.unit = " °F ";
  assert.equal(review._hasEdits(editor), true);
  assert.match(review._reviewStep(), /Unit from °C to °F\. This reading will be unavailable/);
  pending.unit = "   ";
  assert.match(review._reviewStep(), /Unit from °C to none\./);
  let submitted;
  review._ws = async (type, data) => {
    if (type === "sources") return { sources: [] };
    submitted = data.fields;
    return { source_id: source.source_id };
  };
  await review._save();
  assert.deepEqual(submitted, [{ path: "/room", name: "Room temperature", platform: "sensor" }]);
}

const generated = {
  ...source, enabled: true, endpoint_ready: true,
  example: { body: { lesson: { start: "example" } } },
};
// A late clipboard result must not confirm an updated webhook URL.
{
  const dashboard = new Panel();
  dashboard._data = { sources: [generated] };
  dashboard._updateFeedback = () => {};
  const key = `source-copy:${generated.source_id}`;
  const original = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  let finish;
  const clipboard = { writeText: () => new Promise(resolve => { finish = resolve; }) };
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard } });
  try {
    const pending = dashboard._copy(generated.webhook_url, key, "Copied", generated.source_id);
    const updated = { ...generated, webhook_url: "https://example.test/next" };
    dashboard._ws = async () => ({ sources: [updated] });
    await dashboard._fetchSources();
    finish();
    await pending;
    assert.equal(dashboard._feedback.has(key), false);
    clipboard.writeText = async () => {};
    await dashboard._copy(updated.webhook_url, key, "Copied", updated.source_id);
    await dashboard._fetchSources();
    assert.equal(dashboard._feedbackText(key), "Copied", "an unchanged refresh preserves feedback");
    dashboard._ws = async () => ({ sources: [] });
    await dashboard._fetchSources();
    assert.equal(dashboard._feedback.has(key), false);
  } finally {
    if (original) Object.defineProperty(globalThis, "navigator", original);
    else delete globalThis.navigator;
  }
}

// A waiting source can expose a copy action, never the secret in the card.
{
  const dashboard = new Panel();
  const waiting = { ...generated, status: "waiting", name: "Study <test>" };
  const button = /<button data-action="copy"[^>]*>/;
  const card = dashboard._card(waiting);
  assert.match(card, /Copy webhook URL for Study &lt;test&gt;/);
  assert.doesNotMatch(card, /WEBHOOK_PLACEHOLDER|<test>/);
  assert.doesNotMatch(card.match(button)[0], /disabled/);
  const pending = { ...waiting, endpoint_ready: false, url_provisional: true };
  assert.doesNotMatch(dashboard._card(pending), button);
  assert.equal(dashboard._senderUrl(pending), "");
  dashboard._refreshError = "Offline";
  assert.match(dashboard._card(waiting).match(button)[0], /disabled/);
  dashboard._refreshError = "";

  const last_received = new Date(Date.now() - 180000).toISOString();
  const empty = { ...waiting, status: "available", fields: [], last_received,
    last_request: { at: last_received, result: "no_matches", total: 0, applied: 0 } };
  const noFields = dashboard._card(empty);
  assert.match(noFields, /Choose Edit entities to add fields/);
  assert.match(noFields, /data-action="preview"[^>]+disabled/);
  assert.doesNotMatch(noFields, /Check fields|Check the JSON paths/);
  assert.match(dashboard._observation(empty, true), /Request received at/);
  assert.doesNotMatch(dashboard._observation(empty, true), /0 of 0|No configured fields/);
  const stale = dashboard._card({ ...waiting, status: "stale", last_received, overdue: true,
    last_request: { result: "rejected", reason: "payload_too_large" } });
  assert.equal(stale.match(/Update overdue/g).length, 1);
  assert.match(stale, /Latest request rejected/);
  assert.match(stale, /Expected within 90 seconds/);
  assert.match(dashboard._card({ ...waiting, enabled: false, status: "disabled", endpoint_ready: false }),
    /Turn this source back on in Source settings/);
  const disabled = dashboard._card({ ...pending, preview_ready: false, integration_status: "disabled" });
  assert.match(disabled, /Enable the integration to test JSON/);
  assert.match(disabled, /Open integration in Home Assistant/);

  dashboard._hass = { states: { "sensor.study": { attributes: { unit_of_measurement: "°F" } } } };
  const active = { ...waiting, status: "available", last_received,
    fields: [{ ...source.fields[0], unit: "°C", entity_id: "sensor.study", value: 18.2, available: true },
      { ...source.fields[1], value: false, available: true }] };
  assert.match(dashboard._card(active), /Sent in °C. Home Assistant shows °F/);
  assert.match(dashboard._card(active), />Off</);
  const large = {...active, fields:Array.from({length:10}, (_, i) => ({
    ...active.fields[0], path:`/v${i}`, name:`Reading ${i}`,
  })), last_request:{result:"partial", applied:8, total:10, retained:1,
    unmatched:{6:"retained", 9:"expected_number"}}};
  assert.match(dashboard._card(large), /Show all 10 readings · Check Reading 9/);
  dashboard._cardToggles.get("all-readings").add(large.source_id);
  assert.match(dashboard._card(large), /<tr data-reveal[^>]*data-path="\/v9"/);
  dashboard._cardToggles.get("all-readings").clear();
  large.last_request.warnings = {7:"reserved_unknown"};
  assert.match(dashboard._card(large), /Show all 10 readings · 2 more to check/);

  // The card and backend must agree on age despite an incorrect client clock.
  const skew = new Panel();
  skew._ws = async () => ({sources:[], server_time:"2020-12-01T00:02:00Z"});
  await skew._fetchSources();
  const elapsed = new Intl.RelativeTimeFormat(undefined, {numeric:"always"}).format(-2, "minute");
  assert.equal(skew._elapsed("2020-12-01T00:00:00Z"), elapsed);
  assert.doesNotMatch(dashboard._card(active), /<code>|data-action="copy-id"/);
  dashboard._cardToggles.get("details").add(source.source_id);
  const details = dashboard._card(active);
  assert.match(details, /<code>sensor.study<\/code>/);
  assert.match(details, /Copy ID for Next lesson/);
  assert.match(details, /<code>false<\/code>/);
}

// Re-check ownership and the disabling reason after the administrator confirms.
{
  const dashboard = new Panel();
  const field = { ...source.fields[1], disabled: true, can_enable: true, entity_id: "binary_sensor.online" };
  dashboard._data = { entry_id: "bridge", sources: [{ ...generated, fields: [field] }] };
  const entry = { config_entry_id: "bridge", platform: "http_data_bridge",
    unique_id: "lesson:/online", disabled_by: "user" };
  const calls = [];
  let current = entry;
  dashboard._hass = { connection: { sendMessagePromise: async (request) => {
    calls.push(request);
    return request.type.endsWith("/get") ? current : {};
  } } };
  dashboard._render = () => {};
  dashboard.shadowRoot.querySelector = () => null;
  const originalSources = dashboard._data;
  let latestSources = originalSources;
  dashboard._ws = async type => {
    assert.equal(type, "sources");
    return latestSources;
  };
  dashboard._refreshAfterWrite = async () => {};
  dashboard._confirm = async () => false;
  await dashboard._enableEntity("lesson", "/online");
  assert.equal(calls.length, 0);
  dashboard._confirm = async () => true;
  for (const edit of [{revision: "changed"}, {fields: [{...field, can_enable: false}]},
    {fields: [{...field, entity_id: "binary_sensor.renamed"}]}]) {
    const changed = {...originalSources.sources[0], ...edit};
    latestSources = {...originalSources, sources: [changed]};
    await dashboard._enableEntity("lesson", "/online");
    assert.match(dashboard._notice, /entity or source changed/);
    assert.equal(calls.length, 0, "source changed before the registry check");
    dashboard._data = originalSources;
  }
  latestSources = originalSources;
  for (const change of [{ config_entry_id: "other" }, { platform: "other" },
    { unique_id: "lesson:/other" }, { disabled_by: "device" }, { disabled_by: null }]) {
    current = { ...entry, ...change };
    await dashboard._enableEntity("lesson", "/online");
    assert.match(dashboard._notice, /Could not enable/);
  }
  assert.ok(calls.every((request) => request.type === "config/entity_registry/get"));
  current = entry;
  await dashboard._enableEntity("lesson", "/online");
  assert.deepEqual(calls.at(-1), {
    type: "config/entity_registry/update", entity_id: field.entity_id, disabled_by: null,
  });
  assert.match(dashboard._notice, /Online enabled/);
}
edits._openSender(generated);
assert.ok(edits._sender.builder.generatedJson);
const shareable = edits._builderCode(edits._sender.builder, "WEBHOOK_URL", edits._sender.syntheticJson);
assert.match(shareable.code, /"start": "example"/);
assert.doesNotMatch(shareable.code, /Next lesson|WEBHOOK_PLACEHOLDER/);
assert.match(edits._builderCode(edits._sender.builder, generated.webhook_url).code, /WEBHOOK_PLACEHOLDER/);
edits._openSender({ ...generated, example: { body: null, inferred: true } });
assert.equal(edits._sender.builder.json, "null");
assert.match(edits._senderModal(), /Some were inferred from existing fields/);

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
const refreshList = write._refreshAfterWrite.bind(write);
write._refreshAfterWrite = async () => {
  assert.equal(write._delete, source, "keep the confirmation visible through the refresh");
  assert.match(write._deleteModal(), /data-action="delete-cancel"[^>]+disabled/);
  await refreshList();
};
await write._deleteSource();
assert.equal(write._delete, null);
assert.deepEqual(requests, ["source/save", "sources", "source/delete", "sources"]);
assert.deepEqual(write._data.sources, []);
assert.equal(write._notice, "Source deleted.");

const network = new Panel();
network._data = {sources:[generated]};
network._editor = network._newEditor(generated, "settings");
network._editor.localOnly = false;
network._ws = async type => type === "sources"
  ? {sources:[{...generated, local_only:false}]}
  : {source_id:generated.source_id, created:false};
await network._save();
assert.match(network._notice, /Network access changed.*Webhook & examples/);

// A committed change and the list refresh are separate operations. A lost
// refresh cannot establish whether the webhook or any reading is available.
const interrupted = new Panel();
interrupted._hass = {};
const other = {...generated, source_id:"other"};
interrupted._data = {sources:[generated, other]};
interrupted._editor = interrupted._newEditor(generated, "settings");
interrupted._editor.name = "Renamed";
interrupted._ws = async type => {
  if (type === "sources") throw Error("Offline");
  return {source_id:generated.source_id, created:false, revision:"saved"};
};
await interrupted._save();
const [pendingSource, unchangedSource] = interrupted._data.sources;
assert.equal(unchangedSource, other);
assert.equal(pendingSource.name, "Renamed");
assert.match(interrupted._card(pendingSource), /Refresh to see/);
assert.doesNotMatch(interrupted._card(pendingSource), /Unavailable|Starting|No entities|Delete source/);
assert.equal(interrupted._observation(pendingSource), "");
const committed = {...generated, revision:"saved", name:"Renamed"};
interrupted._ws = async () => ({sources:[committed, other]});
await interrupted._load();
assert.equal(interrupted._data.sources[0], committed);
assert.doesNotMatch(interrupted._card(committed), /Refresh to see/);

async function requestBody(tab, code) {
  if (tab === "javascript") {
    let body;
    await vm.runInNewContext(code, {
      fetch(_url, options) {
        body = options.body;
        return Promise.resolve({ ok: true, status: 200, json: async () => ({ok:true}) });
      },
      AbortSignal: { timeout() {} }, console: { log() {}, error() {} },
    });
    return body;
  }
  if (tab === "curl") {
    const argument = code.split("printf '%s' ")[1].split(" | curl -X POST")[0];
    assert.ok(argument.startsWith("'") && argument.endsWith("'"));
    return argument.slice(1, -1).replaceAll(`'"'"'`, "'");
  }
  if (tab === "php") {
    assert.match(code, /CURLOPT_POSTFIELDS => \$payload/);
    return code.match(/\$payload = <<<'JSON'\n([\s\S]*)\nJSON;/)[1];
  }
  assert.match(code, /-Body \(\[Text\.Encoding\]::UTF8\.GetBytes\(\$body\)\)/);
  return code.match(/\$body = @'\n([\s\S]*)\n'@/)[1];
}

const exact = new Panel();
const payload = '{"id":9007199254740993,"label":"Driver\'s seat","precise":1.234567890123456789}';
const exactSource = { ...generated, example: { body: { id: 21.5, label: "example" } } };
exact._openSender(exactSource, { sample_json: payload });
const exampleEditor = exact._sender.builder;
assert.equal(exampleEditor.json, payload, "opt-in JSON arrives as exact text");
for (const tab of Object.keys(codeExpectations)) {
  exampleEditor.tab = tab;
  const withUrl = exact._builderCode(exampleEditor, exactSource.webhook_url);
  assert.equal(await requestBody(tab, withUrl.code), payload);
  const publicCopy = exact._builderCode(exampleEditor, "WEBHOOK_URL", exact._sender.syntheticJson);
  assert.match(publicCopy.code, /WEBHOOK_URL/);
  assert.doesNotMatch(publicCopy.code, /WEBHOOK_PLACEHOLDER|Driver|900719925/);
  assert.deepEqual(JSON.parse(await requestBody(tab, publicCopy.code)), exactSource.example.body);
}
exampleEditor.json = '{\n  "id": 9007199254740993, "private_edit": "LOCAL_ONLY"\n}';
exact._updateSenderCode = () => {};
exact._builderEdited(exampleEditor);
for (const tab of Object.keys(codeExpectations)) {
  exampleEditor.tab = tab;
  const privateCopy = exact._builderCode(exampleEditor, exactSource.webhook_url);
  assert.equal(await requestBody(tab, privateCopy.code), exampleEditor.json);
  const publicCopy = exact._builderCode(exampleEditor, "WEBHOOK_URL", exact._sender.syntheticJson);
  assert.doesNotMatch(publicCopy.code, /LOCAL_ONLY/);
}
exampleEditor.json = '{"id":1e309}';
exact._builderEdited(exampleEditor);
assert.equal(exampleEditor.generatedJson, null);
assert.match(exampleEditor.generationError, /supported range/);
assert.ok(exact._builderCode(exampleEditor, "WEBHOOK_URL", exact._sender.syntheticJson).code);

// Swapping back to the generated example must not discard the private draft
// when another administrator changes the mappings for a second time.
const swapping = new Panel();
swapping._render = () => {};
swapping._updateSenderCode = () => {};
swapping._openSender(exactSource, {sample_json: payload});
swapping._data = {sources: [{...exactSource, revision:"second"}]};
const senderAction = async action => {
  const target = new Element();
  target.closest = () => target;
  target.dataset = {action};
  await swapping._click({target});
};
await senderAction("sender-review");
await senderAction("sender-restore");
assert.equal(swapping._sender.builder.json, payload);
const restoredDescription = swapping._senderModal();
await senderAction("sender-restore");
swapping._data.sources[0].revision = "third";
await senderAction("sender-review");
assert.equal(swapping._sender.previousJson, payload);
assert.doesNotMatch(restoredDescription, /Uses sample values/);
assert.match(restoredDescription, /private values/);

// Two independently edited versions need an explicit choice on the next review.
swapping._sender.builder.json = '{"edited":true}';
swapping._data.sources[0].revision = "fourth";
swapping._confirm = async () => false;
await senderAction("sender-review");
assert.equal(swapping._sender.previousJson, payload);
assert.equal(swapping._sender.builder.json, '{"edited":true}');
assert.ok(swapping._senderBlocked());
swapping._copy = async text => assert.equal(text, payload);
await senderAction("sender-copy-previous");
swapping._confirm = async () => {
  swapping._data.sources = [{...exactSource, revision:"fifth"}];
  return true;
};
await senderAction("sender-review");
assert.ok(swapping._senderBlocked(), "another change during confirmation requires fresh review");
assert.equal(swapping._sender.previousJson, payload);
swapping._confirm = async () => true;
await senderAction("sender-review");
assert.equal(swapping._sender.previousJson, '{"edited":true}');
assert.equal(swapping._senderBlocked(), false);

const exactRows = exact._newBuilder("https://example.test/WEBHOOK_PLACEHOLDER");
exactRows.rows = [{ name: "id", type: "number", value: "9007199254740993" }];
assert.ok(exact._generateBuilder(exactRows));
for (const tab of Object.keys(codeExpectations)) {
  exactRows.tab = tab;
  const body = await requestBody(tab, exact._builderCode(exactRows).code);
  assert.equal(body, '{\n  "id": 9007199254740993\n}');
}

const pending = exact._newEditor(source, "review");
pending.draftId = "pending-draft";
pending.mappings.set("/new", { path: "/new", name: "New", platform: "sensor" });
pending.mappings.get("/lesson/start").name = "Pending name";
pending.staleDuration = "75";
const current = {
  ...source, revision: "latest", name: "Current settings", stale_after: 180,
  fields: [{ ...source.fields[0], name: "Current name" }],
};
assert.equal(exact._restorePendingEdits(pending, current), true);
assert.deepEqual([...pending.mappings.keys()], ["/lesson/start", "/new"]);
assert.equal(pending.mappings.get("/lesson/start").name, "Current name");
assert.equal(pending.staleDuration, "180");
assert.equal(pending.name, "Current settings");
assert.equal(pending.revision, "latest");
assert.equal(pending.draftId, "pending-draft");

const settings = new Panel();
settings._editor = settings._newEditor();
assert.equal(settings._hasEdits(settings._editor), false);
assert.match(settings._settingsStep(), /value="paste" checked/);
assert.doesNotMatch(settings._settingsStep(), /data-key="changesOnly"/);
assert.doesNotMatch(settings._settingsStep(), /data-key="rotate"/);
settings._editor.sample = '{"private":true}';
assert.equal(settings._hasEdits(settings._editor), true);
settings._editor = settings._newEditor(source);
assert.equal(settings._hasEdits(settings._editor), false);
settings._editor.mappings.get("/online").name = "Edited";
assert.equal(settings._hasEdits(settings._editor), true);
settings._editor.mappings.get("/online").name = "Online";
assert.equal(settings._hasEdits(settings._editor), false);
settings._editor = settings._newEditor({
  ...source, changes_only: true, partial: true,
  fields: [{path:"/data", platform:"sensor", name:"Data", attribute_backed:true}],
});
assert.match(settings._settingsStep(), /value="changed" selected/);
assert.match(settings._settingsStep(), /90 seconds after its own last update/);
settings._editor.staleMode = "never";
assert.match(settings._settingsStep(), /until you send it again/);
settings._editor.staleMode = "duration";
settings._editor.staleDuration = "3600";
assert.match(settings._settingsStep(), /value="3600" selected>1 hour/);
settings._editor.customDuration = true;
assert.match(settings._settingsStep(), /value="duration" selected>Custom/);
assert.match(settings._settingsStep(), /data-key="stale"[^>]+value="3600"/);

const timeout = new Panel();
timeout._editor = timeout._newEditor(source);
timeout._editor.staleDuration = "";
timeout._ws = () => assert.fail("A blank duration must not issue a save");
await timeout._save();
assert.equal(timeout._editor.staleMode, "duration");
assert.match(timeout._settingsStep(), /Duration in seconds/);
assert.match(timeout._settingsStep(), /Enter a positive whole number of seconds/);
timeout._editor.staleMode = "never";
assert.equal(timeout._validateSettings(), "");

for (const depth of [128, 129]) {
  const json = "[".repeat(depth) + "0" + "]".repeat(depth);
  const result = panel._builderPayload({ mode: "json", json });
  assert.equal(!result.error, depth === 128);
}
for (const { raw, accepted } of contracts.samples) {
  const result = panel._builderPayload({ mode: "json", json: raw });
  assert.equal(!result.error, accepted, raw);
  if (accepted) assert.equal(result.json, raw);
}
// Recreate the whole element as HA does after five minutes hidden.
globalThis.removeEventListener = () => {};
const oldTab = new Panel();
oldTab._hass = { user: { id: "owner" } };
oldTab._data = { entry_id: "one" };
oldTab._editor = { step: "capture", captureId: "temporary" };
document.hidden = true;
oldTab._ws = () => assert.fail("hidden detach should preserve the draft");
oldTab.disconnectedCallback();
document.hidden = false;
const replacement = new Panel();
replacement.isConnected = true;
replacement._hass = oldTab._hass;
replacement._ws = async () => oldTab._data;
let resumed = 0;
replacement._pollCapture = () => { resumed++; };
await replacement._load();
assert.equal(replacement._editor.captureId, "temporary");
assert.equal(resumed, 1);
const cancelled = [];
replacement._ws = async (type) => cancelled.push(type);
await replacement._closeEditor();
assert.deepEqual(cancelled, ["source/draft/cancel"]);
async function resumeHidden(panel, user = "owner", entry_id = "one") {
  panel._data = {entry_id: "one"};
  panel._hass = oldTab._hass;
  document.hidden = true;
  panel.disconnectedCallback();
  document.hidden = false;
  const next = new Panel();
  next.isConnected = true;
  next._hass = {user: {id: user}};
  next._ws = async () => ({entry_id, sources:[{...generated, revision:"new"}]});
  await next._load();
  return next;
}

const testDraft = new Panel();
testDraft._preview = {source: generated, raw: '{"a":1}', outcomes:[{action:"update"}]};
const restoredTest = await resumeHidden(testDraft);
assert.equal(restoredTest._preview.raw, '{"a":1}');
assert.equal(restoredTest._preview.outcomes, undefined);
assert.match(restoredTest._preview.notice, /Source changed/);
const senderDraft = new Panel();
senderDraft._openSender(generated);
senderDraft._sender.builder.json = '{"a":2}';
const restoredSender = await resumeHidden(senderDraft);
assert.equal(restoredSender._sender.builder.json, '{"a":2}');
assert.ok(restoredSender._senderBlocked(), "review is needed before copying after a source change");
assert.equal((await resumeHidden(restoredSender, "other"))._sender, null);
assert.equal((await resumeHidden(restoredTest, "owner", "two"))._preview, null);

const offline = new Panel();
let attempts = 0;
offline._ws = async () => { attempts++; throw Error("offline"); };
for (let i = 0; i < 10; i++) {
  offline.hass = {};
  await new Promise(resolve => setImmediate(resolve));
}
assert.equal(attempts, 1);
await offline._load();
assert.equal(attempts, 2);
assert.match(offline._observation({enabled:true, integration_status:"disabled"}), /Integration disabled/);
assert.match(offline._observation({enabled:true, integration_status:"not_loaded"}), /Integration unloaded/);

await import(panelPath + "?new-backend");
assert.equal(customElements.get("http-data-bridge-panel"), Panel);
assert.equal(Panel.needsReload, true);

const conflict = new Panel();
conflict._editor = conflict._newEditor(source, "settings");
conflict._editor.rotate = true;
conflict._render = () => {};
conflict._fetchSources = async () => { conflict._data = { sources: [current] }; };
await conflict._reviewLatest();
assert.equal(conflict._editor.rotate, false);
assert.match(conflict._error, /URL regeneration was cleared/);
assert.match(conflict._observation({
  endpoint_ready: true,
  last_request: { at: new Date(), applied: 0, retained: 2, total: 2, result: "no_matches" },
}), /No configured fields matched/);
assert.match(conflict._observation({enabled:true, url_provisional:true}), /Checking the Cloud URL/);
for (const [conversion, example] of [["zero_one", "1 or 0"], ["on_off", '"ON"'], ["true_false", '"true"']]) {
  assert.ok(conflict._unmatched("expected_boolean", {conversion}).includes(example));
}
assert.match(conflict._unmatched("expected_number", {conversion:"number"}), /"21.4"/);

for (const state of ["unknown", "unavailable"]) {
  const observation = conflict._observation({
    endpoint_ready: true, fields: [{name:"Status"}],
    last_request: {at:new Date(), applied:1, total:1, result:"applied", warnings:{"0":"reserved_" + state}},
  });
  assert.ok(observation.includes('"' + state + '"'));
  assert.match(observation, /attribute storage/);
}

function liveEditor() {
  const view = new Panel();
  view._render = () => {};
  view._editor = view._newEditor(null, "capture");
  Object.assign(view._editor, {captureId: "temporary", method: "live", captureUrl: "https://example.test/temp"});
  Object.assign(view._editor.builder, {capture: true, url: view._editor.captureUrl});
  return view;
}

// Leaving live capture must not let a late cancellation navigate a newer draft.
const leaving = liveEditor();
let finishCancel;
leaving._ws = (type, {draft_id}) => {
  assert.equal(type, "source/draft/cancel");
  assert.equal(draft_id, "temporary");
  return new Promise(resolve => { finishCancel = resolve; });
};
leaving._back();
assert.equal(leaving._editor.step, "settings");
assert.equal(leaving._editor.captureId, null);
assert.equal(leaving._editor.builder.url, "");
leaving._editor.step = "sample";
finishCancel();
await new Promise(resolve => setImmediate(resolve));
assert.equal(leaving._editor.step, "sample");

const manual = liveEditor();
const discarded = [];
manual._ws = async (type, data) => {
  if (type === "source/prepare_sample") return {draft_id: "manual", nodes: []};
  assert.equal(type, "source/draft/cancel");
  discarded.push(data.draft_id);
};
await manual._prepareSample('{"temp":21}');
assert.deepEqual(discarded, ["temporary"], "a manual example should retire its unused setup URL");
assert.equal(manual._editor.draftId, "manual");
assert.equal(manual._editor.captureUrl, null);
manual._back();
assert.equal(manual._editor.step, "build");

const racing = liveEditor();
let resolveCheck, rejectSample;
racing._ws = type => {
  if (type === "source/capture/status") return new Promise(resolve => { resolveCheck = resolve; });
  if (type === "source/prepare_sample") return new Promise((_, reject) => { rejectSample = reject; });
  assert.fail(type);
};
const check = racing._pollCapture();
const prepare = racing._prepareSample('{"temp":21}');
resolveCheck({captured: true, nodes: []});
await check;
assert.equal(racing._editor.step, "capture", "a pending poll cannot displace a manual selection");
rejectSample(new Error("Connection interrupted"));
await prepare;
assert.ok(racing._captureTimer, "a failed manual example must resume polling");
racing._stopCapture();
racing._ws = async () => { throw new Error("Status offline"); };
await racing._pollCapture();
assert.match(racing._captureStatus(), /Status offline/);
racing._ws = async () => ({captured: false, expires_in: 35});
await racing._pollCapture();
assert.doesNotMatch(racing._captureStatus(), /Status offline/);
assert.match(racing._draftStatus(), /1 min/);
assert.equal(racing._error, "Connection interrupted", "poll recovery cannot erase the manual submission error");
racing._ws = async () => ({captured: true, nodes: []});
await racing._pollCapture();
assert.equal(racing._editor.draftId, "temporary", "a successful capture should keep its own draft");

const remap = new Panel();
remap._render = () => {};
remap._editor = remap._newEditor({
  ...source, fields: [{path:"/door", name:"Door", platform:"binary_sensor", conversion:"on_off", preset:"door"}],
}, "mappings");
remap._editor.nodes = [{path:"/door", kind:"object"}];
const whole = new Element();
whole.closest = () => whole;
whole.dataset = {action:"select-whole", path:"/door"};
remap._editor.mappings.get("/door").name = "Entrance";
assert.match(remap._mappingsStep(), /Use entire group as one sensor/);
await remap._click({target: whole});
assert.match(remap._mappingsStep(), /Remove whole group sensor/);
const group = remap._editor.mappings.get("/door");
assert.equal(group.name, "Entrance");
assert.equal(group.store_in_attribute, true);
assert.equal(group.conversion, "", "whole-group storage cannot use the previous scalar conversion");
assert.equal(group.preset, "");
const delayed = new Panel();
delayed._hass = {};
delayed._render = () => {};
let rejectOld;
delayed._ws = () => new Promise((_, reject) => { rejectOld = reject; });
const background = delayed._load(true);
delayed._ws = async () => ({sources: [source]});
await delayed._refreshAfterWrite();
rejectOld(new Error("obsolete failure"));
await background;
assert.equal(delayed._refreshError, "", "a superseded failure cannot disable fresh sender details");
assert.ok(!delayed._retryAt);

const detached = liveEditor();
let finishOld;
detached._ws = () => new Promise(resolve => { finishOld = resolve; });
const previousCheck = detached._pollCapture();
const restored = new Panel();
restored._render = () => {};
restored._editor = detached._editor;
detached._editor = null;
restored._editor.polling = null;
let finishNew, checks = 0;
restored._ws = () => {
  checks++;
  return new Promise(resolve => { finishNew = resolve; });
};
const resumedCheck = restored._pollCapture();
finishOld({captured: true, nodes: []});
await previousCheck;
void restored._pollCapture();
assert.equal(checks, 1, "an older panel cannot unlock the restored panel's active poll");
finishNew({captured: true, nodes: []});
await resumedCheck;
assert.equal(restored._editor.step, "mappings");

const failedRestart = liveEditor();
failedRestart._editor.captureExpiresAt = new Date(Date.now() + 600000).toISOString();
failedRestart._editor.builder.generatedJson = '{"temperature":17}';
failedRestart._ws = async type => {
  if (type === "source/capture/start") throw new Error("Offline");
};
await failedRestart._startCapture();
assert.match(failedRestart._captureStep(), /Setup URL unavailable/);
assert.doesNotMatch(failedRestart._captureStep(), /capture-check|No request received|Ready-to-use code/);
assert.equal(failedRestart._editor.builder.generatedJson, null);
assert.equal(failedRestart._draftStatus(), "", "a cancelled URL has no remaining lifetime");

failedRestart._ws = async () => ({draft_id: "fresh", capture_url: "https://example.test/next"});
await failedRestart._startCapture();
failedRestart._stopCapture();
assert.equal(failedRestart._editor.captureId, "fresh");
assert.match(failedRestart._captureStep(), /capture-check/);

const changed = new Panel();
changed._editor = changed._newEditor({
  ...source, fields: [{path:"/door", name:"Door", platform:"binary_sensor", conversion:"on_off"}],
}, "mappings");
changed._editor.nodes = [{path:"/door", kind:"string", validConversions:["on_off"]}];
changed._editor.mappings.get("/door").conversion = "";
assert.match(changed._mappingIssue().message, /true or false/);
changed._editor.nodes = [];
assert.equal(changed._mappingIssue(), null, "settings edits still work without a sample");

const numericText = new Panel();
numericText._editor = numericText._newEditor({
  ...source, fields:[{path:"/flow", name:"Flow", platform:"sensor", example_kind:"string"}],
}, "entities");
const flow = numericText._editor.mappings.get("/flow");
Object.assign(flow, {conversion:"number", unit:"m³"});
assert.equal(numericText._mappingIssue(), null);
flow.conversion = "";
assert.equal(numericText._mappingIssue().field, "unit");
assert.match(numericText._mappingIssue().message, /Numeric text/);
flow.unit = " ";
assert.equal(numericText._mappingIssue(), null);
flow.unit = "m³";
numericText._editor.nodes = [{path:"/flow", kind:"number", is_number:true}];
assert.equal(numericText._mappingIssue(), null);

const formats = new Panel();
formats._data = {presets:{temperature:{label:"Temperature", units:["°C"]}}};
formats._editor = formats._newEditor({
  ...source, fields:[{path:"/reading", name:"Reading", platform:"sensor", preset:"timestamp", example_kind:"string"}],
}, "mappings");
formats._editor.nodes = [{path:"/reading", kind:"number", is_number:true, preview:"42"}];
const reading = formats._editor.mappings.get("/reading");
for (const render of [() => formats._mappingsStep(), () => formats._entitiesStep()]) {
  reading.preset = "timestamp";
  assert.equal(render().match(/data-field="preset"/g)?.length, 1);
  assert.match(render(), /Time format/);
  reading.preset = "";
  assert.match(render(), /Measurement preset/);
}
reading.name = " ";
assert.equal(formats._mappingIssue().field, "name");
assert.equal(formats._mappingIssue().path, "/reading");

// A background refresh must invalidate old mapping results without losing input.
const inspector = new Panel();
inspector._hass = {};
inspector._render = () => {};
inspector._data = {sources:[source]};
const proposed = '{"lesson":{"start":"09:00"}}';
inspector._preview = {source, raw:proposed, outcomes:[{action:"update"}]};
const revised = {...source, revision:"next", name:"Revised", partial:true, fields:[source.fields[1]]};
inspector._ws = async () => ({sources:[revised]});
await inspector._load(true);
assert.equal(inspector._preview.raw, proposed);
assert.doesNotMatch(inspector._previewModal(), /Would update|Missing fields would become unavailable/);
assert.match(inspector._previewModal(), /Revised/);
assert.match(inspector._previewModal(), /Source changed/);
inspector._ws = async () => ({outcomes:[{action:"update"}]});
await inspector._previewSnapshot();
inspector._ws = async () => ({sources:[{...revised, last_received:"new receipt"}]});
await inspector._load(true);
assert.match(inspector._previewModal(), /Earlier results/);
inspector._ws = async () => { throw Error("offline"); };
await inspector._load(true);
assert.match(inspector._previewModal(), /Source refresh failed/);
assert.doesNotMatch(inspector._previewModal(), /Expected changes/);
let resolvePreview;
inspector._ws = (type, options) => {
  assert.equal(options.revision, "next");
  return new Promise(resolve => { resolvePreview = resolve; });
};
const pendingPreview = inspector._previewSnapshot();
inspector._ws = async () => ({sources:[]});
await inspector._load(true);
resolvePreview({outcomes:[{action:"update"}]});
await pendingPreview;
assert.match(inspector._previewModal(), /Source removed/);
assert.doesNotMatch(inspector._previewModal(), /Would update/);
assert.equal(inspector._preview.raw, proposed);

const reader = new Panel();
reader._hass = {};
reader._render = () => {};
const details = {...source.fields[0], attribute_backed:true, available:true, changed_at:"first"};
const original = {...source, fields:[details]};
reader._data = {sources:[original]};
reader._ws = async () => ({available:true, value:{note:"old reading"}});
await reader._viewValue(original, details.path);
assert.match(reader._viewModal(), /old reading/);
reader._ws = async () => ({sources:[{...original, fields:[{...details, changed_at:"next"}]}]});
await reader._load(true);
assert.match(reader._viewModal(), /Refresh value/);
assert.doesNotMatch(reader._viewModal(), /old reading/);
// A read can be newer than the last card refresh. Do not mark the same
// reading obsolete when the card catches up.
reader._ws = async () => ({available:true, value:"latest", changed_at:"third"});
await reader._viewValue(reader._source(source.source_id), details.path);
assert.match(reader._viewModal(), /latest/);
reader._ws = async () => ({sources:[{...original, fields:[{...details, changed_at:"third"}]}]});
await reader._load(true);
assert.match(reader._viewModal(), /latest/);
reader._ws = async () => ({sources:[{...original, fields:[{...details, available:false}]}]});
await reader._load(true);
assert.match(reader._viewModal(), /currently unavailable/);
assert.doesNotMatch(reader._viewModal(), /latest/);
reader._ws = async () => ({sources:[]});
await reader._load(true);
assert.match(reader._viewModal(), /Source removed/);
assert.doesNotMatch(reader._viewModal(), /old reading/);

console.log("HTTP Data Bridge panel helper tests passed");
