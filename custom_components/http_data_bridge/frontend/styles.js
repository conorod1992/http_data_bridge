export function panelStyles() {
  return `<style>
    :host {
      display: block;
      --support: max(.875rem, 14px);
      --label: max(.9375rem, 15px);
      --body: max(1rem, 16px);
      font: var(--body)/1.45 var(--paper-font-body1_-_font-family, system-ui, sans-serif);
      --ink: var(--primary-text-color, #192e3c);
      --surface: var(--card-background-color, #fff);
      --border: color-mix(in srgb, var(--ink) 17%, var(--surface));
      --control: color-mix(in srgb, var(--ink) 53%, var(--surface));
      --muted: color-mix(in srgb, var(--ink) 77%, var(--surface));
      /* Keep the theme's hue, with enough ink for text on bright HA themes. */
      --accent: color-mix(in srgb, var(--primary-color, #039be5) 33%, var(--ink));
      --tint: color-mix(in srgb, var(--accent) 8%, var(--surface));
      --danger: color-mix(in srgb, #e03738 58%, var(--ink));
      --success: color-mix(in srgb, #18a46a 50%, var(--ink));
      --attention: color-mix(in srgb, #ed9200 48%, var(--ink));
      color: var(--ink);
      accent-color: var(--accent);
    }
    :host([dark]) { color-scheme: dark; }
    * { box-sizing: border-box; }
    h1, h2, h3, h4, p { margin: 0; overflow-wrap: anywhere; }
    h1 { font-size: 1.65rem; line-height: 1.25; }
    h2 { font-size: 1.25rem; line-height: 1.3; }
    h3 { font-size: 1.0625rem; }
    small, .muted, .lead { color: var(--muted); font-weight: 400; }
    small { font-size: var(--support); line-height: 1.45; }
    pre, code, .technical, .sample, .builder-json, .url input, textarea[data-key="preview"] {
      font: .9375rem/1.5 ui-monospace, SFMono-Regular, Consolas, monospace;
      overflow-wrap: anywhere;
    }
    pre { margin: 0; white-space: pre-wrap; }
    button, input, select, textarea { font: inherit; color: inherit; min-width: 0; max-width: 100%; }
    button, input, select, textarea, .choice {
      background: var(--surface);
      border: 1px solid var(--control);
      border-radius: 9px;
      min-height: 44px;
      padding: 9px 12px;
    }
    button, summary {
      cursor: pointer;
      font-size: var(--label);
      font-weight: 600;
      overflow-wrap: anywhere;
      color: var(--accent);
    }
    button { border-color: var(--border); }
    button:hover:not(:disabled), .choice:hover, .leaf-select:hover { background: var(--tint); }
    button.primary, .segmented .active, .code-tabs .active {
      background: var(--accent);
      color: var(--surface);
      border-color: transparent;
    }
    button.danger { background: var(--danger); color: var(--surface); border-color: transparent; }
    button.dangerText { color: var(--danger); }
    button:is(.primary, .danger, .active):hover:not(:disabled) {
      background: var(--ink); color: var(--surface);
    }
    button.selected, .choice:has(:checked) { border-color: var(--accent); background: var(--tint); }
    button:disabled { color: var(--muted); background: var(--surface); border-color: var(--border); cursor: not-allowed; }
    :focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
    .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
    .row, .actions, .page-head, .page-title, .draft-status, .mapping-intro, .builder-actions, .capture-actions {
      display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-width: 0;
    }
    .row, .page-head, .mapping-intro { justify-content: space-between; }
    .actions { gap: 8px; }
    ha-menu-button:not(:defined) { display: none; }

    /* Sources. Respond to the width left by the HA sidebar as well as the viewport. */
    .page { max-width: 1000px; margin: auto; padding: 22px; container-type: inline-size; }
    .page-head { margin-bottom: 20px; }
    .page-title { flex-wrap: nowrap; }
    .page-title ha-menu-button { flex: none; }
    .card {
      background: var(--surface); padding: 16px 22px 10px; margin: 14px 0;
      border-radius: 14px; border: 1px solid var(--border); overflow-wrap: anywhere;
    }
    .card-head, .source-actions, .source-extra, .more-actions, .panel-footer, .waiting {
      display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    }
    .source-extra, .more-actions, .panel-footer, .waiting { justify-content: space-between; }
    .card-head h2 { flex: 1 1 12rem; min-width: 0; }
    .source-toggle, .entity-link, .quiet { border: 0; background: transparent; padding: 6px; }
    .source-toggle {
      color: var(--ink); font: inherit; display: flex; align-items: center; gap: 8px; text-align: start;
      margin-inline-start: -6px;
    }
    .source-toggle span:first-child { color: var(--muted); font-size: var(--label); }
    .source-meta, .panel-footer button { color: var(--muted); font-size: var(--support); }
    .source-meta { margin: 0 0 8px; display: flex; flex-wrap: wrap; column-gap: 1em; overflow: hidden; }
    /* Clip the separator at the start of each new line. */
    .source-meta span { position: relative; }
    .source-meta span::before { content: "·"; position: absolute; inset-inline-start: -.65em; }
    .card-body { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; }
    .card-body>.warning { margin-block: 0; }
    .waiting { background: var(--tint); padding: 10px 12px; border-radius: 8px; }
    .waiting span { flex: 1 1 13rem; }
    .status { padding: 4px 11px; border-radius: 999px; font-size: var(--support); font-weight: 600; }
    .status.neutral { background: var(--tint); }
    .status.healthy { color: var(--success); background: color-mix(in srgb, var(--success) 10%, var(--surface)); }
    .status.attention { color: var(--attention); background: color-mix(in srgb, var(--attention) 10%, var(--surface)); }
    .readings { width: 100%; border-collapse: collapse; table-layout: fixed; }
    .readings td { padding: 6px 0; border-top: 1px solid var(--border); overflow-wrap: anywhere; }
    .readings tr td:first-child { width: 60%; padding-inline-end: 10px; }
    .readings td:last-child { text-align: end; font-variant-numeric: tabular-nums; font-weight: 600; font-size: 1.075rem; }
    .unit { font-weight: 400; margin-inline-start: .2em; }
    .entity-link {
      display: block; text-align: start; font-size: var(--body); font-weight: 500; margin-inline-start: -6px;
      text-decoration: underline; text-underline-offset: 3px; text-decoration-color: var(--border);
    }
    .field-meta { display: grid; gap: 2px; margin-block: 4px 8px; }
    .field-meta code { user-select: all; }
    .field-meta button { justify-self: start; font-size: var(--support); margin-inline-start: -6px; }
    .field-note { display: block; margin-bottom: 6px; }
    .caution { color: var(--attention); }
    .source-actions { border-top: 1px solid var(--border); padding-top: 14px; }
    .source-actions [data-action="edit"] { background: var(--tint); }
    .source-actions [data-action="edit"]:hover { border-color: var(--accent); }
    .source-extra { gap: 2px; }
    .source-extra [data-action="more"]::after { content: " ▾"; }
    .source-extra [data-action="more"][aria-expanded=true]::after { content: " ▴"; }
    .source-extra button { font-size: var(--support); }
    .more-actions { padding: 8px 0; border-top: 1px solid var(--border); }
    .more-actions small { flex: 1 1 16rem; }
    .empty { padding: 32px; text-align: center; color: var(--muted); }
    .empty h2 { margin-bottom: 8px; color: var(--ink); }
    @container (max-width: 610px) {
      .card { padding: 12px 14px 6px; }
      .source-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; align-items: stretch; }
      .source-actions button { padding: 8px 4px; font-size: var(--support); }
      .source-extra button { padding-inline: 3px; }
      .panel-footer { gap: 2px; }
      .card-head { gap: 4px; }
      .card-head h2 { flex-basis: 10rem; font-size: 1.125rem; }
      .readings tr td:first-child { width: 60%; }
      .readings td:last-child button { font-size: var(--support); padding-inline: 6px; }
      .page-head { gap: 8px; margin-bottom: 10px; }
      .page-title { gap: 4px; }
    }
    @container (max-width: 410px) {
      .page-head { flex-wrap: nowrap; }
      .page-title h1 { font-size: 1.1rem; }
      .page-head .primary { flex: none; max-width: 42%; padding-inline: 9px; font-size: var(--support); }
      .page-title ha-menu-button { margin-inline-start: -4px; }
    }
    /* Forms and dialogs */
    input, select, textarea { width: 100%; font-weight: 400; }
    input:is([type=checkbox],[type=radio]) {
      width: 18px; height: 18px; min-height: 0; flex: none; margin: 3px 0 0; padding: 0;
    }
    textarea { resize: vertical; }
    fieldset { margin: 0; padding: 0; border: 0; min-width: 0; }
    legend { padding: 0 0 6px; font-weight: 600; }
    .form, .mapping-step, .tree, .options, .field-help, .builder-content, .advanced-body {
      display: grid; gap: 16px; grid-template-columns: minmax(0, 1fr);
    }
    .options, .field-help { gap: 6px; }
    .form>label:not(.check), .mapping-editor>label:not(.check), .sender-example label, .mapping-step>label, .field-help>label {
      display: grid; gap: 6px; font-weight: 600;
    }
    .check, .choice, .leaf-select { display: flex; gap: 10px; align-items: flex-start; cursor: pointer; }
    .check { padding-block: 6px; }
    .choice { border-color: var(--border); padding-block: 10px; }
    .indented { display: block; padding-inline-start: 28px; }
    .sample, .builder-json { min-height: 200px; }
    summary { padding: 11px 0; }
    .settings-section { border-top: 1px solid var(--border); }
    .settings-section .form, .review-settings { margin-bottom: 16px; }
    .review-settings small { display: block; margin-top: 3px; }
    .overlay {
      position: fixed; inset: 0; background: rgb(0 0 0 / 48%); z-index: 100;
      display: flex; align-items: center; justify-content: center; padding: 20px;
    }
    .modal, .confirm {
      background: var(--surface); color: var(--ink); border: 1px solid var(--border);
      border-radius: 16px; width: min(840px, 100%); max-height: calc(100dvh - 40px);
      box-shadow: 0 16px 50px rgb(0 0 0 / 25%); overflow-wrap: anywhere;
    }
    .modal { display: flex; flex-direction: column; overflow: auto; overscroll-behavior: contain; }
    .modal.large { width: min(960px, 100%); }
    .modal.compact { width: min(600px, 100%); }
    .modal.small, .confirm { width: min(460px, 100%); }
    .confirm { padding: 20px; max-width: calc(100% - 24px); }
    .confirm p { margin: 12px 0 20px; }
    .confirm::backdrop { background: rgb(0 0 0 / 48%); }
    .modal-head, .modal-footer {
      padding: 12px 20px; display: flex; align-items: center; justify-content: space-between; gap: 12px;
    }
    .modal-head { border-bottom: 1px solid var(--border); }
    .modal-footer { border-top: 1px solid var(--border); }
    .modal-head h2:focus { outline: none; }
    /* Leave room for the form even with long JSON paths and source names. */
    .modal-head>div { min-width: 0; }
    .modal-head small, .modal-head .value-title {
      display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden;
    }
    .modal-head button { flex-shrink: 0; border: 0; }
    .modal-body { padding: 20px; overflow: auto; min-height: min(8rem, 38dvh); }
    .modal-body>p, .modal-body>label, .modal-body>pre { display: block; margin-bottom: 12px; }
    .modal-body textarea[data-key="preview"] { display: block; margin: 8px 0; }
    [data-preview-result]:not(:empty) { margin-top: 20px; }
    .preview-list { list-style: none; margin: 8px 0; padding: 0; }
    .preview-list li {
      display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 3fr);
      gap: 12px; padding: 14px 0; border-top: 1px solid var(--border);
    }
    .sender-form [data-sender-notice]:empty { display: none; }
    .sender-example [data-sender-edit] textarea { margin-block: 6px; }
    .sender-example [data-sender-description] { font-size: var(--label); }
    [data-preview-result] small, .review-list small, .entity-heading small { display: block; margin-top: 3px; }
    .draft-status { margin-bottom: 14px; }
    .draft-status small { flex: 1 1 11rem; }
    .draft-status button { font-size: var(--support); padding: 6px 10px; }
    .error, .inline-error, .observation, .notice, .warning {
      display: grid; gap: 4px; border-inline-start: 4px solid var(--accent);
      border-radius: 6px; padding: 10px 14px; background: var(--tint); overflow-wrap: anywhere;
    }
    [hidden] { display: none !important; }
    .error, .inline-error {
      color: var(--danger); border-color: currentColor;
      background: color-mix(in srgb, var(--danger) 5%, var(--surface)); margin-block: 12px;
    }
    .modal>.error { margin: 12px 20px 0; max-height: 22dvh; overflow: auto; }
    .notice, .warning { margin-block: 12px; }
    .observation ul { margin: 4px 0; padding-inline-start: 20px; }
    .problem, .warning, .notice[role="alert"] {
      color: var(--attention); border-color: currentColor;
      background: color-mix(in srgb, var(--attention) 6%, var(--surface));
    }
    .observation.received { border-color: var(--success); }
    .url { display: flex; gap: 8px; margin: 6px 0; }
    .url input { flex: 1; min-width: 0; }
    .capture-status { display: flex; gap: 12px; padding: 14px; border-radius: 10px; background: var(--tint); }
    .capture-status>div, .attribute-option span { display: grid; gap: 4px; }
    .pulse { width: 10px; height: 10px; flex: none; border-radius: 50%; background: var(--accent); margin-top: 6px; }

    /* Mapping tree, review and examples */
    .mapping-intro, .container-head { align-items: flex-start; }
    .mapping-intro>div { flex: 1 1 15rem; }
    .selection-summary, .info-box, .request-preview { background: var(--tint); padding: 10px 12px; border-radius: 8px; }
    .tree { gap: 10px; }
    .builder>h3 { padding: 14px 16px 0; }
    .tree-node, .builder { border: 1px solid var(--border); border-radius: 10px; background: var(--surface); }
    .leaf-select { padding: 13px 14px; border-radius: 10px; }
    .leaf-select span, .container-title span, .builder-toggle span:first-child, .info-box {
      display: grid; grid-template-columns: minmax(0, 1fr); gap: 3px; min-width: 0;
    }
    .leaf-select span { flex: 1; }
    .leaf-node>button { margin: 0 12px 12px; }
    .selected-node { border-color: var(--accent); }
    .container-head { display: flex; gap: 6px; padding: 8px; flex-wrap: wrap; }
    .container-title { flex: 1; display: flex; gap: 10px; border: 0; padding: 5px; text-align: start; }
    .children { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; padding: 0 10px 10px 28px; }
    /* Stop both padding and borders accumulating in deeply nested JSON. */
    .container-node.depth-5 { border-inline: 0; border-radius: 0; }
    .depth-5>.children { padding-inline: 0; }
    .empty-child { padding: 12px; color: var(--muted); }
    .mapping-editor {
      display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; padding: 14px;
      border-top: 1px solid var(--border); background: color-mix(in srgb, var(--accent) 4%, var(--surface));
      border-radius: 0 0 10px 10px; align-items: start;
    }
    .mapping-editor .check, .mapping-editor .info-box, .mapping-editor>small { grid-column: 1/-1; }
    .structured-editor { grid-template-columns: minmax(0, 1fr); }
    .advanced { border-top: 1px solid var(--border); }
    .advanced-body { padding-top: 8px; gap: 12px; }
    .advanced-body p, .builder-content p { color: var(--muted); }
    .mapping-list .row { padding-block: 8px; border-bottom: 1px solid var(--border); }
    .review-list {
      display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px 12px;
      container-type: inline-size; margin: 0; padding: 0; list-style: none;
    }
    .review-list li {
      display: grid; grid-column: 1/-1; grid-template-columns: subgrid; align-items: start;
      padding-block: 12px; border-top: 1px solid var(--border);
    }
    @container (max-width: 17em) {
      .review-list li { grid-template-columns: minmax(0, 1fr); gap: 4px; }
    }
    .entity-heading {
      width: 100%; padding: 12px 14px; display: flex; gap: 10px;
      text-align: start; border: 0; align-items: baseline; font-weight: 400;
    }
    .entity-heading b { color: var(--ink); }
    .entity-heading[aria-expanded=true] { background: var(--tint); }
    .builder-toggle { width: 100%; border: 0; padding: 14px; text-align: start; display: flex; justify-content: space-between; }
    .builder-content { padding: 16px; }
    .builder-labels, .builder-row {
      display: grid; grid-template-columns: 1.1fr .8fr 1.1fr 44px; gap: 8px; align-items: center;
    }
    .builder-labels { font-size: var(--support); color: var(--muted); padding: 0 2px; }
    .icon-button { padding: 8px; font-size: 18px; }
    .sender-example { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
    .segmented, .code-tabs { display: flex; gap: 6px; flex-wrap: wrap; }
    @media (max-width: 440px) {
      .code-tabs { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .sender-example>.actions { display: grid; grid-template-columns: minmax(0, 1fr); }
    }
    .segmented button, .code-tabs button { border-radius: 999px; padding: 7px 11px; }
    .request-preview pre { margin-top: 6px; max-height: 220px; overflow: auto; }
    .code-box { background: #152431; color: #f5f8fe; border-radius: 9px; padding: 14px; }
    .code-box pre { max-height: 250px; overflow: auto; }
    .code-box pre:focus-visible { outline-color: #9bdfff; }
    .code-placeholder { padding: 16px; border: 1px dashed var(--border); border-radius: 8px; color: var(--muted); }
    .modal-body * { min-width: 0; overflow-wrap: anywhere; }
    @media(max-width:870px) {
      ha-menu-button:not(:defined) { display: block; }
      h1 { font-size: 1.3rem; }
      .container-title { flex-basis: 100%; }
    }
    @media(max-width:700px) {
      .page { padding: 12px; }
      .row, .mapping-intro { align-items: stretch; flex-direction: column; }
      .mapping-intro>div { flex: auto; }
      .url { display: grid; grid-template-columns: minmax(0, 1fr); }
      .modal { max-height: calc(100dvh - 16px); }
      .overlay { padding: 8px; }
      .modal-head, .modal-footer { padding: 9px 14px; }
      .modal-body { padding: 14px; }
      .preview-list li { grid-template-columns: minmax(0, 1fr); gap: 6px; }
      .mapping-list .row { align-items: flex-start; }
      .mapping-editor { grid-template-columns: minmax(0, 1fr); }
      .container-head>.secondary { margin-inline-start: 20px; }
      .children { padding-inline: 5px; }
      .builder-labels { display: none; }
      .builder-row { grid-template-columns: 1fr 1fr 44px; }
      .builder-row>input:first-child { grid-column: 1/-1; }
      .builder-row>select { grid-column: 1; }
      .builder-row>input:not(:first-child), .builder-row>select+select { grid-column: 2; }
      .builder-row>.icon-button { grid-column: 3; grid-row: 2; }
    }
  </style>`;
}
