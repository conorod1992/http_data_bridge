import assert from "node:assert/strict";
import {
  acceptSample, exampleProblem, exampleWarning, backStep, changeBuilderMode, draftDeadline, draftTimeLeft,
  newBuilder, newEditor, savedMappings, visibleMappings,
} from "../custom_components/http_data_bridge/frontend/editor.js";
import {
  searchNodes, showMore, treeIndex, visibleGroup,
} from "../custom_components/http_data_bridge/frontend/mapping-tree.js";
import { endpointUrl } from "../custom_components/http_data_bridge/frontend/transport.js";

const reserved = {kind: "string", reserved_state: true};
assert.equal(exampleProblem({platform: "sensor"}, reserved), "");
assert.match(exampleWarning({platform: "sensor"}, reserved), /attribute storage/);
assert.equal(exampleWarning({platform: "sensor", store_in_attribute: true}, reserved), "");

const builder = newBuilder(1);
builder.rows = [{ name: "temp", type: "number", value: "17" }];
changeBuilderMode(builder, "json");
assert.deepEqual(JSON.parse(builder.json), { temp: 17 });
for (const json of ['{"temp":22,"unit":"C"}', '{"id":9007199254740993,"raw":[true]}', '{"unfinished":']) {
  builder.json = json;
  builder.manualJson = true;
  changeBuilderMode(builder, "fields");
  assert.equal(builder.rows[0].value, "17");
  changeBuilderMode(builder, "json");
  assert.equal(builder.json, json);
}
builder.manualJson = false;
changeBuilderMode(builder, "fields");
changeBuilderMode(builder, "json");
changeBuilderMode(builder, "fields");
builder.rows[0].value = "";
changeBuilderMode(builder, "json");
assert.equal(builder.json, "", "an invalid edit must not revive an earlier payload");
assert.match(builder.generationError, /valid JSON number/);

const textNode = {kind:"string", preview:"yesterday"};
assert.match(exampleProblem({preset:"timestamp"}, textNode), /timestamp/);
assert.match(exampleProblem({conversion:"number"}, textNode), /number/);
assert.equal(exampleProblem({conversion:"number"}, {kind:"number", is_number:true}), "");
assert.equal(exampleProblem({preset:"timestamp"}, {kind:"null"}), "");
assert.match(exampleProblem({preset:"energy_increasing", conversion:"number"},
  {kind:"string", preview:"-2", validConversions:["number"]}), /non-negative/);
const longNumber = {kind:"string", preview:"-0.00…", truncated:true, requires_attribute:true, validConversions:["number"]};
const counter = {preset:"energy_increasing", conversion:"number", unit:"kWh"};
assert.equal(exampleProblem(counter, longNumber), "");
assert.match(exampleProblem(counter, {...longNumber, negative_number:true}), /non-negative/);
assert.match(exampleProblem({}, longNumber), /Numeric text/);
assert.equal(exampleProblem({preset:"timestamp"}, {...longNumber, timestamp:true, validConversions:[]}), "");

const nodes = [{ path: "", kind: "object" }];
for (let index = 0; index < 4000; index++) nodes.push({ path: `/key_${index}`, kind: "number" });
const editor = newEditor({ source_id: "one", fields: [{ path: "/old", name: "Old" }] }, "entities", builder);
editor.mappings.get("/old").name = "Pending name";
assert.equal(savedMappings(editor), savedMappings(editor));
assert.equal(savedMappings(editor).get("/old").name, "Old");
const rooms = [{ path: "/rooms" }, { path: "/rooms/0" }, { path: "/rooms/0/temp" }];
assert.deepEqual(searchNodes(rooms, "rooms", new Set(["/rooms", "/rooms/0"])), [rooms[0]]);
assert.deepEqual(searchNodes(rooms, "temp", new Set(["/rooms", "/rooms/0"])), [rooms[2]]);
const expires = "2026-03-04T10:15:00Z";
Object.assign(editor, {expired:true, renewing:true, renewError:"Could not extend", retryRenewalAt:Date.now()+30000});
acceptSample(editor, { draft_id: "draft", expires_at: expires, nodes });
assert.equal(editor.expired, false);
assert.equal(editor.renewError, "");
assert.equal(editor.renewing, false);
assert.equal(editor.retryRenewalAt, 0);
editor.mappings.set("/key_3999", { path: "/key_3999", name: "Extra" });
for (const method of ["paste", "build", "live"]) {
  editor.method = method;
  editor.step = "mappings";
  editor.step = backStep(editor);
  if (method !== "live") editor.step = backStep(editor);
  assert.equal(editor.step, "discover");
  editor.step = backStep(editor);
  assert.equal(editor.step, "entities");
  assert.equal(editor.draftId, "draft");
  assert.equal(editor.mappings.get("/old").name, "Pending name");
  assert.deepEqual(visibleMappings(editor).map((field) => field.path), ["/old", "/key_3999"]);
}
assert.equal(draftTimeLeft(expires, Date.parse(expires) - 1000), 1);
assert.equal(draftTimeLeft(expires, Date.parse(expires) + 10), 0);
// A browser clock ahead of the server must not block a newly prepared example.
const deadline = draftDeadline({expires_at: "2001-01-01T00:00:00Z", expires_in: 900});
assert.equal(draftTimeLeft(deadline), 900);
assert.equal(draftTimeLeft(deadline, deadline - 1200), 2);
assert.equal(draftTimeLeft(deadline, deadline), 0);
assert.equal(draftDeadline({expires_at: expires}), expires);
const tree = treeIndex(nodes);
assert.equal(tree, treeIndex(editor.nodes));
assert.equal(tree.leaves, 4000);
assert.equal(tree.children.get("").length, 4000);
assert.equal(tree.byPath.get("/key_3999"), nodes.at(-1));
assert.deepEqual(searchNodes(nodes, "KEY_3999"), [nodes.at(-1)]);
const exact = {path: "/key", kind: "number"};
const similar = searchNodes([...nodes, exact], "/key");
assert.equal(similar[0], exact, "an exact pointer must be reachable before Show more");
assert.deepEqual(similar.slice(1), nodes.slice(1), "keep the other matches in payload order");
const first = visibleGroup(editor, "", tree.children.get(""));
assert.ok(first.visible.length < 100);
assert.equal(first.more + first.visible.length, 4000);
showMore(editor, "");
assert.equal(visibleGroup(editor, "", tree.children.get("")).visible.length, first.visible.length * 2);
acceptSample(editor, { draft_id: "second", expires_at: expires, nodes: nodes.slice(0, 3) });
assert.notEqual(treeIndex(editor.nodes), tree);
assert.equal(treeIndex(editor.nodes).leaves, 2);
assert.equal(editor.visibleCounts.size, 0);
assert.equal(endpointUrl("/api/webhook/TEST", "https://ha.example/panel"), "https://ha.example/api/webhook/TEST");
assert.equal(endpointUrl("/api/webhook/TEST", "about:blank"), "");
assert.equal(endpointUrl("https://example.test/TEST"), "https://example.test/TEST");
console.log("Draft, URL and 4,000-field indexing checks passed");
