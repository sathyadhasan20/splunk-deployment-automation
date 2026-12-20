'use strict';
/* Splunk Deployer front end. Plain JavaScript, no build step.
   Views: projects list, setup wizard, run view (connection / deployment), history.
   The run view builds its DOM once and then only patches what changed, so CSS
   transitions and animations play on real status changes instead of on every redraw. */

const $ = (sel, root = document) => root.querySelector(sel);
const main = $('#main');
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const clone = (o) => JSON.parse(JSON.stringify(o));
const S = { meta: null, project: null, draft: null, tab: 'project', animate: true, phase: '', gate: null, runs: [], run: null, ws: null, sel: null, detailKey: '', bannerText: '', logFilter: '', frame: 0 };

const STATUS_TEXT = { ok: 'ok', changed: 'changed', skipped: 'no change', warn: 'warning', fail: 'failed', blocked: 'blocked', running: 'running' };
const SETUP_TABS = [['project', 'Project'], ['requirements', 'Requirements'], ['inventory', 'Inventory'], ['cluster', 'Cluster'], ['credentials', 'Credentials'], ['package', 'Package'], ['review', 'Review']];

// ---- helpers ---------------------------------------------------------------
async function api(path, body, method) {
  const opts = body !== undefined || method ? { method: method || 'POST', headers: { 'Content-Type': 'application/json' }, body: body !== undefined ? JSON.stringify(body) : undefined } : undefined;
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* keep status text */ }
    throw new Error(msg);
  }
  return r.json();
}
function toast(msg, bad) {
  const t = document.createElement('div');
  t.className = 'toast' + (bad ? ' bad' : '');
  t.textContent = msg;
  $('#toasts').append(t);
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 320); }, bad ? 9000 : 3500);
}
const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); } };
function confirmDialog(title, bodyHtml, okLabel) {
  const d = $('#confirm');
  $('#confirm-title').textContent = title;
  $('#confirm-body').innerHTML = bodyHtml;
  $('#confirm-ok').textContent = okLabel;
  return new Promise((resolve) => {
    d.addEventListener('close', () => resolve(d.returnValue === 'ok'), { once: true });
    d.returnValue = 'cancel';
    d.showModal();
  });
}
const getPath = (o, path) => path.split('.').reduce((a, k) => (a == null ? a : a[k]), o);
function setPath(o, path, v) { const ks = path.split('.'); const last = ks.pop(); ks.reduce((a, k) => (a[k] ??= {}), o)[last] = v; }
const hostLabel = (h) => h.name || h.address;
const roleLabel = (id) => S.meta.roles.find((r) => r.id === id)?.label || id;
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleTimeString([], { hour12: false }) : '');
const fmtDate = (ts) => (ts ? new Date(ts * 1000).toLocaleString([], { hour12: false }) : '');
function fmtDur(sec) { if (sec == null || sec < 0) return ''; sec = Math.round(sec); return sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m ${String(sec % 60).padStart(2, '0')}s`; }
const tag = (status, text) => `<span class="tag st-${esc(status)}">${esc(text ?? STATUS_TEXT[status] ?? status)}</span>`;
/* Restart a one-shot CSS animation on an element. */
function replay(el, cls) { el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls); }

// ---- routing ---------------------------------------------------------------
async function route() {
  S.animate = true;
  const [, a, id, view, runId] = location.hash.replace(/^#/, '').split('/');
  if (a === 'p' && id) return showProject(id, view || 'setup', runId);
  closeRun();
  if (a === 'new') {
    S.project = null; S.draft = blankProject(); S.tab = 'project';
    $('#crumbs').innerHTML = '<a href="#/">Projects</a> / New project';
    main.className = '';
    main.innerHTML = '<div id="view" class="stack"></div>';
    return renderSetup();
  }
  return showProjects();
}
function blankProject() {
  return { id: '', name: '', customer: '', environment: 'production', splunk_version: '10.0.3', splunk_home: '/opt/splunk', splunk_user: 'splunk', admin_user: 'admin', admin_password: '', package_path: '', package_checksum: '', license_file: '', hf_app_name: 'mss', profile: 'production', thresholds: {}, unlisted_os: 'warn',
    cluster: { label: 'idx_cluster', replication_factor: 2, search_factor: 2, secret: '', mgmt_port: 8089, receiving_port: 9997, replication_port: 9887, web_port: 8000 },
    creds: { ssh_user: '', ssh_port: 22, auth: 'password', password: '', key_path: '', key_passphrase: '', sudo_password: '' }, hosts: [], secrets_set: {} };
}

// ---- projects --------------------------------------------------------------
async function showProjects() {
  $('#crumbs').textContent = 'Projects';
  const list = await api('/api/projects');
  const card = (p) => `<a class="card pcard" href="#/p/${p.id}/${p.last_run ? p.last_run.phase : 'setup'}">
      <b>${esc(p.name || 'Untitled')}</b>
      <span class="muted">${esc(p.customer || 'No customer')} · ${esc(p.environment)} · Splunk ${esc(p.splunk_version)}</span>
      <span class="row"><span class="muted small">${p.hosts} servers</span><span class="grow"></span>
      ${p.last_run ? tag(p.last_run.status, `${p.last_run.phase}: ${p.last_run.status}`) : '<span class="muted small">no runs yet</span>'}</span></a>`;
  main.className = 'enter';
  main.innerHTML = `<div class="row"><h1 class="grow">Projects</h1>
      <a class="btn primary" href="#/new">New project</a></div>
    ${list.length ? `<div class="cards enter">${list.map(card).join('')}</div>` : `<div class="card"><h2>No projects yet</h2>
      <p class="muted">A project is one customer environment: its servers, their Splunk roles, and every run against them.</p>
      <p class="muted">Choose "New project" to enter the servers, their roles and logins. Nothing is contacted until you run the connection phase, and nothing is installed until you start the deployment.</p></div>`}`;
}

async function showProject(id, view, runId) {
  if (!S.project || S.project.id !== id) { S.project = await api(`/api/projects/${id}`); S.draft = clone(S.project); S.tab = 'project'; }
  if (view !== 'connection' && view !== 'deployment') closeRun();
  $('#crumbs').innerHTML = `<a href="#/">Projects</a> / ${esc(S.project.name)}`;
  const ph = (v, small, label) => `<a class="phase ${v === view ? 'on' : ''}" href="#/p/${id}/${v}"><small>${small}</small><b>${label}</b></a>`;
  main.className = '';
  main.innerHTML = `<div class="phases">${ph('setup', 'Phase 0', 'Requirements and inventory')}${ph('connection', 'Phase 1', 'Connection')}${ph('deployment', 'Phase 2', 'Deployment')}${ph('history', 'Records', 'Run history')}</div><div id="view" class="stack"></div>`;
  if (view === 'setup') return renderSetup();
  if (view === 'history') return renderHistory();
  return showRunView(view, runId);
}

// ---- setup wizard ----------------------------------------------------------
function field(label, path, o = {}) {
  const v = getPath(S.draft, path) ?? '';
  // Secrets never come back from the server, so a secret value here is one typed in this session.
  const saved = o.secret && S.draft.secrets_set?.[o.setKey || path];
  return `<label>${esc(label)}<input id="f-${path.replace(/\./g, '-')}" data-path="${path}" ${o.num ? 'data-num="1" type="number"' : `type="${o.secret ? 'password' : 'text'}"`}
    value="${esc(v)}" placeholder="${esc(saved ? 'Saved. Leave blank to keep it.' : o.placeholder || '')}" ${o.secret ? 'autocomplete="new-password"' : 'autocomplete="off"'}>
    ${o.hint ? `<span class="hint">${esc(o.hint)}</span>` : ''}</label>`;
}
function pick(label, path, options, hint) {
  const v = getPath(S.draft, path);
  return `<label>${esc(label)}<select id="f-${path.replace(/\./g, '-')}" data-path="${path}" data-rerender="1">${options.map(([val, text]) => `<option value="${val}" ${val === v ? 'selected' : ''}>${esc(text)}</option>`).join('')}</select>
    ${hint ? `<span class="hint">${esc(hint)}</span>` : ''}</label>`;
}
const dirty = () => !S.project || JSON.stringify(S.draft) !== JSON.stringify(S.project);

/* One login form. path is where it lives in the draft ('creds' or 'hosts.3.creds');
   setKey is its stable name in secrets_set ('creds' or 'hosts.<server id>.creds'). */
function loginFields(path, c, setKey) {
  return `<div class="fields">${field('SSH user', `${path}.ssh_user`)}${field('SSH port', `${path}.ssh_port`, { num: true })}
    ${pick('Login method', `${path}.auth`, [['password', 'Password'], ['key', 'Private key']])}
    ${c.auth === 'key' ? field('Private key file on this machine', `${path}.key_path`, { placeholder: '~/.ssh/id_ed25519' }) + field('Key passphrase', `${path}.key_passphrase`, { secret: true, setKey: `${setKey}.key_passphrase` })
      : field('SSH password', `${path}.password`, { secret: true, setKey: `${setKey}.password` })}
    ${field('sudo password', `${path}.sudo_password`, { secret: true, setKey: `${setKey}.sudo_password`, hint: 'Leave blank if sudo needs no password or uses the SSH password.' })}</div>`;
}
const loginSummary = (c) => `${c.ssh_user || 'no user yet'} · port ${c.ssh_port} · ${c.auth === 'key' ? 'private key' : 'password'}`;
const ownLogin = (c) => ({ ssh_user: c.ssh_user, ssh_port: c.ssh_port, auth: c.auth, password: '', key_path: c.key_path, key_passphrase: '', sudo_password: '' });

function renderSetup() {
  const d = S.draft;
  const body = {
    project: () => `<div class="fields">
        ${field('Project name', 'name', { placeholder: 'Customer production rollout' })}${field('Customer', 'customer')}
        ${pick('Environment', 'environment', [['production', 'Production'], ['dr', 'Disaster recovery'], ['test', 'Test'], ['lab', 'Lab']])}
        ${field('Splunk version', 'splunk_version')}${field('Install path', 'splunk_home')}${field('Splunk OS user', 'splunk_user', { hint: 'Created if missing. Splunk runs as this user, not root.' })}
        ${field('Splunk admin user', 'admin_user')}${field('Splunk admin password', 'admin_password', { secret: true, hint: 'At least 8 characters. Stored encrypted.' })}</div>`,
    requirements: () => {
      const prof = S.meta.profiles[d.profile] || S.meta.profiles.production;
      const row = (r) => { const t = d.thresholds[r.id] || prof[r.id]; const inp = (f) => `<input id="th-${r.id}-${f}" type="number" min="1" data-th="${r.id}.${f}" value="${t[f]}">`;
        return `<tr><td>${esc(r.label)}</td><td>${inp('cpus')}</td><td>${inp('ram_gb')}</td><td>${inp('disk_gb')}</td></tr>`; };
      return `<div class="fields">${pick('Requirement profile', 'profile', [['production', 'Production (Splunk reference hardware)'], ['lab', 'Lab (small VMs; misses are warnings)']], 'Choosing a profile resets the numbers below.')}
        ${pick('Operating system not on Splunk\'s support list', 'unlisted_os', [['warn', 'Warning, needs sign-off'], ['block', 'Block the server']])}</div>
        <div class="scroll" style="margin-top:14px"><table><thead><tr><th>Role</th><th>Logical CPUs (vCPU)</th><th>Memory (GB)</th><th>Free disk on install mount (GB)</th></tr></thead><tbody>${S.meta.roles.map(row).join('')}</tbody></table></div>
        <p class="hint" style="margin-top:10px">A server with several roles must meet the largest number in each column. CPU instruction sets (AVX, SSE4.2, AES-NI) are always checked.</p>`;
    },
    inventory: () => `<div class="scroll"><table><thead><tr><th style="width:190px">Host name or IP</th><th style="width:150px">Display name</th><th>Roles</th><th></th></tr></thead><tbody>
        ${d.hosts.map((h, i) => `<tr><td><input id="h-${h.id}-address" data-host="${i}" data-f="address" value="${esc(h.address)}" placeholder="10.0.0.1"></td>
          <td><input id="h-${h.id}-name" data-host="${i}" data-f="name" value="${esc(h.name)}" placeholder="idx1"></td>
          <td><div class="chips">${S.meta.roles.map((r) => `<button type="button" class="chip ${h.roles.includes(r.id) ? 'on' : ''}" data-act="role" data-i="${i}" data-role="${r.id}" aria-pressed="${h.roles.includes(r.id)}">${esc(r.label)}</button>`).join('')}</div></td>
          <td><button class="btn sm danger" data-act="delhost" data-i="${i}" aria-label="Remove ${esc(hostLabel(h))}">Remove</button></td></tr>`).join('') || '<tr><td colspan="4" class="muted">No servers yet. Add one, or paste a list below.</td></tr>'}
        </tbody></table></div>
        <div class="row" style="margin-top:12px"><button class="btn" data-act="addhost">Add server</button></div>
        <label style="margin-top:16px">Paste a list: one server per line as address, name, role;role
          <textarea id="csv" rows="4" placeholder="10.0.0.1, idx1, indexer&#10;10.0.0.3, cm1, cluster_manager;license_manager"></textarea></label>
        <div class="row" style="margin-top:8px"><button class="btn" data-act="importcsv">Add servers from list</button>
          <span class="hint">Role names: ${S.meta.roles.map((r) => r.id).join(', ')}</span></div>`,
    cluster: () => `<div class="fields">${field('Cluster label', 'cluster.label')}${field('Replication factor', 'cluster.replication_factor', { num: true })}${field('Search factor', 'cluster.search_factor', { num: true })}
        ${field('Cluster secret (pass4SymmKey)', 'cluster.secret', { secret: true, hint: 'Shared by the manager, peers and search heads.' })}
        ${field('Management port', 'cluster.mgmt_port', { num: true })}${field('Receiving port', 'cluster.receiving_port', { num: true })}${field('Replication port', 'cluster.replication_port', { num: true })}${field('Web port', 'cluster.web_port', { num: true })}</div>`,
    credentials: () => {
      const shared = d.hosts.filter((h) => !h.creds).length, fresh = S.freshCred; S.freshCred = null;
      const row = (h, i) => `<div class="hostcred ${h.creds ? 'own' : ''} ${fresh === i ? 'fresh' : ''}">
          <div class="row"><div class="grow"><b>${esc(hostLabel(h) || 'Unnamed server')}</b> <span class="muted small">${esc(h.address)}${h.roles.length ? ' · ' + esc(h.roles.map(roleLabel).join(', ')) : ''}</span></div>
            ${h.creds ? '' : `<span class="muted small sharedsum">${esc(loginSummary(d.creds))}</span>`}
            <select id="hc-${h.id}" data-hostcred="${i}" aria-label="Login for ${esc(hostLabel(h))}"><option value="shared" ${h.creds ? '' : 'selected'}>Shared login</option><option value="own" ${h.creds ? 'selected' : ''}>Own login</option></select></div>
          ${h.creds ? loginFields(`hosts.${i}.creds`, h.creds, `hosts.${h.id}.creds`) : ''}</div>`;
      return `<h3>Shared login</h3>
        <p class="hint lead">Used by every server that does not have its own login below${d.hosts.length ? `: ${shared} of ${d.hosts.length} servers right now` : ''}.</p>
        ${loginFields('creds', d.creds, 'creds')}
        <div class="row" style="margin:24px 0 4px"><h3 class="grow" style="margin:0">Login per server</h3>
          <button class="btn sm" data-act="credsall" data-mode="own">Give every server its own login</button>
          <button class="btn sm" data-act="credsall" data-mode="shared">All use the shared login</button></div>
        <p class="hint lead">Choose "Own login" for a server whose user name, password, key or port differs from the shared login.</p>
        ${d.hosts.length ? `<div class="hostcreds">${d.hosts.map(row).join('')}</div>` : '<p class="muted">Add the servers on the Inventory tab first, then set their logins here.</p>'}
        <p class="hint" style="margin-top:14px">Secrets are encrypted on disk, never sent back to the browser, and replaced with **** in every log.</p>`;
    },
    package: () => `<div class="fields">${field('Splunk package (.tgz) on this machine', 'package_path', { placeholder: '/mnt/share/splunk-10.0.3-linux-amd64.tgz', hint: 'Path on the machine that runs this tool. It is copied to /tmp on every server.' })}
        ${field('Package checksum (optional)', 'package_checksum', { hint: 'SHA-256 or SHA-512 from the Splunk download page. Verified before copying.' })}
        ${field('Licence file (optional)', 'license_file', { hint: 'Installed on the license manager. Without it, license peers are not configured.' })}
        ${field('Heavy forwarder app name', 'hf_app_name', { hint: 'outputs.conf is written to etc/apps/<name>/local.' })}</div>`,
    review: () => '<p class="muted" id="review">Checking the setup…</p>',
  };
  const anim = S.animate; S.animate = false;   // animate on navigation and tab change, not on every keystroke redraw
  const at = SETUP_TABS.findIndex(([id]) => id === S.tab);
  $('#view').innerHTML = `<div class="card flush"><div class="tabs" role="tablist">${SETUP_TABS.map(([id, label], i) => `<button class="tab ${S.tab === id ? 'on' : ''} ${i < at ? 'past' : ''}" role="tab" aria-selected="${S.tab === id}" data-act="tab" data-tab="${id}"><i>${i + 1}</i>${label}</button>`).join('')}</div>
    <div class="tabbody ${anim ? 'slide' : ''}">${body[S.tab]()}</div></div>
    <div class="row"><span class="muted small grow">${S.project ? 'Saving a change resets the connection results, so the checks run again on the new setup.' : ''}</span>
      ${S.project ? '<button class="btn danger" data-act="delproject">Delete project</button>' : ''}
      <button class="btn" data-act="save">Save</button><button class="btn primary" data-act="next">${S.tab === 'review' ? 'Go to connection phase' : 'Save and continue'}</button></div>`;
  if (S.tab === 'review') guard(renderReview)();
}

async function saveDraft(quiet) {
  const body = clone(S.draft); delete body.secrets_set;
  const isNew = !body.id;
  const saved = await api('/api/projects', body);
  S.project = saved; S.draft = clone(saved);
  if (!quiet) toast('Saved');
  if (isNew) history.replaceState(null, '', `#/p/${saved.id}/setup`);
  return saved;
}

