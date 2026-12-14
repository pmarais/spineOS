"""Zero-dependency human Web Dashboard (/app) for browsing workspaces, Playbooks, status, and approvals."""

from __future__ import annotations


def render_dashboard_page() -> str:
    return r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Workspace · SpineOS</title>
<style>
  :root {
    --paper:#faf8f3; --paper2:#f2efe7; --panel:#ffffff; --line:#e3ded2; --line2:#cfc8b8;
    --ink:#1c1f26; --dim:#494e5a; --faint:#5c616e;
    --green:#1c664b; --green-deep:#154f3a; --green-soft:#e7f0eb;
    --amber:#7a5f18; --amber-soft:#f5edd8; --rose:#943535; --rose-soft:#fbeaea;
    --serif:'Iowan Old Style','Palatino Linotype',Palatino,Georgia,serif;
    --sans:-apple-system,BlinkMacSystemFont,'Segoe UI',Inter,Roboto,sans-serif;
    --mono:ui-monospace,'SF Mono',Menlo,Consolas,monospace;
  }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:var(--paper); color:var(--ink); font-family:var(--sans); line-height:1.55; font-size:15px; }
  :focus-visible { outline:3px solid var(--green); outline-offset:2px; }
  header.topbar {
    position:sticky; top:0; z-index:20; background:rgba(250,248,243,.94);
    backdrop-filter:blur(8px); border-bottom:1px solid var(--line);
    padding:12px 24px; display:flex; align-items:center; justify-content:space-between; gap:16px; flex-wrap:wrap;
  }
  .brand { display:flex; align-items:center; gap:10px; font-family:var(--mono); font-weight:700; font-size:17px; }
  .brand b { color:var(--green); }
  .badge { font-family:var(--mono); font-size:11.5px; color:var(--dim); background:var(--paper2); border:1px solid var(--line2); padding:2px 8px; border-radius:6px; font-weight:600; }
  .top-actions { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  .btn {
    display:inline-flex; align-items:center; justify-content:center; gap:6px;
    padding:8px 14px; min-height:36px; border-radius:8px; font-size:13.5px; font-weight:600;
    border:1.5px solid var(--line2); background:var(--panel); color:var(--ink); cursor:pointer;
  }
  .btn:hover { border-color:var(--green); color:var(--green-deep); }
  .btn-g { background:var(--green); color:#fff; border-color:var(--green); }
  .btn-g:hover { background:var(--green-deep); color:#fff; border-color:var(--green-deep); }
  .btn-r { color:var(--rose); border-color:rgba(148,53,53,.35); background:var(--rose-soft); }
  .btn-r:hover { border-color:var(--rose); }
  .btn-sm { padding:5px 10px; min-height:30px; font-size:12.5px; }

  /* Auth gate view */
  .auth-wrap { max-width:440px; margin:56px auto; background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:28px; box-shadow:0 8px 30px rgba(28,31,38,.05); }
  .auth-wrap h1 { font-family:var(--serif); font-size:26px; margin-bottom:6px; }
  .tabs { display:grid; grid-template-columns:1fr 1fr 1fr; gap:4px; background:var(--paper2); padding:4px; border-radius:9px; margin:16px 0; }
  .tabs button { border:none; background:transparent; padding:8px; border-radius:6px; font-size:13px; font-weight:600; color:var(--dim); cursor:pointer; }
  .tabs button[aria-pressed="true"] { background:var(--panel); color:var(--green-deep); box-shadow:0 1px 3px rgba(0,0,0,.08); }
  .field { margin-bottom:12px; }
  label { display:block; font-size:13px; font-weight:600; margin-bottom:4px; }
  input, select {
    width:100%; padding:9px 11px; font-size:14.5px; border:1.5px solid var(--line2);
    border-radius:8px; background:var(--panel); color:var(--ink);
  }

  /* Main 2-column dashboard */
  .shell { max-width:1240px; margin:0 auto; padding:22px 24px 48px; display:grid; grid-template-columns:300px 1fr; gap:22px; align-items:start; }
  @media(max-width:860px) { .shell { grid-template-columns:1fr; } }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:18px; }
  .panel + .panel { margin-top:16px; }
  .kicker { font-family:var(--mono); font-size:11.5px; text-transform:uppercase; letter-spacing:.1em; color:var(--green); font-weight:700; margin-bottom:10px; }
  .stats { display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin-top:12px; }
  .stat { background:var(--paper2); border:1px solid var(--line); border-radius:8px; padding:8px; text-align:center; }
  .stat strong { display:block; font-family:var(--mono); font-size:17px; }
  .stat span { font-size:11px; color:var(--faint); }

  .node-list { list-style:none; display:flex; flex-direction:column; gap:8px; }
  .node-item {
    width:100%; text-align:left; background:var(--paper); border:1px solid var(--line);
    border-radius:9px; padding:10px 12px; cursor:pointer; color:var(--ink);
  }
  .node-item:hover, .node-item[aria-current="true"] { border-color:var(--green); background:var(--green-soft); }
  .node-item .ntitle { font-weight:650; font-size:14px; display:flex; justify-content:space-between; gap:8px; }
  .node-item .nmeta { font-family:var(--mono); font-size:11.5px; color:var(--faint); margin-top:2px; }
  .node-item .nnext { font-size:12.5px; color:var(--dim); margin-top:4px; }

  h2.proj-title { font-family:var(--serif); font-size:28px; line-height:1.18; }
  .pill { display:inline-block; font-family:var(--mono); font-size:11.5px; padding:2px 8px; border-radius:999px; font-weight:600; }
  .pill-g { background:var(--green-soft); color:var(--green-deep); }
  .pill-a { background:var(--amber-soft); color:var(--amber); }
  .pill-r { background:var(--rose-soft); color:var(--rose); }

  .pipeline { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:8px 0 12px; }
  .stage { background:var(--green-soft); color:var(--green-deep); border:1px solid rgba(28,102,75,.25); padding:5px 11px; border-radius:8px; font-size:13px; font-weight:600; }
  .arrow { color:var(--faint); font-family:var(--mono); font-weight:700; }
  .sitrep-box {
    background:#10141d; color:#dbe4f0; border-radius:10px; padding:16px 18px;
    font-family:var(--mono); font-size:12.5px; line-height:1.68; white-space:pre-wrap; overflow-x:auto;
  }
  .card-list { display:flex; flex-direction:column; gap:10px; }
  .item-row { background:var(--paper); border:1px solid var(--line); border-radius:9px; padding:12px 14px; display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; }
  .item-row .meta { font-family:var(--mono); font-size:11.5px; color:var(--faint); }
  .item-row .summary { font-size:14px; color:var(--ink); margin-top:3px; }
  .row-actions { display:flex; gap:8px; }
  .inline-form { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; }
  .inline-form input, .inline-form select { flex:1; min-width:140px; }
  .toast { position:fixed; bottom:20px; right:20px; background:var(--ink); color:#fff; padding:10px 16px; border-radius:9px; font-size:13.5px; display:none; z-index:50; box-shadow:0 8px 24px rgba(0,0,0,.22); }
  .hidden { display:none !important; }
  .dim { color:var(--dim); font-size:14px; }
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <svg width="26" height="26" viewBox="0 0 64 64" fill="none" aria-hidden="true">
      <rect width="64" height="64" rx="14" fill="#1c664b"/>
      <rect x="30.25" y="9" width="3.5" height="46" rx="1.75" fill="#7fd0b2" fill-opacity="0.75"/>
      <rect x="19" y="9" width="30" height="8.5" rx="4.25" fill="#faf8f3"/>
      <rect x="14" y="21.5" width="27" height="8.5" rx="4.25" fill="#faf8f3"/>
      <rect x="23" y="34" width="27" height="8.5" rx="4.25" fill="#faf8f3"/>
      <rect x="15" y="46.5" width="30" height="8.5" rx="4.25" fill="#faf8f3"/>
      <circle cx="32" cy="13.25" r="1.75" fill="#1c664b"/>
      <circle cx="32" cy="25.75" r="1.75" fill="#1c664b"/>
      <circle cx="32" cy="38.25" r="1.75" fill="#1c664b"/>
      <circle cx="32" cy="50.75" r="1.75" fill="#1c664b"/>
    </svg>
    <span><b>spine</b>OS</span>
    <span class="badge">Workspace Console</span>
  </div>
  <div class="top-actions hidden" id="authed-bar">
    <span class="dim" id="who-label"></span>
    <button class="btn btn-sm" id="refresh-btn" type="button">Refresh</button>
    <button class="btn btn-sm" id="signout-btn" type="button">Sign out</button>
  </div>
</header>

<section id="auth-view" class="auth-wrap" aria-label="Sign in">
  <h1>Open your SpineOS workspace</h1>
  <p class="dim">View projects, read Playbooks, share workspaces, and approve pending decisions.</p>
  <div class="tabs" role="group" aria-label="Sign-in mode">
    <button type="button" id="m-login" aria-pressed="true">Sign in</button>
    <button type="button" id="m-reg" aria-pressed="false">Create account</button>
    <button type="button" id="m-tok" aria-pressed="false">Access code</button>
  </div>
  <form id="auth-form">
    <div id="email-fields">
      <div class="field hidden" id="f-name"><label for="a-name">Your name</label><input id="a-name" type="text" placeholder="Philip"></div>
      <div class="field"><label for="a-email">Email</label><input id="a-email" type="email" placeholder="you@example.com"></div>
      <div class="field"><label for="a-pw">Password</label><input id="a-pw" type="password" placeholder="At least 8 characters"></div>
    </div>
    <div id="tok-fields" class="hidden">
      <div class="field"><label for="a-tok">Workspace or user token (spn_ or spu_)</label><input id="a-tok" type="password" placeholder="spn_..."></div>
    </div>
    <button class="btn btn-g" style="width:100%" type="submit" id="a-submit">Sign in</button>
  </form>
  <p class="dim" id="a-err" style="color:var(--rose);margin-top:10px"></p>
</section>

<div id="dash-view" class="shell hidden">
  <aside aria-label="Workspaces and projects">
    <div class="panel" id="ws-panel">
      <div class="kicker">Workspace</div>
      <select id="ws-select" aria-label="Select workspace"></select>
      <div class="stats">
        <div class="stat"><strong id="st-gates">0</strong><span>Gates</span></div>
        <div class="stat"><strong id="st-props">0</strong><span>Proposals</span></div>
        <div class="stat"><strong id="st-stale">0</strong><span>Stale</span></div>
      </div>
      <details style="margin-top:14px">
        <summary style="cursor:pointer;font-size:13px;font-weight:600;color:var(--green-deep)">+ New workspace or share</summary>
        <form id="create-ws-form" class="inline-form">
          <input id="new-ws-id" placeholder="new-workspace-id" required>
          <button class="btn btn-g btn-sm" type="submit">Create</button>
        </form>
        <form id="share-ws-form" class="inline-form">
          <input id="share-email" type="email" placeholder="colleague@example.com" required>
          <select id="share-role"><option value="operator">operator</option><option value="owner">owner</option><option value="agent">agent</option><option value="auditor">auditor</option></select>
          <button class="btn btn-sm" type="submit">Share</button>
        </form>
      </details>
    </div>

    <div class="panel">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px">
        <div class="kicker" style="margin-bottom:0">Projects &amp; Tracks</div>
        <label style="display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--dim);margin:0;cursor:pointer">
          <input type="checkbox" id="show-done" style="width:auto"> Show done
        </label>
      </div>
      <ul class="node-list" id="node-list"></ul>
    </div>
  </aside>

  <main id="detail-pane" aria-live="polite">
    <div class="panel">
      <p class="dim">Select a project on the left to inspect its Playbook, status brief, pinned decisions, and pending approvals.</p>
    </div>
  </main>
</div>

<div class="toast" id="toast" role="status" aria-live="polite"></div>

<script>
  let token = sessionStorage.getItem('spineos_token') || '';
  let activeWorkspace = sessionStorage.getItem('spineos_ws') || '';
  let activeNodeId = '';
  let authMode = 'login';

  const $ = (id) => document.getElementById(id);
  function toast(msg) {
    const t = $('toast'); t.textContent = msg; t.style.display = 'block';
    clearTimeout(window._t); window._t = setTimeout(() => t.style.display = 'none', 3200);
  }
  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  async function api(path, opts = {}) {
    const headers = Object.assign({'Content-Type':'application/json'}, opts.headers || {});
    if (token) headers['Authorization'] = 'Bearer ' + token;
    if (activeWorkspace && token.startsWith('spu_')) headers['X-Spine-Workspace'] = activeWorkspace;
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || data.detail || ('HTTP ' + res.status));
    return data;
  }

  function setAuthMode(m) {
    authMode = m;
    $('m-login').setAttribute('aria-pressed', String(m === 'login'));
    $('m-reg').setAttribute('aria-pressed', String(m === 'register'));
    $('m-tok').setAttribute('aria-pressed', String(m === 'token'));
    $('email-fields').classList.toggle('hidden', m === 'token');
    $('tok-fields').classList.toggle('hidden', m !== 'token');
    $('f-name').classList.toggle('hidden', m !== 'register');
    $('a-submit').textContent = m === 'register' ? 'Create account' : (m === 'token' ? 'Connect with token' : 'Sign in');
    $('a-err').textContent = '';
  }
  $('m-login').onclick = () => setAuthMode('login');
  $('m-reg').onclick = () => setAuthMode('register');
  $('m-tok').onclick = () => setAuthMode('token');

  $('auth-form').onsubmit = async (e) => {
    e.preventDefault();
    $('a-err').textContent = '';
    try {
      if (authMode === 'token') {
        token = $('a-tok').value.trim();
        if (!token) throw new Error('Paste a valid spn_ or spu_ token');
      } else {
        const endpoint = authMode === 'register' ? '/v1/auth/register' : '/v1/auth/login';
        const body = { email: $('a-email').value.trim(), password: $('a-pw').value };
        if (authMode === 'register') body.display_name = $('a-name').value.trim() || null;
        const res = await api(endpoint, { method: 'POST', body: JSON.stringify(body) });
        token = res.token;
      }
      sessionStorage.setItem('spineos_token', token);
      await bootDashboard();
    } catch (err) {
      $('a-err').textContent = err.message;
    }
  };

  $('signout-btn').onclick = () => {
    sessionStorage.removeItem('spineos_token');
    sessionStorage.removeItem('spineos_ws');
    token = ''; activeWorkspace = ''; activeNodeId = '';
    $('dash-view').classList.add('hidden');
    $('authed-bar').classList.add('hidden');
    $('auth-view').classList.remove('hidden');
  };
  $('refresh-btn').onclick = () => loadWorkspace();
  $('show-done').onchange = () => loadWorkspace();

  $('ws-select').onchange = () => {
    activeWorkspace = $('ws-select').value;
    sessionStorage.setItem('spineos_ws', activeWorkspace);
    activeNodeId = '';
    loadWorkspace();
  };

  $('create-ws-form').onsubmit = async (e) => {
    e.preventDefault();
    try {
      const tid = $('new-ws-id').value.trim();
      await api('/v1/workspaces', { method: 'POST', body: JSON.stringify({ tenant_id: tid, rulepack: 'starter' }) });
      $('new-ws-id').value = '';
      activeWorkspace = tid;
      sessionStorage.setItem('spineos_ws', tid);
      toast('Created workspace ' + tid);
      await bootDashboard();
    } catch (err) { toast(err.message); }
  };

  $('share-ws-form').onsubmit = async (e) => {
    e.preventDefault();
    try {
      const email = $('share-email').value.trim();
      const role = $('share-role').value;
      const tid = activeWorkspace || window._currentTenant;
      await api('/v1/workspaces/' + encodeURIComponent(tid) + '/share', {
        method: 'POST',
        body: JSON.stringify({ email, role, allowed_roots: ['*'] }),
      });
      $('share-email').value = '';
      toast('Shared ' + tid + ' with ' + email + ' (' + role + ')');
    } catch (err) { toast(err.message); }
  };

  async function bootDashboard() {
    $('auth-view').classList.add('hidden');
    $('dash-view').classList.remove('hidden');
    $('authed-bar').classList.remove('hidden');

    if (token.startsWith('spu_')) {
      const ws = await api('/v1/workspaces');
      $('who-label').textContent = ws.email;
      const sel = $('ws-select');
      sel.innerHTML = '';
      ws.workspaces.forEach((w) => {
        const opt = document.createElement('option');
        opt.value = w.tenant_id;
        opt.textContent = w.tenant_id + ' (' + w.ownership + ' · ' + w.role + ')';
        sel.appendChild(opt);
      });
      if (!activeWorkspace || !ws.workspaces.some((w) => w.tenant_id === activeWorkspace)) {
        activeWorkspace = ws.workspaces[0] ? ws.workspaces[0].tenant_id : '';
      }
      sel.value = activeWorkspace;
      sessionStorage.setItem('spineos_ws', activeWorkspace);
      $('ws-panel').querySelector('select').disabled = false;
    } else {
      $('ws-select').innerHTML = '<option value="">Token-scoped workspace</option>';
      $('ws-select').disabled = true;
    }
    await loadWorkspace();
  }

  async function loadWorkspace() {
    try {
      const orient = await api('/v1/orient');
      window._currentTenant = orient.tenant_id;
      if (!token.startsWith('spu_')) {
        $('who-label').textContent = orient.actor_id + ' (' + orient.role + ')';
        $('ws-select').innerHTML = '<option>' + esc(orient.tenant_id) + ' (' + esc(orient.role) + ')</option>';
      }
      $('st-gates').textContent = orient.pending_gates_count;
      $('st-props').textContent = orient.pending_proposals_count;
      $('st-stale').textContent = orient.stale_contract_count;

      let nodes = orient.nodes || [];
      if ($('show-done').checked || !nodes.length) {
        const allRes = await api('/v1/nodes?include_terminal=true');
        if (!nodes.length && allRes.nodes.length) {
          $('show-done').checked = true;
        }
        if ($('show-done').checked) {
          nodes = allRes.nodes;
        }
      }

      const list = $('node-list');
      list.innerHTML = '';
      if (!nodes.length) {
        list.innerHTML = '<li class="dim">No projects yet. Ask your chat to create one.</li>';
        return;
      }
      nodes.forEach((n) => {
        const li = document.createElement('li');
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'node-item';
        if (n.node_id === activeNodeId) btn.setAttribute('aria-current', 'true');
        const pillClass = n.status === 'done' ? 'pill-a' : 'pill-g';
        btn.innerHTML = '<div class="ntitle"><span>' + esc(n.title) + '</span><span class="pill ' + pillClass + '">v' + n.version + '</span></div>'
          + '<div class="nmeta">' + esc(n.node_id) + ' · ' + esc(n.status) + '</div>'
          + (n.next_action ? '<div class="nnext">Next: ' + esc(n.next_action) + '</div>' : '');
        btn.onclick = () => openProject(n.node_id);
        li.appendChild(btn);
        list.appendChild(li);
      });
      if (!activeNodeId && nodes[0]) {
        await openProject(nodes[0].node_id);
      } else if (activeNodeId) {
        await openProject(activeNodeId);
      }
    } catch (err) {
      toast(err.message);
    }
  }

  async function openProject(nodeId) {
    activeNodeId = nodeId;
    document.querySelectorAll('.node-item').forEach((el) => {
      el.setAttribute('aria-current', el.textContent.includes(nodeId) ? 'true' : 'false');
    });
    try {
      const [slice, sitrep, playbook] = await Promise.all([
        api('/v1/nodes/' + encodeURIComponent(nodeId)),
        api('/v1/nodes/' + encodeURIComponent(nodeId) + '/sitrep'),
        api('/v1/nodes/' + encodeURIComponent(nodeId) + '/playbook'),
      ]);
      const stagesHtml = (playbook.pipeline || []).length
        ? '<div class="pipeline">' + playbook.pipeline.map((s) => '<span class="stage">' + esc(s) + '</span>').join('<span class="arrow">→</span>') + '</div>'
        : '<p class="dim">No workflow stages configured yet.</p>';
      const rulesHtml = (playbook.rules_of_engagement || []).length
        ? '<ul style="margin-left:18px;font-size:14px;color:var(--dim)">' + playbook.rules_of_engagement.map((r) => '<li>' + esc(r) + '</li>').join('') + '</ul>'
        : '';

      const pendingGates = (slice.stage_gates || []).filter((g) => g.status === 'STAGED');
      const gatesHtml = pendingGates.length
        ? pendingGates.map((g) =>
            '<div class="item-row"><div><div class="meta">' + esc(g.gate_id) + ' · ' + esc(g.gate_kind) + '</div>'
            + '<div class="summary">' + esc(g.action_verb || g.unlocks_node_id || 'Pending approval') + '</div></div>'
            + '<div class="row-actions">'
            + '<button class="btn btn-g btn-sm" type="button" data-gate="' + esc(g.gate_id) + '" data-op="approve">Approve</button>'
            + '<button class="btn btn-r btn-sm" type="button" data-gate="' + esc(g.gate_id) + '" data-op="reject">Reject</button>'
            + '</div></div>'
          ).join('')
        : '<p class="dim">No gates waiting for approval.</p>';

      const pendingProps = (slice.pending_proposals || []);
      const propsHtml = pendingProps.length
        ? pendingProps.map((p) =>
            '<div class="item-row"><div><div class="meta">' + esc(p.proposal_id) + ' · by ' + esc(p.proposer_id) + ' (' + esc(p.kind) + ')</div>'
            + '<div class="summary">' + esc(p.summary) + '</div></div>'
            + '<div class="row-actions">'
            + '<button class="btn btn-g btn-sm" type="button" data-prop="' + esc(p.proposal_id) + '" data-action="promote">Promote</button>'
            + '<button class="btn btn-r btn-sm" type="button" data-prop="' + esc(p.proposal_id) + '" data-action="reject">Reject</button>'
            + '</div></div>'
          ).join('')
        : '<p class="dim">No pending agent proposals.</p>';

      const pinnedHtml = (slice.pinned_commits || []).length
        ? slice.pinned_commits.map((c) =>
            '<div class="item-row"><div><div class="meta">v' + c.node_version + ' · ' + esc(c.kind) + ' · ' + esc(c.author_id) + '</div>'
            + '<div class="summary">' + esc(c.summary) + '</div></div></div>'
          ).join('')
        : '<p class="dim">No pinned decisions or dead ends yet.</p>';

      $('detail-pane').innerHTML =
        '<div class="panel">'
          + '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap">'
          + '<h2 class="proj-title">' + esc(slice.node.title) + '</h2>'
          + '<span class="pill pill-g">' + esc(slice.node.node_id) + ' · v' + slice.node.version + '</span></div>'
          + '<div style="margin-top:14px"><div class="kicker">Current Status Brief</div><div class="sitrep-box">' + esc(sitrep.markdown) + '</div></div>'
        + '</div>'
        + '<div class="panel"><div class="kicker">Project Playbook</div>' + stagesHtml + rulesHtml + '</div>'
        + '<div class="panel"><div class="kicker">Waiting for Approval (Gates)</div><div class="card-list">' + gatesHtml + '</div></div>'
        + '<div class="panel"><div class="kicker">Pending Agent Proposals</div><div class="card-list">' + propsHtml + '</div></div>'
        + '<div class="panel"><div class="kicker">Pinned Decisions &amp; Dead Ends</div><div class="card-list">' + pinnedHtml + '</div></div>';
    } catch (err) {
      toast(err.message);
    }
  }

  window.decideGate = async (gateId, op) => {
    try {
      await api('/v1/gates', { method: 'POST', body: JSON.stringify({ op, gate_id: gateId }) });
      toast('Gate ' + gateId + ': ' + op);
      await loadWorkspace();
    } catch (err) { toast(err.message); }
  };
  window.decideProp = async (propId, action) => {
    try {
      await api('/v1/proposals/' + encodeURIComponent(propId) + '/review', { method: 'POST', body: JSON.stringify({ action }) });
      toast('Proposal ' + propId + ': ' + action);
      await loadWorkspace();
    } catch (err) { toast(err.message); }
  };

  $('detail-pane').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-gate], button[data-prop]');
    if (!btn) return;
    if (btn.dataset.gate) window.decideGate(btn.dataset.gate, btn.dataset.op);
    if (btn.dataset.prop) window.decideProp(btn.dataset.prop, btn.dataset.action);
  });

  if (token) bootDashboard().catch(() => { sessionStorage.removeItem('spineos_token'); token = ''; });
</script>
</body>
</html>
"""
