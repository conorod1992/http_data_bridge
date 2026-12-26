// Keep URL fallback and the admin WebSocket namespace consistent across views.
export function bridgeRequest(hass, type, data = {}) {
  return hass.connection.sendMessagePromise({ type: `http_data_bridge/${type}`, ...data });
}

export function endpointUrl(value, base = globalThis.document?.baseURI) {
  if (!value) return "";
  try {
    const url = new URL(value, base);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}