async function renderReview() {
  const wasNew = !S.project;
  if (dirty()) await saveDraft(true);
  if (wasNew) return route();
  const r = await api(`/api/projects/${S.project.id}/review`);
  const errors = r.issues.filter((i) => i.level === 'error').length;
  const el = $('#review'); if (!el) return;
  el.outerHTML = `<div class="stagger">${r.issues.length ? `<ul class="issues">${r.issues.map((i) => `<li class="${i.level}"><b>${i.level === 'error' ? 'Fix' : 'Note'}:</b> ${esc(i.message)}</li>`).join('')}</ul>` : ''}
    <div class="banner ${errors ? 'bad' : 'good'}" style="margin-bottom:16px">${errors ? `${errors} problem${errors > 1 ? 's' : ''} to fix before the connection phase can run.` : 'The setup is valid. The connection phase can run.'}</div>
    <div><h3>Role configuration order</h3><ol class="chain">${r.plan.map((s) => `<li><b>${esc(s.label)}</b> <span class="muted">${esc(s.hosts.join(', '))}</span></li>`).join('')}</ol></div>
    <div><h3>Login and requirement per server</h3><div class="scroll"><table><thead><tr><th>Server</th><th>Roles</th><th>Login</th><th class="num">CPUs</th><th class="num">Memory</th><th class="num">Free disk</th></tr></thead><tbody>
      ${S.project.hosts.map((h) => { const q = r.requirements[h.id];
        const login = `${h.creds ? tag('running', 'own') : tag('skipped', 'shared')} <span class="small">${esc(loginSummary(h.creds || S.project.creds))}</span>`;
        return `<tr><td><b>${esc(hostLabel(h))}</b> <span class="muted small">${esc(h.address)}</span></td><td>${esc(h.roles.map(roleLabel).join(', '))}</td><td>${login}</td><td class="num">${q.cpus}</td><td class="num">${q.ram_gb} GB</td><td class="num">${q.disk_gb} GB</td></tr>`; }).join('')}</tbody></table></div>
    <p class="hint" style="margin-top:10px">${r.paths.length} network paths between servers will be tested in the prerequisite check.</p></div></div>`;
}

