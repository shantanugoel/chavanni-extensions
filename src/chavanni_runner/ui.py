"""Single-page local UI for chavanni-runner (inline, no external assets)."""

from __future__ import annotations

UI_HTML = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chavanni Runner</title>
<style nonce="__NONCE__">
:root { color-scheme: light dark; --bg:#f7f6f3; --card:#ffffff; --ink:#1f2933; --muted:#5f6b76; --line:#d8d4cc; --accent:#315c8a; --accent-ink:#fff; --ok:#1f6b47; --ok-bg:#e8f4ee; --warn:#8a5a12; --warn-bg:#fbf1dd; --err:#a12a2a; --err-bg:#f8e5e5; --mono:ui-monospace,SFMono-Regular,Menlo,monospace; }
@media (prefers-color-scheme: dark) { :root { --bg:#12161a; --card:#1b2127; --ink:#e8edf2; --muted:#a2adb7; --line:#303a44; --accent:#7eb3e6; --accent-ink:#102131; --ok:#82d3aa; --ok-bg:#173127; --warn:#e8bd72; --warn-bg:#33280f; --err:#ef9d9d; --err-bg:#351b1b; } }
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin:0; background:var(--bg); color:var(--ink); font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; }
header { padding:16px 20px; border-bottom:1px solid var(--line); background:var(--card); display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:space-between; }
h1 { font-size:18px; margin:0; }
h2 { font-size:16px; margin:0 0 8px; }
h3 { font-size:14px; margin:0 0 4px; }
p { margin:0 0 8px; }
main { max-width:1120px; margin:0 auto; padding:18px 16px 60px; }
nav { display:flex; gap:6px; flex-wrap:wrap; margin-bottom:14px; }
button, select, input, textarea { font:inherit; color:inherit; }
button { cursor:pointer; border:1px solid var(--line); border-radius:6px; background:var(--card); padding:6px 10px; }
button.primary { background:var(--accent); color:var(--accent-ink); border-color:var(--accent); font-weight:600; }
button.danger { color:var(--err); border-color:var(--err); }
button:disabled { opacity:.5; cursor:not-allowed; }
.tab.active { font-weight:700; border-color:var(--accent); }
input, select, textarea { background:var(--card); border:1px solid var(--line); border-radius:6px; padding:6px 8px; width:100%; }
label { display:block; font-size:12px; color:var(--muted); margin-bottom:8px; }
label span { display:block; margin-bottom:3px; font-weight:600; color:var(--ink); }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px; margin-bottom:10px; }
.row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between; }
.stack { display:grid; gap:8px; }
.grid2 { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:10px; }
.badge { display:inline-block; border:1px solid var(--line); border-radius:999px; padding:2px 8px; font-size:11px; font-weight:600; white-space:nowrap; }
.ok { color:var(--ok); background:var(--ok-bg); border-color:var(--ok); }
.warn { color:var(--warn); background:var(--warn-bg); border-color:var(--warn); }
.err { color:var(--err); background:var(--err-bg); border-color:var(--err); }
.muted { color:var(--muted); font-size:12px; }
.mono { font-family:var(--mono); font-size:12px; }
pre { background:var(--bg); border:1px solid var(--line); border-radius:6px; padding:8px; overflow:auto; max-height:260px; white-space:pre-wrap; word-break:break-word; font-family:var(--mono); font-size:12px; }
details { margin:8px 0; }
summary { cursor:pointer; font-weight:600; }
.error-banner { background:var(--err-bg); color:var(--err); border:1px solid var(--err); padding:8px 10px; border-radius:6px; margin-bottom:10px; white-space:pre-wrap; }
.notice { background:var(--ok-bg); color:var(--ok); border:1px solid var(--ok); padding:8px 10px; border-radius:6px; margin-bottom:10px; }
.pill-row { display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
.form-actions { display:flex; gap:8px; flex-wrap:wrap; margin-top:8px; }
.modal-card { border-color:var(--accent); }
code { font-family:var(--mono); font-size:12px; }
.row-start { justify-content: flex-start; }
.login-card { max-width: 520px; margin: 40px auto; }
.mt4 { margin-top: 4px; }
.mt6 { margin-top: 6px; }
.mt10 { margin-top: 10px; }
.mb10 { margin-bottom: 10px; }
.check-row { display: flex; gap: 8px; align-items: center; margin-top: 8px; }
.check-row input { width: auto; }
.check-row span { margin: 0; }
.edit-card { margin-top: 10px; border-color: var(--accent); }
@media (max-width: 620px) { header { padding:12px; } main { padding:12px 10px 40px; } }
</style>
</head>
<body>
<header>
  <div><h1>Chavanni Runner</h1><div class="muted" id="summary">Local extension runner</div></div>
  <div class="row row-start">
    <span class="muted" id="conn-badge"></span>
    <button type="button" id="refresh-btn">Refresh</button>
  </div>
</header>
<main>
  <div id="login" hidden class="card stack login-card">
    <h2>Open Chavanni Runner</h2>
    <p class="muted">Paste the runner API token from <code>~/.config/chavanni-runner/api_token</code> (or open the authorized URL printed by <code>chavanni-runner serve</code>).</p>
    <label><span>Runner token</span><input id="login-token" type="password" autocomplete="off"></label>
    <div><button type="button" class="primary" id="login-btn">Open</button></div>
    <div id="login-error" class="error-banner" hidden></div>
  </div>
  <div id="app" hidden>
    <div id="error" class="error-banner" hidden></div>
    <div id="notice" class="notice" hidden></div>
    <nav id="tabs">
      <button type="button" class="tab" data-tab="instances">Instances</button>
      <button type="button" class="tab" data-tab="plugins">Plugins</button>
      <button type="button" class="tab" data-tab="marketplaces">Marketplaces</button>
    </nav>
    <div id="content"></div>
  </div>
</main>
<script nonce="__NONCE__">
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const TOKEN_KEY = "chavanniRunnerToken";
  let token = "";
  let state = {
    tab: "instances",
    instances: [],
    plugins: [],
    installed: [],
    marketplaces: [],
    status: null,
    editingId: null,
    editDraft: null,
    logId: null,
    logText: "",
    showAdd: false,
    addDraft: null,
    notice: "",
    error: "",
    busy: false,
    runArgs: {},
  };
  let noticeTimer = null;

  function setNotice(msg) {
    state.notice = msg || "";
    if (noticeTimer) clearTimeout(noticeTimer);
    if (msg) noticeTimer = setTimeout(() => { state.notice = ""; renderNotice(); }, 4000);
    renderNotice();
  }
  function renderNotice() {
    const n = $("notice");
    n.hidden = !state.notice;
    n.textContent = state.notice || "";
    const e = $("error");
    e.hidden = !state.error;
    e.textContent = state.error || "";
  }
  function showLogin(error) {
    $("app").hidden = true;
    $("login").hidden = false;
    $("login-error").hidden = !error;
    $("login-error").textContent = error || "";
    $("login-token").focus();
  }
  function storeToken(value) {
    token = (value || "").trim();
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  }
  async function api(path, options) {
    const opts = Object.assign({ method: options && options.method || "GET" }, options || {});
    const headers = Object.assign({}, opts.headers || {}, { Authorization: "Bearer " + token });
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    opts.headers = headers;
    if (opts.body !== undefined) opts.body = JSON.stringify(opts.body);
    const res = await fetch(path, opts);
    let data = null;
    try { data = await res.json(); } catch (_) { data = null; }
    if (res.status === 401) {
      storeToken("");
      showLogin("Runner token is missing or invalid.");
      throw new Error("Unauthorized");
    }
    if (!res.ok) {
      const msg = data && (data.error || data.detail) ? (data.error || data.detail) : ("Request failed (" + res.status + ")");
      throw new Error(String(msg));
    }
    return data;
  }
  async function run(fn) {
    if (state.busy) return;
    state.busy = true;
    state.error = "";
    renderError();
    try { await fn(); }
    catch (err) { if (String(err && err.message) !== "Unauthorized") { state.error = String(err && err.message || err); } }
    finally { state.busy = false; renderError(); }
  }
  function renderError() {
    $("error").hidden = !state.error;
    $("error").textContent = state.error || "";
  }
  function statusBadge(status) {
    const cls = status === "running" ? "ok" : (status === "backoff" || status === "failed" || status === "crash_loop" ? "err" : (status === "exited" ? "warn" : ""));
    return '<span class="badge ' + cls + '">' + esc(status || "stopped") + '</span>';
  }
  function pluginFor(id) {
    return state.plugins.find((p) => p.id === id) || null;
  }
  function selectedPlugin() {
    const id = state.addDraft && state.addDraft.plugin_id;
    return (state.installed || []).find((p) => p.id === id) || null;
  }
  async function refreshCore() {
    const [statusRes, instRes, plugRes, mktRes] = await Promise.all([
      api("/api/status"), api("/api/instances"), api("/api/plugins"), api("/api/marketplaces"),
    ]);
    state.status = statusRes;
    state.instances = instRes.instances || [];
    state.plugins = plugRes.available || [];
    state.installed = plugRes.installed || [];
    state.marketplaces = mktRes.marketplaces || [];
  }
  async function loadAll() {
    await run(async () => { await refreshCore(); render(); });
  }
  async function poll() {
    if (!token || document.hidden) return;
    if (state.busy) return;
    if (state.showAdd || state.editingId !== null) return;
    const activeEl = document.activeElement;
    if (activeEl && ["INPUT", "TEXTAREA", "SELECT"].includes(activeEl.tagName)) return;
    if (state.tab === "marketplaces" && state.mktDraft && (state.mktDraft.name || state.mktDraft.source)) return;
    try {
      await refreshCore();
      if (state.logId !== null) await refreshLogs(false);
      render();
    } catch (_) { /* login/error handled by api */ }
  }
  function renderLogin() {
    if (!token) { showLogin(""); return; }
    $("login").hidden = true;
    $("app").hidden = false;
  }
  function renderTabs() {
    document.querySelectorAll("#tabs .tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === state.tab);
    });
  }
  function renderSummary() {
    const s = state.status || {};
    $("summary").textContent = s.version
      ? ("v" + s.version + " · " + (s.instances || 0) + " instance(s), " + (s.running || 0) + " running · " +
         (s.plugins_installed || 0) + " plugin(s) installed · " + (s.marketplaces || 0) + " marketplace(s)")
      : "Local extension runner";
    $("conn-badge").textContent = "localhost";
  }
  function renderInstances() {
    const addForm = state.showAdd ? renderAddForm() : "";
    const cards = state.instances.map((inst) => {
      const rt = inst.runtime || {};
      const editing = state.editingId === inst.id;
      const isTool = inst.plugin_mode === "tool";
      const status = rt.status || "stopped";
      const canStart = !isTool || status === "stopped" || status === "exited" || status === "failed";
      const details = [
        "plugin " + inst.plugin_id + " v" + inst.plugin_version + " (" + inst.plugin_mode + ")",
        "extension id " + inst.extension_id,
        "Chavanni " + inst.chavanni_url,
      ].join(" · ");
      let runtimeLine = "";
      if (rt.pid) runtimeLine = "pid " + rt.pid + (rt.uptime_seconds != null ? " · up " + rt.uptime_seconds + "s" : "");
      if (rt.restarts) runtimeLine += (runtimeLine ? " · " : "") + rt.restarts + " restart(s)";
      if (rt.next_restart_seconds != null) runtimeLine += " · next restart in " + rt.next_restart_seconds + "s";
      if (rt.error) runtimeLine += " · " + rt.error;
      if (!isTool && inst.desired_state === "running" && status !== "running") runtimeLine += " · desired running";
      return '<article class="card" data-instance="' + esc(inst.id) + '">' +
        '<div class="row"><div><h3>' + esc(inst.name) + ' ' + statusBadge(status) + '</h3>' +
        '<div class="muted">' + esc(inst.id) + ' · ' + esc(details) + '</div>' +
        (runtimeLine ? '<div class="muted">' + esc(runtimeLine) + '</div>' : '') +
        (isTool ? '<div class="mt6"><input type="text" data-run-args-id="' + esc(inst.id) + '" placeholder="arguments (relative to working folder, or absolute)" value="' + esc(state.runArgs[inst.id] || "") + '" aria-label="Run arguments for ' + esc(inst.id) + '"></div>' : '') +
        '</div><div class="pill-row">' +
        (canStart ? '<button type="button" data-action="start" data-id="' + esc(inst.id) + '">' + (isTool ? "Run once" : "Start") + '</button>' : '') +
        (status === "running" || status === "backoff" || status === "crash_loop" ? '<button type="button" data-action="stop" data-id="' + esc(inst.id) + '">Stop</button>' : '') +
        (!isTool ? '<button type="button" data-action="restart" data-id="' + esc(inst.id) + '">Restart</button>' : '') +
        '<button type="button" data-action="logs" data-id="' + esc(inst.id) + '">Logs</button>' +
        '<button type="button" data-action="edit" data-id="' + esc(inst.id) + '">Configure</button>' +
        '<button type="button" class="danger" data-action="remove" data-id="' + esc(inst.id) + '">Remove</button>' +
        '</div></div>' +
        (isTool && inst.plugin_usage ? '<div class="muted mt6">CLI tool: <code>' + esc(inst.plugin_usage) + '</code></div>' : '') +
        (editing ? renderEditForm(inst) : '') +
        (state.logId === inst.id ? '<div class="mt10"><div class="row"><strong>Logs · ' + esc(inst.id) + '</strong><button type="button" data-action="close-logs">Close logs</button></div><pre>' + esc(state.logText) + '</pre></div>' : '') +
        '</article>';
    }).join("");
    const noInstances = state.instances.length === 0 ? '<div class="card muted">No instances yet. Install a plugin and create an instance to connect it to Chavanni.</div>' : "";
    return '<div class="row mb10"><h2>Instances</h2><button type="button" class="primary" data-action="toggle-add">' + (state.showAdd ? "Close add form" : "Add instance") + '</button></div>' +
      addForm + noInstances + cards;
  }
  function envFieldsHtml(plugin, editMode, envSet) {
    const keys = (plugin && plugin.env) || [];
    if (!keys.length) return '<p class="muted">This plugin declares no local secret environment variables.</p>';
    return '<div class="grid2">' + keys.map((key) => {
      const placeholder = editMode
        ? ((envSet && envSet[key]) ? "currently set — leave blank to keep" : "not set — leave blank to keep unset")
        : key;
      return '<label><span>' + esc(key) + (editMode && envSet && envSet[key] ? ' <em class="muted">set</em>' : '') + '</span><input type="password" autocomplete="off" data-env-key="' + esc(key) + '" data-env-scope="' + (editMode ? "edit" : "add") + '" placeholder="' + esc(placeholder) + '"></label>';
    }).join("") + '</div>';
  }
  function renderAddForm() {
    const draft = state.addDraft || (state.addDraft = { name: "", plugin_id: "", chavanni_url: "http://127.0.0.1:8765", extension_id: "", token: "", env: {}, workdir: "", start: true });
    const plugins = state.installed || [];
    const options = ['<option value="">Choose an installed plugin…</option>'].concat(plugins.map((p) => '<option value="' + esc(p.id) + '"' + (draft.plugin_id === p.id ? ' selected' : '') + '>' + esc(p.name + " " + p.version + " (" + p.mode + ")") + '</option>')).join("");
    const plugin = selectedPlugin();
    const manifest = plugin ? (plugin.manifest_toml || "") : "";
    const pluginNote = plugin && plugin.mode === "tool" && plugin.usage ? '<p class="muted">CLI tool usage: <code>' + esc(plugin.usage) + '</code></p>' : "";
    return '<section class="card modal-card" id="add-instance-form"><h2>Add instance</h2>' +
      '<div class="grid2"><label><span>Instance name</span><input data-add-field="name" value="' + esc(draft.name) + '" placeholder="e.g. Mail fetcher · Home Gmail"></label>' +
      '<label><span>Installed plugin</span><select data-add-field="plugin_id">' + options + '</select></label></div>' + pluginNote +
      '<div class="grid2"><label><span>Chavanni URL</span><input data-add-field="chavanni_url" value="' + esc(draft.chavanni_url) + '" placeholder="http://127.0.0.1:8765"></label>' +
      '<label><span>Extension ID (from Connections)</span><input data-add-field="extension_id" value="' + esc(draft.extension_id) + '" placeholder="mail-fetcher or mail-fetcher-2"></label></div>' +
      '<label><span>Extension token (shown once in Chavanni Connections)</span><input type="password" autocomplete="off" data-add-field="token"></label>' +
      (plugin && manifest ? '<details><summary>Manifest to paste in Chavanni → Settings → Connections</summary><p class="muted">In Chavanni open Settings → Connections → Add connection, paste this manifest, approve scopes, copy the token and extension ID back here.</p><pre id="add-manifest">' + esc(manifest) + '</pre><div class="form-actions"><button type="button" data-action="copy-manifest" data-scope="add">Copy manifest</button><button type="button" data-action="copy-toml" data-scope="add">Copy TOML</button></div></details>' : '') +
      (plugin && plugin.mode === "tool" ? '<label><span>Working folder for tool (optional; absolute path, defaults to home)</span><input data-add-field="workdir" value="' + esc(draft.workdir || "") + '" placeholder="/home/you/statements"></label>' : '') +
      envFieldsHtml(plugin, false, null) +
      (plugin && plugin.mode === "tool" ? '' : '<label class="check-row"><input type="checkbox" data-add-field="start"' + (draft.start ? ' checked' : '') + '><span>Start automatically after creating (service plugins)</span></label>') +
      '<div class="form-actions"><button type="button" class="primary" data-action="create-instance">Create instance</button><button type="button" data-action="toggle-add">Cancel</button></div></section>';
  }
  function renderEditForm(inst) {
    const draft = state.editDraft || {};
    const manifest = inst.manifest_toml || "";
    const envKeys = inst.declared_env || [];
    const pluginForEnv = { env: envKeys };
    return '<div class="card edit-card"><h3>Configure ' + esc(inst.name) + '</h3>' +
      '<div class="row"><div class="muted">manifest: <code>' + esc(inst.plugin_name || inst.plugin_id) + '</code> · version ' + esc(inst.plugin_version) + '</div><button type="button" data-action="edit-close">Close</button></div>' +
      '<div class="grid2"><label><span>Name</span><input data-edit-field="name" value="' + esc(draft.name ?? inst.name) + '"></label>' +
      '<label><span>Chavanni URL</span><input data-edit-field="chavanni_url" value="' + esc(draft.chavanni_url ?? inst.chavanni_url) + '"></label>' +
      '<label><span>Extension ID</span><input data-edit-field="extension_id" value="' + esc(draft.extension_id ?? inst.extension_id) + '"></label>' +
      '<label><span>Replace token (' + (inst.has_token ? 'currently set' : 'not set') + ' — leave blank to keep)</span><input type="password" autocomplete="off" data-edit-field="token" value=""></label>' +
      (inst.plugin_mode === "tool" ? '<label><span>Working folder for tool (optional; absolute path, blank uses home)</span><input data-edit-field="workdir" value="' + esc(draft.workdir || "") + '" placeholder="/home/you/statements"></label>' : '') +
      '</div>' +
      '<p class="muted">Local secrets are never returned by the API or pre-filled in the UI. Leave a secret field blank to keep the existing value.</p>' +
      envFieldsHtml(pluginForEnv, true, inst.env_set) +
      '<details><summary>Manifest &amp; setup</summary><pre>' + esc(manifest) + '</pre><div class="form-actions"><button type="button" data-action="copy-manifest" data-scope="edit">Copy manifest</button><button type="button" data-action="copy-toml" data-scope="edit">Copy TOML</button></div></details>' +
      '<div class="form-actions"><button type="button" class="primary" data-action="save-instance" data-id="' + esc(inst.id) + '">Save</button><button type="button" data-action="edit-close">Cancel</button></div></div>';
  }
  function renderPlugins() {
    const rows = state.plugins.map((p) => {
      const hasInstalled = !!p.installed_version;
      const mark = p.installed ? '<span class="badge ok">installed</span>' : (hasInstalled ? '<span class="badge warn">installed ' + esc(p.installed_version) + ' · upgrade available</span>' : '<span class="badge">not installed</span>');
      const trustNote = p.bundled ? '<span class="badge ok">bundled first-party</span>' : '<span class="badge warn">third-party marketplace</span>';
      return '<article class="card"><div class="row"><div><h3>' + esc(p.name) + ' <span class="mono muted">' + esc(p.id) + ' v' + esc(p.version) + '</span> ' + mark + '</h3>' +
        '<div class="muted">' + esc(p.description || '') + '</div>' +
        '<div class="pill-row mt4">' + trustNote + '<span class="badge">' + esc(p.mode) + '</span><span class="badge">' + esc(p.marketplace_title || p.marketplace) + '</span>' + (p.usage ? '<span class="muted">usage: <code>' + esc(p.usage) + '</code></span>' : '') + '</div>' +
        ((p.env || []).length ? '<div class="muted">local env: <code>' + esc((p.env || []).join(", ")) + '</code></div>' : '') +
        '</div><div class="pill-row">' +
        (!hasInstalled ? '<button type="button" class="primary" data-action="install-plugin" data-id="' + esc(p.id) + '" data-trust="' + (p.bundled ? "0" : "1") + '">Install</button>' : '') +
        (hasInstalled && p.upgrade_available ? '<button type="button" data-action="upgrade-plugin" data-id="' + esc(p.id) + '" data-trust="' + (p.bundled ? "0" : "1") + '">Upgrade</button>' : '') +
        (hasInstalled ? '<button type="button" class="danger" data-action="uninstall-plugin" data-id="' + esc(p.id) + '">Uninstall</button>' : '') +
        '</div></div></article>';
    }).join("");
    const installedEmpty = state.installed.length === 0 ? '<p class="muted">No plugins installed yet. Install one below (bundled first-party plugins are already shipped with the runner).</p>' : '<p class="muted">Installed: ' + esc(state.installed.map((p) => p.id + " " + p.version).join(", ")) + '</p>';
    return '<h2>Plugins</h2><div class="card"><h3>Installed</h3>' + installedEmpty + '</div>' + (rows || '<div class="card muted">No plugins available.</div>');
  }
  function renderMarketplaces() {
    const rows = state.marketplaces.map((m) => {
      const custom = !(m.name === "bundled");
      return '<article class="card"><div class="row"><div><h3>' + esc(m.title || m.name) + ' <span class="mono muted">' + esc(m.name) + '</span></h3>' +
        '<div class="muted">' + esc(m.description || '') + '</div>' +
        '<div class="muted">' + esc(m.kind) + ' · ' + esc(m.plugin_count) + ' plugin(s) · ' + esc(m.source) + (m.updated_at ? ' · updated ' + esc(m.updated_at) : '') + '</div></div>' +
        (custom ? '<div class="pill-row"><button type="button" data-action="update-marketplace" data-name="' + esc(m.name) + '">Update</button><button type="button" class="danger" data-action="remove-marketplace" data-name="' + esc(m.name) + '">Remove</button></div>' : '<span class="badge ok">built-in</span>') +
        '</div></article>';
    }).join("");
    const d = state.mktDraft || (state.mktDraft = { name: "", source: "" });
    return '<h2>Marketplaces</h2>' + rows +
      '<section class="card"><h3>Add custom marketplace</h3><p class="muted">A marketplace is a local folder or an https/ssh Git URL containing <code>chavanni-marketplace.json</code> and plugin folders (each with <code>chavanni-extension.toml</code> and <code>runner.json</code>).</p>' +
      '<div class="grid2"><label><span>Marketplace name</span><input data-mkt-field="name" value="' + esc(d.name) + '" placeholder="e.g. my-market"></label>' +
      '<label><span>Source (local path or https/ssh Git URL)</span><input data-mkt-field="source" value="' + esc(d.source) + '" placeholder="/path/to/market or https://github.com/you/market.git"></label></div>' +
      '<div class="form-actions"><button type="button" class="primary" data-action="add-marketplace">Add marketplace</button></div></section>';
  }
  function render() {
    renderLogin();
    if (!token) return;
    renderSummary();
    renderTabs();
    if (state.tab === "instances") $("content").innerHTML = renderInstances();
    else if (state.tab === "plugins") $("content").innerHTML = renderPlugins();
    else $("content").innerHTML = renderMarketplaces();
    renderNotice();
  }
  function syncFormDrafts() {
    // Capture typed values before re-rendering on plugin selection changes.
    const addName = document.querySelector('[data-add-field="name"]');
    if (addName && state.addDraft) state.addDraft.name = addName.value;
  }
  async function refreshLogs(renderAfter) {
    if (state.logId === null) return;
    try {
      const res = await api("/api/instances/" + encodeURIComponent(state.logId) + "/logs?lines=300");
      state.logText = res.text || "";
    } catch (err) {
      state.logText = "Could not load logs: " + (err && err.message || err);
    }
    if (renderAfter !== false) render();
  }
  async function handleAction(action, el) {
    const id = el.dataset.id || "";
    if (action === "toggle-add") {
      state.showAdd = !state.showAdd;
      if (state.showAdd) {
        state.editingId = null;
        state.logId = null;
        const installed = (state.plugins || []).filter((p) => p.installed || (state.installed || []).some((x) => x.id === p.id));
        const defaultPlugin = state.addDraft && state.addDraft.plugin_id || (installed[0] && installed[0].id) || "";
        state.addDraft = { name: "", plugin_id: defaultPlugin, chavanni_url: "http://127.0.0.1:8765", extension_id: "", token: "", env: {}, workdir: "", start: true };
      }
      render();
      return;
    }
    if (action === "create-instance") {
      await run(async () => {
        const d = state.addDraft;
        if (!d || !d.name.trim() || !d.plugin_id || !d.chavanni_url.trim() || !d.extension_id.trim() || !d.token.trim()) {
          throw new Error("Name, plugin, Chavanni URL, extension ID and token are required.");
        }
        const env = {};
        document.querySelectorAll('[data-env-scope="add"]').forEach((input) => {
          if (input.value) env[input.dataset.envKey] = input.value;
        });
        const createBody = {
          name: d.name.trim(), plugin_id: d.plugin_id, chavanni_url: d.chavanni_url.trim(),
          extension_id: d.extension_id.trim(), token: d.token.trim(), env: env,
          start: (selectedPlugin() && selectedPlugin().mode === "tool") ? false : !!d.start,
        };
        if ((d.workdir || "").trim()) createBody.workdir = d.workdir.trim();
        await api("/api/instances", { method: "POST", body: createBody });
        state.showAdd = false; state.addDraft = null;
        await refreshCore(); setNotice("Instance created."); render();
      });
      return;
    }
    if (action === "start" || action === "stop" || action === "restart") {
      await run(async () => {
        const body = {};
        const inst = state.instances.find((x) => x.id === id);
        if (action === "start" && inst && inst.plugin_mode === "tool") {
          body.arguments = state.runArgs[id] || "";
        }
        await api("/api/instances/" + encodeURIComponent(id) + "/" + action, { method: "POST", body });
        await refreshCore(); setNotice("Instance " + action + " requested."); render();
      });
      return;
    }
    if (action === "logs") {
      state.logId = state.logId === id ? null : id;
      state.editingId = null; state.showAdd = false;
      if (state.logId !== null) await run(async () => { await refreshLogs(false); render(); });
      else render();
      return;
    }
    if (action === "close-logs") { state.logId = null; render(); return; }
    if (action === "edit") {
      const inst = state.instances.find((x) => x.id === id);
      if (!inst) return;
      state.editingId = state.editingId === id ? null : id;
      state.showAdd = false; state.logId = null;
      state.editDraft = { name: inst.name, chavanni_url: inst.chavanni_url, extension_id: inst.extension_id, env: {}, workdir: inst.workdir || "" };
      render();
      return;
    }
    if (action === "edit-close") { state.editingId = null; state.editDraft = null; render(); return; }
    if (action === "save-instance") {
      await run(async () => {
        const draft = state.editDraft || {};
        const body = {
          name: draft.name, chavanni_url: draft.chavanni_url, extension_id: draft.extension_id,
        };
        const tokenField = document.querySelector('[data-edit-field="token"]');
        if (tokenField && tokenField.value.trim()) body.token = tokenField.value.trim();
        const env = {};
        let hasEnv = false;
        document.querySelectorAll('[data-env-scope="edit"]').forEach((input) => {
          if (input.value) { env[input.dataset.envKey] = input.value; hasEnv = true; }
        });
        if (hasEnv) body.env = env;
        const inst = state.instances.find((x) => x.id === id);
        if (inst && inst.plugin_mode === "tool") body.workdir = (draft.workdir || "").trim();
        await api("/api/instances/" + encodeURIComponent(id), { method: "PATCH", body: body });
        state.editingId = null; state.editDraft = null;
        await refreshCore(); setNotice("Instance saved."); render();
      });
      return;
    }
    if (action === "remove") {
      if (!window.confirm("Remove this instance? Its local secrets and logs will be deleted.")) return;
      await run(async () => {
        await api("/api/instances/" + encodeURIComponent(id), { method: "DELETE" });
        await refreshCore(); setNotice("Instance removed."); render();
      });
      return;
    }
    if (action === "install-plugin" || action === "upgrade-plugin") {
      const trust = el.dataset.trust === "1";
      if (trust && !window.confirm("This plugin comes from an external marketplace and will execute third-party code on this machine. Continue?")) return;
      await run(async () => {
        const endpoint = action === "upgrade-plugin" ? "upgrade" : "install";
        const res = await api("/api/plugins/" + encodeURIComponent(id) + "/" + endpoint, { method: "POST", body: { trust: trust, upgrade: action === "upgrade-plugin" } });
        await refreshCore();
        if (res.restart_errors && res.restart_errors.length) {
          state.error = "Plugin updated, but some running instances failed to restart: " + res.restart_errors.map((e) => e.id + ": " + e.error).join("; ");
        } else setNotice("Plugin " + (action === "upgrade-plugin" ? "upgraded" : "installed") + ".");
        render();
        renderError();
      });
      return;
    }
    if (action === "uninstall-plugin") {
      if (!window.confirm("Uninstall this plugin? Instances using it must be removed first.")) return;
      await run(async () => {
        await api("/api/plugins/" + encodeURIComponent(id), { method: "DELETE" });
        await refreshCore(); setNotice("Plugin uninstalled."); render();
      });
      return;
    }
    if (action === "add-marketplace") {
      await run(async () => {
        const d = state.mktDraft || {};
        if (!d.name || !d.source) throw new Error("Marketplace name and source are required.");
        await api("/api/marketplaces", { method: "POST", body: { name: d.name, source: d.source } });
        state.mktDraft = { name: "", source: "" };
        await refreshCore(); setNotice("Marketplace added."); render();
      });
      return;
    }
    if (action === "update-marketplace") {
      await run(async () => {
        await api("/api/marketplaces/" + encodeURIComponent(el.dataset.name) + "/update", { method: "POST", body: {} });
        await refreshCore(); setNotice("Marketplace updated."); render();
      });
      return;
    }
    if (action === "remove-marketplace") {
      if (!window.confirm("Remove this marketplace? Installed plugins must be uninstalled first.")) return;
      await run(async () => {
        await api("/api/marketplaces/" + encodeURIComponent(el.dataset.name), { method: "DELETE" });
        await refreshCore(); setNotice("Marketplace removed."); render();
      });
      return;
    }
    if (action === "copy-manifest" || action === "copy-toml") {
      const scope = el.dataset.scope;
      let text = "";
      if (scope === "add") {
        const plugin = selectedPlugin();
        text = plugin ? (plugin.manifest_toml || "") : "";
      } else {
        const inst = state.instances.find((x) => x.id === state.editingId);
        text = inst ? (inst.manifest_toml || "") : "";
      }
      if (!text) { setNotice("No manifest available to copy."); return; }
      try { await navigator.clipboard.writeText(text); setNotice("Manifest copied."); }
      catch (_) { setNotice("Could not copy automatically; select the manifest text and copy it."); }
      return;
    }
  }
  // Delegated click handling.
  document.addEventListener("click", (ev) => {
    const tabBtn = ev.target.closest("#tabs [data-tab]");
    if (tabBtn) {
      state.tab = tabBtn.dataset.tab;
      state.error = ""; state.editingId = null; state.showAdd = false; state.logId = null;
      render();
      run(async () => { await refreshCore(); render(); });
      return;
    }
    const actionBtn = ev.target.closest("[data-action]");
    if (actionBtn) {
      ev.preventDefault();
      void handleAction(actionBtn.dataset.action, actionBtn);
    }
  });
  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (t.dataset.addField && state.addDraft) {
      if (t.dataset.addField === "start") state.addDraft.start = !!t.checked;
      else state.addDraft[t.dataset.addField] = t.value;
    }
    if (t.dataset.editField && state.editDraft) state.editDraft[t.dataset.editField] = t.value;
    if (t.dataset.envScope && t.dataset.envKey) {
      const draft = t.dataset.envScope === "edit" ? state.editDraft : state.addDraft;
      if (draft) { draft.env = draft.env || {}; draft.env[t.dataset.envKey] = t.value; }
    }
    if (t.dataset.mktField && state.mktDraft) state.mktDraft[t.dataset.mktField] = t.value;
    if (t.dataset.runArgsId) state.runArgs[t.dataset.runArgsId] = t.value;
  });
  document.addEventListener("change", (ev) => {
    const t = ev.target;
    if (t.dataset.addField === "plugin_id" && state.addDraft) {
      state.addDraft.plugin_id = t.value;
      state.addDraft.env = {};
      state.addDraft.token = "";
      state.addDraft.extension_id = "";
      state.addDraft.workdir = "";
      const chosen = selectedPlugin();
      state.addDraft.start = !(chosen && chosen.mode === "tool");
      render();
    }
    if (t.dataset.addField === "start" && state.addDraft) state.addDraft.start = !!t.checked;
  });
  $("refresh-btn").addEventListener("click", () => { if (token) void loadAll(); });
  $("login-btn").addEventListener("click", () => {
    storeToken($("login-token").value);
    $("login-token").value = "";
    if (!token) { showLogin("Paste the runner token."); return; }
    $("login-error").hidden = true;
    void loadAll();
  });
  $("login-token").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("login-btn").click(); });
  // Token arrives in the URL fragment (never sent to the server); store then clean the address bar.
  (function initToken() {
    const hash = window.location.hash || "";
    const params = new URLSearchParams(hash.startsWith("#") ? hash.slice(1) : hash);
    const fromHash = params.get("token");
    const saved = sessionStorage.getItem(TOKEN_KEY) || "";
    storeToken(fromHash || saved);
    if (fromHash) {
      try { window.history.replaceState(null, "", window.location.pathname + window.location.search); } catch (_) {}
    }
    window.setInterval(poll, 3000);
    if (!token) { showLogin(""); return; }
    $("login").hidden = true; $("app").hidden = false;
    void loadAll();
  })();
})();
</script>
</body>
</html>'''
