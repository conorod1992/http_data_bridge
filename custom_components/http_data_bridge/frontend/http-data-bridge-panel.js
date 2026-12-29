import { acceptSample, backStep, changeBuilderMode, draftDeadline, draftTimeLeft, exampleProblem, newBuilder, newEditor, normalizedMapping, savedMappings, typeChanged } from "./editor.js";
import { builderPayload, senderCode } from "./senders.js";
import { controlPath, escapeHtml, escapePath, MappingView } from "./mapping-view.js";
import { parentPath, showMore, treeIndex } from "./mapping-tree.js";
import { reviewSettings, sampleMethods, settingsView, updateHint } from "./settings-view.js";
import { previewHelp, sourceCard } from "./source-view.js";
import { panelStyles } from "./styles.js";
import { bridgeRequest, endpointUrl } from "./transport.js";

// The HA custom-panel wrapper can rebuild its child after a hidden tab
// resumes. Keep only a short-lived, same-document session for the same admin.
let suspended;

class HttpDataBridgePanel extends HTMLElement {
  static moduleUrl = import.meta.url;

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
    this._cardToggles = new Map(
      ["collapse", "details", "more", "all-readings"].map((action) => [action, new Set()]),
    );
    this._feedback = new Map();
    this._feedbackTimers = new Map();
    this._timer = null;
    this._captureTimer = null;
    this._builderCounter = 0;
    this._showUpdate = () => this._render();