// ---- run view --------------------------------------------------------------
function closeRun() { if (S.ws) { const ws = S.ws; S.ws = null; ws.close(); } S.run = null; document.body.classList.remove('live'); }
const phaseSteps = () => S.meta.steps.filter((s) => s.phase === S.phase);
const running = () => S.run && S.run.status === 'running';

async function showRunView(phase, runId) {
  const id = S.project.id;
  S.phase = phase; S.sel = null; S.detailKey = ''; S.bannerText = ''; S.logFilter = '';
  [S.gate, S.runs] = await Promise.all([api(`/api/projects/${id}/gate`), api(`/api/projects/${id}/runs`)]);
  const mine = S.runs.filter((r) => r.phase === phase);
  const chosen = (runId && mine.find((r) => r.id === runId)) || mine[0];
  const steps = phaseSteps(), hosts = S.project.hosts;
  const view = $('#view');
  view.innerHTML = `<div id="actions" class="stack" style="gap:12px"></div>
    <div class="card overall" id="overall" hidden><div class="row"><b id="ov-title">Progress</b><span id="ov-text" class="muted small grow"></span><b id="ov-pct" class="pct">0%</b></div>
      <div class="meter" id="ov-meter" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" aria-label="Run progress"><i id="ov-bar"></i></div></div>
    <div class="run"><div class="card"><h3>Steps</h3><div class="timeline" id="timeline">
        ${steps.map((s) => `<div class="tstep" id="ts-${s.id}"><span class="dot">${s.number}</span><div><b>${esc(s.title)}</b><small>waiting</small></div></div>`).join('')}</div>
        <p class="small muted" id="runmeta" style="margin:14px 0 0"></p></div>
      <div class="stack" style="min-width:0">
        <div class="card flush"><div class="scroll grid" id="grid"><table><thead><tr><th>Server</th>${steps.map((s) => `<th class="c">${s.number}. ${esc(s.title)}</th>`).join('')}</tr></thead><tbody>
          ${hosts.map((h) => `<tr><td class="host"><div class="hostcell"><div class="grow"><b>${esc(hostLabel(h))}</b><small>${esc(h.address)} · ${esc(h.roles.map(roleLabel).join(', '))}</small></div>
              <button class="btn sm" data-act="term" data-host="${h.id}" title="Open an SSH terminal on this server" aria-label="Open an SSH terminal on ${esc(hostLabel(h))}">SSH</button></div></td>
            ${steps.map((s) => `<td class="c"><button class="cell st-none" id="c-${s.id}-${h.id}" data-act="cell" data-step="${s.id}" data-host="${h.id}" disabled><span class="fill"></span><span class="lbl">·</span></button></td>`).join('')}</tr>`).join('')}</tbody></table></div>
          <div id="detail"></div></div>
        <div class="console"><div class="bar"><b>Live log</b><select id="logfilter" aria-label="Filter log by server"><option value="">All servers</option>
          ${hosts.map((h) => `<option value="${h.id}">${esc(hostLabel(h))}</option>`).join('')}</select><span class="grow"></span><span id="logcount"></span></div>
          <pre id="log" tabindex="0" aria-label="Command log"></pre></div></div></div>`;
  replay(view, 'enter');
  closeRun();
  if (chosen) openRun(chosen);
  renderActions(); paint();
}

