// The same scripts are used for native setup and panel copies.
import templates from "./sender-templates.json" with { type: "json" };

function validInteger(literal) {
  if (/[.eE]/.test(literal)) return true;
  if (literal.length > 20) return false;
  const value = BigInt(literal);
  return value >= -(2n ** 63n) && value < 2n ** 64n;
}

function validateJson(json) {
  if (new TextEncoder().encode(json).length > 256 * 1024) return "The example exceeds 256 KiB.";
  try {
    const stack = [[JSON.parse(json), 0]];
    const invalidUnicode = /[\uD800-\uDFFF]/u;
    while (stack.length) {
      const [item, depth] = stack.pop();
      if (depth > 128) return "The example exceeds 128 levels of nesting.";
      if (typeof item === "number" && !Number.isFinite(item)) return "A JSON number exceeds the supported range.";
      if (typeof item === "string" && invalidUnicode.test(item)) return "Check the Unicode characters in your text.";
      if (item && typeof item === "object") {
        for (const [key, value] of Object.entries(item)) {
          if (invalidUnicode.test(key)) return "Check the Unicode characters in your keys.";
          stack.push([value, depth + 1]);
        }
      }
    }
  } catch {
    return "Enter valid JSON to generate code.";
  }
  // Inspect the original tokens, skipping quoted strings. JSON.parse alone
  // rounds both sides of the 64-bit boundary to the same JS Number.
  const tokens = /"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
  for (const [literal] of json.matchAll(tokens)) {
    if (literal[0] !== '"' && !validInteger(literal)) return "Quote large identifiers as JSON strings.";
  }
  return "";
}

export function builderPayload(builder) {
  if (builder.mode === "json") {
    const json = builder.json.trim();
    const error = validateJson(json);
    return error ? { error } : { json, error };
  }

  const payload = new Map();
  if (!builder.rows.length) return { error: "Add at least one example value." };
  for (const row of builder.rows) {
    const name = row.name.trim();
    if (!name) return { error: "Give every example value a name." };
    if (payload.has(name)) {
      return { error: `The name ${name} is used more than once.` };
    }
    if (row.type === "number") {
      const literal = row.value.trim();
      if (!/^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(literal) || !Number.isFinite(Number(literal))) {
        return { error: `${name} needs a valid JSON number.` };
      }
      payload.set(name, literal);
    } else if (row.type === "boolean") {
      payload.set(name, row.value === "true" ? "true" : "false");
    } else {
      payload.set(name, JSON.stringify(row.value));
    }
  }
  const members = [...payload].map(([key, json]) => `  ${JSON.stringify(key)}: ${json}`);
  const json = `{\n${members.join(",\n")}\n}`;
  const error = validateJson(json);
  return error ? { error } : { json, error };
}

function shellQuote(value) {
  return `'${String(value).replaceAll("'", `'"'"'`)}'`;
}

export function senderCode(builder, url = builder.url, json = builder.generatedJson) {
  if (!json) return { code: "", error: "Generate the request first." };
  if (!url) return { code: "", error: "No webhook URL is available yet." };
  const capture = !!builder.capture;
  const quoting = {
    curl: () => [shellQuote(url), shellQuote(json), capture ? "True" : "False"],
    javascript: () => [JSON.stringify(url), JSON.stringify(json), String(capture)],
    php: () => [`'${url.replaceAll("\\", "\\\\").replaceAll("'", "\\'")}'`, json, String(capture)],
    powershell: () => [`'${url.replaceAll("'", "''")}'`, json, `$${capture}`],
  };
  const [endpoint, body, expected] = quoting[builder.tab]();
  const values = {
    url: endpoint, payload: body, capture: expected,
    operation: capture ? "capture" : "acceptance",
  };
  // Callback substitution never reinterprets dollar signs or tokens in user data.
  const code = templates[builder.tab].join("\n").replace(/\{\{(\w+)\}\}/g, (_, key) => values[key]);
  return { code, error: "" };
}
