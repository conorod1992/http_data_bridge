class HttpDataBridgePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._panel = null;
    this._data = null;
    this._busy = false;
    this._loading = false;
    this._requestNumber = 0;
    this._notice = "";
    this._refreshError = "";
    this._returnFocus = null;
    this._error = "";
    this._editor = null;
    this._delete = null;
    this._view = null;
    this._preview = null;
    this._sender = null;
    this._expanded = new Set();
    this._technical = false;
    this._feedback = new Map();
    this._feedbackTimers = new Map();
    this._timer = null;
    this._captureTimer = null;
    this._builderCounter = 0;

    this.shadowRoot.addEventListener("click", (event) => void this._click(event));
    this.shadowRoot.addEventListener("input", (event) => this._input(event));
    this.shadowRoot.addEventListener("change", (event) => this._change(event));
    this.shadowRoot.addEventListener("keydown", (event) => this._dialogKeydown(event));
  }

  set hass(value) {
    this._hass = value;
    if (!this._data && !this._loading) void this._load();
  }

  set panel(value) {
    this._panel = value;
  }

  connectedCallback() {
    this._render();
    this._timer ??= setInterval(() => {
      if (document.visibilityState === "visible") void this._load(true);
    }, 4000);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    this._timer = null;
    this._stopCapture();
    for (const timer of this._feedbackTimers.values()) clearTimeout(timer);
    this._feedbackTimers.clear();
    if (this._editor?.draftId) void this._cancelDraft(this._editor.draftId);
  }

  async _ws(type, data = {}) {
    return this._hass.connection.sendMessagePromise({
      type: `http_data_bridge/${type}`,
      ...data,
    });
  }

  _err(error) {
    return error instanceof Error ? error.message : String(error?.message ?? error);
  }

  async _load(silent = false) {
    if (!this._hass || this._busy || this._loading) return;
    this._loading = true;
    if (!silent) this._render();
    try {
      await this._fetchSources();
    } catch (error) {
      this._refreshError = this._err(error);
    } finally {
      this._loading = false;
      this._render({ background: silent });
    }
  }

  async _fetchSources() {
    const request = ++this._requestNumber;
    const data = await this._ws("sources");
    if (request !== this._requestNumber) return;
    this._data = data;
    this._refreshError = "";
  }

  _source(id) {
    return this._data?.sources?.find((source) => source.source_id === id);
  }

  _newBuilder(url = "") {
    this._builderCounter += 1;
    return {
      id: `builder-${this._builderCounter}`,
      url,
      open: false,
      mode: "fields",
      tab: "powershell",
      rows: [
        {
          id: crypto.randomUUID?.() ?? `${Date.now()}-${this._builderCounter}`,
          name: "",
          type: "text",
          value: "",
        },
      ],
      json: '{\n  "example": "value"\n}',
      generatedJson: null,
      generationError: "",
    };
  }

  _invalidateBuilder(builder) {
    if (!builder) return;
    builder.generatedJson = null;
    builder.generationError = "";

    // Keep field editing stable: invalidate only this builder's generated UI
    // instead of rebuilding the whole panel and resetting scroll/focus.
    const shell = this.shadowRoot?.querySelector?.(
      `[data-builder-shell="${builder.id}"]`,
    );
    if (!shell) return;
    const output = shell.querySelector?.("[data-builder-output]");
    if (output) output.innerHTML = "";
    const error = shell.querySelector?.("[data-builder-error]");
    if (error) {
      error.textContent = "";
      error.hidden = true;
    }
    const generate = shell.querySelector?.('[data-action="builder-generate"]');
    if (generate) generate.textContent = "Generate";
  }

  _newEditor(source = null, step = "settings") {
    const existing = (source?.fields || []).map((field) => ({
      path: field.path,
      name: field.name,
      platform: field.platform,
      store_in_attribute: !!field.attribute_backed,
      unit: field.unit || "",
      preset: field.preset || "",
      exampleKind: field.example_kind,
    }));
    return {
      mode: source ? "edit" : "add",
      sourceId: source?.source_id || null,
      revision: source?.revision,
      baseline: source,
      step,
      name: source?.name || "Push source",
      enabled: source?.enabled ?? true,
      localOnly: source?.local_only ?? false,
      staleMode: source?.stale_after ? "duration" : "never",
      staleDuration: String(source?.stale_after || 300),
      durationError: "",
      method: source ? "paste" : "build",
      sample: '{\n  "temperature": 21.4,\n  "online": true\n}',
      draftId: null,
      captureUrl: null,
      captureKind: "",
      captureRejection: "",
      captureExpired: false,
      useSampleValues: false,
      nodes: [],
      existing,
      mappings: new Map(existing.map((field) => [field.path, { ...field }])),
      builder: this._newBuilder(),
    };
  }

  _activeBuilder(element = null) {
    const builderId = element?.dataset?.builder;
    const candidates = [this._editor?.builder, this._sender?.builder].filter(Boolean);
    if (builderId) return candidates.find((builder) => builder.id === builderId) || null;
    return this._sender?.builder || this._editor?.builder || null;
  }

  _input(event) {
    const target = event.target;
    if (!(target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement)) return;
    if (this._preview && target.dataset.key === "preview") {
      this._preview.raw = target.value;
      this._preview.outcomes = null;
      this._preview.error = "";
      this.shadowRoot.querySelector("[data-preview-result]").replaceChildren();
      return;
    }

    const builder = this._activeBuilder(target);
    const rowIndex = target.dataset.builderIndex;
    const builderField = target.dataset.builderField;
    if (builder && rowIndex !== undefined && builderField) {
      const row = builder.rows[Number(rowIndex)];
      if (row) row[builderField] = target.value;
      this._invalidateBuilder(builder);
      return;
    }
    if (builder && target.dataset.builderJson !== undefined) {
      builder.json = target.value;
      this._builderEdited(builder);
      return;
    }

    if (!this._editor) return;
    const key = target.dataset.key;
    if (key === "name") this._editor.name = target.value;
    if (key === "stale") this._editor.staleDuration = target.value;
    if (key === "sample") this._editor.sample = target.value;

    const path = target.dataset.path;
    const field = target.dataset.field;
    if (path !== undefined && field) {
      const mapping = this._editor.mappings.get(path);
      if (mapping) mapping[field] = target.value;
    }
  }

  _change(event) {
    const target = event.target;
    if (!(target instanceof HTMLInputElement || target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement)) return;

    const builder = this._activeBuilder(target);
    const rowIndex = target.dataset.builderIndex;
    const builderField = target.dataset.builderField;
    if (builder && rowIndex !== undefined && builderField) {
      const index = Number(rowIndex);
      const row = builder.rows[index];
      if (row) {
        row[builderField] = target.value;
        if (builderField === "type" && row.type === "boolean" && !["true", "false"].includes(row.value)) {
          row.value = "true";
        }
      }
      this._invalidateBuilder(builder);
      if (row && builderField === "type") {
        const valueControl = target.closest?.(".builder-row")?.querySelector('[data-builder-field="value"]');
        if (valueControl) valueControl.outerHTML = this._builderValueControlHtml(builder, row, index);
      }
      return;
    }
    if (builder && target.dataset.builderJson !== undefined) {
      builder.json = target.value;
      return;
    }

    if (!this._editor) return;
    const key = target.dataset.key;
    if (key === "enabled" && target instanceof HTMLInputElement) this._editor.enabled = target.checked;
    if (key === "local" && target instanceof HTMLInputElement) this._editor.localOnly = target.checked;
    if (key === "method") this._editor.method = target.value;
    if (key === "use-sample") this._editor.useSampleValues = target.checked;
    if (key === "stale-mode") {
      this._editor.staleMode = target.value;
      this._editor.durationError = "";
      this._render();
    }

    const path = target.dataset.path;
    const field = target.dataset.field;
    if (path === undefined || !field) return;
    const node = this._editor.nodes.find((item) => item.path === path);

    if (field === "selected" && target instanceof HTMLInputElement) {
      if (target.checked && !this._editor.mappings.has(path)) {
        this._editor.mappings.set(path, this._defaultMap(node));
        this._expandAncestors(path);
      }
      if (!target.checked) this._editor.mappings.delete(path);
      this._render();
      return;
    }

    const mapping = this._editor.mappings.get(path);
    if (!mapping) return;
    if (field === "preset") {
      mapping.preset = target.value;
      const preset = this._data?.presets?.[mapping.preset];
      if (preset && !preset.units.includes(mapping.unit)) mapping.unit = preset.units[0];
      this._render();
    }
    if (field === "unit") mapping.unit = target.value;
    if (field === "platform") {
      mapping.platform = target.value;
      if (mapping.platform === "binary_sensor") {
        mapping.store_in_attribute = false;
        mapping.unit = "";
        mapping.preset = "";
      }
      this._render();
    }
    if (field === "store" && target instanceof HTMLInputElement) {
      mapping.store_in_attribute = target.checked;
      if (mapping.store_in_attribute) Object.assign(mapping, { unit: "", preset: "" });
      this._render();
    }
  }

  _defaultMap(node) {
    const old = this._editor.existing.find((field) => field.path === node.path);
    if (old) return { ...old };
    const structured = node.kind === "object" || node.kind === "array";
    return {
      path: node.path,
      name: node.path === "" ? (structured ? "Payload" : "Value") : node.suggested_name,
      platform: structured ? "sensor" : node.is_boolean ? "binary_sensor" : "sensor",
      store_in_attribute: structured || !!node.requires_attribute,
      unit: "",
      preset: "",
    };
  }

  _flash(key, text, duration = 1800) {
    const token = Symbol(key);
    this._feedback.set(key, { text, token });
    const oldTimer = this._feedbackTimers.get(key);
    if (oldTimer) clearTimeout(oldTimer);
    const timer = setTimeout(() => {
      if (this._feedback.get(key)?.token === token) {
        this._feedback.delete(key);
        this._feedbackTimers.delete(key);
        this._updateFeedback(key);
      }
    }, duration);
    this._feedbackTimers.set(key, timer);
    this._updateFeedback(key);
  }

  _updateFeedback(key) {
    for (const control of this.shadowRoot.querySelectorAll("[data-feedback]")) {
      if (control.dataset.feedback === key) {
        control.textContent = this._feedbackText(key, control.dataset.label);
      }
    }
    const status = this.shadowRoot.querySelector("[data-copy-status]");
    if (status) status.textContent = this._feedbackText(key, "");
  }

  _feedbackText(key, fallback) {
    return this._feedback.get(key)?.text || fallback;
  }

  async _click(event) {
    const button = event.target instanceof Element ? event.target.closest("button") : null;
    if (!button) return;
    const action = button.dataset.action;
    const id = button.dataset.id;
    if (this._busy && !["copy", "builder-copy", "builder-copy-url"].includes(action)) return;
    if (!this._dialogKey() && ["add", "edit", "entities", "delete", "sender", "view", "preview"].includes(action)) {
      this._returnFocus = this._controlKey(button);
      this._error = "";
    }

    if (action === "refresh") return void await this._load();
    if (action === "settings") {
      history.pushState(null, "", "/config/integrations/integration/http_data_bridge");
      dispatchEvent(new Event("location-changed"));
      return;
    }
    if (action === "add") {
      this._editor = this._newEditor();
      this._expanded.clear();
      this._error = "";
      this._render();
      return;
    }
    if (action === "edit" || action === "entities") {
      this._editor = this._newEditor(this._source(id), action === "entities" ? "entities" : "settings");
      this._expanded.clear();
      this._error = "";
      this._render();
      return;
    }
    if (action === "preview") {
      this._preview = { source: this._source(id), raw: "", outcomes: null, error: "", loading: false };
      this._render();
      return;
    }
    if (action === "preview-run") return void await this._previewSnapshot();
    if (action === "preview-close") {
      this._preview = null;
      this._render();
      return;
    }
    if (action === "delete") {
      this._delete = this._source(id);
      this._render();
      return;
    }
    if (action === "delete-cancel") {
      this._delete = null;
      this._render();
      return;
    }
    if (action === "delete-go") return void await this._deleteSource();
    if (action === "copy") {
      if (!this._source(id)?.endpoint_ready) return;
      return void await this._copy(
        this._senderUrl(this._source(id)),
        `source-copy:${id}`,
      );
    }
    if (action === "sender") {
      const source = this._source(id);
      if (!source) return;
      this._openSender(source);
      this._render();
      return;
    }
    if (action === "sender-close") {
      this._sender = null;
      this._render();
      return;
    }
    if (action === "view") return void await this._viewValue(this._source(id), button.dataset.path ?? "");
    if (action === "view-close") {
      this._view = null;
      this._render();
      return;
    }
    if (action === "editor-cancel") return void await this._closeEditor();
    if (action === "back") return void await this._back();
    if (action === "review-latest") return void await this._reviewLatest();
    if (action === "discover") {
      this._editor.step = "discover";
      this._render();
      return;
    }
    if (action === "remove-mapping" || action === "restore-mapping") {
      const path = button.dataset.path;
      if (action === "remove-mapping") this._editor.mappings.delete(path);
      else this._editor.mappings.set(path, { ...this._editor.existing.find((field) => field.path === path) });
      this._render();
      return;
    }
    if (action === "next") return void await this._next();
    if (action === "analyze") return void await this._prepareSample();
    if (action === "capture-copy") {
      return void await this._copy(this._editor?.captureUrl || "", "capture-copy");
    }
    if (action === "capture-check") return void await this._pollCapture(true);
    if (action === "capture-retry") return void await this._startCapture();
    if (action === "review") {
      this._error = this._mappingError();
      if (!this._error) {
        this._editor.reviewBack = this._editor.step;
        this._editor.step = "review";
      }
      this._render();
      return;
    }
    if (action === "save") return void await this._save();
    if (action === "toggle-node") {
      const path = button.dataset.path ?? "";
      this._expanded.has(path) ? this._expanded.delete(path) : this._expanded.add(path);
      this._render();
      return;
    }
    if (action === "select-whole") {
      const path = button.dataset.path ?? "";
      const node = this._editor?.nodes.find((item) => item.path === path);
      if (!node) return;
      if (this._editor.mappings.has(path)) {
        this._editor.mappings.delete(path);
      } else {
        const mapping = this._defaultMap(node);
        mapping.platform = "sensor";
        mapping.store_in_attribute = true;
        mapping.unit = "";
        mapping.preset = "";
        this._editor.mappings.set(path, mapping);
        this._expandAncestors(path);
      }
      this._render();
      return;
    }
    if (action === "technical") {
      this._technical = !this._technical;
      this._render();
      return;
    }

    const builder = this._activeBuilder(button);
    if (action === "builder-toggle" && builder) {
      builder.open = !builder.open;
      this._render();
      return;
    }
    if (action === "builder-add" && builder) {
      builder.rows.push({
        id: crypto.randomUUID?.() ?? `${Date.now()}-${builder.rows.length}`,
        name: "",
        type: "text",
        value: "",
      });
      this._invalidateBuilder(builder);
      this._render();
      return;
    }
    if (action === "builder-remove" && builder) {
      const index = Number(button.dataset.builderIndex);
      builder.rows.splice(index, 1);
      if (!builder.rows.length) {
        builder.rows.push({ id: `${Date.now()}-0`, name: "", type: "text", value: "" });
      }
      this._invalidateBuilder(builder);
      this._render();
      return;
    }
    if (action === "builder-mode" && builder) {
      const mode = button.dataset.mode;
      if (mode === "json" && builder.mode !== "json") {
        const parsed = this._builderPayload(builder);
        if (!parsed.error) builder.json = parsed.json;
      }
      builder.mode = mode === "json" ? "json" : "fields";
      this._invalidateBuilder(builder);
      this._render();
      return;
    }
    if (action === "builder-generate" && builder) {
      this._generateBuilder(builder);
      return;
    }
    if (action === "builder-tab" && builder) {
      builder.tab = button.dataset.tab || "powershell";
      this._render();
      return;
    }
    if (action === "builder-use" && builder) {
      const parsed = this._builderPayload(builder);
      if (parsed.error) {
        builder.generationError = parsed.error;
        this._render();
        return;
      }
      return void await this._prepareSample(parsed.json);
    }
    if ((action === "builder-copy" || action === "builder-copy-url") && builder) {
      const source = this._sender && this._source(this._sender.sourceId);
      const withUrl = action === "builder-copy-url";
      const activeUrl = this._sender
        ? source?.endpoint_ready && this._senderUrl(source)
        : this._editor?.step === "capture" && !this._editor.captureExpired && builder.url;
      const url = withUrl ? (activeUrl || "") : "WEBHOOK_URL";
      const key = `${action}:${builder.id}`;
      const json = withUrl ? builder.generatedJson : this._sender?.syntheticJson ?? null;
      const result = this._builderCode(builder, url, json);
      if (result.error) {
        this._flash(key, result.error);
        return;
      }
      return void await this._copy(result.code, key, "Copied");
    }
  }

  _validateSettings() {
    const editor = this._editor;
    const timeout = Number(editor.staleDuration);
    editor.durationError = editor.staleMode === "duration" && (!Number.isSafeInteger(timeout) || timeout <= 0)
      ? "Enter a positive whole number of seconds." : "";
    return !editor.name.trim() ? "Enter a source name." : editor.durationError;
  }

  async _next() {
    const error = this._validateSettings();
    if (error) {
      this._error = error === this._editor.durationError && this._editor.step === "settings" ? "" : error;
      this._render();
      if (this._editor.durationError) this.shadowRoot.querySelector?.('[data-key="stale"]')?.focus();
      return;
    }
    this._error = "";
    if (this._editor.mode === "edit" && this._editor.step === "settings") {
      return void await this._save();
    }
    if (this._editor.method === "build") {
      this._editor.step = "build";
      this._render();
      return;
    }
    if (this._editor.method === "paste") {
      this._editor.step = "sample";
      this._render();
      return;
    }
    await this._startCapture();
  }

  async _back() {
    const editor = this._editor;
    if (editor.step === "review") {
      editor.step = editor.reviewBack;
    } else if (editor.step === "mappings") {
      if (editor.method === "live") return void await this._startCapture();
      editor.step = editor.method === "paste" ? "sample" : "build";
    } else {
      await this._cancelCurrentDraft();
      editor.step = editor.step === "discover" ? "entities" : editor.mode === "edit" ? "discover" : "settings";
    }
    this._error = "";
    this._render();
  }

  async _prepareSample(sample = this._editor.sample) {
    this._busy = true;
    this._render();
    try {
      const result = await this._ws("source/prepare_sample", {
        sample_payload: sample,
      });
      await this._cancelCurrentDraft();
      this._editor.draftId = result.draft_id;
      this._editor.nodes = result.nodes;
      this._primeMappings();
      this._editor.step = "mappings";
      this._error = "";
    } catch (error) {
      this._error = this._err(error);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _startCapture() {
    this._busy = true;
    this._render();
    try {
      await this._cancelCurrentDraft();
      const result = await this._ws("source/capture/start", {
        source_name: this._editor.name,
        local_only: !!this._editor.localOnly,
      });
      this._editor.draftId = result.draft_id;
      this._editor.captureUrl = result.capture_url;
      this._editor.captureKind = result.endpoint_kind;
      this._editor.captureRejection = "";
      this._editor.captureExpired = false;
      this._editor.builder.url = result.capture_url;
      this._editor.step = "capture";
      this._error = "";
      this._startCapturePoll();
    } catch (error) {
      this._error = this._err(error);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  _startCapturePoll() {
    this._stopCapture();
    this._captureTimer = setInterval(() => void this._pollCapture(), 1800);
  }

  _stopCapture() {
    if (this._captureTimer) {
      clearInterval(this._captureTimer);
      this._captureTimer = null;
    }
  }

  async _pollCapture(manual = false) {
    const editor = this._editor;
    const draftId = editor?.draftId;
    if (editor?.step !== "capture" || !draftId || this._busy) return;
    if (manual) this._flash("capture-check", "Checking…", 5000);
    try {
      const result = await this._ws("source/capture/status", {
        draft_id: draftId,
      });
      if (this._editor !== editor || editor.draftId !== draftId) return;
      if (result.captured) {
        this._stopCapture();
        this._feedback.delete("capture-check");
        this._editor.nodes = result.nodes;
        this._primeMappings();
        this._editor.step = "mappings";
        this._error = "";
        this._render();
      } else {
        editor.captureRejection = result.rejection;
        if (manual) this._flash("capture-check", result.rejection ? "Request rejected" : "Still waiting");
        const status = this.shadowRoot.querySelector("[data-capture-status]");
        if (status) this._replaceRegion(status, this._captureStatus());
      }
    } catch (error) {
      if (this._editor !== editor || editor.draftId !== draftId) return;
      this._stopCapture();
      this._feedback.delete("capture-check");
      editor.captureExpired = error?.code === "not_found";
      this._error = this._err(error);
      this._render();
    }
  }

  _primeMappings() {
    for (const path of this._editor.mappings.keys()) this._expandAncestors(path);
  }

  _typeChanged(mapping, old) {
    return mapping.platform !== old.platform || mapping.store_in_attribute !== old.store_in_attribute;
  }

  _exampleProblem(mapping, node) {
    if (!node) return "Missing from this example";
    if (mapping.platform === "binary_sensor" && !node.is_boolean) return "Incompatible example. This entity needs true or false.";
    if (node.requires_attribute && !mapping.store_in_attribute) return "Incompatible example. This value needs attribute storage.";
    if (mapping.unit && !node.is_number) return "Incompatible example. A sensor with a unit needs a number.";
    if (mapping.exampleKind && mapping.exampleKind !== node.kind) return `Example type changed to ${this._technicalType(node)}.`;
    return "";
  }

  _mappingError() {
    if (this._editor.mode === "add" && !this._editor.mappings.size) return "Choose at least one value to add to Home Assistant.";
    for (const mapping of this._editor.mappings.values()) {
      if (!mapping.name.trim()) return "Every selected value needs an entity name.";
      if (mapping.preset && !this._data?.presets?.[mapping.preset]?.units.includes(mapping.unit)) {
        return `Choose an appropriate unit for ${mapping.name}.`;
      }
      const node = this._editor.nodes.find((item) => item.path === mapping.path);
      const old = this._editor.existing.find((field) => field.path === mapping.path);
      if (!old || this._typeChanged(mapping, old)) {
        const problem = this._exampleProblem({ ...mapping, exampleKind: null }, node);
        if (problem) return `${mapping.name} · ${problem}`;
      }
    }
    return "";
  }

  async _save() {
    if (this._busy) return;
    const editor = this._editor;
    const settingsOnly = editor.step === "settings";
    const useDraft = editor.reviewBack === "mappings";
    const error = this._validateSettings() || (!settingsOnly && this._mappingError());
    if (error) {
      this._error = error === editor.durationError && settingsOnly ? "" : error;
      this._render();
      return;
    }

    this._busy = true;
    this._requestNumber += 1;
    this._error = "";
    this._notice = "";
    this._render();
    try {
      const data = {
        name: editor.name.trim(),
        enabled: !!editor.enabled,
        local_only: !!editor.localOnly,
        stale_after: editor.staleMode === "duration" ? Number(editor.staleDuration) : 0,
        replace_mappings: useDraft,
        fields: settingsOnly
          ? []
          : [...editor.mappings.values()].map((mapping) => ({
              path: mapping.path,
              name: mapping.name.trim(),
              platform: mapping.platform,
              ...(mapping.store_in_attribute ? { store_in_attribute: true } : {}),
              ...(mapping.preset ? { preset: mapping.preset } : {}),
              ...(!mapping.store_in_attribute && mapping.unit.trim()
                ? { unit: mapping.unit.trim() }
                : {}),
            })),
        remove_paths: settingsOnly ? [] : editor.existing.filter((field) => !editor.mappings.has(field.path)).map((field) => field.path),
        use_sample_values: useDraft && editor.useSampleValues,
      };
      if (editor.sourceId) {
        data.source_id = editor.sourceId;
        data.revision = editor.revision;
      }
      if (useDraft && editor.draftId) data.draft_id = editor.draftId;
      const result = await this._ws("source/save", data);
      editor.draftId = null;
      this._stopCapture();
      this._editor = null;
      const previous = this._source(result.source_id);
      const source = {
        ...previous,
        ...data,
        source_id: result.source_id,
        revision: result.revision,
        webhook_url: result.webhook_url,
        example: result.example,
        endpoint_ready: false,
        status: data.enabled ? "unloaded" : "disabled",
        last_request: null,
        fields: [...editor.mappings.values()].map((field) => ({
          ...field, path_label: field.path || "Value", attribute_backed: field.store_in_attribute,
        })),
      };
      this._data = { ...this._data, sources: [...(this._data?.sources || []).filter((item) => item.source_id !== source.source_id), source] };
      this._notice = result.created ? "Source saved." : "Changes saved.";
      if (result.created) this._openSender(source, result);
      this._render();
      await this._refreshAfterWrite();
    } catch (error) {
      this._error = this._err(error);
      if (error?.code === "source_changed") editor.revisionConflict = true;
      if (error?.code === "sample_required" && useDraft) {
        editor.step = "mappings";
      }
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _deleteSource() {
    if (!this._delete || this._busy) return;
    this._busy = true;
    this._requestNumber += 1;
    this._error = "";
    this._notice = "";
    this._render();
    try {
      const id = this._delete.source_id;
      await this._ws("source/delete", { source_id: id, revision: this._delete.revision });
      this._data = { ...this._data, sources: (this._data?.sources || []).filter((source) => source.source_id !== id) };
      this._delete = null;
      this._notice = "Source deleted.";
      this._render();
      await this._refreshAfterWrite();
    } catch (error) {
      if (error?.code === "source_changed" || error?.code === "not_found") {
        this._delete = null;
        await this._refreshAfterWrite();
      }
      this._error = this._err(error);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  _sameMapping(a, b) {
    if (!a || !b) return a === b;
    return a.name === b.name && a.unit === b.unit && (a.preset || "") === (b.preset || "") && !this._typeChanged(a, b);
  }

  _restorePendingEdits(editor, source) {
    const current = this._newEditor(source, editor.step);
    const previous = new Map(editor.existing.map((field) => [field.path, field]));
    let overlappingEdits = false;
    for (const path of new Set([...previous.keys(), ...editor.mappings.keys()])) {
      const before = previous.get(path);
      const pending = editor.mappings.get(path);
      const latest = current.mappings.get(path);
      if (this._sameMapping(before, pending) || this._sameMapping(pending, latest)) continue;
      if (!this._sameMapping(before, latest)) {
        overlappingEdits = true;
      } else if (pending) {
        current.mappings.set(path, { ...pending, exampleKind: latest?.exampleKind });
      } else {
        current.mappings.delete(path);
      }
    }

    for (const [key, sourceKey] of [["name", "name"], ["enabled", "enabled"], ["localOnly", "local_only"]]) {
      const before = editor.baseline[sourceKey];
      if (editor[key] === before || editor[key] === current[key]) continue;
      if (before === current[key]) current[key] = editor[key];
      else overlappingEdits = true;
    }
    const pendingTimeout = editor.staleMode === "duration" ? Number(editor.staleDuration) : 0;
    if (pendingTimeout !== editor.baseline.stale_after && pendingTimeout !== source.stale_after) {
      if (editor.baseline.stale_after === source.stale_after) {
        current.staleMode = editor.staleMode;
        current.staleDuration = editor.staleDuration;
      } else {
        overlappingEdits = true;
      }
    }

    Object.assign(editor, {
      baseline: source, revision: current.revision, existing: current.existing, mappings: current.mappings,
      name: current.name, enabled: current.enabled, localOnly: current.localOnly,
      staleMode: current.staleMode, staleDuration: current.staleDuration, revisionConflict: false,
    });
    return overlappingEdits;
  }

  async _reviewLatest() {
    const editor = this._editor;
    this._busy = true;
    try {
      await this._fetchSources();
      const source = this._source(editor.sourceId);
      if (!source) {
        this._error = "This source was deleted. Your example is still available in this editor.";
      } else {
        const overlaps = this._restorePendingEdits(editor, source);
        this._primeMappings();
        this._error = overlaps
          ? "Loaded the current configuration and kept your other pending edits. Where both sessions edited the same setting or mapping, the saved version is shown. Review it before saving."
          : "Loaded the current configuration and kept your pending edits. Review them before saving.";
      }
    } catch (error) {
      this._error = this._err(error);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _refreshAfterWrite() {
    try {
      await this._fetchSources();
    } catch (error) {
      this._refreshError = this._err(error);
    }
  }

  async _closeEditor() {
    await this._cancelCurrentDraft();
    this._editor = null;
    this._error = "";
    this._render();
  }

  async _cancelCurrentDraft() {
    this._stopCapture();
    const id = this._editor?.draftId;
    if (id) {
      this._editor.draftId = null;
      try {
        await this._cancelDraft(id);
      } catch (_error) {
      }
    }
  }

  async _cancelDraft(id) {
    return this._ws("source/draft/cancel", { draft_id: id });
  }

  async _viewValue(source, path) {
    const field = source?.fields.find((item) => item.path === path);
    if (!field) return;
    const view = this._view = {
      title: field.name,
      source: source.name,
      path,
      loading: true,
      value: null,
      available: false,
      error: "",
    };
    this._render();
    try {
      const result = await this._ws("attribute_value", {
        source_id: source.source_id,
        path,
      });
      Object.assign(view, {
        loading: false,
        value: result.value,
        valueJson: result.value_json,
        available: !!result.available,
      });
    } catch (error) {
      Object.assign(view, { loading: false, error: this._err(error) });
    }
    this._render();
  }

  async _copy(text, feedbackKey, successText = "✓ Copied") {
    try {
      await navigator.clipboard.writeText(text);
    } catch (_error) {
      const active = this.shadowRoot.activeElement;
      let textarea;
      try {
        textarea = document.createElement("textarea");
        textarea.value = text;
        textarea.style.cssText = "position:fixed;opacity:0;pointer-events:none;top:0";
        (this.shadowRoot.querySelector('[role="dialog"]') || this.shadowRoot).append(textarea);
        textarea.select();
        if (!document.execCommand("copy")) throw new Error("Copy failed");
      } catch (_fallbackError) {
        this._flash(feedbackKey, "Copy failed");
        return;
      } finally {
        textarea?.remove();
        active?.focus({ preventScroll: true });
      }
    }
    this._flash(feedbackKey, successText);
  }

  _nodeMap() {
    return new Map((this._editor?.nodes || []).map((node) => [node.path, node]));
  }

  _parentPath(path) {
    if (!path) return null;
    const index = path.lastIndexOf("/");
    return index <= 0 ? "" : path.slice(0, index);
  }

  _children(path) {
    return (this._editor?.nodes || []).filter(
      (node) => node.path !== "" && this._parentPath(node.path) === path,
    );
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
    const parent = this._nodeMap().get(this._parentPath(node.path));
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

  _technicalType(node) {
    return ({
      object: "JSON object",
      array: "JSON array",
      boolean: "Boolean",
      number: "Number",
      string: "Text",
      null: "Null",
    })[node?.kind] || node?.kind || "Value";
  }

  _expandAncestors(path) {
    let parent = this._parentPath(path);
    while (parent !== null) {
      if (parent !== "") this._expanded.add(parent);
      parent = this._parentPath(parent);
    }
  }

  _esc(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  _time(value) {
    if (!value) return "Never";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? this._esc(value) : this._esc(date.toLocaleString());
  }

  _elapsed(value) {
    const seconds = Math.max(0, Math.round((Date.now() - new Date(value)) / 1000));
    if (seconds < 10) return "just now";
    const [unit, divisor] = seconds < 60 ? ["second", 1] : seconds < 3600 ? ["minute", 60]
      : seconds < 86400 ? ["hour", 3600] : ["day", 86400];
    return new Intl.RelativeTimeFormat(undefined, { numeric: "always" }).format(-Math.floor(seconds / divisor), unit);
  }

  _endpointLabel(kind) {
    return ({ local: "Local network only", cloud: "Home Assistant Cloud", home_assistant: "Home Assistant URL" })[kind];
  }

  _endpointKind(source) {
    return source.local_only ? "local" : source.uses_cloudhook ? "cloud" : "home_assistant";
  }

  _rejection(reason) {
    if (reason === "integer_out_of_range") return "Quote large identifiers as JSON strings.";
    return reason === "payload_too_large" ? "Send a JSON body smaller than 256 KiB." : "Check that the request body contains valid UTF-8 JSON.";
  }

  _unmatched(reason) {
    return ({
      missing: "Field missing. Include this JSON path in the next request.",
      expected_boolean: "Send true or false without quotes.",
      expected_number: "Send a JSON number without quotes for this unit.",
      negative_counter: "Use a non-negative energy reading for an increasing counter.",
      structured_value: "Send a single value or use attribute storage for this mapping.",
      value_too_long: "Shorten the value to 255 characters or use attribute storage.",
      unsupported_entity: "Check the entity type in Edit entities.",
    })[reason] || "";
  }

  _observation(source, showEntities = false) {
    if (!source) return '<div class="observation"><b>Source deleted</b></div>';
    if (!source.endpoint_ready) {
      if (source.enabled && source.endpoint_failed) {
        return '<div class="observation problem"><b>Endpoint unavailable</b><small>Check HTTP Data Bridge in Home Assistant Settings for the setup error.</small></div>';
      }
      return `<div class="observation"><b>${source.enabled ? "Endpoint is loading" : "Source is disabled"}</b><small>${source.enabled ? "Wait for Home Assistant to register the endpoint." : "Enable this source in Source settings to receive requests."}</small></div>`;
    }
    const request = source.last_request;
    if (!request) {
      return `<div class="observation"><b>${source.last_received ? "Waiting for a new request" : "No request received"}</b><small>${source.last_received ? "Send another request to see which entities receive values." : "Send a POST from your app to test this endpoint."}</small></div>`;
    }
    const time = this._esc(new Date(request.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
    if (request.result === "rejected") {
      return `<div class="observation problem"><b>Request received but rejected</b><small>Received at ${time} · ${this._rejection(request.reason)}</small></div>`;
    }
    const problems = showEntities ? source.fields.flatMap((field, index) => {
      const reason = request.unmatched?.[index];
      return reason ? [`<li><b>${this._esc(field.name)}</b> · ${this._unmatched(reason)}</li>`] : [];
    }) : [];
    return `<div class="observation ${request.result === "partial" ? "problem" : "received"}">
      <b>${request.result === "partial" ? "Valid request received with missing or incompatible values" : "Valid request received"}</b>
      <small>Received at ${time} · Matched ${request.applied} of ${request.total} mappings</small>
      ${problems.length ? `<ul>${problems.join("")}</ul>` : ""}
    </div>`;
  }

  _status(status) {
    return ({
      available: "Active",
      stale: "Update overdue",
      waiting: "Waiting for data",
      disabled: "Disabled",
      unloaded: "Endpoint loading",
    })[status] || status;
  }

  _card(source) {
    const fields = source.fields
      .map((field, index) => {
        const current = !field.available
          ? `<span class="muted">${field.disabled ? "Disabled in Home Assistant" : "Unavailable"}</span>`
          : field.attribute_backed
            ? `<button data-action="view" data-id="${this._esc(source.source_id)}" data-path="${this._esc(field.path)}">View value</button>`
            : this._esc(typeof field.value === "string" ? field.value : JSON.stringify(field.value));
        const type = field.attribute_backed
          ? "Sensor · value stored in attribute"
          : field.platform === "binary_sensor"
            ? "Binary sensor"
            : `Sensor${field.unit ? ` · ${this._esc(field.unit)}` : ""}`;
        return `<tr>
          <td><b>${this._esc(field.name)}</b><small>${this._esc(field.path || "Entire request")}</small>${field.entity_id ? `<small>${this._esc(field.entity_id)}</small>` : ""}</td>
          <td>${type}</td>
          <td>${current}${source.last_request?.unmatched?.[index] ? `<small>${this._unmatched(source.last_request.unmatched[index])}</small>` : ""}</td>
        </tr>`;
      })
      .join("");
    return `<section class="card">
      <div class="row card-title">
        <div>
          <h2>${this._esc(source.name)}</h2>
          <small>${this._endpointLabel(this._endpointKind(source))}</small>
        </div>
        <div class="actions">
          <span class="status ${this._esc(source.status)}">${this._esc(this._status(source.status))}</span>
          <button data-action="entities" data-id="${this._esc(source.source_id)}">Edit entities</button>
          <button data-action="edit" data-id="${this._esc(source.source_id)}">Source settings</button>
          <button class="dangerText" data-action="delete" data-id="${this._esc(source.source_id)}">Delete</button>
        </div>
      </div>
      <div class="stats">
        <div><small>Last update</small><b title="${this._time(source.last_received)}">${source.last_received ? this._esc(this._elapsed(source.last_received)) : "Never"}</b></div>
        <div><small>Mark unavailable after</small><b>${source.stale_after ? `${source.stale_after} seconds` : "Never"}</b></div>
        <div><small>Home Assistant entities</small><b>${source.fields.length}</b></div>
      </div>
      ${this._observation(source)}
      ${source.cloud_fallback ? '<p class="warning">Cloud is unavailable. The displayed Home Assistant URL must be reachable from the sender. Cloud will retry automatically.</p>' : ""}
      <div class="row secondary-row">
        <button data-action="sender" data-id="${this._esc(source.source_id)}">Connect your sender</button>
        <button data-action="preview" data-id="${this._esc(source.source_id)}">Preview an update</button>
      </div>
      <div class="table"><table>
        <thead><tr><th>Entity</th><th>Type</th><th>Current</th></tr></thead>
        <tbody>${fields}</tbody>
      </table></div>
    </section>`;
  }

  _settingsStep() {
    const editor = this._editor;
    return `<div class="form">
      <label>Source name
        <input data-key="name" value="${this._esc(editor.name)}">
      </label>
      <label>Mark unavailable if no update arrives for…
        <select data-key="stale-mode">
          <option value="never" ${editor.staleMode === "never" ? "selected" : ""}>Never</option>
          <option value="duration" ${editor.staleMode === "duration" ? "selected" : ""}>A set duration</option>
        </select>
      </label>
      ${editor.staleMode === "never" ? "" : `<label>Duration in seconds
        <input data-key="stale" type="number" min="1" step="1" value="${this._esc(editor.staleDuration)}" ${editor.durationError ? 'aria-invalid="true" aria-describedby="duration-error"' : ""}>
        ${editor.durationError ? `<small id="duration-error" class="problem" role="alert">${this._esc(editor.durationError)}</small>` : ""}
      </label>`}
      <label class="check"><input data-key="enabled" type="checkbox" ${editor.enabled ? "checked" : ""}>Enable source</label>
      <label class="check"><input data-key="local" type="checkbox" ${editor.localOnly ? "checked" : ""}>Only allow local network requests</label>
      ${editor.mode === "add" ? this._sampleMethods() : ""}
    </div>`;
  }

  _sampleMethods() {
    const editor = this._editor;
    return `<fieldset class="form"><legend>How will you provide an example?</legend>
      <label class="choice"><input data-key="method" type="radio" name="method" value="build" ${editor.method === "build" ? "checked" : ""}><span><b>Build an example in the panel</b><small>Enter the fields your app sends and use them immediately.</small></span></label>
      <label class="choice"><input data-key="method" type="radio" name="method" value="live" ${editor.method === "live" ? "checked" : ""}><span><b>Send a test from your app</b><small>Use a temporary setup URL to check connectivity and discover fields.</small></span></label>
      <label class="choice"><input data-key="method" type="radio" name="method" value="paste" ${editor.method === "paste" ? "checked" : ""}><span><b>Paste example JSON</b><small>Useful if you already have a sample payload.</small></span></label>
    </fieldset>`;
  }

  _sampleStep() {
    return `<div class="form">
      <h3>Paste example JSON</h3>
      <p class="lead">Paste one example of the data your app or service will send. You'll choose what becomes Home Assistant entities on the next screen.</p>
      <label>Example JSON<textarea class="sample" data-key="sample" spellcheck="false">${this._esc(this._editor.sample)}</textarea></label>
      <small>The example is used only for setup and is not kept as a raw payload.</small>
    </div>`;
  }

  _captureStep() {
    const builder = this._editor.builder;
    const copyLabel = this._feedbackText("capture-copy", "Copy URL");
    const checkLabel = this._feedbackText("capture-check", "Check now");
    return `<div class="form">
      <h3>Send a test from your app</h3>
      <p class="lead">Send JSON to this temporary setup URL. After saving, your app will use a separate permanent URL.</p>
      <div class="capture-status" role="status" data-capture-status>${this._captureStatus()}</div>
      <label for="capture-url">Temporary setup URL · ${this._endpointLabel(this._editor.captureKind) || "Webhook"}</label>
      <div class="url">
        <input id="capture-url" readonly value="${this._esc(this._editor.captureExpired ? "" : this._editor.captureUrl || "")}">
        <button data-action="capture-copy" data-feedback="capture-copy" data-label="Copy URL" ${this._editor.captureExpired ? "disabled" : ""}>${this._esc(copyLabel)}</button>
      </div>
      <div class="capture-actions">
        <button data-action="capture-check" data-feedback="capture-check" data-label="Check now" ${this._editor.captureExpired ? "disabled" : ""}>${this._esc(checkLabel)}</button>
        <button data-action="capture-retry">Start a new setup URL</button>
      </div>
      ${this._editor.captureExpired ? "" : this._builderHtml(builder, { collapsible: true, title: "Need help sending a request?" })}
    </div>`;
  }

  _captureStatus() {
    const { captureExpired, captureRejection } = this._editor;
    return `<div><b>${captureExpired ? "Setup URL expired" : captureRejection ? "Request received but rejected" : "No request received"}</b>
      <small>${captureExpired ? "Start a new temporary URL and resend the example." : captureRejection ? this._rejection(captureRejection) : "This URL expires after 15 minutes. Where it can be reached depends on your network."}</small></div>`;
  }

  _leafCount() {
    return (this._editor?.nodes || []).filter(
      (node) => !this._structured(node),
    ).length;
  }

  _containerCount() {
    return (this._editor?.nodes || []).filter(
      (node) => node.path !== "" && (node.kind === "object" || node.kind === "array"),
    ).length;
  }

  _structured(node) {
    return node.kind === "object" || node.kind === "array";
  }

  _mappingEditor(node, mapping) {
    const structured = this._structured(node);
    const friendly = this._friendlyName(node);
    const warning = this._exampleProblem(mapping, node);
    if (structured && mapping.store_in_attribute) {
      return `<div class="mapping-editor structured-editor">
        <label>Home Assistant entity name
          <input data-path="${this._esc(node.path)}" data-field="name" value="${this._esc(mapping.name)}">
        </label>
        <div class="info-box"><b>Creates a Sensor</b><span>The selected ${node.path === "" ? "request" : node.kind === "array" ? "list" : "group"} is stored in the sensor's <code>value</code> attribute. The sensor state shows when the data was last received.</span></div>
        ${warning ? `<small class="problem">${this._esc(warning)}</small>` : ""}
        ${this._technical ? `<small>Technical path: <code>${this._esc(node.label)}</code> · ${this._esc(this._technicalType(node))}</small>` : ""}
      </div>`;
    }

    const sensor = mapping.platform === "sensor";
    const requiredAttribute = !!node.requires_attribute;
    const canHaveUnit = sensor && !mapping.store_in_attribute && (node.is_number || !!mapping.unit);
    return `<div class="mapping-editor">
      <label>Home Assistant entity name
        <input data-path="${this._esc(node.path)}" data-field="name" value="${this._esc(mapping.name)}">
      </label>
      <label>Entity type
        <select data-path="${this._esc(node.path)}" data-field="platform">
          <option value="sensor" ${sensor ? "selected" : ""}>Sensor</option>
          ${node.is_boolean || !sensor ? `<option value="binary_sensor" ${!sensor ? "selected" : ""}>Binary sensor</option>` : ""}
        </select>
        <small>${mapping.platform === "binary_sensor" ? "Binary sensors are designed for simple Yes/No or On/Off values." : "Sensors hold a value such as text, a number, or a timestamp."}</small>
      </label>
      ${sensor ? `<label class="check attribute-option"><input data-path="${this._esc(node.path)}" data-field="store" type="checkbox" ${mapping.store_in_attribute ? "checked" : ""} ${requiredAttribute && mapping.store_in_attribute ? "disabled" : ""}><span><b>Store value in an attribute instead of the sensor state</b><small>Home Assistant sensor states are limited to 255 characters. Use this for long text or structured data.${requiredAttribute ? ` Required for this example (${this._esc(friendly)} cannot fit in a normal sensor state).` : ""}</small></span></label>` : ""}
      ${canHaveUnit ? this._measurementControls(mapping) : ""}
      ${warning ? `<small class="problem">${this._esc(warning)}</small>` : ""}
      ${this._technical ? `<small>Technical path: <code>${this._esc(node.label)}</code> · ${this._esc(this._technicalType(node))}</small>` : ""}
    </div>`;
  }

  _nodeHtml(node, depth = 0) {
    const mapping = this._editor.mappings.get(node.path);
    const selected = !!mapping;
    const structured = this._structured(node);
    const name = this._friendlyName(node);
    const preview = this._friendlyPreview(node);
    const technical = this._technical
      ? `<small class="technical">Path: <code>${this._esc(node.label)}</code> · ${this._esc(this._technicalType(node))}</small>`
      : "";

    if (structured) {
      const expanded = this._expanded.has(node.path);
      const noun = node.kind === "array" ? "list" : "group";
      const children = expanded
        ? this._children(node.path).map((child) => this._nodeHtml(child, depth + 1)).join("")
        : "";
      return `<div class="tree-node container-node depth-${Math.min(depth, 5)}">
        <div class="container-head">
          <button class="container-title" data-action="toggle-node" data-path="${this._esc(node.path)}" aria-expanded="${expanded}">
            <span aria-hidden="true">${expanded ? "▾" : "▸"}</span><span><b>${this._esc(name)}</b><small>${this._esc(preview)}</small>${technical}</span>
          </button>
          <button class="secondary ${selected ? "selected" : ""}" data-action="select-whole" data-path="${this._esc(node.path)}">${selected ? `Remove whole ${noun} sensor` : `Use entire ${noun} as one sensor`}</button>
        </div>
        ${selected ? this._mappingEditor(node, mapping) : ""}
        ${expanded ? `<div class="children">${children || '<div class="empty-child">This group is empty.</div>'}</div>` : ""}
      </div>`;
    }

    return `<div class="tree-node leaf-node depth-${Math.min(depth, 5)} ${selected ? "selected-node" : ""}">
      <label class="leaf-select">
        <input type="checkbox" data-path="${this._esc(node.path)}" data-field="selected" ${selected ? "checked" : ""}>
        <span><b>${this._esc(name)}</b><small>Example value · ${this._esc(preview)}</small>${technical}</span>
      </label>
      ${selected ? this._mappingEditor(node, mapping) : ""}
    </div>`;
  }

  _advancedRootHtml() {
    const root = this._editor.nodes.find((node) => node.path === "");
    if (!root || !this._structured(root)) return "";
    const selected = this._editor.mappings.has("");
    const mapping = this._editor.mappings.get("");
    return `<details class="advanced" ${selected ? "open" : ""}>
      <summary>Advanced options</summary>
      <div class="advanced-body">
        <p>Most people should choose individual values above. You can instead keep the complete JSON request as one sensor.</p>
        <button class="secondary ${selected ? "selected" : ""}" data-action="select-whole" data-path="">${selected ? "Remove entire-request sensor" : "Use the entire request as one sensor"}</button>
        ${selected ? this._mappingEditor(root, mapping) : ""}
        ${this._technical ? `<small>Technical JSON Pointer for the entire document: <code>$</code> (internally an empty pointer).</small>` : ""}
      </div>
    </details>`;
  }

  _mappingsStep() {
    const root = this._nodeMap().get("");
    const topLevel = root && !this._structured(root) ? [root] : this._children("");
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
      <div class="tree">${topLevel.map((node) => this._nodeHtml(node, 0)).join("") || '<div class="empty">No values were found in this example.</div>'}</div>
      ${this._advancedRootHtml()}
      ${this._missingMappings()}
      ${this._editor.mode === "add" ? `<label class="check"><input data-key="use-sample" type="checkbox" ${this._editor.useSampleValues ? "checked" : ""}>Use the selected example values in my private working code</label>` : ""}
    </div>`;
  }

  _missingMappings() {
    const { existing, mappings } = this._editor;
    const savedPaths = new Set(existing.map((field) => field.path));
    const missing = [...existing, ...[...mappings.values()].filter((field) => !savedPaths.has(field.path))]
      .filter((field) => !this._nodeMap().has(field.path));
    if (!missing.length) return "";
    return `<section class="mapping-list"><h3>Missing from this example</h3>
      <p class="lead">Existing mappings are kept. Send another example if you want to check these fields.</p>
      ${missing.map((field) => {
        const kept = mappings.has(field.path);
        const action = kept ? "remove-mapping" : "restore-mapping";
        const label = kept ? (savedPaths.has(field.path) ? "Remove mapping" : "Deselect field") : "Keep mapping";
        return `<div class="row"><span><b>${this._esc(field.name)}</b> <code>${this._esc(field.path || "$")}</code>${kept ? "" : " · Will be removed"}</span>
          <button data-action="${action}" data-path="${this._esc(field.path)}">${label}</button></div>`;
      }).join("")}
    </section>`;
  }

  _measurementControls(field) {
    const path = this._esc(field.path);
    const presets = this._data?.presets || {};
    const preset = presets[field.preset];
    return `<label>Measurement preset
      <select data-path="${path}" data-field="preset">
        <option value="">Generic sensor</option>
        ${Object.entries(presets).map(([key, item]) => `<option value="${this._esc(key)}" ${field.preset === key ? "selected" : ""}>${this._esc(item.label)}</option>`).join("")}
      </select>
      <small>${field.preset === "energy_increasing" ? "Use only for an increasing meter. Home Assistant treats a decrease as a reset." : "Choose a preset to enable long-term statistics for this measurement."}</small>
    </label>
    <label>Unit of measurement
      ${preset
        ? `<select data-path="${path}" data-field="unit">${preset.units.map((unit) => `<option ${unit === field.unit ? "selected" : ""}>${this._esc(unit)}</option>`).join("")}</select>`
        : `<input data-path="${path}" data-field="unit" value="${this._esc(field.unit || "")}" placeholder="Optional, e.g. °C, %, W">`}
      <small>Use the unit sent in your JSON.</small>
    </label>`;
  }

  _entitiesStep() {
    const editor = this._editor;
    return `<div class="mapping-step">
      <p class="lead">Rename entities, edit known numeric units, or remove mappings. To discover fields or check a new format, provide an example.</p>
      <div><button data-action="discover">Discover fields</button></div>
      ${editor.existing.map((old) => {
        const path = this._esc(old.path);
        const field = editor.mappings.get(old.path);
        if (!field) return `<div class="info-box"><b>${this._esc(old.name)} will be removed</b><div><button data-action="restore-mapping" data-path="${path}">Keep mapping</button></div></div>`;
        const numeric = old.platform === "sensor" && !old.store_in_attribute && (old.exampleKind === "number" || old.unit);
        return `<section class="tree-node">
          <div class="entity-heading"><b>${this._esc(field.name)}</b><small>${this._esc(field.path || "$")} · ${this._entityType(field)}</small></div>
          <div class="mapping-editor">
            <label>Home Assistant entity name<input data-path="${path}" data-field="name" value="${this._esc(field.name)}"></label>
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

  _reviewStep() {
    const editor = this._editor;
    const rows = [...new Set([...editor.existing.map((field) => field.path), ...editor.mappings.keys()])].map((path) => {
      const before = editor.existing.find((field) => field.path === path);
      const after = editor.mappings.get(path);
      const field = after || before;
      const typeChanged = before && after && this._typeChanged(after, before);
      const details = [];
      const presetLabel = (item) => this._data?.presets?.[item?.preset]?.label || "Generic sensor";
      if (before && after && before.preset !== after.preset) details.push(`Preset from ${presetLabel(before)} to ${presetLabel(after)}`);
      if (before && after && before.name !== after.name) details.push(`Name from ${before.name} to ${after.name}`);
      if (before && after && before.unit !== after.unit) details.push(`Unit from ${before.unit || "none"} to ${after.unit || "none"}`);
      if (typeChanged) details.push(`Type from ${this._entityType(before)} to ${this._entityType(after)}`);
      if (before && !after) details.push("The mapped entity will be removed from Home Assistant.");
      if (typeChanged && before.platform !== after.platform) details.push("A different entity ID will be created.");
      const action = !before ? "Add" : !after ? "Remove" : details.length ? "Change" : "Keep";
      const warning = editor.reviewBack === "mappings" && after && this._exampleProblem(after, this._nodeMap().get(path));
      return `<li><b>${action}</b><div><strong>${this._esc(field.name)}</strong><small><code>${this._esc(path || "$")}</code> · ${this._entityType(field)}${field.preset ? ` · ${this._esc(presetLabel(field))}` : ""}${field.unit ? ` · ${this._esc(field.unit)}` : ""}</small>
        ${details.map((detail) => `<small>${this._esc(detail)}</small>`).join("")}
        ${warning ? `<small class="problem">${this._esc(warning)}</small>` : ""}</div></li>`;
    });
    return `<div class="mapping-step"><p class="lead">Review what Home Assistant will add, keep, change or remove before saving.</p>
      <ul class="review-list">${rows.join("")}</ul></div>`;
  }

  _builderPayload(builder) {
    if (builder.mode === "json") {
      try {
        let finite = true;
        JSON.parse(builder.json, (_key, item) => {
          if (typeof item === "number" && !Number.isFinite(item)) finite = false;
          return item;
        });
        if (!finite) return { error: "A JSON number exceeds the supported range." };
        // Parsing is validation only. Sending the text preserves number literals
        // that JavaScript cannot represent exactly, including large integer IDs.
        return { json: builder.json.trim(), error: "" };
      } catch (_error) {
        return { error: "Enter valid JSON to generate code." };
      }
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
    return { json: `{\n${members.join(",\n")}\n}`, error: "" };
  }

  _generateBuilder(builder) {
    const payloadResult = this._builderPayload(builder);
    if (payloadResult.error) {
      builder.generatedJson = null;
      builder.generationError = payloadResult.error;
      this._render();
      return false;
    }
    if (!builder.url) {
      builder.generatedJson = null;
      builder.generationError = "No webhook URL is available yet.";
      this._render();
      return false;
    }
    builder.generatedJson = payloadResult.json;
    builder.generationError = "";
    this._render();
    return true;
  }

  _shellQuote(value) {
    return `'${String(value).replaceAll("'", `'"'"'`)}'`;
  }

  _builderCode(builder, url = builder.url, json = builder.generatedJson) {
    if (!json) return { code: "", error: "Generate the request first." };
    if (!url) return { code: "", error: "No webhook URL is available yet." };
    const urlJson = JSON.stringify(url);

    if (builder.tab === "curl") {
      return {
        error: "",
        code: `curl -X POST ${this._shellQuote(url)} --fail-with-body --show-error --include \\
  -H 'Content-Type: application/json' \\
  --data-raw ${this._shellQuote(json)}`,
      };
    }
    if (builder.tab === "javascript") {
      return {
        error: "",
        code: `fetch(${urlJson}, {\n  method: "POST",\n  headers: { "Content-Type": "application/json" },\n  body: ${JSON.stringify(json)}\n}).then(async (response) => {\n  console.log(response.status, await response.text());\n  if (!response.ok) process.exitCode = 1;\n}).catch((error) => {\n  console.error(error);\n  process.exitCode = 1;\n});`,
      };
    }
    if (builder.tab === "php") {
      return {
        error: "",
        code: `<?php\n$payload = <<<'JSON'\n${json}\nJSON;\n\n$ch = curl_init('${url.replaceAll("\\", "\\\\").replaceAll("'", "\\'")}');\ncurl_setopt_array($ch, [\n    CURLOPT_POST => true,\n    CURLOPT_HTTPHEADER => ['Content-Type: application/json'],\n    CURLOPT_POSTFIELDS => $payload,\n    CURLOPT_RETURNTRANSFER => true,\n]);\n$response = curl_exec($ch);\nif ($response === false) {\n    fwrite(STDERR, curl_error($ch) . PHP_EOL);\n    exit(1);\n}\n$status = curl_getinfo($ch, CURLINFO_RESPONSE_CODE);\necho "HTTP $status", PHP_EOL, $response, PHP_EOL;\nexit($status >= 400 ? 1 : 0);`,
      };
    }
    return {
      error: "",
      code: `$body = @'\n${json}\n'@\nInvoke-RestMethod -Method Post -Uri '${url.replaceAll("'", "''")}' -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body)) -ErrorAction Stop`,
    };
  }

  _builderValueControlHtml(builder, row, index) {
    return row.type === "boolean"
      ? `<select aria-label="Example value ${index + 1}" data-builder="${builder.id}" data-builder-index="${index}" data-builder-field="value"><option value="true" ${row.value === "true" ? "selected" : ""}>Yes</option><option value="false" ${row.value === "false" ? "selected" : ""}>No</option></select>`
      : `<input aria-label="Example value ${index + 1}" data-builder="${builder.id}" data-builder-index="${index}" data-builder-field="value" ${row.type === "number" ? 'type="number" step="any"' : ""} value="${this._esc(row.value)}" placeholder="${row.type === "number" ? "e.g. 21.5" : "e.g. running"}">`;
  }

  _builderRowHtml(builder, row, index) {
    return `<div class="builder-row">
      <input aria-label="Incoming key ${index + 1}" data-builder="${builder.id}" data-builder-index="${index}" data-builder-field="name" value="${this._esc(row.name)}" placeholder="e.g. temperature">
      <select aria-label="Value type ${index + 1}" data-builder="${builder.id}" data-builder-index="${index}" data-builder-field="type">
        <option value="text" ${row.type === "text" ? "selected" : ""}>Text</option>
        <option value="number" ${row.type === "number" ? "selected" : ""}>Number</option>
        <option value="boolean" ${row.type === "boolean" ? "selected" : ""}>Yes / No</option>
      </select>
      ${this._builderValueControlHtml(builder, row, index)}
      <button class="icon-button" data-action="builder-remove" data-builder="${builder.id}" data-builder-index="${index}" aria-label="Remove example value ${index + 1}">×</button>
    </div>`;
  }

  _builderRowsHtml(builder) {
    return builder.rows
      .map((row, index) => this._builderRowHtml(builder, row, index))
      .join("");
  }

  _builderHtml(builder, { collapsible = false, title = "Build an example request", setupOnly = false } = {}) {
    const generated = builder.generatedJson
      ? `<div class="request-preview"><small>JSON request preview</small><pre>${this._esc(builder.generatedJson)}</pre></div>
        <h4>Ready-to-use code</h4>
        ${this._codeTabs(builder)}
        <div class="code-box"><pre>${this._esc(this._builderCode(builder, "WEBHOOK_URL").code)}</pre></div>
        ${this._copyButtons(builder)}`
      : "";
    const generateButton = setupOnly ? "" : `<button class="primary" data-action="builder-generate" data-builder="${builder.id}">${builder.generatedJson ? "Generate again" : "Generate"}</button>`;
    const editor = builder.mode === "fields"
      ? `<div class="builder-labels"><span>Name</span><span>Type</span><span>Example value</span><span></span></div>
        ${this._builderRowsHtml(builder)}
        <div class="builder-actions"><button class="secondary add-value" data-action="builder-add" data-builder="${builder.id}">+ Add value</button>${generateButton}</div>`
      : `<label>Example JSON<textarea class="builder-json" data-builder="${builder.id}" data-builder-json spellcheck="false">${this._esc(builder.json)}</textarea></label>
        <div class="builder-actions">${generateButton}</div>`;
    const content = `<div class="builder-content" data-builder-shell="${builder.id}">
      <p>Use the incoming keys and sample values your app sends.</p>
      <div class="segmented">
        <button data-action="builder-mode" data-builder="${builder.id}" data-mode="fields" class="${builder.mode === "fields" ? "active" : ""}">Simple values</button>
        <button data-action="builder-mode" data-builder="${builder.id}" data-mode="json" class="${builder.mode === "json" ? "active" : ""}">Edit JSON directly</button>
      </div>
      ${editor}
      <div class="inline-error" role="alert" data-builder-error ${builder.generationError ? "" : "hidden"}>${this._esc(builder.generationError)}</div>
      <div class="builder-actions"><button class="${setupOnly ? "primary" : "secondary"}" data-action="builder-use" data-builder="${builder.id}">Use these fields</button></div>
      <div data-builder-output>${generated}</div>
    </div>`;

    if (!collapsible) return `<section class="builder"><h3>${this._esc(title)}</h3>${content}</section>`;
    return `<section class="builder ${builder.open ? "open" : ""}">
      <button class="builder-toggle" data-action="builder-toggle" data-builder="${builder.id}">
        <span><b>${this._esc(title)}</b><small>Build a test payload, then generate ready-to-copy PowerShell, cURL, JavaScript, or PHP code.</small></span><span>${builder.open ? "▴" : "▾"}</span>
      </button>
      ${builder.open ? content : ""}
    </section>`;
  }

  _editorFooter() {
    const step = this._editor.step;
    const disabled = this._busy ? "disabled" : "";
    const left = ["settings", "entities"].includes(step)
      ? '<span></span>'
      : `<button data-action="back">Back</button>`;
    let right = "";
    if (step === "settings" || step === "discover") right = `<button class="primary" data-action="next" ${disabled}>${step === "settings" && this._editor.mode === "edit" ? "Save changes" : "Continue"}</button>`;
    if (step === "sample") right = `<button class="primary" data-action="analyze" ${disabled}>Use these fields</button>`;
    if (step === "mappings" || step === "entities") right = `<button class="primary" data-action="review" ${disabled}>Review changes</button>`;
    if (step === "review") right = `<button class="primary" data-action="save" ${disabled}>${this._busy ? "Saving…" : this._editor.mode === "add" ? "Save source" : "Save changes"}</button>`;
    return `<div class="modal-footer">${left}<div>${right}</div></div>`;
  }

  _editorModal() {
    if (!this._editor) return "";
    const step = this._editor.step;
    const [title, body] = ({
      settings: () => [this._editor.mode === "edit" ? "Source settings" : "Add source", this._settingsStep()],
      discover: () => ["Discover fields", this._sampleMethods()],
      build: () => ["Build an example", this._builderHtml(this._editor.builder, { setupOnly: true, title: "Example request" })],
      sample: () => ["Example JSON", this._sampleStep()],
      capture: () => ["Temporary setup URL", this._captureStep()],
      mappings: () => ["Choose entities", this._mappingsStep()],
      entities: () => ["Edit entities", this._entitiesStep()],
      review: () => ["Review mapping changes", this._reviewStep()],
    })[step]();
    return `<div class="overlay"><section class="modal large" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" tabindex="-1">${title}</h2>${step === "settings" ? "" : `<small>${this._esc(this._editor.name)}</small>`}</div><button data-action="editor-cancel" ${this._busy ? "disabled" : ""}>Close</button></div>
      ${this._error ? `<div class="error" role="alert">${this._esc(this._error)}</div>` : ""}
      <div class="modal-body">${this._editor.revisionConflict ? `<p><button data-action="review-latest" ${this._busy ? "disabled" : ""}>Review against latest</button></p>` : ""}${body}</div>
      ${this._editorFooter()}
    </section></div>`;
  }

  _codeTabs(builder) {
    return `<div class="code-tabs" aria-label="Sender language" role="group">
      ${[["powershell", "PowerShell"], ["curl", "curl"], ["javascript", "Node.js"], ["php", "PHP"]].map(([tab, label]) => `<button data-action="builder-tab" data-builder="${builder.id}" data-tab="${tab}" aria-pressed="${builder.tab === tab}" class="${builder.tab === tab ? "active" : ""}">${label}</button>`).join("")}
    </div>
    <small>${({ powershell: "Run in PowerShell.", curl: "Run in a Bash-compatible terminal with curl.", javascript: "Run as a script in Node.js 18 or later.", php: "Save as a PHP script and run with PHP CLI and its cURL extension." })[builder.tab]}</small>`;
  }

  _copyButtons(builder, shareable = false) {
    const actions = [["builder-copy-url", "Copy with URL"]];
    if (shareable) actions.unshift(["builder-copy", "Copy shareable code"]);
    return `<div class="actions">${actions.map(([action, label]) => {
      const key = `${action}:${builder.id}`;
      return `<button data-action="${action}" data-builder="${builder.id}" data-feedback="${key}" data-label="${label}">${this._esc(this._feedbackText(key, label))}</button>`;
    }).join("")}</div>`;
  }

  _senderUrl(source) {
    if (!source.webhook_url?.startsWith("/")) return source.webhook_url || "";
    return new URL(source.webhook_url, document.baseURI).href;
  }

  _openSender(source, saved = {}) {
    const builder = this._newBuilder();
    const example = source.example || {};
    const { body = {} } = example;
    const syntheticJson = JSON.stringify(body, null, 2);
    const realValues = typeof saved.sample_json === "string";
    builder.mode = "json";
    builder.json = realValues ? saved.sample_json : syntheticJson;
    builder.generatedJson = builder.json;
    this._sender = {
      sourceId: source.source_id, name: source.name, example,
      saved: !!saved.created, realValues, syntheticJson, sampleWarning: saved.sample_warning, builder,
    };
  }

  _builderEdited(builder) {
    if (builder !== this._sender?.builder) return this._invalidateBuilder(builder);
    const parsed = this._builderPayload(builder);
    builder.generatedJson = parsed.json ?? null;
    builder.generationError = parsed.error;
    this._updateSenderCode();
  }

  _updateSenderCode() {
    if (!this._sender) return;
    const builder = this._sender.builder;
    const preview = this.shadowRoot.querySelector("[data-sender-code]");
    if (!preview) return;
    const code = this._builderCode(builder, "WEBHOOK_URL");
    if (preview.textContent !== code.code) preview.textContent = code.code;
    preview.parentElement.hidden = !builder.generatedJson;
    const error = this.shadowRoot.querySelector("[data-sender-error]");
    error.hidden = !builder.generationError;
    if (error.textContent !== builder.generationError) error.textContent = builder.generationError;
    const source = this._source(this._sender.sourceId);
    this.shadowRoot.querySelector('[data-action="builder-copy-url"]').disabled = !builder.generatedJson || !source?.endpoint_ready;
  }

  _senderModal() {
    if (!this._sender) return "";
    const { builder, example, realValues, name, saved, sampleWarning } = this._sender;
    return `<div class="overlay"><section class="modal large" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" tabindex="-1">Connect your sender</h2><small>${this._esc(name)}${saved ? " · Source saved" : ""}</small></div><button data-action="sender-close">Close</button></div>
      <div class="modal-body">
        <div class="form">
          <div>
            <label for="sender-url">Permanent webhook URL</label> <small data-sender-kind></small>
            <div class="url"><input id="sender-url" readonly><button data-action="copy" data-id="${this._esc(this._sender.sourceId)}" data-feedback="source-copy:${this._esc(this._sender.sourceId)}" data-label="Copy URL">Copy URL</button></div>
            <small>Keep this URL private. Where your sender can reach it depends on your network.</small>
          </div>
          <div data-sender-observation role="status"></div>
          <section class="sender-example">
            <h3>Sender code</h3>
            <p class="lead">${realValues ? "This example uses the setup values you chose to include." : "This example uses synthetic values based on your mappings."} Edit the JSON if your sender needs different values.</p>
            ${sampleWarning ? `<p class="problem">${this._esc(sampleWarning)}</p>` : ""}
            ${example.inferred ? '<p class="problem">Some shapes or types in the synthetic example were inferred. Check numeric keys, arrays, and value types against your sender.</p>' : ""}
            ${example.illustrative ? '<p class="problem">Whole-group examples are illustrative. Fill in any other fields your app sends.</p>' : ""}
            ${example.omitted ? '<p class="problem">Some paths could not fit in the synthetic example because of a large array position or size.</p>' : ""}
            ${example.conflicts?.length ? `<p class="problem">No single example can match all these shapes. The synthetic example omits conflicting paths: ${example.conflicts.map((path) => `<code>${this._esc(path || "$")}</code>`).join(", ")}.</p>` : ""}
            ${this._codeTabs(builder)}
            <div class="code-box"><pre data-sender-code></pre></div>
            <div class="inline-error" data-sender-error role="alert" hidden></div>
            ${this._copyButtons(builder, true)}
            <small>Shareable code always uses synthetic data and WEBHOOK_URL. Copy with URL uses the working JSON and the private endpoint.</small>
            <details class="advanced" data-sender-edit><summary>Edit example JSON</summary>
              <label>Example JSON<textarea class="builder-json" data-builder="${builder.id}" data-builder-json spellcheck="false">${this._esc(builder.json)}</textarea></label>
            </details>
          </section>
        </div>
      </div>
    </section></div>`;
  }

  async _previewSnapshot() {
    const preview = this._preview;
    if (!preview || preview.loading) return;
    const { source, raw } = preview;
    Object.assign(preview, { loading: true, error: "", outcomes: null });
    this._render();
    try {
      const result = await this._ws("source/preview", {
        source_id: source.source_id, revision: source.revision, sample_payload: raw,
      });
      if (preview.raw === raw) preview.outcomes = result.outcomes;
    } catch (error) {
      if (preview.raw === raw) preview.error = this._err(error);
    } finally {
      preview.loading = false;
      if (preview === this._preview) this._render();
    }
  }

  _previewModal() {
    const preview = this._preview;
    if (!preview) return "";
    const labels = {
      update: "Would update", unknown: "Would become unknown",
      unavailable: "Would become unavailable", disabled: "Disabled in Home Assistant",
      unregistered: "Entity is not registered",
    };
    const rows = preview.outcomes?.map((result, index) => {
      const field = preview.source.fields[index];
      return `<li><b>${this._esc(field.name)}</b> · ${labels[result.action]}
        <small>${this._esc(field.path || "Entire request")}${result.reason ? ` · ${this._unmatched(result.reason)}` : ""}</small></li>`;
    }).join("");
    return `<div class="overlay"><section class="modal" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" tabindex="-1">Preview an update</h2><small>${this._esc(preview.source.name)}</small></div>
        <button data-action="preview-close">Close</button></div>
      <div class="modal-body">
        <p>Paste a complete JSON snapshot. Missing fields would become unavailable. This check leaves live readings and timestamps unchanged.</p>
        <label>Proposed snapshot<textarea data-key="preview" data-initial rows="6" spellcheck="false">${this._esc(preview.raw)}</textarea></label>
        <button data-action="preview-run" class="primary" ${preview.loading ? "disabled" : ""}>${preview.loading ? "Checking…" : "Check snapshot"}</button>
        <div data-preview-result aria-live="polite">${preview.error ? `<p class="error" role="alert">${this._esc(preview.error)}</p>` : ""}
          ${rows ? `<h3>Expected changes</h3><ul>${rows}</ul>` : ""}</div>
      </div>
    </section></div>`;
  }

  _deleteModal() {
    if (!this._delete) return "";
    return `<div class="overlay"><section class="modal small" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><h2 id="dialog-title" tabindex="-1">Delete source?</h2></div>
      ${this._error ? `<div class="error" role="alert">${this._esc(this._error)}</div>` : ""}
      <div class="modal-body"><p>This will remove <b>${this._esc(this._delete.name)}</b>, its webhook, and its HTTP Data Bridge entities. This cannot be undone.</p></div>
      <div class="modal-footer"><button data-action="delete-cancel" data-initial>Cancel</button><button class="danger" data-action="delete-go" ${this._busy ? "disabled" : ""}>${this._busy ? "Deleting…" : "Delete source"}</button></div>
    </section></div>`;
  }

  _viewModal() {
    if (!this._view) return "";
    let body = "";
    if (this._view.loading) body = `<p>Loading…</p>`;
    else if (this._view.error) body = `<div class="error">${this._esc(this._view.error)}</div>`;
    else if (!this._view.available) body = `<p>This value is currently unavailable.</p>`;
    else body = `<pre class="value-view">${this._esc(this._view.valueJson ?? JSON.stringify(this._view.value, null, 2))}</pre>`;
    return `<div class="overlay"><section class="modal large" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" tabindex="-1">${this._esc(this._view.title)}</h2><small>${this._esc(this._view.source)} · ${this._esc(this._view.path || "Entire request")}</small></div><button data-action="view-close">Close</button></div>
      <div class="modal-body">${body}</div>
    </section></div>`;
  }

  _dialogKey() {
    if (this._editor) return `editor:${this._editor.step}`;
    if (this._sender) return "sender";
    if (this._delete) return "delete";
    if (this._view) return "view";
    if (this._preview) return "preview";
    return "";
  }

  _controlKey(element) {
    if (!element) return null;
    const data = element.dataset;
    return JSON.stringify([
      element.tagName, element.id, data.action, data.id, data.key, data.path, data.field,
      data.tab, data.builder, data.builderIndex, data.builderField, data.mode,
      element.type === "radio" ? element.value : undefined,
    ]);
  }

  _findControl(parent, key) {
    return Array.from(parent.querySelectorAll("button,input,textarea,select,summary,[tabindex]"))
      .find((element) => !element.disabled && this._controlKey(element) === key);
  }

  _dialogKeydown(event) {
    const dialog = this.shadowRoot.querySelector('[role="dialog"]');
    if (!dialog) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      dialog.querySelector('[data-action="editor-cancel"],[data-action="sender-close"],[data-action="delete-cancel"],[data-action="view-close"],[data-action="preview-close"]')?.click();
    }
    if (event.key !== "Tab") return;
    const controls = Array.from(dialog.querySelectorAll("button,input,textarea,select,summary"))
      .filter((element) => !element.disabled && element.getClientRects().length && (element.type !== "radio" || element.checked));
    const active = this.shadowRoot.activeElement;
    const edge = event.shiftKey ? controls[0] : controls.at(-1);
    if (!controls.length || active === edge || (!controls.includes(active) && event.shiftKey)) {
      event.preventDefault();
      (event.shiftKey ? controls.at(-1) : controls[0] || dialog.querySelector("h2"))?.focus();
    }
  }

  _replaceRegion(region, html) {
    if (region.renderedHtml === html) return false;
    region.innerHTML = html;
    region.renderedHtml = html;
    return true;
  }

  _renderSenderLive() {
    if (!this._sender) return;
    const source = this._source(this._sender.sourceId);
    const url = this.shadowRoot.querySelector("#sender-url");
    const ready = source?.endpoint_ready;
    const value = ready ? this._senderUrl(source) : "";
    if (url.value !== value) url.value = value;
    url.placeholder = ready ? "" : "Endpoint unavailable";
    this.shadowRoot.querySelector('[data-action="copy"]').disabled = !value;
    const kind = source ? this._endpointLabel(this._endpointKind(source)) : "";
    const label = this.shadowRoot.querySelector("[data-sender-kind]");
    if (label.textContent !== kind) label.textContent = kind;
    this._replaceRegion(this.shadowRoot.querySelector("[data-sender-observation]"), this._observation(source, true));
    this._updateSenderCode();
  }

  _styles() {
    return `<style>
      :host{display:block;color:var(--primary-text-color);font-family:var(--paper-font-body1_-_font-family,system-ui,-apple-system,sans-serif);--border:var(--divider-color,#ddd);--surface:var(--card-background-color,#fff);--muted:var(--secondary-text-color,#666);--accent:var(--primary-color,#03a9f4);--danger:#c62828}
      *{box-sizing:border-box}button,input,select,textarea{font:inherit;color:inherit}button{border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:9px 13px;cursor:pointer}button:hover{background:var(--secondary-background-color,#f5f5f5)}button.primary{background:var(--accent);color:var(--text-primary-color,#fff);border-color:var(--accent);font-weight:600}button.secondary{padding:7px 10px}button.danger{background:var(--danger);border-color:var(--danger);color:#fff}button.dangerText{color:var(--danger)}button.selected{border-color:var(--accent);color:var(--accent)}button:disabled{opacity:.55;cursor:not-allowed}
      .page{max-width:1200px;margin:0 auto;padding:24px}.page-head,.row,.secondary-row,.mapping-intro{display:flex;align-items:center;justify-content:space-between;gap:16px}.page-head{margin-bottom:20px}.page-head h1,.modal h2,.card h2{margin:0}.actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.card{background:var(--surface);border-radius:12px;padding:20px;margin:16px 0;box-shadow:var(--ha-card-box-shadow,0 2px 4px rgba(0,0,0,.12))}.card-title{align-items:flex-start}.stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:18px 0}.stats>div{display:flex;flex-direction:column;gap:4px;padding:12px;background:var(--secondary-background-color,#f5f5f5);border-radius:8px}.status{padding:5px 8px;border-radius:999px;font-size:12px;background:var(--secondary-background-color,#eee)}.status.available{background:rgba(76,175,80,.14)}.status.stale{background:rgba(255,152,0,.16)}.status.disabled{opacity:.7}.url{display:flex;gap:8px;margin:6px 0}.url input{flex:1;min-width:0;font-family:monospace}.secondary-row{margin-top:6px}.table{overflow:auto;margin-top:18px}table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:10px;border-bottom:1px solid var(--border);vertical-align:top}td small{display:block;color:var(--muted);margin-top:3px}.muted,small{color:var(--muted)}.empty{padding:32px;text-align:center;color:var(--muted)}
      input,select,textarea{border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:10px;width:100%}textarea{resize:vertical}.form{display:grid;gap:16px}.form>label:not(.check):not(.choice),.mapping-editor>label:not(.check){display:grid;gap:6px;font-weight:600}.lead{margin-top:0;color:var(--muted);line-height:1.5}.check,.choice{display:flex;gap:10px;align-items:flex-start}.check input,.choice input{width:auto;margin-top:3px}.choice{padding:12px;border:1px solid var(--border);border-radius:10px}.choice span,.attribute-option span{display:grid;gap:3px}.sample,.builder-json{min-height:220px;font-family:monospace;line-height:1.45}
      .overlay{position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:10;display:flex;align-items:center;justify-content:center;padding:20px}.modal{background:var(--surface);border-radius:14px;width:min(920px,100%);max-height:calc(100vh - 40px);display:flex;flex-direction:column;box-shadow:0 16px 50px rgba(0,0,0,.3)}.modal.large{width:min(1000px,100%)}.modal.small{width:min(480px,100%)}.modal-head,.modal-footer{padding:18px 20px;display:flex;align-items:center;justify-content:space-between;gap:16px}.modal-head{border-bottom:1px solid var(--border)}.modal-footer{border-top:1px solid var(--border)}.modal-body{padding:20px;overflow:auto}.error,.inline-error{padding:11px 14px;border-radius:8px;background:rgba(198,40,40,.1);color:var(--error-color,#c62828);margin:12px 20px}.inline-error{margin:12px 0}.value-view,pre{white-space:pre-wrap;overflow-wrap:anywhere;font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
      .capture-status{display:flex;gap:12px;align-items:flex-start;padding:14px;border-radius:10px;background:rgba(3,169,244,.08)}.capture-status>div{display:grid;gap:3px}.pulse{width:11px;height:11px;border-radius:50%;background:var(--accent);margin-top:5px;box-shadow:0 0 0 0 rgba(3,169,244,.5);animation:pulse 1.8s infinite}@keyframes pulse{70%{box-shadow:0 0 0 8px rgba(3,169,244,0)}100%{box-shadow:0 0 0 0 rgba(3,169,244,0)}}.capture-actions{display:flex;align-items:center;gap:10px}
      .mapping-step{display:grid;gap:14px}.mapping-intro{align-items:flex-start}.mapping-intro h3{margin:0 0 6px}.selection-summary{padding:10px 12px;background:var(--secondary-background-color,#f5f5f5);border-radius:8px}.tree{display:grid;gap:10px}.tree-node{border:1px solid var(--border);border-radius:10px;background:var(--surface);overflow:hidden}.leaf-select{display:flex;gap:10px;padding:13px 14px;align-items:flex-start}.leaf-select input{width:auto;margin-top:3px}.leaf-select span,.container-title span{display:grid;gap:3px}.selected-node{border-color:color-mix(in srgb,var(--accent) 55%,var(--border))}.container-head{display:flex;align-items:center;gap:6px;padding:8px}.expand{border:0;padding:7px;background:transparent;font-size:18px}.container-title{border:0;background:transparent;padding:5px;text-align:left;flex:1;display:flex}.children{display:grid;gap:8px;padding:0 10px 10px 32px}.children .tree-node{background:var(--secondary-background-color,#fafafa)}.empty-child{padding:12px;color:var(--muted)}.technical{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}.mapping-editor{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;padding:14px;border-top:1px solid var(--border);background:color-mix(in srgb,var(--accent) 4%,var(--surface))}.mapping-editor .check,.mapping-editor .info-box,.mapping-editor>small{grid-column:1/-1}.structured-editor{grid-template-columns:1fr}.info-box{display:grid;gap:4px;padding:11px 13px;background:var(--secondary-background-color,#f5f5f5);border-radius:8px}.advanced{border:1px dashed var(--border);border-radius:10px;padding:12px}.advanced summary{cursor:pointer;font-weight:600}.advanced-body{padding-top:12px;display:grid;gap:12px}.advanced-body p{margin:0;color:var(--muted)}
      .builder{margin-top:10px;border:1px solid var(--border);border-radius:10px;overflow:hidden}.builder-toggle{width:100%;border:0;border-radius:0;padding:14px;text-align:left;display:flex;align-items:center;justify-content:space-between}.builder-toggle span:first-child{display:grid;gap:3px}.builder-content{padding:16px;display:grid;gap:14px}.builder-content p{margin:0;color:var(--muted)}.segmented,.code-tabs{display:flex;gap:4px;flex-wrap:wrap}.segmented button,.code-tabs button{border-radius:999px;padding:7px 11px}.segmented button.active,.code-tabs button.active{background:var(--accent);color:#fff;border-color:var(--accent)}.builder-labels,.builder-row{display:grid;grid-template-columns:1.1fr .7fr 1.1fr 38px;gap:8px;align-items:center}.builder-labels{font-size:12px;color:var(--muted);padding:0 2px}.icon-button{padding:8px;font-size:18px}.builder-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.request-preview{background:var(--secondary-background-color,#f5f5f5);border-radius:8px;padding:10px}.request-preview pre{margin:6px 0 0;max-height:220px;overflow:auto}.builder-content h4{margin:4px 0 0}.code-box{position:relative;background:#111;color:#f5f5f5;border-radius:9px;padding:14px}.code-box pre{margin:0;padding-right:100px;max-height:320px;overflow:auto}.code-box button{position:absolute;top:10px;right:10px;background:#222;color:#fff;border-color:#444}.code-placeholder{padding:16px;border:1px dashed var(--border);border-radius:8px;color:var(--muted)}
      @media(max-width:700px){.page{padding:14px}.page-head,.row,.mapping-intro,.secondary-row{align-items:stretch;flex-direction:column}.actions{width:100%}.stats{grid-template-columns:1fr}.url{display:grid;grid-template-columns:1fr auto}.url input{grid-column:1/-1}.modal{max-height:calc(100vh - 16px)}.overlay{padding:8px}.modal-body{padding:14px}.mapping-editor{grid-template-columns:1fr}.mapping-editor>*{grid-column:1}.container-head{align-items:flex-start;flex-wrap:wrap}.container-title{min-width:70%}.container-head>.secondary{margin-left:35px}.children{padding-left:14px}.builder-labels{display:none}.builder-row{grid-template-columns:1fr 1fr 38px}.builder-row>input:first-child{grid-column:1/-1}.builder-row>select{grid-column:1}.builder-row>input:not(:first-child),.builder-row>select+select{grid-column:2}.builder-row>.icon-button{grid-column:3;grid-row:2}.code-box pre{padding-right:0;padding-top:42px}}
      :host{--focus:var(--primary-color,#007aa8);--problem:var(--warning-color,#965a0a)}
      :focus-visible{outline:2px solid var(--focus);outline-offset:3px}
      fieldset{margin:0;padding:0;border:0;min-width:0}legend{font-weight:600;margin-bottom:8px}
      .form>label,.sender-example label{display:grid;gap:6px}
      .form>.choice,.form>.check{display:flex}
      .modal{max-height:calc(100dvh - 40px)}.modal-body{min-height:0;overscroll-behavior:contain}.overlay{z-index:100}
      .modal-head h2:focus{outline:none}.modal-head small{overflow-wrap:anywhere}
      .observation,.notice{display:grid;gap:5px;border:1px solid var(--border);border-radius:8px;padding:12px 14px;background:var(--secondary-background-color,#f5f5f5)}
      .observation small{font-size:.875rem}.observation ul{margin:4px 0 0;padding-inline-start:20px;overflow-wrap:anywhere}
      .observation.problem,.observation.received,.notice{border-inline-start-width:4px}
      .observation.problem{border-inline-start-color:var(--problem)}
      .observation.received,.notice{border-inline-start-color:var(--success-color,#348349)}
      .problem{font-weight:600}
      .sender-example{display:grid;gap:12px}.sender-example h3,.sender-example p{margin:0}
      .sender-example .advanced label{margin-top:12px}
      .code-box pre{padding:0;max-height:250px;overflow:auto}
      .review-list{display:grid;gap:8px;margin:0;padding:0;list-style:none}
      .review-list li{display:grid;grid-template-columns:5em minmax(0,1fr);gap:10px;padding:12px;border:1px solid var(--border);border-radius:8px;overflow-wrap:anywhere}
      .review-list small,.entity-heading small{display:block;margin-top:3px}
      .mapping-list .row{padding-block:8px;border-block-end:1px solid var(--border);overflow-wrap:anywhere}
      .entity-heading{padding:12px 14px;overflow-wrap:anywhere}
      .container-title{gap:10px;overflow-wrap:anywhere}.container-title:focus-visible{outline-offset:0}
      .sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
      @media(max-width:700px){.modal{max-height:calc(100dvh - 16px)}.modal-head,.modal-footer{padding:12px 14px}.modal-head h2{font-size:1.35rem}.review-list li{grid-template-columns:4em minmax(0,1fr)}.mapping-list .row{align-items:flex-start}}
    </style>`;
  }

  _render({ background = false } = {}) {
    if (!this.shadowRoot?.querySelector) return;
    const root = this.shadowRoot;
    if (!root.querySelector("[data-page]")) {
      root.innerHTML = `${this._styles()}<main class="page" data-page></main><div data-dialog-slot></div><div class="sr-only" data-copy-status role="status"></div>`;
    }
    const page = root.querySelector("[data-page]");
    const modal = root.querySelector("[data-dialog-slot]");
    const active = root.activeElement;
    const activeKey = this._controlKey(active);
    const dialogKey = this._dialogKey();
    const previousKey = this._previousDialogKey || "";
    const sameDialog = !!dialogKey && dialogKey === previousKey;
    const body = modal.querySelector(".modal-body");
    const scroll = body?.scrollTop || 0;
    const detailsOpen = modal.querySelector("details.advanced")?.open;
    const selection = active?.selectionStart == null ? null : [active.selectionStart, active.selectionEnd];
    this._previousDialogKey = dialogKey;
    const sources = this._data?.sources || [];
    const cards = sources.length
      ? sources.map((source) => this._card(source)).join("")
      : `<div class="card empty"><h2>No push sources yet</h2><p>Add a source to turn incoming JSON into Home Assistant entities.</p><button class="primary" data-action="add">Add source</button></div>`;
    this._replaceRegion(page, `
        <div class="page-head">
          <div><h1>HTTP Data Bridge</h1><small>Turn incoming JSON into native Home Assistant entities.</small></div>
          <div class="actions"><button data-action="refresh">${this._loading ? "Refreshing…" : "Refresh"}</button><button data-action="settings">HA settings</button><button class="primary" data-action="add">Add source</button></div>
        </div>
        ${this._notice ? `<p class="notice" role="status">${this._esc(this._notice)}</p>` : ""}
        ${this._refreshError ? `<div class="error" role="alert">Could not refresh sources. ${this._esc(this._refreshError)}</div>` : ""}
        ${cards}`);
    page.inert = !!dialogKey;
    if (background && sameDialog) {
      this._renderSenderLive();
      return;
    }
    const modalHtml = this._editorModal() || this._senderModal() || this._deleteModal() || this._viewModal() || this._previewModal();
    // Sender drafts update their own DOM when edited. Polling should only
    // update readiness and request feedback, never replace the text editor.
    const senderTab = this._sender?.builder.tab;
    const replaced = !(sameDialog && dialogKey === "sender" && senderTab === this._previousSenderTab)
      && this._replaceRegion(modal, modalHtml);
    this._previousSenderTab = senderTab;
    this._renderSenderLive();
    if (dialogKey && !sameDialog) {
      (modal.querySelector("[data-initial]:not(:disabled),[data-key='name'],[data-key='sample'],[data-builder-field='name']") || modal.querySelector("h2"))?.focus();
    } else if (sameDialog && replaced) {
      const currentDetails = modal.querySelector("details.advanced");
      if (currentDetails && detailsOpen) currentDetails.open = true;
      const target = this._findControl(modal, activeKey) || modal.querySelector("h2");
      target?.focus({ preventScroll: true });
      if (selection && target?.setSelectionRange) target.setSelectionRange(...selection);
      modal.querySelector(".modal-body").scrollTop = scroll;
    } else if (!dialogKey && previousKey) {
      (this._findControl(page, this._returnFocus) || page.querySelector('[data-action="add"]'))?.focus({ preventScroll: true });
      this._returnFocus = null;
    } else if (!dialogKey && activeKey && root.activeElement !== active) {
      this._findControl(page, activeKey)?.focus({ preventScroll: true });
    }
  }
}

customElements.define("http-data-bridge-panel", HttpDataBridgePanel);