function openRun(row) {
  S.run = { id: row.id, status: row.status, live: row.status === 'running', dry_run: !!row.dry_run, started: row.started, finished: row.finished,
    hosts: typeof row.hosts === 'string' ? JSON.parse(row.hosts) : row.hosts, cells: {}, steps: {}, logs: [], shown: 0, progress: {}, lastId: 0 };
  connect();
}
function connect() {
  const run = S.run;
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/runs/${run.id}?after=${run.lastId}`);
  S.ws = ws;
  ws.onmessage = (e) => { if (S.run === run) onEvent(JSON.parse(e.data)); };
  ws.onclose = () => { if (S.ws === ws && S.run === run && run.status === 'running') setTimeout(() => { if (S.run === run) connect(); }, 1500); };
}

function onEvent(ev) {
  const run = S.run; run.lastId = ev.id;
  const line = (cls, text) => run.logs.push({ ts: ev.ts, host: ev.host || '', step: ev.step || '', cls, text });
  if (ev.type === 'run_started') run.started = ev.ts;
  else if (ev.type === 'step_started') run.steps[ev.step] = { t0: ev.ts };
  else if (ev.type === 'step_finished') (run.steps[ev.step] ??= {}).t1 = ev.ts;
  else if (ev.type === 'host_status') { run.cells[`${ev.step}|${ev.host}`] = { status: ev.status, summary: ev.summary, detail: ev.detail }; if (ev.status !== 'running') { delete run.progress[ev.host]; line(ev.status === 'fail' || ev.status === 'blocked' ? 'bad' : 'meta', `== ${STATUS_TEXT[ev.status] || ev.status}: ${ev.summary}`); } }
  else if (ev.type === 'cmd') line('cmd', `$ ${ev.command}`);
  else if (ev.type === 'out') { if (ev.stdout.trim()) line('out', ev.stdout.replace(/\s+$/, '')); if (ev.stderr.trim()) line('err', ev.stderr.replace(/\s+$/, '')); line(ev.exit === 0 ? 'meta' : 'bad', `   exit ${ev.exit} in ${ev.duration}s`); }
  else if (ev.type === 'log') line('out', ev.line);
  else if (ev.type === 'progress') run.progress[ev.host] = ev.pct;
  else if (ev.type === 'run_finished') { const live = run.status === 'running'; run.status = ev.status; run.finished = ev.ts; if (live) guard(afterRun)(); }
  if (!S.frame) S.frame = requestAnimationFrame(() => { S.frame = 0; paint(); });
}
async function afterRun() {
  const id = S.project.id;
  [S.gate, S.runs] = await Promise.all([api(`/api/projects/${id}/gate`), api(`/api/projects/${id}/runs`)]);
  renderActions(); S.detailKey = ''; paint();
  toast(`Run finished: ${S.run.status}`, S.run.status === 'failed');
}

function renderActions() {
  const el = $('#actions'); if (!el) return;
  const p = S.project, g = S.gate, run = S.run, busy = running();
  const count = (st) => g.hosts.filter((h) => h.state === st).length;
  const mine = S.runs.filter((r) => r.phase === S.phase);
  let banner, buttons;
  if (S.phase === 'connection') {
    const n = g.hosts.length, ready = count('ready'), sign = count('needs_signoff'), failed = count('failed'), notRun = count('not_run');
    banner = !mine.length ? ['info', `Not run yet. The connection phase checks access and prerequisites on ${n} servers, then copies the package to /tmp. It installs nothing.`]
      : g.open ? ['good', `All ${n} servers are ready. Deployment can start.`]
      : failed ? ['bad', `${ready} of ${n} servers ready. ${failed} failed${sign ? `, ${sign} need sign-off` : ''}. Open a red cell to see why, fix the server, then re-run.`]
      : sign ? ['warnb', `${ready} of ${n} servers ready. ${sign} ${sign > 1 ? 'have warnings' : 'has a warning'} to sign off. Open the amber cell to review it.`]
      : ['info', `${ready} of ${n} servers ready. ${notRun} not checked with the current setup yet.`];
    buttons = `<button class="btn primary" data-act="run" data-phase="connection" ${busy ? 'disabled' : ''}>${mine.length ? 'Run all checks again' : 'Run connection phase'}</button>
      ${mine.length && (failed || notRun) && ready ? `<button class="btn" data-act="run" data-phase="connection" data-failed="1" ${busy ? 'disabled' : ''}>Re-run failed servers only</button>` : ''}
      ${g.open ? `<a class="btn" href="#/p/${p.id}/deployment">Go to deployment</a>` : ''}`;
  } else {
    const notReady = g.hosts.length - count('ready');
    banner = !g.open ? ['bad', `Deployment is locked. ${notReady} server${notReady === 1 ? ' has' : 's have'} not passed the connection phase.`]
      : !mine.some((r) => !r.dry_run) ? ['good', `All ${g.hosts.length} servers passed the connection phase. Nothing is installed yet.`]
      : ['info', 'Running again is safe: finished work is detected and left as it is.'];
    buttons = `<button class="btn primary" data-act="deploy" ${busy || !g.open ? 'disabled' : ''}>${mine.some((r) => !r.dry_run) ? 'Run deployment again' : 'Start deployment'}</button>
      <button class="btn" data-act="run" data-phase="deployment" data-dry="1" ${busy ? 'disabled' : ''}>Dry run (show commands only)</button>
      ${!g.open ? `<a class="btn" href="#/p/${p.id}/connection">Go to connection phase</a>` : ''}`;
  }
  if (busy) banner = ['info', `${run.dry_run ? 'Dry run' : 'Run'} in progress. You can close this page; the run continues and the page catches up when you return.`];
  const fresh = S.bannerText !== banner[1]; S.bannerText = banner[1];
  el.innerHTML = `<div class="banner ${banner[0]} ${fresh ? 'swap' : ''}"><span class="grow">${esc(banner[1])}</span></div>
    <div class="row">${buttons}${busy ? '<button class="btn danger" data-act="cancel">Cancel run</button>' : ''}<span class="grow"></span>
      ${run ? `<a class="btn sm" target="_blank" rel="noopener" href="/api/runs/${run.id}/report">Report</a><a class="btn sm" href="/api/runs/${run.id}/report.pdf">PDF</a><a class="btn sm" href="/api/runs/${run.id}/bundle">Debug bundle</a>` : ''}
      ${mine.length > 1 ? `<select id="runsel" aria-label="Choose a run">${mine.map((r) => `<option value="${r.id}" ${run && r.id === run.id ? 'selected' : ''}>${esc(fmtDate(r.started))} · ${esc(r.status)}${r.dry_run ? ' · dry run' : ''}</option>`).join('')}</select>` : ''}</div>`;
}

/* Overall progress: finished steps plus the share of servers done in the current step. */
function progress() {
  const run = S.run, steps = phaseSteps(), n = run.hosts.length || 1;
  let done = 0, current = null;
  for (const s of steps) {
    const st = run.steps[s.id];
    if (st?.t1) done += 1;
    else if (st) { current = s; done += Math.min(0.95, run.hosts.filter((h) => { const c = run.cells[`${s.id}|${h}`]; return c && c.status !== 'running'; }).length / n); }
  }
  const all = steps.every((s) => run.steps[s.id]?.t1);
  return { pct: all ? 100 : Math.round((done / steps.length) * 100), current, all };
}

function paint() {
  const run = S.run, steps = phaseSteps(), hosts = S.project.hosts;
  if (!$('#timeline')) return;
  document.body.classList.toggle('live', !!running());
  const cell = (step, host) => run?.cells[`${step}|${host}`];

  // Overall progress bar.
  const ov = $('#overall'); ov.hidden = !run;
  if (run) {
    const { pct, current } = progress(), live = run.status === 'running';
    $('#ov-bar').style.width = `${pct}%`;
    $('#ov-pct').textContent = `${pct}%`;
    const meter = $('#ov-meter'); meter.className = `meter st-${run.status} ${live ? 'live' : ''}`; meter.setAttribute('aria-valuenow', pct);
    $('#ov-title').textContent = live ? (current ? `Step ${current.number}: ${current.title}` : 'Starting') : `Finished: ${run.status}`;
    $('#ov-text').textContent = live ? `${100 - pct}% remaining` : `${fmtDur(run.finished - run.started)} · ${fmtDate(run.started)}${run.dry_run ? ' · dry run' : ''}`;
  }

  // Timeline: one entry per step, with a count of each result. Only patched when it changes.
  for (const s of steps) {
    const sts = hosts.map((h) => cell(s.id, h.id)?.status).filter(Boolean);
    const n = (x) => sts.filter((v) => x.includes(v)).length;
    const st = run?.steps[s.id];
    const cls = !st ? '' : !st.t1 ? 'running' : n(['fail', 'blocked']) ? 'fail' : n(['warn']) ? 'warn' : 'done';
    const parts = [[n(['ok', 'changed', 'skipped']), 'ok'], [n(['warn']), 'warning'], [n(['fail']), 'failed'], [n(['blocked']), 'blocked'], [n(['running']), 'running']].filter(([c]) => c).map(([c, t]) => `${c} ${t}`);
    const dur = st ? fmtDur((st.t1 || (running() ? Date.now() / 1000 : st.t0)) - st.t0) : '';
    const text = st ? `${parts.join(' · ') || 'starting'}${dur ? ` · ${dur}` : ''}` : 'waiting';
    const el = $(`#ts-${s.id}`);
    if (el.dataset.cls !== cls) { el.dataset.cls = cls; el.className = `tstep ${cls}`; $('.dot', el).textContent = cls === 'done' ? '✓' : cls === 'fail' ? '!' : s.number; }
    const small = $('small', el); if (small.textContent !== text) small.textContent = text;
  }
  $('#runmeta').innerHTML = run ? `Run ${esc(run.id)}${run.dry_run ? ' (dry run)' : ''}<br>${tag(run.status)} ${esc(fmtTime(run.started))}${run.finished ? ` to ${esc(fmtTime(run.finished))}` : ''}` : '';

  // Grid: patch each cell in place; a real status change plays a short pop.
  for (const h of hosts) for (const s of steps) {
    const c = cell(s.id, h.id), st = c?.status || 'none';
    const pct = st === 'running' && run.progress[h.id] != null ? run.progress[h.id] : null;
    const selected = !!(S.sel && S.sel.step === s.id && S.sel.host === h.id);
    const sig = `${st}|${pct ?? ''}|${selected}|${c?.summary || ''}`;
    const el = $(`#c-${s.id}-${h.id}`);
    if (el.dataset.sig === sig) continue;
    const before = el.dataset.st;
    el.dataset.sig = sig; el.dataset.st = st;
    el.className = `cell st-${st}${selected ? ' sel' : ''}`;
    el.disabled = !c; el.title = c?.summary || '';
    $('.lbl', el).textContent = pct != null ? `${pct}%` : STATUS_TEXT[st] || '·';
    $('.fill', el).style.width = pct != null ? `${pct}%` : '0';
    if (run?.live && before && before !== st && st !== 'running') replay(el, 'pop');
  }
  renderDetail(); appendLogs();
}