    this.shadowRoot.addEventListener("pointerdown", (event) => {
      if (!event.isPrimary || event.button !== 0 || !event.target.closest("[data-page] button")) return;
      this._pagePress?.abort();
      const press = this._pagePress = new AbortController();
      // The pointer can be released outside the panel or cancelled by scrolling.
      for (const type of ["pointerup", "pointercancel", "blur"]) {
        globalThis.addEventListener(type, () => press.abort(), {
          signal: press.signal, capture: type !== "blur",
        });
      }
    }, true);
    this.shadowRoot.addEventListener("click", (event) => void this._click(event));
    this.shadowRoot.addEventListener("input", (event) => this._input(event));
    this.shadowRoot.addEventListener("change", (event) => this._change(event));
    this.shadowRoot.addEventListener("keydown", (event) => this._dialogKeydown(event));
  }

  set hass(value) {
    this._hass = value;
    this.toggleAttribute?.("dark", !!value?.themes?.darkMode);
    this._setMenuContext();
    if (!this._data && !this._loading && !this._refreshError) void this._load();
  }

  set narrow(value) {
    this._narrow = value;
    this._setMenuContext();
  }

  _setMenuContext() {
    const menu = this.shadowRoot?.querySelector?.("ha-menu-button");
    if (!menu || !this._hass) return;
    menu.hass = this._hass;
    menu.narrow = this._narrow ?? globalThis.matchMedia?.("(max-width: 870px)")?.matches;
  }

  set panel(value) {
    this._panel = value;
  }

  connectedCallback() {
    globalThis.addEventListener("http-data-bridge-updated", this._showUpdate);
    this._render();
    this._timer ??= setInterval(() => {
      if (document.visibilityState === "visible") {
        this._updateDraftTime();
        if (!this._retryAt || Date.now() >= this._retryAt) void this._load(true);
      }
    }, 4000);
  }

  disconnectedCallback() {
    globalThis.removeEventListener("http-data-bridge-updated", this._showUpdate);
    clearInterval(this._timer);
    this._pagePress?.abort();
    this._timer = null;
    this._stopCapture();
    this._clearCopy();
    for (const timer of this._feedbackTimers.values()) clearTimeout(timer);
    this._feedbackTimers.clear();
    if (document.hidden && this._hass?.user?.id && this._data?.entry_id && !this._busy) {
      this._suspendDraft();
    } else if (this._editor) {
      void this._closeEditor();
    }
  }

  _suspendDraft() {
    const editor = this._editor;
    const sender = this._sender;
    const preview = this._preview;
    this._editor = this._sender = this._preview = null;
    const workingJson = sender && (sender.builder.json !== sender.syntheticJson || sender.previousJson != null);
    if (!editor && !workingJson && !preview?.raw.trim()) return;
    if (editor) {
      editor.polling = null;
      editor.renewing = false;
    }
    // A JSON test needs its input and source identity, not a stale response or webhook URL.
    let test;
    if (preview) {
      const { source_id, name, revision, preview_ready } = preview.source;
      test = { source: { source_id, name, revision, preview_ready }, raw: preview.raw };
    }
    clearTimeout(suspended?.timer);
    suspended = {
      editor, sender, test, expanded: this._expanded, technical: this._technical,
      sections: this._openSections(), counter: this._builderCounter,
      user: this._hass.user.id, entry: this._data.entry_id,
      timer: setTimeout(() => { suspended = null; }, 15 * 60 * 1000),
    };
  }

  _resumeDraft() {
    if (!suspended || !this.isConnected) return;
    const draft = suspended;
    clearTimeout(draft.timer);
    suspended = null;
    if (this._dialogKey() || draft.user !== this._hass.user?.id || draft.entry !== this._data.entry_id) return;
    this._editor = draft.editor;
    this._sender = draft.sender;
    this._preview = draft.test || null;
    this._expanded = draft.expanded;
    this._technical = draft.technical;
    this._builderCounter = draft.counter;
    if (draft.editor?.captureId) void this._pollCapture();
    else if (draft.editor) this._updateDraftTime();
    return draft.sections;
  }

  async _ws(type, data = {}) {
    return bridgeRequest(this._hass, type, data);
  }

  _err(error) {
    return error instanceof Error ? error.message : String(error?.message ?? error);
  }

  async _load(silent = false) {
    if (!this._hass || this._busy || this._loading) return;
    const wasOffline = !!this._refreshError;
    let sections;
    this._loading = true;
    if (!silent) this._render();
    try {
      if (!await this._fetchSources()) return;
      sections = this._resumeDraft();
      if (this._syncPreview()) silent = false;
    } catch (error) {
      this._retryDelay = Math.min(60000, (this._retryDelay || 2000) * 2);
      this._retryAt = Date.now() + this._retryDelay;
      this._refreshError = this._err(error);
    } finally {
      this._loading = false;
      const refreshChanged = this._preview && wasOffline !== !!this._refreshError;
      this._render({ background: silent && !refreshChanged && !sections, sections });
    }
  }

  async _fetchSources() {
    const request = ++this._requestNumber;
    let data;
    try {
      data = await this._ws("sources");
    } catch (error) {
      if (request !== this._requestNumber) return false;
      throw error;
    }
    if (request !== this._requestNumber) return false;
    const copiedSource = this._copyFeedback?.sourceId;
    const previous = copiedSource && this._source(copiedSource);
    this._data = data;
    if (previous) {
      const current = this._source(copiedSource);
      if (!current?.endpoint_ready || current.revision !== previous.revision ||
          this._senderUrl(current) !== this._senderUrl(previous)) this._clearCopy();
    }
    // Use HA's clock for the age of a reading, just as HA does for expiry.
    this._serverEpoch = Date.parse(data.server_time) - performance.now();
    this._retryAt = this._retryDelay = 0;
    this._refreshError = "";
    return true;
  }

  _source(id) {
    return this._data?.sources?.find((source) => source.source_id === id);
  }

  _newBuilder(url = "") {
    return newBuilder(++this._builderCounter, url);
  }

  _invalidateBuilder(builder) {
    if (!builder) return;
    this._clearCopy();
    builder.generatedJson = null;
    builder.generationError = "";

    // Keep field editing stable: invalidate only this builder's generated UI
    // instead of rebuilding the whole panel and resetting scroll/focus.
    const shell = this.shadowRoot?.querySelector?.(
      `[data-builder-shell="${builder.id}"]`,
    );
    if (!shell) return;
    this._invalidateDialog();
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
    return newEditor(source, step, this._newBuilder());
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

    this._recordDraftActivity();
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
      builder.manualJson = true;
      this._builderEdited(builder);
      return;
    }

    if (!this._editor) return;
    const key = target.dataset.key;
    if (key === "name") {
      this._editor.name = target.value;
      if (target.value.trim()) this._clearFieldError(target);
    }
    if (key === "stale") {
      this._editor.staleDuration = target.value;
      this._editor.durationError = "";
      target.removeAttribute("aria-invalid");
      const hint = this.shadowRoot.querySelector("#update-hint");
      hint.classList.remove("problem");
      hint.textContent = updateHint(this._editor);
    }
    if (key === "sample") this._editor.sample = target.value;
    if (key === "search" || key === "entity-search") return this._filterMappings(target);

    const path = controlPath(target);
    const field = target.dataset.field;
    if (path !== undefined && (field === "name" || field === "unit")) {
      const mapping = this._editor.mappings.get(path);
      if (mapping) mapping[field] = target.value;
      if (field === "unit" || target.value.trim()) this._clearFieldError(target);
    }
  }

  _filterMappings(input) {
    // Replacing the search input interrupts composition and discards Undo.
    const entities = input.dataset.key === "entity-search";
    if (entities) this._editor.entitySearch = input.value;
    else {
      this._editor.search = input.value;
      this._editor.visibleCounts.delete("search");
    }
    const tree = input.closest(".mapping-step").querySelector(".tree");
    const view = this._mappingView();
    tree.innerHTML = entities ? view.entityResults() : view.fieldResults();
    this._invalidateDialog();
    this._restoreFieldError(tree);
    input.scrollIntoView({ block: "nearest" });
  }

  _restoreFieldError(parent) {
    const issue = this._editor?.fieldError;
    if (issue && issue.message === this._error) {
      this._markFieldError(this._findControl(parent, issue.key), issue.invalid);
    }
  }

  _markFieldError(target, invalid = true) {
    if (!target) return;
    this._editor.fieldError = { key: this._controlKey(target), message: this._error, invalid };
    if (invalid) target.setAttribute("aria-invalid", "true");
    target.setAttribute("aria-describedby", "editor-error");
  }

  _clearFieldError(target) {
    if (target?.getAttribute?.("aria-describedby") !== "editor-error") return;
    this._error = "";
    this._editor.fieldError = null;
    target.removeAttribute("aria-invalid");
    target.removeAttribute("aria-describedby");
    // Keep the text control (and its caret) in place while the user types.
    this.shadowRoot.querySelector("#editor-error")?.remove();
    this._invalidateDialog();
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
      builder.manualJson = true;
      return;
    }

    if (!this._editor) return;
    const key = target.dataset.key;
    if (key === "enabled" && target instanceof HTMLInputElement) this._editor.enabled = target.checked;
    if (key === "partial") this._editor.partial = target.value === "keep";
    if (key === "changesOnly") this._editor.changesOnly = target.value === "changed";
    if (key === "rotate") this._editor.rotate = target.checked;
    if (key === "local" && target instanceof HTMLInputElement) this._editor.localOnly = target.checked;
    if (key === "method") this._editor.method = target.value;
    if (key === "use-sample") this._editor.useSampleValues = target.checked;
    if (key === "stale-mode") {
      this._editor.staleMode = target.value === "never" ? "never" : "duration";
      this._editor.customDuration = target.value === "duration";
      if (!["duration", "never"].includes(target.value)) this._editor.staleDuration = target.value;
      this._editor.durationError = "";
    }
    if (["partial", "local", "rotate", "stale-mode"].includes(key)) this._render();

    const path = controlPath(target);
    const field = target.dataset.field;
    if (path === undefined || !field) return;
    const node = this._nodeMap().get(path);
    if (target instanceof HTMLSelectElement) this._clearFieldError(target);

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
    if (field === "conversion") {
      mapping.conversion = target.value;
      if (mapping.conversion && mapping.preset === "timestamp") mapping.preset = "";
      this._render();
    }
    if (field === "preset") {
      mapping.preset = target.value;
      if (mapping.preset === "timestamp") Object.assign(mapping, { unit: "", conversion: "" });
      const preset = mapping.platform === "sensor" && this._data?.presets?.[mapping.preset];
      if (preset && !preset.units.includes(mapping.unit)) mapping.unit = preset.units[0];
      this._render();
    }
    if (field === "unit") mapping.unit = target.value;
    if (field === "platform") {
      mapping.platform = target.value;
      mapping.conversion = mapping.preset = "";
      if (mapping.platform === "binary_sensor") {
        mapping.store_in_attribute = false;
        mapping.unit = "";
        mapping.preset = "";
      }
      this._render();
    }
    if (field === "store" && target instanceof HTMLInputElement) {
      mapping.store_in_attribute = target.checked;
      if (mapping.store_in_attribute) Object.assign(mapping, { unit: "", preset: "", conversion: "" });
      this._render();
    }
  }

  _defaultMap(node) {
    const old = savedMappings(this._editor).get(node.path);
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
        if (this._copyFeedback?.key === key) this._copyFeedback = null;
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
    const path = controlPath(button);
    if (this._busy && !["copy", "builder-copy", "builder-copy-url"].includes(action)) return;
    if (!this._dialogKey() && ["add", "edit", "entities", "delete", "sender", "view", "preview"].includes(action)) {
      if (action !== "add" && !this._source(id)) {
        this._notice = "This source was removed in another session.";
        return this._render();
      }
      this._returnFocus = this._controlKey(button);
      this._error = "";
    }

    const set = this._cardToggles.get(action);
    if (set) {
      if (set.has(id)) set.delete(id);
      else set.add(id);
      this._render();
      if (action === "all-readings") this._focusReadings(id, set.has(id));
      return;
    }
    if (action === "copy-id") return void await this._copy(id, `copy-id:${id}`);
    if (action === "enable-entity") return void await this._enableEntity(id, path);
    if (action === "reload-panel") return void location.reload();
    if (action === "refresh") return void await this._load();
    if (action === "entity-info" || action === "menu") {
      this.dispatchEvent(new CustomEvent(action === "menu" ? "hass-toggle-menu" : "hass-more-info", {
        bubbles: true, composed: true, detail: action === "menu" ? {} : { entityId: id },
      }));
      return;
    }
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
      if (this._preview.raw.trim() && !await this._discardChanges("The JSON you entered will be lost.")) return;
      this._preview = null;
      this._render();
      return;
    }
    if (action === "delete") {
      this._error = "";
      this._notice = "";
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
      if (this._refreshError || this._senderBlocked() || !this._source(id)?.endpoint_ready) return;
      return void await this._copy(
        this._senderUrl(this._source(id)),
        `source-copy:${id}`, "✓ Copied", id,
      );
    }
    if (action === "sender") {
      const source = this._source(id);
      if (!source) return;
      this._openSender(source);
      this._render();
      return;
    }
    if (action === "sender-review") {
      const current = this._source(this._sender.sourceId);
      if (!current || this._refreshError) return;
      const sender = this._sender;
      const { builder, previousJson, syntheticJson } = sender;
      // Only one previous draft is kept. A second review must not silently
      // overwrite an earlier edit while another one is in progress.
      if (builder.json !== syntheticJson && previousJson != null &&
          previousJson !== syntheticJson && previousJson !== builder.json) {
        if (!await this._confirm("Replace previous working JSON?",
          "Your current JSON will replace the earlier draft. Keep editing to copy the earlier version first.",
          "Replace previous JSON", "Keep editing")) return;
        if (this._sender !== sender || this._refreshError ||
            this._source(sender.sourceId)?.revision !== current.revision) return;
      }
      this._openSender(current);
      this._sender.builder.tab = builder.tab;
      this._sender.previousJson = builder.json === syntheticJson ? previousJson : builder.json;
      this._previousSenderTab = null;
      this._render();
      return;
    }
    if (action === "sender-copy-draft") {
      return void await this._copy(this._sender.builder.json, "sender-draft", "Copied");
    }
    if (action === "sender-copy-previous") {
      return void await this._copy(this._sender.previousJson, "sender-previous", "Copied");
    }
    if (action === "sender-restore") {
      const { builder, previousJson } = this._sender;
      if (previousJson == null) return;
      this._sender.previousJson = builder.json;
      builder.json = previousJson;
      builder.manualJson = true;
      this._previousSenderTab = null;
      this._builderEdited(builder);
      this._render();
      return;
    }
    if (action === "sender-close") {
      const { builder, initialJson, previousJson } = this._sender;
      if ((builder.json !== initialJson || previousJson != null) &&
          !await this._discardChanges("Your edited example JSON will be lost.")) return;
      this._sender = null;
      this._render();
      return;
    }
    if (action === "view") return void await this._viewValue(this._source(id), path ?? "");
    if (action === "view-refresh" && this._view) {
      return void await this._viewValue(this._source(this._view.sourceId), this._view.path);
    }
    if (action === "view-close") {
      this._view = null;
      this._render();
      return;
    }
    if (action === "editor-cancel") {
      const editor = this._editor;
      const message = editor.captureId ? "Your changes and the temporary URL will be discarded." : "Your unsaved changes will be lost.";
      if (this._hasEdits(editor) && !await this._discardChanges(message)) return;
      if (this._editor === editor) await this._closeEditor();
      return;
    }
    if (action === "renew-draft") return void await this._renewDraft();
    if (action === "replace-sample") return void await this._replaceSample();
    if (action === "resume-mappings") {
      this._editor.step = "mappings";
      this._render();
      return;
    }
    if (action === "back") return this._back();
    if (action === "review-latest") return void await this._reviewLatest();
    if (action === "discover") {
      this._editor.entitySearch = "";
      this._editor.step = "discover";
      this._render();
      return;
    }
    if (action === "remove-mapping" || action === "restore-mapping") {
      if (action === "remove-mapping") this._editor.mappings.delete(path);
      else this._editor.mappings.set(path, { ...savedMappings(this._editor).get(path) });
      this._render();
      return;
    }
    if (action === "next") return void await this._next();
    if (action === "analyze") return void await this._prepareSample();
    if (action === "capture-copy") {
      if (this._editor?.captureExpired || !this._editor?.captureUrl) return;
      return void await this._copy(this._editor?.captureUrl || "", "capture-copy");
    }
    if (action === "capture-check") return void await this._pollCapture(true);
    if (action === "capture-retry") return void await this._startCapture();
    if (action === "review") {
      const issue = this._mappingIssue();
      if (issue) return this._showMappingIssue(issue);
      this._error = "";
      this._editor.reviewBack = this._editor.step;
      this._editor.step = "review";
      this._render();
      return;
    }
    if (action === "save") return void await this._save();
    if (action === "toggle-entity") {
      const fields = this._editor.openFields;
      if (fields.has(path)) fields.delete(path);
      else fields.add(path);
      this._render();
      return;
    }
    if (action === "toggle-node") {
      this._expanded.has(path) ? this._expanded.delete(path) : this._expanded.add(path);
      this._render();
      return;
    }
    if (action === "select-whole") {
      const node = this._nodeMap().get(path);
      if (!node) return;
      const existing = this._editor.mappings.get(path);
      if (existing?.store_in_attribute) {
        this._editor.mappings.delete(path);
      } else {
        const mapping = existing || this._defaultMap(node);
        Object.assign(mapping, {
          platform: "sensor", store_in_attribute: true, unit: "", preset: "", conversion: "",
        });
        this._editor.mappings.set(path, mapping);
        this._expandAncestors(path);
      }
      this._render();
      return;
    }
    if (action === "show-more") {
      showMore(this._editor, path);
      this._render();
      return;
    }
    if (action === "expand-value") return void await this._expandPreview(path);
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
      this._invalidateBuilder(builder);
      changeBuilderMode(builder, button.dataset.mode);
      this._render();
      return;
    }
    if (action === "builder-generate" && builder) {
      this._generateBuilder(builder);
      return;
    }
    if (action === "builder-tab" && builder) {
      this._clearCopy();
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
      if (this._sender && this._senderBlocked()) return;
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
      return void await this._copy(result.code, key, "Copied", source?.source_id);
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
      const invalid = this._editor.name.trim() ? "stale" : "name";
      const target = this.shadowRoot.querySelector?.(`[data-key="${invalid}"]`);
      if (invalid === "name") this._markFieldError(target);
      target?.focus();
      return;
    }
    this._error = "";
    if (this._editor.mode === "edit" && this._editor.step === "settings") {
      const editor = this._editor;
      if (editor.rotate && !await this._confirm("Replace webhook URL?",
        `The current URL for “${editor.name}” will stop working. Update every sender with the new URL.`,
        "Save and replace URL", "Keep editing")) return;
      if (this._editor === editor) return void await this._save();
      return;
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

  _back() {
    const editor = this._editor;
    // Detach the URL now. A slow cancellation must not move a newer step back.
    if (editor.step === "capture") void this._cancelCapture();
    // Discovery is a retained draft. Back changes only the visible step, so
    // pending additions and type edits always travel with their sample.
    editor.step = backStep(editor);
    this._error = "";
    this._render();
  }

  async _prepareSample(sample = this._editor.sample) {
    const editor = this._editor;
    this._busy = true;
    this._render();
    try {
      const result = await this._ws("source/prepare_sample", { sample_payload: sample });
      if (this._editor === editor && editor.captureId) {
        // "Use these fields" chose the builder instead of the temporary URL.
        // Release only the unused capture, keeping the prepared draft editable.
        void this._cancelCapture();
        editor.method = "build";
      }
      this._acceptSample(editor, result);
    } catch (error) {
      this._error = this._err(error);
    } finally {
      this._busy = false;
      if (this._editor === editor && editor.captureId && !editor.captureExpired) {
        this._startCapturePoll();
      }
      this._render();
    }
  }

  _acceptSample(editor, result) {
    if (this._editor !== editor) {
      void this._cancelDraft(result.draft_id);
      return;
    }
    const previous = editor.draftId;
    this._stopCapture();
    editor.captureId = null;
    acceptSample(editor, result);
    Object.assign(editor.builder, { url: "", capture: false, generatedJson: null });
    this._primeMappings();
    this._error = "";
    if (previous && previous !== editor.draftId) void this._cancelDraft(previous);
  }

  async _startCapture() {
    const editor = this._editor;
    this._busy = true;
    this._render();
    try {
      await this._cancelCapture();
      const result = await this._ws("source/capture/start", {
        source_name: editor.name, local_only: !!editor.localOnly,
      });
      if (this._editor !== editor) return void await this._cancelDraft(result.draft_id);
      Object.assign(editor, {
        captureId: result.draft_id, captureExpiresAt: draftDeadline(result),
        captureUrl: endpointUrl(result.capture_url), captureKind: result.endpoint_kind,
        captureRejection: "", capturePollError: "", captureExpired: false, retryDelay: 1800, step: "capture",
      });
      editor.builder.url = editor.captureUrl;
      editor.builder.capture = true;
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
    this._captureTimer = setTimeout(() => void this._pollCapture(), this._editor.retryDelay);
  }

  _stopCapture() {
    clearTimeout(this._captureTimer);
    this._captureTimer = null;
  }

  async _cancelCapture() {
    this._stopCapture();
    const editor = this._editor;
    if (!editor?.captureId) return;
    const id = editor.captureId;
    editor.captureId = null;
    editor.captureUrl = null;
    editor.captureExpiresAt = null;
    editor.polling = null;
    editor.builder.url = "";
    editor.builder.capture = false;
    this._invalidateBuilder(editor.builder);
    this._feedback.delete("capture-check");
    this._feedback.delete("capture-copy");
    await this._cancelDraft(id);
  }

  async _pollCapture(manual = false) {
    const editor = this._editor;
    const draftId = editor?.captureId;
    if (editor?.step !== "capture" || !draftId || editor.polling || this._busy) return;
    // A replacement panel can resume the same draft before this request settles.
    const poll = Symbol();
    editor.polling = poll;
    this._stopCapture();
    if (manual) this._flash("capture-check", "Checking…", 5000);
    try {
      const result = await this._ws("source/capture/status", { draft_id: draftId });
      if (this._editor !== editor || editor.polling !== poll || editor.captureId !== draftId || this._busy) return;
      editor.retryDelay = 1800;
      if (result.captured) {
        this._feedback.delete("capture-check");
        this._acceptSample(editor, { ...result, draft_id: draftId });
        this._render();
      } else {
        editor.captureRejection = result.rejection;
        editor.captureExpiresAt = draftDeadline(result);
        editor.capturePollError = "";
        if (manual) this._flash("capture-check", result.rejection ? "Request rejected" : "Still waiting");
        this._updateCaptureStatus();
      }
    } catch (error) {
      if (this._editor !== editor || editor.polling !== poll || editor.captureId !== draftId || this._busy) return;
      this._feedback.delete("capture-check");
      editor.captureExpired = error?.code === "not_found";
      editor.retryDelay = Math.min(15000, editor.retryDelay * 2);
      editor.capturePollError = editor.captureExpired ? "" : `Connection interrupted. Retrying automatically. ${this._err(error)}`;
      if (editor.captureExpired) {
        this._clearCopy();
        this._render();
      } else this._updateCaptureStatus();
    } finally {
      if (editor.polling === poll) {
        editor.polling = null;
        if (this._editor === editor && editor.captureId === draftId && !editor.captureExpired) this._startCapturePoll();
      }
    }
  }

  _primeMappings() {
    for (const path of this._editor.mappings.keys()) this._expandAncestors(path);
  }

  _mappingIssue() {
    const editor = this._editor;
    if (editor.expired) return { message: "The example expired. Replace the sample to keep your selections and continue." };
    if (editor.mode === "add" && !editor.mappings.size) return { message: "Choose at least one value to add to Home Assistant." };
    for (const pending of editor.mappings.values()) {
      const mapping = normalizedMapping(pending);
      const { path, unit } = mapping;
      if (!mapping.name) return { path, field: "name", message: `Enter an entity name for ${path || "the entire request"}.` };
      if (mapping.platform === "sensor" && mapping.preset && mapping.preset !== "timestamp" && !this._data?.presets?.[mapping.preset]?.units.includes(mapping.unit)) {
        return { path, field: "unit", message: `Choose an appropriate unit for ${mapping.name}.` };
      }
      const node = this._nodeMap().get(mapping.path);
      const old = savedMappings(this._editor).get(mapping.path);
      // Match save validation while allowing retained fields in partial samples.
      const unitChanged = unit !== old?.unit || mapping.preset !== old?.preset;
      if (old && !node && unit && !old.unit && old.exampleKind !== "number" && mapping.conversion !== "number") {
        return { path, field: "unit", message: `${mapping.name} needs a number for this unit. Choose Numeric text or provide a numeric example.` };
      }
      const validateFormat = node && (mapping.conversion !== old?.conversion ||
        (unitChanged && (unit || mapping.preset === "timestamp")));
      if (!old || typeChanged(mapping, old) || validateFormat) {
        const problem = exampleProblem({ ...mapping, exampleKind: null }, node);
        if (problem) {
          const field = mapping.preset === "energy_increasing" || mapping.preset === "timestamp" ? "preset" : undefined;
          return { path, field, message: `${mapping.name} · ${problem}` };
        }
      }
    }
    return null;
  }

  _showMappingIssue({ path, field, message }) {
    const editor = this._editor;
    this._error = message;
    editor.mappingError = { path, message };
    if (path === undefined) return this._render();

    // A filter or a collapsed row must not hide the field that blocked review.
    if (editor.step === "review") editor.step = editor.reviewBack;
    if (editor.mode === "edit" && !this._nodeMap().has(path)) editor.step = "entities";
    if (editor.step === "entities") {
      editor.entitySearch = "";
      editor.openFields.add(path);
    } else {
      this._expandAncestors(path);
    }
    this._render();
    const control = () => {
      const row = Array.from(this.shadowRoot.querySelectorAll('.mapping-editor [data-field="name"]'))
        .find((el) => controlPath(el) === path)?.closest(".mapping-editor");
      if (field) return row?.querySelector(`[data-field="${field}"]`);
      // The example can conflict with the format even when the name is valid.
      return row?.querySelector('[data-field="conversion"],[data-field="preset"]') ||
        row?.querySelector("select,button");
    };
    if (editor.step === "mappings" && this._nodeMap().has(path) && !control()) {
      // Search can reach items beyond the first page without expanding every sibling.
      editor.search = path;
      editor.visibleCounts.delete("search");
      this._render();
    }
    const target = control() || Array.from(this.shadowRoot.querySelectorAll(".mapping-list button"))
      .find((button) => controlPath(button) === path) || this.shadowRoot.querySelector("#editor-error");
    if (target.dataset.field) this._markFieldError(target, !!field);
    const section = target.closest("details");
    if (section) section.open = true;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "center" });
  }

  async _save() {
    if (this._busy) return;
    const editor = this._editor;
    const settingsOnly = editor.step === "settings";
    const useDraft = !settingsOnly && (editor.reviewBack === "mappings" || !!editor.draftId);
    const error = this._validateSettings();
    const issue = !settingsOnly && this._mappingIssue();
    if (!error && issue) return this._showMappingIssue(issue);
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
        partial: !!editor.partial, changes_only: !!editor.changesOnly,
        ...(settingsOnly && editor.rotate ? {rotate:true} : {}),
        stale_after: editor.staleMode === "duration" ? Number(editor.staleDuration) : 0,
        replace_mappings: useDraft,
        fields: settingsOnly
          ? []
          : Array.from(editor.mappings.values(), normalizedMapping).map((mapping) => ({
              path: mapping.path,
              name: mapping.name,
              platform: mapping.platform,
              ...(mapping.store_in_attribute ? { store_in_attribute: true } : {}),
              ...(mapping.conversion ? {conversion:mapping.conversion} : {}),
              ...(mapping.preset ? { preset: mapping.preset } : {}),
              ...(!mapping.store_in_attribute && mapping.unit
                ? { unit: mapping.unit }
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
      const source = {
        source_id: result.source_id, name: data.name,
        revision: result.revision, example: result.example,
      };
      this._notice = result.created ? "Source saved." : "Changes saved.";
      if (data.rotate) this._notice = "URL replaced. Update every sender with the new permanent address.";
      else if (settingsOnly && data.local_only !== !!editor.baseline.local_only) {
        this._notice = "Network access changed. Check the URL in Webhook & examples before sending updates.";
      }
      // Only the refreshed snapshot knows which entities and readings are
      // available. A failed refresh must not invent a webhook or sensor state.
      await this._refreshAfterWrite();
      if (this._refreshError) {
        const sources = [...(this._data?.sources || [])];
        const index = sources.findIndex((item) => item.source_id === source.source_id);
        sources[index < 0 ? sources.length : index] = { ...source, awaitingRefresh: true, fields: [] };
        this._data = { ...this._data, sources };
      }
      this._editor = null;
      if (result.created || data.rotate) this._openSender(source, result);
    } catch (error) {
      this._error = this._err(error);
      if (error?.code === "source_changed") editor.revisionConflict = true;
      if (error?.code === "sample_required" && useDraft) {
        editor.expired = true;
        editor.step = "mappings";
      }
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _enableEntity(id, path) {
    const source = this._source(id);
    const field = source?.fields.find((item) => item.path === path);
    if (!field?.can_enable || !field.entity_id || this._refreshError) return;
    if (!await this._confirm("Enable entity?",
      `Home Assistant may briefly reload HTTP Data Bridge to enable “${field.name}” (${field.entity_id}).`,
      "Enable entity", "Cancel", false)) return;
    this._busy = true;
    this._requestNumber += 1;
    this._notice = `Enabling ${field.name}…`;
    this._render();
    try {
      // Another admin can change a source between polls while confirmation is open.
      const refreshed = await this._fetchSources();
      const latest = this._source(id);
      const current = latest?.fields.find((item) => item.path === path);
      if (!refreshed || !current?.can_enable || current.entity_id !== field.entity_id ||
          latest.revision !== source.revision) {
        throw new Error("The entity or source changed. Check its current settings.");
      }
      const registry = (method, options = {}) => this._hass.connection.sendMessagePromise({
        type: `config/entity_registry/${method}`, entity_id: field.entity_id, ...options,
      });
      const entry = await registry("get");
      if (entry.config_entry_id !== this._data.entry_id || entry.platform !== "http_data_bridge" ||
          entry.unique_id !== `${id}:${path}` || !["user", "integration"].includes(entry.disabled_by)) {
        throw new Error("The entity or source changed. Check its current settings.");
      }
      const result = await registry("update", { disabled_by: null });
      this._notice = result.require_restart
        ? `Restart Home Assistant to finish enabling ${field.name}.`
        : `${field.name} enabled. It may take a moment for readings to appear.`;
    } catch (error) {
      this._notice = `Could not enable ${field.name}. ${this._err(error)}`;
    } finally {
      await this._refreshAfterWrite();
      this._busy = false;
      this._render();
      this.shadowRoot.querySelector("[data-notice]")?.focus();
    }
  }

  async _deleteSource() {
    if (!this._delete || this._busy) return;
    const id = this._delete.source_id;
    this._busy = true;
    this._requestNumber += 1;
    this._error = "";
    this._notice = "";
    this._render();
    try {
      await this._ws("source/delete", { source_id: id, revision: this._delete.revision });
      this._data = { ...this._data, sources: (this._data?.sources || []).filter((source) => source.source_id !== id) };
      this._notice = "Source deleted.";
      for (const set of this._cardToggles.values()) set.delete(id);
      await this._refreshAfterWrite();
      this._delete = null;
    } catch (error) {
      if (error?.code === "source_changed" || error?.code === "not_found") {
        await this._refreshAfterWrite();
        this._delete = null;
        const latest = this._source(id);
        if (this._refreshError) {
          this._notice = "Deletion stopped. Refresh the list and review the current source.";
        } else if (latest) {
          const count = latest.fields.length;
          this._notice = `Deletion stopped. ${latest.name} changed and now has ${count} mapping${count === 1 ? "" : "s"}. Review it before choosing Delete again.`;
        } else {
          this._notice = "The source was already removed in another session.";
        }
      } else {
        this._error = this._err(error);
      }
    } finally {
      this._busy = false;
      this._render();
    }
  }

  _sameMapping(left, right) {
    if (!left || !right) return left === right;
    const a = normalizedMapping(left);
    const b = normalizedMapping(right);
    return a.name === b.name && a.unit === b.unit && !typeChanged(a, b)
      && (a.conversion || "") === (b.conversion || "") && (a.preset || "") === (b.preset || "");
  }

  _restorePendingEdits(editor, source) {
    const current = this._newEditor(source, editor.step);
    const previous = savedMappings(editor);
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
        current.customDuration = editor.customDuration;
        current.staleMode = editor.staleMode;
        current.staleDuration = editor.staleDuration;
      } else {
        overlappingEdits = true;
      }
    }

    Object.assign(editor, {
      baseline: source, revision: current.revision, existing: current.existing, mappings: current.mappings,
      name: current.name, enabled: current.enabled, localOnly: current.localOnly,
      partial: editor.partial !== !!editor.baseline?.partial ? editor.partial : current.partial,
      changesOnly: editor.changesOnly !== !!editor.baseline?.changes_only ? editor.changesOnly : current.changesOnly,
      rotate: false,
      customDuration: current.customDuration, staleMode: current.staleMode, staleDuration: current.staleDuration, revisionConflict: false,
    });
    return overlappingEdits;
  }

  async _reviewLatest() {
    const editor = this._editor;
    this._busy = true;
    this._render();
    try {
      await this._fetchSources();
      const source = this._source(editor.sourceId);
      if (!source) {
        this._error = "This source was deleted. Your example is still available in this editor.";
      } else {
        const rotationRequested = editor.rotate;
        const overlaps = this._restorePendingEdits(editor, source);
        this._primeMappings();
        this._error = overlaps
          ? "Loaded the current configuration and kept your other pending edits. Where both sessions edited the same setting or mapping, the saved version is shown. Review it before saving."
          : "Loaded the current configuration. Review your edits before saving.";
        if (rotationRequested) {
          this._error += " URL regeneration was cleared. Select Replace webhook URL again if you still need a new address.";
        }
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

  _hasEdits(editor) {
    const { baseline, builder, mappings } = editor;
    const timeout = editor.staleMode === "never" ? 0 : Number(editor.staleDuration);
    return editor.name !== (baseline?.name ?? "") || editor.enabled !== (baseline?.enabled ?? true)
      || editor.partial !== !!baseline?.partial || editor.changesOnly !== !!baseline?.changes_only
      || editor.localOnly !== !!baseline?.local_only || editor.rotate
      || timeout !== (baseline?.stale_after ?? 0) || !!editor.durationError
      || !!editor.sample.trim() || !!editor.draftId || !!editor.captureId
      || builder.manualJson || builder.rows.some((row) => row.name || row.value)
      || mappings.size !== editor.existing.length
      || editor.existing.some((field) => !this._sameMapping(field, mappings.get(field.path)));
  }

  _discardChanges(message) {
    return this._confirm("Discard changes?", message, "Discard changes", "Keep editing");
  }

  _confirm(title, message, action, cancel, destructive = true) {
    // A native modal keeps the editor, focus and temporary capture intact on cancel.
    const dialog = document.createElement("dialog");
    dialog.className = "confirm";
    dialog.setAttribute("aria-labelledby", "confirm-title");
    dialog.setAttribute("aria-describedby", "confirm-message");
    dialog.innerHTML = `<h2 id="confirm-title">${escapeHtml(title)}</h2>
      <p id="confirm-message">${escapeHtml(message)}</p>
      <form method="dialog" class="actions">
        <button value="cancel" autofocus>${escapeHtml(cancel)}</button>
        <button class="${destructive ? "danger" : "primary"}" data-confirm value="confirm">${escapeHtml(action)}</button>
      </form>`;
    this.shadowRoot.append(dialog);
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => {
        dialog.remove();
        resolve(dialog.returnValue === "confirm");
      }, { once: true });
      dialog.showModal();
    });
  }

  async _closeEditor() {
    const editor = this._editor;
    this._stopCapture();
    this._editor = null;
    this._error = "";
    this._render();
    await Promise.all([editor?.draftId, editor?.captureId].filter(Boolean).map((id) => this._cancelDraft(id)));
  }

  _replaceSample() {
    const editor = this._editor;
    if (editor.method === "live") return this._startCapture();
    editor.step = editor.method === "paste" ? "sample" : "build";
    this._error = "";
    this._render();
  }

  _recordDraftActivity() {
    const editor = this._editor;
    if (!editor?.draftId || editor.expired || editor.renewing || !editor.expiresAt) return;
    if (draftTimeLeft(editor.expiresAt) < 300 && Date.now() >= (editor.retryRenewalAt || 0)) {
      void this._renewDraft();
    }
  }

  async _renewDraft() {
    const editor = this._editor;
    const id = editor?.draftId;
    if (!id || editor.renewing) return;
    editor.renewing = true;
    try {
      const result = await this._ws("source/draft/renew", { draft_id: id });
      if (this._editor !== editor || editor.draftId !== id) return;
      editor.expiresAt = draftDeadline(result);
      editor.expired = false;
      editor.renewError = "";
      this._updateDraftTime();
    } catch (error) {
      if (this._editor !== editor || editor.draftId !== id) return;
      editor.retryRenewalAt = Date.now() + 30000;
      editor.expired = error?.code === "not_found";
      editor.renewError = "Could not extend the session. Try again.";
      this._updateDraftTime();
    } finally {
      if (this._editor === editor && editor.draftId === id) editor.renewing = false;
    }
  }

  _draftTimeText(remaining) {
    return this._editor.expired || remaining === 0
      ? "Example expired. Your selections are still here."
      : `Example expires in ${Math.ceil(remaining / 60)} min. ${this._editor.renewError || ""}`.trim();
  }

  _draftStatus() {
    const editor = this._editor;
    const capture = editor.step === "capture";
    const remaining = draftTimeLeft(capture ? editor.captureExpiresAt : editor.expiresAt);
    if (capture) return remaining && !editor.captureExpired ? `<small>Setup URL expires in ${Math.ceil(remaining / 60)} min</small>` : "";
    if (!editor.draftId || !["mappings", "review", "entities"].includes(editor.step)) return "";
    const expired = editor.expired || remaining === 0;
    return `<div class="draft-status">
      <small role="status">${escapeHtml(this._draftTimeText(remaining))}</small>
      <button data-action="renew-draft" ${expired ? "hidden" : ""}>Keep editing</button>
      <button data-action="replace-sample">Replace sample</button>
    </div>`;
  }

  _updateDraftTime() {
    const editor = this._editor;
    if (!editor) return;
    const status = this.shadowRoot.querySelector?.("[data-draft-status]");
    if (editor.step === "capture") {
      if (!editor.captureExpired && draftTimeLeft(editor.captureExpiresAt) === 0) {
        // Check with the server once more. A successful capture renews the TTL.
        void this._pollCapture();
      }
      if (status) this._replaceRegion(status, this._draftStatus());
      return;
    }
    const remaining = draftTimeLeft(editor.expiresAt);
    if (remaining === 0) editor.expired = true;
    // Keep the buttons attached. A timer tick between pointer down and up
    // must not cancel a click or remove keyboard focus.
    const label = status?.querySelector(".draft-status small");
    if (!label) return;
    const text = this._draftTimeText(remaining);
    if (label.textContent !== text) label.textContent = text;
    const renew = status.querySelector('[data-action="renew-draft"]');
    if (editor.expired && this.shadowRoot.activeElement === renew) {
      status.querySelector('[data-action="replace-sample"]').focus();
    }
    renew.hidden = editor.expired;
  }

  async _cancelDraft(id) {
    try {
      await this._ws("source/draft/cancel", { draft_id: id });
    } catch {
      // The server also expires abandoned sessions after 15 minutes.
    }
  }

  async _viewValue(source, path) {
    const field = source?.fields.find((item) => item.path === path);
    if (!field) return;
    const view = this._view = {
      title: field.name,
      source: source.name,
      sourceId: source.source_id,
      revision: source.revision,
      listedAt: field.changed_at,
      path,
      loading: true,
      available: false,
      error: "",
    };
    this._render();
    try {
      const result = await this._ws("attribute_value", {
        source_id: source.source_id,
        revision: source.revision,
        path,
      });
      Object.assign(view, {
        loading: false,
        changedAt: result.changed_at,
        html: result.available ? escapeHtml(result.value_json ?? JSON.stringify(result.value, null, 2)) : "",
        available: !!result.available,
      });
    } catch (error) {
      Object.assign(view, { loading: false, error: this._err(error) });
    }
    if (this._view === view) this._render();
  }

  // Only the most recent copy can describe the clipboard. Don't retain a
  // private URL or payload just to decide when its confirmation is stale.
  _clearCopy() {
    if (!this._copyFeedback) return;
    const { key } = this._copyFeedback;
    this._copyFeedback = null;
    clearTimeout(this._feedbackTimers.get(key));
    this._feedbackTimers.delete(key);
    if (this._feedback.delete(key)) this._updateFeedback(key);
  }

  async _copy(text, feedbackKey, successText = "✓ Copied", sourceId) {
    this._clearCopy();
    const copy = this._copyFeedback = { key: feedbackKey, sourceId };
    try {
      await navigator.clipboard.writeText(text);
    } catch (_error) {
      if (this._copyFeedback !== copy) return;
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
    if (this._copyFeedback === copy) this._flash(feedbackKey, successText);
  }

  _nodeMap() {
    return treeIndex(this._editor.nodes).byPath;
  }

  _expandAncestors(path) {
    let parent = parentPath(path);
    while (parent !== null) {
      if (parent !== "") this._expanded.add(parent);
      parent = parentPath(parent);
    }
  }

  _time(value) {
    if (!value) return "Never";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? escapeHtml(value) : escapeHtml(date.toLocaleString());
  }

  _elapsed(value) {
    const now = Number.isFinite(this._serverEpoch) ? this._serverEpoch + performance.now() : Date.now();
    const seconds = Math.max(0, Math.round((now - Date.parse(value)) / 1000));
    if (!Number.isFinite(seconds)) return "at an unknown time";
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
    return reason === "payload_too_large" ? "Send up to 256 KiB of JSON." : "Check that the request body contains valid UTF-8 JSON.";
  }

  _unmatched(reason, field) {
    if (reason === "reserved_unknown" || reason === "reserved_unavailable") {
      return `Home Assistant treats "${reason.slice(9)}" as a special state. Use attribute storage to preserve the literal text.`;
    }
    if (reason === "expected_boolean") {
      const examples = { on_off: '"ON" or "OFF"', true_false: '"true" or "false"', zero_one: "integer 1 or 0" };
      const example = examples[field?.conversion];
      if (example) return `Send ${example}, or a JSON boolean.`;
    }
    if (reason === "expected_number" && field?.conversion === "number") {
      return 'Send numeric text such as "21.4" or a JSON number.';
    }
    return ({
      retained: "Previous value kept. Its original timeout still applies.",
      expected_timestamp: "Send an ISO 8601 timestamp with a time zone.",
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
    if (source.awaitingRefresh) return "";
    if (!source.endpoint_ready) {
      if (source.url_provisional && source.enabled) return '<div class="observation"><b>Checking the Cloud URL</b><small>Wait for the current address before updating your sender.</small></div>';
      if (source.integration_status === "setup_retry") return '<div class="observation problem">Setup delayed. Home Assistant will retry.</div>';
      if (source.integration_status === "disabled" || source.integration_status === "not_loaded") {
        return '<div class="observation"><b>' + this._status(source.status, source) +
          '</b><small>Check HTTP Data Bridge in Settings → Devices &amp; services.</small></div>';
      }
      if (source.enabled && source.endpoint_failed) {
        return '<div class="observation problem"><b>Endpoint unavailable</b><small>Check HTTP Data Bridge in Home Assistant Settings for the setup error.</small></div>';
      }
      return `<div class="observation"><b>${source.enabled ? "Starting…" : "Source is disabled"}</b><small>${source.enabled ? "Waiting for Home Assistant to register the webhook." : "Enable this source in Source settings to receive requests."}</small></div>`;
    }
    const request = source.last_request;
    if (!request) {
      return `<div class="observation"><b>${source.last_received ? "Waiting for a new request" : "No request received"}</b><small>${source.last_received ? "Saved readings were restored. Send a POST to see which fields match." : "Send a POST from your app to test this endpoint."}</small></div>`;
    }
    const time = escapeHtml(new Date(request.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
    if (request.result === "rejected") {
      return `<div class="observation problem"><b>Request received but rejected</b><small>Received at ${time} · ${this._rejection(request.reason)}</small></div>`;
    }
    if (request.total === 0) {
      return `<div class="observation received"><b>Request received at ${time}</b><small>No fields selected. Choose Edit entities to add readings.</small></div>`;
    }
    const problems = showEntities || request.warnings ? source.fields.flatMap((field, index) => {
      const reason = request.warnings?.[index] || (showEntities && request.unmatched?.[index]);
      return reason ? [`<li><b>${escapeHtml(field.name)}</b> · ${this._unmatched(reason, field)}</li>`] : [];
    }) : [];
    const noMatches = request.applied === 0;
    const retainedOnly = request.retained && request.retained + request.applied === request.total;
    const warning = request.warnings || noMatches || (request.result === "partial" && !retainedOnly);
    return `<div class="observation ${warning ? "problem" : "received"}">
      <b>${noMatches ? "No configured fields matched this request" : retainedOnly ? "Partial update received" : request.result === "partial" ? "Check missing or incompatible fields" : "Update received"}</b>
      <small>Received at ${time} · Matched ${request.applied} of ${request.total} fields${request.retained ? ` · Kept ${request.retained}` : ""}</small>
      ${problems.length ? `<ul>${problems.join("")}</ul>` : ""}
    </div>`;
  }

  _status(status, source) {
    if (source?.integration_status === "disabled") return "Integration disabled";
    if (source?.integration_status === "not_loaded") return "Integration unloaded";
    if (source?.endpoint_failed) return "Setup failed";
    if (source?.integration_status === "setup_retry") return "Setup retry pending";
    return ({
      available: "Active",
      stale: "Update overdue",
      waiting: "Waiting for data",
      disabled: "Disabled",
      unloaded: "Starting…",
    })[status] || status;
  }

  _cleanupNotice() {
    const { cloudhooks, stores } = this._data?.pending_cleanup || {};
    if (!cloudhooks && !stores) return "";
    const items = [];
    if (stores) items.push(`${stores} stored snapshot${stores === 1 ? "" : "s"}`);
    if (cloudhooks) items.push(`${cloudhooks} Cloud webhook${cloudhooks === 1 ? "" : "s"}`);
    return `<p class="notice" role="status">Cleanup pending for ${escapeHtml(items.join(" and "))}. HTTP Data Bridge will retry automatically.${cloudhooks ? " Check the Home Assistant Cloud connection if this persists." : ""}</p>`;
  }

  _focusReadings(id, expanded) {
    // The toggle can move several screens when a long table opens or closes.
    const button = Array.from(this.shadowRoot.querySelectorAll('[data-action="all-readings"]'))
      .find((el) => el.dataset.id === id);
    if (!button) return;
    const target = expanded ? button.closest(".card").querySelector("[data-reveal]") : button;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: expanded ? "center" : "nearest" });
  }

  _card(source) {
    const id = source.source_id;
    return sourceCard(source, {
      data: this._data,
      status: this._status(source.status, source),
      endpoint: this._endpointLabel(this._endpointKind(source)),
      elapsed: source.last_received && this._elapsed(source.last_received),
      time: this._time(source.last_received),
      unmatched: (reason, field) => this._unmatched(reason, field),
      rejection: this._rejection(source.last_request?.reason),
      offline: !!this._refreshError,
      copyReady: !this._refreshError && !!this._senderUrl(source),
      copyText: this._feedbackText(`source-copy:${id}`, "Copy webhook URL"),
      entityUnit: (entityId) => this._hass?.states?.[entityId]?.attributes?.unit_of_measurement,
      copyIdText: (entityId) => this._feedbackText(`copy-id:${entityId}`, "Copy ID"),
      collapsed: this._cardToggles.get("collapse").has(id),
      details: this._cardToggles.get("details").has(id),
      more: this._cardToggles.get("more").has(id),
      all: this._cardToggles.get("all-readings").has(id),
    });
  }

  _settingsStep() {
    return settingsView(this._editor);
  }

  _sampleMethods() {
    return sampleMethods(this._editor);
  }

  _sampleStep() {
    return `<div class="form">
      <label>Paste JSON<textarea class="sample" data-key="sample" spellcheck="false" aria-describedby="sample-help" placeholder='{"temperature": 21.4, "online": true}'>\n${escapeHtml(this._editor.sample)}</textarea></label>
      <small id="sample-help">Include every field you want to add. Quote large IDs to preserve all digits. The example expires after 15 minutes.</small>
    </div>`;
  }

  _captureStep() {
    if (!this._editor.captureId) {
      return `<div class="form">
        <p role="status">Setup URL unavailable. Start a new URL before sending another example.</p>
        <button data-action="capture-retry">Start a new setup URL</button>
      </div>`;
    }
    const builder = this._editor.builder;
    const copyLabel = this._feedbackText("capture-copy", "Copy URL");
    const checkLabel = this._feedbackText("capture-check", "Check now");
    return `<div class="form">
      <h3>Send a test from your app</h3>
      <p class="lead">The first valid JSON request supplies the example. Further attempts return “already captured”. After saving, switch to the permanent URL.</p>
      <small>Use a host your sender can reach. ${this._editor.localOnly ? "This URL only accepts local network requests. A remote browser address may not work." : "Check the address from the sender’s network."}</small>
      ${!this._editor.captureUrl ? '<p class="problem">Configure a reachable Home Assistant URL and start a new setup URL.</p>' : ""}
      <div class="capture-status" role="status" data-capture-status>${this._captureStatus()}</div>
      <label for="capture-url">Temporary setup URL · ${this._endpointLabel(this._editor.captureKind) || "Webhook"}</label>
      <div class="url">
        <input id="capture-url" readonly value="${escapeHtml(this._editor.captureExpired ? "" : this._editor.captureUrl || "")}">
        <button data-action="capture-copy" data-feedback="capture-copy" data-label="Copy URL" ${this._editor.captureExpired || !this._editor.captureUrl ? "disabled" : ""}>${escapeHtml(copyLabel)}</button>
      </div>
      <div class="capture-actions">
        <button data-action="capture-check" data-feedback="capture-check" data-label="Check now" ${this._editor.captureExpired ? "disabled" : ""}>${escapeHtml(checkLabel)}</button>
        <button data-action="capture-retry">Start a new setup URL</button>
      </div>
      ${this._editor.captureExpired ? "" : this._builderHtml(builder, { collapsible: true, title: "Need help sending a request?" })}
    </div>`;
  }

  _updateCaptureStatus() {
    // Successful and failed polls update the same region without replacing
    // a partly edited example or disturbing other validation messages.
    const status = this.shadowRoot.querySelector?.("[data-capture-status]");
    if (status) this._replaceRegion(status, this._captureStatus());
  }

  _captureStatus() {
    const { captureExpired, captureRejection, capturePollError } = this._editor;
    if (capturePollError) return `<div class="error">${escapeHtml(capturePollError)}</div>`;
    return `<div><b>${captureExpired ? "Setup URL expired" : captureRejection ? "Request received but rejected" : "No request received"}</b>
      <small>${captureExpired ? "Start a new temporary URL and resend the example." : captureRejection ? this._rejection(captureRejection) : "This URL expires after 15 minutes. Where it can be reached depends on your network."}</small></div>`;
  }

  _mappingView() {
    return new MappingView(this._editor, this._expanded, this._technical, this._data?.presets, this._data);
  }

  _mappingsStep() {
    return this._mappingView().selection();
  }

  _entitiesStep() {
    return this._mappingView().entities();
  }

  _reviewStep() {
    return reviewSettings(this._editor) + this._mappingView().review();
  }

  async _expandPreview(path) {
    const editor = this._editor;
    const id = editor.draftId;
    if (editor.expandedPreview?.path === path) {
      editor.expandedPreview = null;
    } else {
      try {
        const result = await this._ws("source/draft/value", { draft_id: id, path });
        if (this._editor !== editor || editor.draftId !== id) return;
        editor.expandedPreview = { path, value: result.value };
      } catch (error) {
        if (this._editor !== editor || editor.draftId !== id) return;
        this._error = this._err(error);
      }
    }
    this._render();
  }

  _builderPayload(builder) {
    return builderPayload(builder);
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

  _builderCode(builder, url, json) {
    return senderCode(builder, url, json);
  }

  _builderValueControlHtml(builder, row, index) {
    // Let builderPayload validate the exact text. A number input silently
    // blanks incompatible values when the user changes an existing row’s type.
    return row.type === "boolean"
      ? `<select aria-label="Example value ${index + 1}" data-builder="${builder.id}" data-builder-index="${index}" data-builder-field="value"><option value="true" ${row.value === "true" ? "selected" : ""}>Yes</option><option value="false" ${row.value === "false" ? "selected" : ""}>No</option></select>`
      : `<input aria-label="Example value ${index + 1}" data-builder="${builder.id}" data-builder-index="${index}" data-builder-field="value" ${row.type === "number" ? 'inputmode="decimal"' : ""} value="${escapeHtml(row.value)}" placeholder="${row.type === "number" ? "e.g. 21.5" : "e.g. running"}">`;
  }

  _builderRowHtml(builder, row, index) {
    return `<div class="builder-row">
      <input aria-label="Incoming key ${index + 1}" data-builder="${builder.id}" data-builder-index="${index}" data-builder-field="name" value="${escapeHtml(row.name)}" placeholder="e.g. temperature">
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
      ? `<div class="request-preview"><small>JSON request preview</small><pre tabindex="0" role="region" aria-label="JSON request">${escapeHtml(builder.generatedJson)}</pre></div>
        <h4>Ready-to-use code</h4>
        ${this._codeTabs(builder)}
        <div class="code-box"><pre tabindex="0" role="region" aria-label="Test request code">${escapeHtml(this._builderCode(builder, "WEBHOOK_URL").code)}</pre></div>
        ${this._copyButtons(builder)}`
      : "";
    const generateButton = setupOnly ? "" : `<button class="primary" data-action="builder-generate" data-builder="${builder.id}">${builder.generatedJson ? "Generate again" : "Generate"}</button>`;
    const editor = builder.mode === "fields"
      ? `<div class="builder-labels"><span>Name</span><span>Type</span><span>Example value</span><span></span></div>
        ${this._builderRowsHtml(builder)}
        <div class="builder-actions"><button class="secondary add-value" data-action="builder-add" data-builder="${builder.id}">+ Add value</button>${generateButton}</div>`
      : `<label>Example JSON<textarea class="builder-json" data-builder="${builder.id}" data-builder-json spellcheck="false">\n${escapeHtml(builder.json)}</textarea></label>
        <div class="builder-actions">${generateButton}</div>`;
    const content = `<div class="builder-content" data-builder-shell="${builder.id}">
      <p>Use the incoming keys and sample values your app sends. Direct JSON edits and simple values are kept separately. Quote large identifiers as strings.</p>
      <div class="segmented">
        <button data-action="builder-mode" data-builder="${builder.id}" data-mode="fields" aria-pressed="${builder.mode === "fields"}" class="${builder.mode === "fields" ? "active" : ""}">Simple values</button>
        <button data-action="builder-mode" data-builder="${builder.id}" data-mode="json" aria-pressed="${builder.mode === "json"}" class="${builder.mode === "json" ? "active" : ""}">Edit JSON directly</button>
      </div>
      ${editor}
      <div class="inline-error" role="alert" data-builder-error ${builder.generationError ? "" : "hidden"}>${escapeHtml(builder.generationError)}</div>
      <div class="builder-actions"><button class="${setupOnly ? "primary" : "secondary"}" data-action="builder-use" data-builder="${builder.id}">Use these fields</button></div>
      <div data-builder-output>${generated}</div>
    </div>`;

    if (!collapsible) return `<section class="builder"><h3>${escapeHtml(title)}</h3>${content}</section>`;
    return `<section class="builder ${builder.open ? "open" : ""}">
      <button class="builder-toggle" data-action="builder-toggle" aria-expanded="${builder.open}" data-builder="${builder.id}">
        <span><b>${escapeHtml(title)}</b><small>Build a test payload, then generate ready-to-copy PowerShell, cURL, JavaScript, or PHP code.</small></span><span>${builder.open ? "▴" : "▾"}</span>
      </button>
      ${builder.open ? content : ""}
    </section>`;
  }

  _editorFooter() {
    const step = this._editor.step;
    const disabled = this._busy ? "disabled" : "";
    const left = ["settings", "entities"].includes(step)
      ? '<span></span>'
      : `<button data-action="back" ${disabled}>Back</button>`;
    let right = "";
    if (step === "settings" || step === "discover") {
      const saving = step === "settings" && this._editor.mode === "edit";
      const saveLabel = this._busy ? "Saving…" : this._editor.rotate ? "Save and replace URL" : "Save changes";
      right = `<button class="primary" data-action="next" ${disabled}>${saving ? saveLabel : "Continue"}</button>`;
    }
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
      discover: () => ["Add fields from JSON", this._sampleMethods()],
      build: () => ["Build an example", this._builderHtml(this._editor.builder, { setupOnly: true, title: "Example request" })],
      sample: () => ["Example JSON", this._sampleStep()],
      capture: () => ["Temporary setup URL", this._captureStep()],
      mappings: () => ["Choose entities", this._mappingsStep()],
      entities: () => ["Edit entities", this._entitiesStep()],
      review: () => ["Review changes", this._reviewStep()],
    })[step]();
    return `<div class="overlay"><section class="modal ${["settings", "discover", "sample"].includes(step) ? "compact" : "large"}" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" tabindex="-1">${title}</h2>${step === "settings" ? "" : `<small title="${escapeHtml(this._editor.name)}">${escapeHtml(this._editor.name)}</small>`}</div><button data-action="editor-cancel" ${this._busy ? "disabled" : ""}>Close</button></div>
      ${this._error ? `<div class="error" id="editor-error" role="alert" tabindex="0">${escapeHtml(this._error)}</div>` : ""}
      <div class="modal-body"><fieldset ${this._busy ? 'disabled aria-busy="true"' : ""}>
        <div data-draft-status>${this._draftStatus()}</div>
        ${this._editor.revisionConflict ? '<p><button data-action="review-latest">Review against latest</button></p>' : ""}
        ${body}
      </fieldset></div>
      ${this._editorFooter()}
    </section></div>`;
  }

  _codeTabs(builder) {
    return `<div class="code-tabs" aria-label="Sender language" role="group">
      ${[["powershell", "PowerShell"], ["curl", "curl"], ["javascript", "Node.js"], ["php", "PHP"]].map(([tab, label]) => `<button data-action="builder-tab" data-builder="${builder.id}" data-tab="${tab}" aria-pressed="${builder.tab === tab}" class="${builder.tab === tab ? "active" : ""}">${label}</button>`).join("")}
    </div>
    <small>${({ powershell: "Run in PowerShell.", curl: "Run in Bash with curl and Python 3. Use a UTF-8 payload file for large messages.", javascript: "Run as a script in Node.js 18 or later.", php: "Save as a PHP script and run with PHP CLI and its cURL extension." })[builder.tab]}</small>`;
  }

  _copyButtons(builder, shareable = false) {
    const actions = [["builder-copy-url", "Copy with URL"]];
    if (shareable) actions.unshift(["builder-copy", "Copy shareable code"]);
    return `<div class="actions">${actions.map(([action, label]) => {
      const key = `${action}:${builder.id}`;
      return `<button ${shareable ? 'aria-describedby="code-help"' : ""} data-action="${action}" data-builder="${builder.id}" data-feedback="${key}" data-label="${label}">${escapeHtml(this._feedbackText(key, label))}</button>`;
    }).join("")}</div>`;
  }

  _senderUrl(source) {
    return source.url_provisional ? "" : endpointUrl(source.webhook_url);
  }

  _openSender(source, saved = {}) {
    this._clearCopy();
    const builder = this._newBuilder();
    const example = source.example || {};
    const { body = {} } = example;
    const syntheticJson = JSON.stringify(body, null, 2);
    const realValues = typeof saved.sample_json === "string";
    builder.mode = "json";
    builder.json = realValues ? saved.sample_json : syntheticJson;
    builder.generatedJson = builder.json;
    this._sender = {
      sourceId: source.source_id, name: source.name, revision: source.revision, example,
      saved: !!saved.created, initialJson: builder.json, syntheticJson, sampleWarning: saved.sample_warning, builder,
    };
  }

  _builderEdited(builder) {
    if (builder !== this._sender?.builder) return this._invalidateBuilder(builder);
    this._clearCopy();
    builder.manualJson = true;
    const parsed = this._builderPayload(builder);
    builder.generatedJson = parsed.json ?? null;
    builder.generationError = parsed.error;
    this._updateSenderCode();
  }

  _senderBlocked() {
    if (!this._sender) return false;
    const source = this._source(this._sender.sourceId);
    return !!this._refreshError || !source || source.revision !== this._sender.revision;
  }

  _senderNotice(source) {
    if (this._refreshError) return `<div class="error" role="alert">Could not refresh this source. ${escapeHtml(this._refreshError)} <button data-action="refresh">Retry</button></div>`;
    if (!source) return '<div class="error" role="alert">Source removed. Save a copy of your JSON before closing.</div>';
    if (source.revision !== this._sender.revision) {
      const fields = source.fields.map((field) => `<li>${escapeHtml(field.name)} · <code>${escapePath(field.path || "$")}</code></li>`);
      return `<div class="notice" role="alert"><b>Source changed · ${escapeHtml(source.name)}</b>
        <p>Review the latest mappings before copying code. Your current JSON will remain available.</p>
        <ul>${fields.join("")}</ul><button data-action="sender-review">Review updated mappings</button></div>`;
    }
    return source.cloud_fallback ? '<div class="warning">Cloud is unavailable. Check that the sender can reach the displayed Home Assistant URL.</div>' : "";
  }

  _senderDescription() {
    return this._sender.builder.json === this._sender.syntheticJson
      ? "Uses sample values for your selected fields."
      : "Your JSON may contain private values. Copy shareable code uses sample values instead.";
  }

  _updateSenderCode() {
    if (!this._sender) return;
    const builder = this._sender.builder;
    const preview = this.shadowRoot.querySelector("[data-sender-code]");
    if (!preview) return;
    const description = this.shadowRoot.querySelector("[data-sender-description]");
    const text = this._senderDescription();
    if (description.textContent !== text) description.textContent = text;
    const code = this._builderCode(builder, "WEBHOOK_URL");
    if (preview.textContent !== code.code) preview.textContent = code.code;
    const error = this.shadowRoot.querySelector("[data-sender-error]");
    error.hidden = !builder.generationError;
    if (error.textContent !== builder.generationError) error.textContent = builder.generationError;
    const source = this._source(this._sender.sourceId);
    const blocked = this._senderBlocked();
    this.shadowRoot.querySelector('[data-action="builder-copy"]').disabled = blocked;
    this.shadowRoot.querySelector('[data-action="builder-copy-url"]').disabled = blocked || !builder.generatedJson || !source?.endpoint_ready || !this._senderUrl(source);
    preview.closest("details").hidden = blocked || !builder.generatedJson;
  }

  _senderModal() {
    if (!this._sender) return "";
    const { builder, example, name, saved, sampleWarning } = this._sender;
    return `<div class="overlay"><section class="modal large" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" tabindex="-1">Webhook &amp; examples</h2><small title="${escapeHtml(name)}">${escapeHtml(name)}${saved ? " · Source saved" : ""}</small></div><button data-action="sender-close">Close</button></div>
      <div class="modal-body">
        <div class="form sender-form">
          <div data-sender-notice></div>
          <div>
            <label for="sender-url"><b>Webhook URL</b></label> · <small data-sender-kind></small>
            <div class="url"><input id="sender-url" aria-describedby="sender-help" readonly><button data-action="copy" data-id="${escapeHtml(this._sender.sourceId)}" data-feedback="source-copy:${escapeHtml(this._sender.sourceId)}" data-label="Copy URL">Copy URL</button></div>
            <small id="sender-help">Keep this URL private. Use an address your sender can reach.</small>
          </div>
          <div data-sender-observation role="status"></div>
          <section class="sender-example">
            <h3>Example request</h3>
            <p class="lead" data-sender-description>${this._senderDescription()}</p>
            ${sampleWarning ? `<p class="problem">${escapeHtml(sampleWarning)}</p>` : ""}
            ${example.inferred ? '<p class="problem">Check numeric keys, arrays and value types. Some were inferred from existing fields.</p>' : ""}
            ${example.illustrative ? '<p class="problem">Add any missing fields to the example group before sending it.</p>' : ""}
            ${example.omitted ? '<p class="problem">Some fields were left out to keep the example within the size limit.</p>' : ""}
            ${example.conflicts?.length ? `<p class="problem">The example omits these conflicting paths: ${example.conflicts.map((path) => `<code>${escapeHtml(path || "$")}</code>`).join(", ")}.</p>` : ""}
            <details class="advanced" data-section="working" data-sender-edit><summary>View or edit JSON</summary>
              <label>Example JSON<textarea class="builder-json" data-builder="${builder.id}" data-builder-json spellcheck="false">\n${escapeHtml(builder.json)}</textarea></label>
              <button data-action="sender-copy-draft" data-feedback="sender-draft" data-label="Copy JSON">Copy JSON</button>
            </details>
            <div class="inline-error" data-sender-error role="alert" hidden></div>
            ${this._codeTabs(builder)}
            <small id="code-help"><b>Copy with URL</b> includes your private URL and the current JSON. Shareable code uses sample values and <code>WEBHOOK_URL</code>.</small>
            ${this._copyButtons(builder, true)}
            <details class="advanced" data-section="code"><summary>View code without the URL</summary>
              <div class="code-box"><pre data-sender-code tabindex="0" role="region" aria-label="Example code"></pre></div>
            </details>
            ${this._sender.previousJson == null ? "" : `<details class="advanced" data-section="previous"><summary>Previous working JSON</summary><pre>${escapeHtml(this._sender.previousJson)}</pre>
              <div class="actions">
                <button data-action="sender-copy-previous" data-feedback="sender-previous" data-label="Copy previous JSON">Copy previous JSON</button>
                <button data-action="sender-restore">Swap with working JSON</button>
              </div></details>`}
          </section>
        </div>
      </div>
    </section></div>`;
  }

  _syncPreview() {
    const preview = this._preview;
    if (!preview) return false;
    const before = preview.source;
    const current = this._source(before.source_id);
    if (!current && preview.removed) return false;
    const changed = !current || preview.removed || before.revision !== current.revision;
    const readiness = current && current.preview_ready !== before.preview_ready;
    if (changed || readiness) {
      // Detach any pending reply. Its rows refer to the old mapping order.
      this._preview = {
        source: current || before, raw: preview.raw, removed: !current,
        notice: !current ? "Source removed. Copy your JSON before closing."
          : "Source changed. Review the current settings and check your JSON again.",
      };
      return true;
    }
    preview.source = current;
    if (!(preview.outcomes || preview.loading) || preview.outdated) return false;
    if (current.last_received === before.last_received && current.fields.every((field, i) => {
      const old = before.fields[i];
      return field.available === old.available && field.disabled === old.disabled && field.entity_id === old.entity_id;
    })) return false;
    preview.outdated = true;
    return true;
  }

  async _previewSnapshot() {
    const preview = this._preview;
    if (!preview || preview.loading || preview.removed || previewHelp(preview.source)) return;
    const { source, raw } = preview;
    Object.assign(preview, { loading: true, error: "", outcomes: null, notice: "", outdated: false });
    this._render();
    try {
      const result = await this._ws("source/preview", {
        source_id: source.source_id, revision: source.revision, sample_payload: raw,
      });
      if (preview.raw === raw) preview.outcomes = result.outcomes;
    } catch (error) {
      if (preview.raw === raw) preview.error = this._err(error);
      if (preview === this._preview && error?.code === "source_changed") await this._load(true);
    } finally {
      preview.loading = false;
      if (preview === this._preview) this._render();
    }
  }

  _previewModal() {
    const preview = this._preview;
    if (!preview) return "";
    const help = !preview.removed && previewHelp(preview.source);
    const labels = {
      retain: "Would keep previous value", retain_unavailable: "Would stay unavailable",
      unchanged: "Value unchanged · last received would refresh",
      update: "Would update", unknown: "Would become unknown",
      unavailable: "Would become unavailable", disabled: "Disabled in Home Assistant",
      unregistered: "Entity is not registered", source_disabled: "Source is disabled",
    };
    const rows = preview.outcomes?.map((result, index) => {
      const field = preview.source.fields[index];
      const issue = ["unavailable", "disabled", "unregistered", "source_disabled"].includes(result.action);
      return `<li><div><b>${escapeHtml(field.name)}</b><small><code>${escapePath(field.path || "Entire request")}</code></small></div>
        <div class="${issue ? "caution" : ""}">${labels[result.action]}
          ${result.reason && result.reason !== "retained" ? `<small>${this._unmatched(result.reason, field)}</small>` : ""}
        </div></li>`;
    }).join("");
    return `<div class="overlay"><section class="modal" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" tabindex="-1">Test JSON</h2><small title="${escapeHtml(preview.source.name)}">${escapeHtml(preview.source.name)}</small></div>
        <button data-action="preview-close">Close</button></div>
      <div class="modal-body">
        ${this._refreshError ? '<p class="notice" role="alert">Source refresh failed. Results may be out of date. <button data-action="refresh">Retry</button></p>' : ""}
        ${preview.notice ? `<p class="notice" role="status">${preview.notice}</p>` : ""}
        ${help ? `<p role="status">${help}</p>` : ""}
        ${preview.removed ? "" : `<p id="preview-hint">Live readings won’t change. ${preview.source.partial ? "Missing fields keep their last values and expiry times." : "Missing fields would become unavailable."}</p>`}
        <label>JSON to test<textarea data-key="preview" ${preview.removed ? "" : 'aria-describedby="preview-hint"'} data-initial rows="6" spellcheck="false">\n${escapeHtml(preview.raw)}</textarea></label>
        <button data-action="preview-run" class="primary" ${preview.loading || preview.removed || help ? "disabled" : ""}>${preview.loading ? "Checking…" : "Check JSON"}</button>
        <div data-preview-result aria-live="polite">${preview.error ? `<p class="error" role="alert">${escapeHtml(preview.error)}</p>` : ""}
          ${rows && preview.outdated ? '<p class="notice">Readings or availability changed. Check again for current results.</p>' : ""}
          ${rows ? `<h3>${preview.outdated ? "Earlier results" : "Expected changes"}</h3><ul class="preview-list">${rows}</ul>` : ""}</div>
      </div>
    </section></div>`;
  }

  _deleteModal() {
    if (!this._delete) return "";
    return `<div class="overlay"><section class="modal small" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><h2 id="dialog-title" tabindex="-1">Delete source?</h2></div>
      ${this._error ? `<div class="error" role="alert">${escapeHtml(this._error)}</div>` : ""}
      <div class="modal-body"><p>This will remove <b>${escapeHtml(this._delete.name)}</b>, its webhook, ${this._delete.fields.length} mapping${this._delete.fields.length === 1 ? "" : "s"} and its HTTP Data Bridge entities. This cannot be undone.</p></div>
      <div class="modal-footer"><button data-action="delete-cancel" data-initial ${this._busy ? "disabled" : ""}>Cancel</button><button class="danger" data-action="delete-go" ${this._busy ? "disabled" : ""}>${this._busy ? "Deleting…" : "Delete source"}</button></div>
    </section></div>`;
  }

  _viewModal() {
    if (!this._view) return "";
    const view = this._view;
    const source = this._source(view.sourceId);
    const field = source?.fields.find(item => item.path === view.path);
    let body;
    if (!source) body = "<p>Source removed.</p>";
    else if (source.revision !== view.revision || !field?.attribute_backed) {
      body = "<p>Source changed. Reopen the value from the source card.</p>";
    } else if (!field.available) body = "<p>This value is currently unavailable.</p>";
    else if (view.loading) body = "<p>Loading…</p>";
    else {
      if (field.changed_at !== view.listedAt && field.changed_at !== view.changedAt) {
        body = '<p role="status">A newer value is available.</p>';
      } else if (view.error) body = `<div class="error">${escapeHtml(view.error)}</div>`;
      else if (!view.available) body = "<p>This value is currently unavailable.</p>";
      else body = `<pre class="value-view">${view.html}</pre>`;
      body += '<button data-action="view-refresh">Refresh value</button>';
    }
    return `<div class="overlay"><section class="modal large" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
      <div class="modal-head"><div><h2 id="dialog-title" class="value-title" title="${escapeHtml(view.title)}" tabindex="-1">${escapeHtml(view.title)}</h2><small title="${escapeHtml(view.source)} · ${escapeHtml(view.path || "Entire request")}">${escapeHtml(view.source)} · ${escapeHtml(view.path || "Entire request")}</small></div><button data-action="view-close">Close</button></div>
      <div class="modal-body">
        ${this._refreshError ? '<p class="notice" role="alert">Source refresh failed. The value may be out of date. <button data-action="refresh">Retry</button></p>' : ""}
        ${body}
      </div>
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
      element.tagName, element.id, element.tagName === "PRE" ? element.getAttribute("aria-label") : null,
      data.action, data.id, data.key, data.path, data.field,
      data.section || element.parentElement?.dataset.section,
      data.tab, data.builder, data.builderIndex, data.builderField, data.mode,
      element.type === "radio" ? element.value : undefined,
    ]);
  }

  _findControl(parent, key) {
    return Array.from(parent.querySelectorAll("button,input,textarea,select,summary,[tabindex]"))
      .find((element) => !element.matches(":disabled") && this._controlKey(element) === key);
  }

  _dialogKeydown(event) {
    if (event.isComposing || event.target.closest("dialog")) return;
    const dialog = this.shadowRoot.querySelector('[role="dialog"]');
    if (!dialog) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (event.target.type === "search" && event.target.value) {
        event.target.value = "";
        this._filterMappings(event.target);
        return;
      }
      dialog.querySelector('[data-action="editor-cancel"],[data-action="sender-close"],[data-action="delete-cancel"],[data-action="view-close"],[data-action="preview-close"]')?.click();
    }
    if (event.key !== "Tab") return;
    const controls = Array.from(dialog.querySelectorAll('button,input,textarea,select,summary,[tabindex="0"]'))
      .filter((element) => !element.matches(":disabled") && element.getClientRects().length && (element.type !== "radio" || element.checked));
    const active = this.shadowRoot.activeElement;
    const edge = event.shiftKey ? controls[0] : controls.at(-1);
    if (!controls.length || active === edge || (!controls.includes(active) && event.shiftKey)) {
      event.preventDefault();
      (event.shiftKey ? controls.at(-1) : controls[0] || dialog.querySelector("h2"))?.focus();
    }
  }

  _invalidateDialog() {
    // An in-place edit may be undone before the next render. The cached HTML
    // then matches the model but no longer describes the visible dialog.
    const slot = this.shadowRoot.querySelector("[data-dialog-slot]");
    if (slot) slot.renderedHtml = null;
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
    const ready = source?.endpoint_ready && !this._senderBlocked();
    this._replaceRegion(this.shadowRoot.querySelector("[data-sender-notice]"), this._senderNotice(source));
    const value = ready ? this._senderUrl(source) : "";
    if (url.value !== value) url.value = value;
    url.placeholder = ready ? "" : "URL unavailable";
    url.parentElement.querySelector('[data-action="copy"]').disabled = !value;
    const kind = source && !source.awaitingRefresh ? this._endpointLabel(this._endpointKind(source)) : "";
    const label = this.shadowRoot.querySelector("[data-sender-kind]");
    if (label.textContent !== kind) label.textContent = kind;
    this._replaceRegion(this.shadowRoot.querySelector("[data-sender-observation]"), this._observation(source, true));
    this._updateSenderCode();
  }

  _openSections() {
    return new Set(Array.from(this.shadowRoot.querySelectorAll?.("details[open]") || [], el => el.dataset.section));
  }

  _render({ background = false, sections } = {}) {
    if (!this.shadowRoot?.querySelector) return;
    const root = this.shadowRoot;
    if (!root.querySelector("[data-page]")) {
      root.innerHTML = `${panelStyles()}<main class="page" data-page></main><div data-dialog-slot></div><div class="sr-only" data-copy-status role="status"></div>`;
    }
    const page = root.querySelector("[data-page]");
    const modal = root.querySelector("[data-dialog-slot]");
    const active = root.activeElement;
    const activeKey = this._controlKey(active);
    const dialogKey = this._dialogKey();
    const previousKey = this._previousDialogKey || "";
    // A routine refresh must not replace the target of an in-progress click.
    // The click or next poll will render the latest data.
    if (background && !dialogKey && this._pagePress && !this._pagePress.signal.aborted) return;
    if (dialogKey !== previousKey) this._clearCopy();
    const sameDialog = !!dialogKey && dialogKey === previousKey;
    const body = modal.querySelector(".modal-body");
    const scroll = body?.scrollTop || 0;
    const openSections = sections || (sameDialog && this._openSections());
    const selection = active?.selectionStart == null ? null : [active.selectionStart, active.selectionEnd];
    this._previousDialogKey = dialogKey;
    const sources = this._data?.sources || [];
    const cards = sources.length ? sources.map((source) => this._card(source)).join("")
      : !this._data ? (this._refreshError ? "" : '<p role="status">Loading sources…</p>')
      : `<div class="card empty"><h2>No sources yet</h2><p>Paste JSON, send a test request or build an example to create your first entities.</p></div>`;
    this._replaceRegion(page, `
        <div class="page-head">
          <div class="page-title">
            <ha-menu-button><button data-action="menu" aria-label="Toggle sidebar">☰</button></ha-menu-button>
            <h1>HTTP Data Bridge</h1>
          </div>
          <button class="primary" data-action="add" ${this._data ? "" : "disabled"}>Add source</button>
        </div>
        ${this.constructor.needsReload ? '<p class="notice" role="status">HTTP Data Bridge was updated. Finish any edits, then <button data-action="reload-panel">Reload page</button>.</p>' : ""}
        ${this._notice ? `<p class="notice" data-notice tabindex="-1" role="status">${escapeHtml(this._notice)}</p>` : ""}
        ${this._cleanupNotice()}
        ${this._refreshError ? `<div class="error" role="alert">Could not refresh sources. ${escapeHtml(this._refreshError)} Retrying automatically. <button data-action="refresh">Retry now</button></div>` : ""}
        ${cards}
        <footer class="panel-footer">
          ${this._refreshError ? "" : `<button class="quiet" data-action="refresh">${this._loading ? "Refreshing…" : "Refresh"}</button>`}
          <button class="quiet" data-action="settings">Open integration in Home Assistant ↗</button>
        </footer>`);
    this._setMenuContext();
    page.inert = !!dialogKey;
    if (this._busy && !dialogKey) {
      // Enabling an entity runs directly on the source list.
      for (const button of page.querySelectorAll("button")) button.disabled = true;
      page.renderedHtml = null;
    }
    if (background && sameDialog && !this._view) {
      this._renderSenderLive();
      return;
    }
    // Changing a selection or format may resolve the issue without editing
    // the original input. Never clear a separate server or save error here.
    const issue = this._editor?.mappingError;
    if (issue) {
      if (this._error === issue.message && this._mappingIssue()?.message !== issue.message) this._error = "";
      if (this._error !== issue.message) this._editor.mappingError = null;
    }
    const modalHtml = this._editorModal() || this._senderModal() || this._deleteModal() || this._viewModal() || this._previewModal();
    // Sender drafts update their own DOM when edited. Polling should only
    // update readiness and request feedback, never replace the text editor.
    const senderTab = this._sender?.builder.tab;
    const replaced = !(sameDialog && dialogKey === "sender" && senderTab === this._previousSenderTab)
      && this._replaceRegion(modal, modalHtml);
    this._previousSenderTab = senderTab;
    this._renderSenderLive();
    if (replaced) this._restoreFieldError(modal);
    if (openSections && replaced) {
      for (const section of modal.querySelectorAll("details")) {
        if (openSections.has(section.dataset.section)) section.open = true;
      }
    }
    if (dialogKey && !sameDialog) {
      (modal.querySelector("[data-initial]:not(:disabled),[data-key='name'],[data-key='sample'],[data-builder-field='name']") || modal.querySelector("h2"))?.focus();
    } else if (sameDialog && replaced) {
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

const tag = "http-data-bridge-panel";
const registered = customElements.get(tag);
if (!registered) {
  customElements.define(tag, HttpDataBridgePanel);
} else if (registered.moduleUrl !== import.meta.url) {
  registered.needsReload = true;
  globalThis.dispatchEvent?.(new Event("http-data-bridge-updated"));
}