function renderDetail() {
  const el = $('#detail'); if (!el) return;
  if (!S.sel || !S.run) { if (S.detailKey !== 'none') { S.detailKey = 'none'; el.innerHTML = S.run ? '<div class="detail muted small">Select a cell to see what happened on that server in that step.</div>' : '<div class="detail muted">No run yet for this phase.</div>'; } return; }
  const { step, host } = S.sel, c = S.run.cells[`${step}|${host}`];
  const gs = S.gate.hosts.find((h) => h.host_id === host)?.steps[step];
  const key = JSON.stringify([step, host, c, gs]);
  if (key === S.detailKey) return;   // keep typed sign-off text while events arrive
  S.detailKey = key;
  const h = S.project.hosts.find((x) => x.id === host), s = S.meta.steps.find((x) => x.id === step);
  const d = c?.detail || {}, checks = d.checks || [], parts = d.parts || [];
  const order = { fail: 0, warn: 1, info: 3, pass: 2 };
  let sign = '';
  if (S.phase === 'connection' && c?.status === 'warn' && gs) {
    sign = gs.state === 'signed' ? `<div class="banner good" style="margin-bottom:12px">Signed off: ${esc(gs.reason)}</div>`
      : gs.state === 'needs_signoff' ? `<div class="banner warnb" style="margin-bottom:12px"><label class="grow">Reason for accepting this warning (kept in the run record)
          <input id="signoff-reason" placeholder="For example: customer confirmed NTP is fixed before go-live"></label>
          <button class="btn primary" data-act="signoff" data-step="${step}" data-host="${host}">Sign off</button></div>` : '';
  }
  el.innerHTML = `<div class="detail"><div class="row" style="margin-bottom:8px"><h3 class="grow" style="margin:0">${esc(hostLabel(h))} · ${s.number}. ${esc(s.title)}</h3>${tag(c?.status || 'none')}
      <button class="btn sm" data-act="filterlog" data-host="${host}">Show this server's log</button>
      <button class="btn sm" data-act="term" data-host="${host}">Open terminal</button></div>
    ${c?.status === 'fail' && /host key/i.test(c.summary || '') ? `<div class="banner bad" style="margin-bottom:12px"><span class="grow">If this server was rebuilt or replaced on purpose, accept its new key. If not, stop: something else is answering on this address.</span>
      <button class="btn" data-act="forgetkey" data-host="${host}">Accept the new host key</button></div>` : ''}
    ${sign}${parts.length > 1 ? `<table style="margin-bottom:10px"><tbody>${parts.map((p) => `<tr><td style="width:210px"><b>${esc(p.stage)}</b></td><td style="width:100px">${tag(p.status)}</td><td>${esc(p.summary)}</td></tr>`).join('')}</tbody></table>` : `<p>${esc(c?.summary || '')}</p>`}
    ${checks.length ? `<div class="scroll"><table><thead><tr><th>Check</th><th>Measured</th><th>Rule</th><th>Result</th></tr></thead><tbody>
      ${[...checks].sort((a, b) => order[a.status] - order[b.status]).map((k) => `<tr><td>${esc(k.label)}</td><td class="mono small">${esc(k.value)}</td><td class="muted">${esc(k.rule)}</td><td>${tag(k.status === 'pass' ? 'ok' : k.status, k.status)}</td></tr>`).join('')}</tbody></table></div>` : ''}</div>`;
}

function appendLogs(reset) {
  const pre = $('#log'), run = S.run; if (!pre) return;
  if (reset || !run) { pre.textContent = ''; if (run) run.shown = 0; }
  if (!run) { $('#logcount').textContent = ''; return; }
  const names = Object.fromEntries(S.project.hosts.map((h) => [h.id, hostLabel(h)]));
  const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 60;
  const frag = document.createDocumentFragment();
  for (; run.shown < run.logs.length; run.shown++) {
    const l = run.logs[run.shown];
    if (S.logFilter && l.host !== S.logFilter) continue;
    const row = document.createElement('div');
    const head = l.cls === 'cmd' || l.cls === 'meta' || l.cls === 'bad';
    if (head && l.host) { const who = document.createElement('span'); who.className = 'l-host'; who.textContent = `${fmtTime(l.ts)} ${names[l.host] || l.host} `; row.append(who); }
    const text = document.createElement('span'); text.className = `l-${l.cls}`; text.textContent = head ? l.text : l.text.replace(/^/gm, '    ');
    row.append(text); frag.append(row);
  }
  pre.append(frag);
  while (pre.childElementCount > 4000) pre.firstElementChild.remove();
  if (stick) pre.scrollTop = pre.scrollHeight;
  $('#logcount').textContent = `${run.logs.length} lines`;
}

async function startRun(phase, extra) {
  const { run_id } = await api(`/api/projects/${S.project.id}/runs`, { phase, ...extra });
  const target = `#/p/${S.project.id}/${phase}/${run_id}`;
  if (location.hash === target) route(); else location.hash = target;
}

// ---- history ---------------------------------------------------------------
async function renderHistory() {
  const [runs, terms] = await Promise.all([api(`/api/projects/${S.project.id}/runs`), api(`/api/projects/${S.project.id}/terminals`)]);
  const view = $('#view');
  view.innerHTML = `<div class="card flush"><div class="scroll"><table class="rows"><thead><tr><th>Started</th><th>Phase</th><th>Result</th><th class="num">Duration</th><th class="num">Servers</th><th>Setup revision</th><th></th></tr></thead><tbody>
    ${runs.map((r) => `<tr><td>${esc(fmtDate(r.started))}</td><td>${esc(r.phase)}${r.dry_run ? ' <span class="muted">(dry run)</span>' : ''}</td><td>${tag(r.status)}</td>
      <td class="num">${esc(fmtDur(r.finished ? r.finished - r.started : null))}</td><td class="num">${JSON.parse(r.hosts).length}</td><td class="muted">${r.revision}${r.revision === S.project.revision ? ' (current)' : ''}</td>
      <td><div class="row end"><a class="btn sm" href="#/p/${S.project.id}/${r.phase}/${r.id}">Open</a><a class="btn sm" target="_blank" rel="noopener" href="/api/runs/${r.id}/report">Report</a><a class="btn sm" href="/api/runs/${r.id}/report.pdf">PDF</a><a class="btn sm" href="/api/runs/${r.id}/bundle">Debug bundle</a></div></td></tr>`).join('')
      || '<tr><td colspan="7" class="muted">No runs yet. Start with the connection phase.</td></tr>'}</tbody></table></div></div>
    <p class="muted small">Every run is kept with its full command transcript. The debug bundle is a zip of the run record and one log per server, with secrets removed.</p>
    <div class="card flush"><div class="scroll"><table class="rows"><thead><tr><th>Terminal session</th><th>Server</th><th>Login</th><th class="num">Duration</th><th></th></tr></thead><tbody>
    ${terms.map((s) => { const h = S.project.hosts.find((x) => x.id === s.host_id);
      return `<tr><td>${esc(fmtDate(s.started))}</td><td><b>${esc(h ? hostLabel(h) : s.address)}</b> <span class="muted small">${esc(s.address)}</span></td>
        <td>${esc(s.user)}${s.one_off ? ' <span class="muted small">(typed for the session)</span>' : ''}</td><td class="num">${s.finished ? esc(fmtDur(s.finished - s.started)) : tag('running', 'open')}</td>
        <td><div class="row end"><a class="btn sm" target="_blank" rel="noopener" href="/api/terminals/${s.id}/log">Transcript</a></div></td></tr>`; }).join('')
      || '<tr><td colspan="5" class="muted">No terminal sessions yet. Use the SSH button next to a server on the Connection or Deployment page.</td></tr>'}</tbody></table></div></div>
    <p class="muted small">A terminal transcript holds what the server printed during the session. Keystrokes are not recorded.</p>`;
  replay(view, 'enter');
}

// ---- terminal ---------------------------------------------------------------
/* An SSH shell on one server, shown with xterm.js. The page asks for a one-time ticket,
   then opens a WebSocket and sends the ticket as its first message. */
const T = { ws: null, term: null, fit: null, host: null };
function termStatus(status, text) { const el = $('#term-status'); el.className = `tag st-${status}`; el.textContent = text; el.dataset.state = status; }
function termSocketClose() { if (T.ws) { const ws = T.ws; T.ws = null; ws.close(); } }
function termSend(msg) { if (T.ws?.readyState === 1) T.ws.send(JSON.stringify(msg)); }
function termClose() {
  termSocketClose();
  $('#term').hidden = true;
  $('#term-pass').value = '';
  T.returnFocus?.focus?.();
  if (location.hash.endsWith('/history')) guard(renderHistory)();   // show the session that just ended
}
async function openTerminal(hostId, login) {
  const h = S.project.hosts.find((x) => x.id === hostId);
  if (!h) return;
  if (typeof Terminal === 'undefined') return toast('The terminal component did not load. Reload the page.', true);
  if ($('#term').hidden) T.returnFocus = document.activeElement;
  T.host = hostId;
  $('#term-title').textContent = `Terminal · ${hostLabel(h)} (${h.address})`;
  $('#term-login').hidden = true;
  $('#term').hidden = false;
  if (!T.term) {
    T.term = new Terminal({ cursorBlink: true, fontFamily: '"Cascadia Mono", Consolas, "Courier New", monospace', fontSize: 13, scrollback: 5000,
      theme: { background: '#0f151b', foreground: '#d5dde5', cursor: '#8fd3da', selectionBackground: '#2b5560' } });
    T.fit = new FitAddon.FitAddon();
    T.term.loadAddon(T.fit);
    T.term.open($('#term-screen'));
    T.term.onData((d) => termSend({ t: 'i', d }));
    T.term.onResize(({ cols, rows }) => termSend({ t: 'r', c: cols, r: rows }));
    new ResizeObserver(() => { if (!$('#term').hidden) T.fit.fit(); }).observe($('#term-screen'));
  }
  termSocketClose();
  T.term.reset(); T.fit.fit(); T.term.focus();
  termStatus('running', 'connecting');
  const dim = (s) => `\x1b[90m${s}\x1b[0m`, red = (s) => `\x1b[31m${s}\x1b[0m`;
  let ticket;
  try { ({ ticket } = await api(`/api/projects/${S.project.id}/hosts/${hostId}/terminal`, { cols: T.term.cols, rows: T.term.rows, login })); }
  catch (e) { termStatus('fail', 'not connected'); T.term.writeln(red(e.message)); return; }
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/terminal`);
  ws.binaryType = 'arraybuffer';
  T.ws = ws;
  ws.onopen = () => ws.send(JSON.stringify({ ticket }));
  ws.onmessage = (e) => {
    if (T.ws !== ws) return;
    if (typeof e.data !== 'string') { T.term.write(new Uint8Array(e.data)); return; }
    const m = JSON.parse(e.data);
    if (m.state === 'connecting') T.term.writeln(dim(m.message + ' …'));
    else if (m.state === 'ready') { termStatus('ok', 'connected'); T.term.focus(); }
    else if (m.state === 'closed') { termStatus('skipped', 'session ended'); T.term.writeln('\r\n' + dim(m.message)); }
    else if (m.state === 'error') {
      termStatus('fail', 'not connected'); T.term.writeln(red(m.message));
      if (m.can_retry) { $('#term-login').hidden = false; $('#term-user').value ||= (S.project.hosts.find((x) => x.id === hostId)?.creds || S.project.creds).ssh_user; $('#term-user').focus(); }
    }
  };
  ws.onclose = () => { if (T.ws === ws && $('#term-status').dataset.state === 'ok') { termStatus('skipped', 'disconnected'); T.term.writeln('\r\n' + dim('Connection closed.')); } };
}
$('#term-close').addEventListener('click', termClose);
$('#term-reconnect').addEventListener('click', () => guard(openTerminal)(T.host));
$('#term').addEventListener('mousedown', (e) => { if (e.target.id === 'term') T.term?.focus(); });   // a click on the backdrop keeps the session
$('#term-login').addEventListener('submit', (e) => {
  e.preventDefault();
  const login = { ssh_user: $('#term-user').value.trim(), password: $('#term-pass').value };
  $('#term-pass').value = '';
  guard(openTerminal)(T.host, login);
});

// ---- actions ---------------------------------------------------------------
const ACT = {
  tab: async (el) => { S.tab = el.dataset.tab; S.animate = true; renderSetup(); },
  save: async () => { const wasNew = !S.project; await saveDraft(); return wasNew ? route() : renderSetup(); },
  next: async () => {
    if (S.tab === 'review') { location.hash = `#/p/${S.project.id}/connection`; return; }
    const wasNew = !S.project;
    if (dirty()) await saveDraft();
    S.tab = SETUP_TABS[SETUP_TABS.findIndex(([id]) => id === S.tab) + 1][0];
    S.animate = true;
    return wasNew ? route() : renderSetup();   // a new project now has an id, so draw the full project page
  },
  delproject: async () => {
    if (!await confirmDialog('Delete this project?', `<p>This removes <b>${esc(S.project.name)}</b> and its sign-offs from the tool. Run logs on disk are kept. Nothing changes on the servers.</p>`, 'Delete project')) return;
    await api(`/api/projects/${S.project.id}`, undefined, 'DELETE'); S.project = null; location.hash = '#/';
  },
  addhost: async () => { S.draft.hosts.push({ id: 'h' + Math.random().toString(36).slice(2, 8), address: '', name: '', roles: [] }); renderSetup(); },
  delhost: async (el) => { S.draft.hosts.splice(+el.dataset.i, 1); renderSetup(); },
  credsall: async (el) => {   // every server gets its own login (started from the shared one), or none does
    const own = el.dataset.mode === 'own';
    for (const h of S.draft.hosts) h.creds = own ? h.creds || ownLogin(S.draft.creds) : null;
    renderSetup();
  },
  role: async (el) => {   // toggled in place so the chip's own transition plays
    const h = S.draft.hosts[+el.dataset.i], r = el.dataset.role, on = !h.roles.includes(r);
    h.roles = on ? [...h.roles, r] : h.roles.filter((x) => x !== r);
    el.classList.toggle('on', on); el.setAttribute('aria-pressed', on);
  },
  importcsv: async () => {
    const known = S.meta.roles.map((r) => r.id); let added = 0;
    for (const raw of $('#csv').value.split('\n')) {
      const [address, name = '', roles = ''] = raw.split(',').map((x) => x.trim());
      if (!address) continue;
      const list = roles.split(/[;| ]+/).map((x) => x.trim().toLowerCase()).filter(Boolean);
      const bad = list.filter((x) => !known.includes(x));
      if (bad.length) throw new Error(`Unknown role "${bad[0]}" for ${address}. Use: ${known.join(', ')}`);
      S.draft.hosts.push({ id: 'h' + Math.random().toString(36).slice(2, 8), address, name, roles: list }); added++;
    }
    renderSetup(); toast(`${added} server${added === 1 ? '' : 's'} added`);
  },
  run: async (el) => startRun(el.dataset.phase, { dry_run: !!el.dataset.dry, only_failed: !!el.dataset.failed }),
  deploy: async () => {
    const p = S.project;
    const ok = await confirmDialog(`Start deployment on ${p.hosts.length} servers?`,
      `<p>This installs Splunk ${esc(p.splunk_version)} in <code>${esc(p.splunk_home)}</code>, starts it, enables boot-start and configures the roles on:</p>
       <p class="muted">${p.hosts.map((h) => esc(hostLabel(h))).join(', ')}</p><p>Use the dry run first if you want to read every command before it runs.</p>`, 'Start deployment');
    if (ok) await startRun('deployment', { confirm: true });
  },
  cancel: async () => { await api(`/api/runs/${S.run.id}/cancel`, {}); },
  cell: async (el) => { S.sel = { step: el.dataset.step, host: el.dataset.host }; paint(); },
  term: async (el) => openTerminal(el.dataset.host),
  forgetkey: async (el) => {
    const h = S.project.hosts.find((x) => x.id === el.dataset.host);
    if (!await confirmDialog('Accept a new host key?', `<p>Do this only if <b>${esc(hostLabel(h))}</b> (${esc(h.address)}) was rebuilt or replaced on purpose. The next connection will trust whatever key that address presents.</p>`, 'Accept the new key')) return;
    await api(`/api/projects/${S.project.id}/hosts/${h.id}/forget-key`, {});
    toast('Old key forgotten. Run the connection phase again for this server.');
  },
  filterlog: async (el) => { S.logFilter = el.dataset.host; $('#logfilter').value = S.logFilter; appendLogs(true); $('#log').scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); },
  signoff: async (el) => {
    S.gate = await api(`/api/projects/${S.project.id}/signoff`, { host_id: el.dataset.host, step: el.dataset.step, reason: $('#signoff-reason').value });
    renderActions(); S.detailKey = ''; renderDetail(); toast('Warning signed off');
  },
};
main.addEventListener('click', (e) => { const el = e.target.closest('[data-act]'); if (el && ACT[el.dataset.act] && !el.disabled) guard(ACT[el.dataset.act])(el); });
main.addEventListener('input', (e) => {
  const el = e.target, d = S.draft;
  if (el.dataset.path) setPath(d, el.dataset.path, el.dataset.num ? Number(el.value) : el.value === 'true' ? true : el.value === 'false' ? false : el.value);
  else if (el.dataset.th) { const [role, f] = el.dataset.th.split('.'); d.thresholds[role] ??= { ...S.meta.profiles[d.profile][role] }; d.thresholds[role][f] = Number(el.value); }
  else if (el.dataset.host) d.hosts[+el.dataset.host][el.dataset.f] = el.value.trim();
  // Servers on the shared login show a one-line summary of it; keep that in step while it is typed.
  if (el.dataset.path?.startsWith('creds.')) for (const s of main.querySelectorAll('.sharedsum')) s.textContent = loginSummary(d.creds);
});
main.addEventListener('change', (e) => {
  const el = e.target;
  if (el.id === 'logfilter') { S.logFilter = el.value; appendLogs(true); }
  else if (el.id === 'runsel') location.hash = `#/p/${S.project.id}/${S.phase}/${el.value}`;
  else if (el.dataset.hostcred) {   // a server switches between the shared login and its own
    const i = +el.dataset.hostcred, h = S.draft.hosts[i];
    h.creds = el.value === 'own' ? ownLogin(S.draft.creds) : null;
    S.freshCred = i; renderSetup(); $(`#${CSS.escape(el.id)}`)?.focus();
  }
  else if (el.dataset.rerender) { if (el.dataset.path === 'profile') S.draft.thresholds = {}; renderSetup(); $(`#${CSS.escape(el.id)}`)?.focus(); }
});

window.addEventListener('hashchange', guard(route));
guard(async () => { S.meta = await api('/api/meta'); $('#version').textContent = `v${S.meta.version}`; await route(); })();
