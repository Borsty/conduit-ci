// conduit web UI: vanilla JS, hash router, no build step. Strict CSP: no inline handlers, everything via delegation.
'use strict';
const $app = document.getElementById('app');
const API = 'api';
let me = null, ROLE = null, timer = null;
let VER = '';
let WS = localStorage.getItem('conduit.ws') || '', WSLIST = [];   // one workspace is always picked once loadWs() ran
const wsq = (pre = '?') => WS ? `${pre}ws=${encodeURIComponent(WS)}` : '';
const wsTitle = n => { const w = WSLIST.find(x => x.name === n); return w ? w.title || w.name : n; };
const ROUTE = { manual: 'Manual', button: 'Button', dark: 'Dark deployment', cd: 'CD', manuell: 'Manual', knopfdruck: 'Button' };   // old German keys of earlier runs

// ---------- Helpers ----------
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const ago = t => { if (!t) return '–'; const s = Date.now() / 1000 - t; if (s < 60) return 'just now'; if (s < 3600) return `${Math.floor(s / 60)} min ago`; if (s < 86400) return `${Math.floor(s / 3600)} h ago`; return new Date(t * 1000).toLocaleDateString('en-GB'); };
const dur = s => s == null ? '–' : s < 60 ? `${s.toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
const ST = { success: 'success', failed: 'failed', running: 'running', starting: 'starting', queued: 'queued', pending: 'pending', skipped: 'skipped', cancelled: 'cancelled', allowed_failure: 'failure allowed', waiting: 'awaiting approval' };
// run status as shown: "awaiting approval" while a step waits for a human
const rst = r => r?.waiting ? 'waiting' : r?.status;
const st = s => `<span class="st ${esc(s)}">${esc(ST[s] || s)}</span>`;
const COL = { success: 'var(--ok)', failed: 'var(--err)', running: 'var(--run)', starting: 'var(--run)', allowed_failure: 'var(--warn)', waiting: 'var(--warn)' };

async function api(path, opt = {}) {
  const r = await fetch(`${API}${path}`, { ...opt, headers: { 'Content-Type': 'application/json', 'X-Conduit': '1', ...(opt.headers || {}) }, body: opt.body ? JSON.stringify(opt.body) : undefined });
  if (r.status === 401 && path !== '/login') { me = null; renderLogin(); throw new Error('not signed in'); }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
  return r.status === 204 ? null : r.json();
}
function toast(msg) { const t = document.createElement('div'); t.className = 'toast'; t.textContent = msg; document.body.append(t); setTimeout(() => t.remove(), 3200); }

function drawer(html, onSubmit) {
  const s = document.createElement('div'); s.className = 'scrim';
  s.innerHTML = `<form class="drawer">${html}<div class="acts"><button class="btn pri" type="submit">Save</button><button class="btn ghost" type="button" data-close>Cancel</button></div></form>`;
  const close = () => s.remove();
  s.addEventListener('click', e => { if (e.target === s || e.target.closest('[data-close]')) close(); });
  s.querySelector('form').addEventListener('submit', async e => { e.preventDefault(); try { if (await onSubmit(Object.fromEntries(new FormData(e.target)), s) !== false) close(); } catch (err) { toast(err.message); } });
  document.body.append(s); s.querySelector('input,textarea')?.focus();
  return s;
}

// read-only side panel (drawer without a form): details behind a widget
function panel(html) {
  const s = document.createElement('div'); s.className = 'scrim';
  s.innerHTML = `<div class="drawer wide">${html}<div class="acts"><button class="btn ghost" type="button" data-close>Close</button></div></div>`;
  s.addEventListener('click', e => { if (e.target === s || e.target.closest('[data-close]')) s.remove(); });
  document.body.append(s);
  return s;
}

// ---------- Login ----------
const SSO_ERR = { state: 'Sign-in expired, please try again', denied: 'SSO: access denied', error: 'SSO error (see server log)' };
async function renderLogin() {
  clearInterval(timer); stopStream();
  let info = { oidc: false, password: true };
  try { info = await (await fetch('api/auth-info')).json(); } catch {}
  const sso = (location.hash.match(/^#sso=(\w+)/) || [])[1];
  if (sso) history.replaceState(null, '', location.pathname);
  $app.innerHTML = `<div class="login"><form class="card" id="lf">
    <div class="brand"><img src="favicon.svg" alt="">Conduit CI</div>
    <div class="sub" style="text-align:center">Pipelines in Python, Builds in Docker</div>
    ${info.password ? `<label>Username</label><input name="user" autocomplete="username" required>
    <label>Password</label><input name="password" type="password" autocomplete="current-password" required>
    <button class="btn pri" style="width:100%;justify-content:center;margin-top:18px">Sign in</button>` : ''}
    ${info.oidc ? `<a class="btn${info.password ? '' : ' pri'}" href="api/oidc/login" style="width:100%;justify-content:center;margin-top:10px">Sign in with ${esc(info.label)}</a>` : ''}
    <div class="err" id="le">${sso ? esc(SSO_ERR[sso] || 'SSO: ' + sso) : ''}</div></form></div>`;
  document.getElementById('lf').addEventListener('submit', async e => {
    e.preventDefault();
    try { await api('/login', { method: 'POST', body: Object.fromEntries(new FormData(e.target)) }); boot(); }
    catch (err) { document.getElementById('le').textContent = err.message; }
  });
}

// ---------- Shell ----------
const NAV = [['#/home', 'Home', 'M3 11l9-7 9 7M5 10v10h14V10M10 20v-6h4v6'], ['#/', 'Pipelines', 'M4 6h16M4 12h10M4 18h6'], ['#/runs', 'Runs', 'M5 4l14 8-14 8z'], ['#/deploy', 'Deployments', 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 12l8-4.5M12 12v9M12 12L4 7.5'], ['#/secrets', 'Secrets', 'M7 11V8a5 5 0 0 1 10 0v3M5 11h14v10H5z'], ['#/agents', 'Agents & Tokens', 'M4 7h16v10H4zM8 21h8M12 17v4'], ['#/docs', 'Pipeline script', 'M8 4H5v16h3M16 4h3v16h-3M10 9l-2 3 2 3M14 9l2 3-2 3']];
const SHORT = { '#/deploy': 'Deploy', '#/agents': 'Agents', '#/docs': 'Script' };   // labels of the phone tab bar
function shell(active, inner) {
  const nav = ROLE === 'admin' ? [...NAV, ['#/admin', 'Admin', 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-2.9 1.2V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-2.9-1.2l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0-1.2-2.9H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.2-2.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 2.9-1.2V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 2.9 1.2l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0 1.2 2.9H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z']] : NAV;
  document.body.dataset.role = ROLE || '';
  const ic = d => `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg>`;
  $app.innerHTML = `<div class="shell"><aside class="side"><div class="brand"><img src="favicon.svg" alt=""><span class="bt">Conduit CI</span></div>
    <div class="wsdd"><button class="wssel" data-act="wsmenu" aria-haspopup="listbox" aria-label="Workspace"><span>${esc(WSLIST.find(w => w.name === WS)?.title || WS)}</span><b>▾</b></button>
    <div class="wsmenu" role="listbox" hidden>${WSLIST.map(w => [w.name, w.title || w.name]).map(([n, t]) => `<button role="option" class="${n === WS ? 'on' : ''}" data-act="pickws" data-id="${esc(n)}">${esc(t)}</button>`).join('')}</div></div>
    <nav class="nav">${nav.map(([h, t, d]) => `<a href="${h}" class="${active === h ? 'on' : ''}${h === '#/docs' ? ' nophone' : ''}">${ic(d)}<span class="l">${t}</span><span class="s">${SHORT[h] || t}</span></a>`).join('')}<a href="monitor.html${WS ? '#ws=' + encodeURIComponent(WS) : ''}" target="_blank" rel="noopener">${ic('M3 5h18v12H3zM8 21h8M12 17v4M7 13l3-3 2 2 4-4')}<span class="l">Build-Monitor ↗</span><span class="s">Monitor</span></a></nav>
    <div id="activity" class="actbox">${actHtml()}</div>
    <div class="ver" title="Conduit version">Conduit ${esc(VER)}</div><div class="foot"><span class="who" title="${esc(me)} · role ${esc(ROLE)}">${esc(me)}</span>${me.startsWith('sso:') ? '' : `<button class="ib" data-act="mypw" title="Change password" aria-label="Change password">${ic('M15 7a4 4 0 1 1-3.9 4.9L3 20v-3h3v-3h3l2.1-2.1A4 4 0 0 1 15 7zM16 10h.01')}</button>`}<button class="ib" data-act="logout" title="Sign out" aria-label="Sign out">${ic('M12 3v9M6.3 6.3a8 8 0 1 0 11.4 0')}</button></div></aside>
    <main id="main">${inner}</main></div>`;
}
document.addEventListener('click', e => { if (!e.target.closest('.wsdd')) document.querySelectorAll('.wsmenu').forEach(m => m.hidden = true); });
document.addEventListener('click', async e => {
  const a = e.target.closest('[data-act]'); if (!a) return;
  const act = a.dataset.act, id = a.dataset.id;
  if (act === 'fav') { e.preventDefault(); e.stopPropagation(); }
  if (act === 'wsmenu') { const m = a.nextElementSibling; m.hidden = !m.hidden; return; }
  if (act === 'pickws') { WS = id || ''; localStorage.setItem('conduit.ws', WS); route(); return; }
  if (act === 'layout') { LAYOUT = id; localStorage.setItem('conduit.layout', id); location.hash = id === 'jenkins' ? '#/jk' : '#/'; route(); return; }
  try {
    if (act === 'fav') { await api('/favs', { method: 'PUT', body: { kind: a.dataset.kind, key: id, on: a.dataset.on === '1' } }); route(); }
    if (act === 'mypw') myPassword();
    if (act === 'newuser') editUser();
    if (act === 'pwuser') editUser(id, true);
    if (act === 'deluser' && confirm(`Delete user ${id}? Their sessions end immediately.`)) { await api(`/users/${encodeURIComponent(id)}`, { method: 'DELETE' }); toast('deleted'); route(); }
    if (act === 'logout') { await api('/logout', { method: 'POST' }); me = null; renderLogin(); }
    if (act === 'scan') { const r = await api(`/jobs/${id}/scan`, { method: 'POST', body: {} }); a.closest('.scrim')?.remove(); toast('Scan queued: an agent reads the pipeline file'); location.hash = `#/runs/${r.id}`; return; }
    if (act === 'trigger' && a.dataset.from && RUN.run?.id === a.dataset.from && Object.keys(RUN.run.meta.params || {}).length) return buildForm(id, RUN.run.meta.ref || '', RUN.run.meta.params, RUN.run.number);
    if (act === 'trigger' && a.dataset.ref) return buildForm(id, a.dataset.ref);
    if (act === 'trigger') { const j = pipeData?.jobs.find(x => x.id === id); if (j ? j.params?.length || j.pipe_params?.length || j.branches : (await api(`/jobs/${id}/params`)).params.length) return buildForm(id); const r = await api(`/jobs/${id}/trigger`, { method: 'POST' }); location.hash = `#/runs/${r.id}`; }
    if (act === 'findings') return findingsPanel(id, a.dataset.step);
    if (act === 'tests') return testsPanel(id, a.dataset.step);
    if (act === 'rerun') { const r = await api(`/runs/${id}/rerun`, { method: 'POST' }); location.hash = `#/runs/${r.id}`; }
    if (act === 'approve' || act === 'reject') { await api(`/runs/${id}/approvals/${encodeURIComponent(a.dataset.step)}`, { method: 'POST', body: { ok: act === 'approve' } }); toast(act === 'approve' ? 'Approved' : 'Rejected'); if (!es) refreshRun(); }
    if (act === 'newjob') newJob();
    if (act === 'editjob') editJob(id);
    if (act === 'groupby') { view.group = id; localStorage.setItem('conduit.group', id); drawPipelines(); }
    if (act === 'tagfilter') { view.tag = view.tag === id ? '' : id; drawPipelines(); }
    if (act === 'hook') { if (a.dataset.on === '1' && !confirm('Rotate the webhook secret? GitHub needs the new one, the old one stops working.')) return; hookShow(id, await api(`/jobs/${id}/hook`, { method: 'POST' })); return; }
    if (act === 'delhook' && confirm('Remove the webhook? Pushes are refused from now on.')) { await api(`/jobs/${id}/hook`, { method: 'DELETE' }); toast('Webhook removed'); route(); }
    if (act === 'deljob' && confirm('Delete job? Its runs are kept.')) { await api(`/jobs/${id}`, { method: 'DELETE' }); document.querySelector('.scrim')?.remove(); route(); }
    if (act === 'cancel') { if (!confirm('Abort this run?')) return; await api(`/runs/${id}/cancel`, { method: 'POST' }); route(); }
    if (act === 'newcluster') editCluster();
    if (act === 'ctoggle') return toggleCluster(id);
    if (act === 'editcluster') editCluster(JSON.parse(a.dataset.c));
    if (act === 'delcluster' && confirm(`Remove cluster ${id}? Its deploy history here is removed too.`)) { await api(`/clusters/${id}`, { method: 'DELETE' }); route(); }
    if (act === 'newsecret') editSecret();
    if (act === 'editsecret') editSecret(id, a.dataset.type);
    if (act === 'secfilter') { SECRET_FILTER = id === '*' ? null : id; viewSecrets(); }
    if (act === 'delsecret' && confirm(`Delete secret ${id}?`)) { await api(`/secrets/${id}`, { method: 'DELETE' }); route(); }
    if (act === 'newtoken') newToken();
    if (act === 'monflag') { await api('/monitor/flags', { method: 'PUT', body: { pipeline: id, on: a.dataset.on === '1' } }); route(); }
    if (act === 'monkey') monitorKey();
    if (act === 'delmonkey' && confirm('Invalidate the monitor link? Screens using it lose access.')) { await api('/monitor/key', { method: 'DELETE' }); toast('Monitor link revoked'); }
    if (act === 'deltoken' && confirm(`Revoke token ${id}?`)) { await api(`/tokens/${id}`, { method: 'DELETE' }); route(); }
  } catch (err) { toast(err.message); }
});
document.addEventListener('click', e => { const r = e.target.closest('tr[data-go], [data-go]:not(a)'); if (r && !e.target.closest('[data-act]')) location.hash = r.dataset.go; });

// ---------- Home: a few numbers and the user's starred pipelines and folders ----------
const isFav = (favs, kind, key) => favs.some(f => f.kind === kind && f.key === key);
function star(favs, kind, key) {
  const on = isFav(favs, kind, key);
  return `<button class="btn sm ghost star${on ? ' on' : ''}" data-act="fav" data-kind="${kind}" data-id="${esc(key)}" data-on="${on ? 0 : 1}" title="${on ? 'Remove from favourites' : 'Add to favourites (Home)'}" aria-label="Favourite">${on ? '★' : '☆'}</button>`;
}
async function viewHome() {
  shell('#/home', '<div class="head"><h1>Home</h1></div><div class="empty">loading …</div>');
  const [m, favs, jobs, runs] = await Promise.all([api('/home' + wsq()), api('/favs'), api('/jobs' + wsq()), api('/runs?limit=200' + wsq('&'))]);
  const last = {};
  for (const r of runs) last[r.pipeline] ??= r;
  const folderOf = n => jobs.find(j => j.name === n)?.folder || '';
  const pipes = [...new Set([...jobs.map(j => j.name), ...Object.keys(last)])].sort();
  const tile = (v, l, c = '') => `<div class="tile"><b${c ? ` style="color:${c}"` : ''}>${v}</b><span>${l}</span></div>`;
  const days = Array.from({ length: 14 }, (_, d) => m.per_day.find(x => x.d === 13 - d) || { n: 0, ok: 0, bad: 0 });
  const peak = Math.max(1, ...days.map(d => d.n));
  const bars = days.map((d, i) => `<i title="${13 - i ? `${13 - i} d ago` : 'last 24 h'}: ${d.n} runs, ${d.ok || 0} ok, ${d.bad || 0} failed" style="height:${4 + 96 * d.n / peak}%;--ok-p:${d.n ? 100 * (d.ok || 0) / d.n : 0}%;--fl:${d.n ? 100 * (d.bad || 0) / d.n : 0}%"></i>`).join('');
  const row = n => { const r = last[n]; return `<a class="fav" href="${r ? `#/runs/${r.id}` : '#/'}">${r ? st(rst(r)) : '<span class="st pending">never</span>'}<span class="name">${esc(n)}</span><span class="sub">${r ? `#${r.number} ${ago(r.created)}` : ''}</span></a>`; };
  const favHtml = favs.map(f => {
    if (f.kind === 'pipeline') return `<div class="favrow">${row(f.key)}${star(favs, 'pipeline', f.key)}</div>`;
    const inside = pipes.filter(n => { const d = folderOf(n); return d === f.key || d.startsWith(f.key + '/'); });
    const c = {}; for (const n of inside) { const s = last[n]?.status; if (s) c[s] = (c[s] || 0) + 1; }
    return `<details class="favrow fold" open><summary><span class="name">📁 ${esc(f.key)}</span><span class="sub">${inside.length}</span>${Object.entries(c).map(([s, k]) => `<span class="dot" style="--c:${COL[s] || 'var(--dim)'}" title="${esc(ST[s] || s)}">${k}</span>`).join('')}${star(favs, 'folder', f.key)}</summary>${inside.map(row).join('') || '<div class="sub">empty</div>'}</details>`;
  }).join('');
  const failing = pipes.filter(n => ['failed', 'error'].includes(last[n]?.status));
  const rate = m.success_rate_7d;
  document.getElementById('main').innerHTML = `<div class="head"><h1>Home</h1></div>
    <div class="tiles">${tile(m.runs_24h, 'runs, 24 h')}${tile(m.failed_24h, 'failed, 24 h', m.failed_24h ? 'var(--err)' : '')}${tile(rate == null ? '–' : rate + ' %', 'success, 7 d', rate == null ? '' : rate >= 90 ? 'var(--ok)' : rate >= 70 ? 'var(--warn)' : 'var(--err)')}${tile(m.median_7d == null ? '–' : dur(m.median_7d), 'median build, 7 d')}${tile(m.running + (m.queued ? ` <small>+${m.queued}</small>` : ''), 'running (+queued)', m.running ? 'var(--info)' : '')}${tile(m.agents_active, 'agents active')}</div>
    <div class="card"><div class="sub" style="margin-bottom:6px">Runs per day, 14 days (green ok, red failed)</div><div class="days">${bars}</div></div>
    <h2>Favourites</h2>${favHtml || '<div class="empty">No favourites yet. Star pipelines or folders (☆) on the <a href="#/">Pipelines</a> page.</div>'}
    <h2>Failing now</h2>${failing.length ? failing.map(n => `<div class="favrow">${row(n)}</div>`).join('') : '<div class="empty">Nothing failing. 🎉</div>'}
    <h2>Recent runs</h2>${runs.slice(0, 8).map(r => `<div class="favrow">${row(r.pipeline).replace(/href="[^"]*"/, `href="#/runs/${r.id}"`).replace(/#\d+ [^<]*/, `#${r.number} ${ago(r.created)}`).replace(/<span class="st[^]*?<\/span>/, st(rst(r)))}</div>`).join('') || '<div class="empty">no runs yet</div>'}`;
  timer = setInterval(() => { if (location.hash === '#/home' && !document.hidden) viewHomeQuiet(); }, 15000);
}
async function viewHomeQuiet() { const y = scrollY; clearInterval(timer); await viewHome(); scrollTo(0, y); }

// ---------- "Jenkins" layout: job table with status ball and weather, multibranch branches, stage view ----------
let LAYOUT = localStorage.getItem('conduit.layout') || 'conduit';
const layoutSwitch = () => `<div class="seg" role="group" aria-label="Layout"><button class="${LAYOUT === 'conduit' ? 'on' : ''}" data-act="layout" data-id="conduit">Cards</button><button class="${LAYOUT === 'jenkins' ? 'on' : ''}" data-act="layout" data-id="jenkins" title="Jenkins-like layout: job table, branches, stage view">Jenkins</button></div>`;
const FIN = ['success', 'failed', 'error', 'allowed_failure', 'cancelled'];
const ball = r => `<span class="ball${r && ACTIVE.includes(r.status) ? ' blink' : ''}" style="--c:${r ? COL[r.status] || (r.status === 'error' ? 'var(--err)' : 'var(--dim)') : 'var(--dim)'}" title="${esc(r ? ST[r.status] || r.status : 'not built')}"></span>`;
function weather(rs) {
  const f = rs.filter(r => FIN.includes(r.status)).slice(0, 5);
  if (!f.length) return '<span class="wx" title="no finished builds">–</span>';
  const ok = f.filter(r => r.status === 'success').length, pc = Math.round(100 * ok / f.length);
  const ic = pc >= 80 ? '☀️' : pc >= 60 ? '🌤️' : pc >= 40 ? '☁️' : pc >= 20 ? '🌧️' : '⛈️';
  return `<span class="wx" title="Build stability: ${f.length - ok} of the last ${f.length} builds failed (${pc} %)">${ic}</span>`;
}
const lastOf = (rs, ok) => rs.find(r => ok ? r.status === 'success' : ['failed', 'error'].includes(r.status));
const since = r => r ? `<a href="#/runs/${r.id}">${ago(r.created)} · #${r.number}</a>` : '<span class="sub">N/A</span>';
const took = r => r?.finished && r.started ? dur(r.finished - r.started) : '<span class="sub">N/A</span>';
function crumbs(parts) {
  return `<div class="crumbs"><a href="#/jk">Dashboard</a>${parts.map(([t, h]) => ` <span class="sub">›</span> ${h ? `<a href="${h}">${esc(t)}</a>` : `<b>${esc(t)}</b>`}`).join('')}</div>`;
}
const jkTable = (head, rows) => `<div class="card jk"><table class="tbl jkt"><thead><tr>${head.map(h => `<th${h[1] ? ` class="${h[1]}"` : ''}>${h[0]}</th>`).join('')}</tr></thead><tbody>${rows.join('') || `<tr><td colspan="${head.length}" class="sub">nothing here</td></tr>`}</tbody></table></div>`;
const HEAD = [['S'], ['W'], ['Name'], ['Last success', 'wide'], ['Last failure', 'wide'], ['Last duration', 'wide'], ['']];
async function viewJenkins(h) {
  if (LAYOUT !== 'jenkins') { LAYOUT = 'jenkins'; localStorage.setItem('conduit.layout', LAYOUT); }   // a Jenkins URL (bookmark, link) switches too
  const [jobs, runs, favs] = await Promise.all([api('/jobs' + wsq()), api('/runs?limit=500' + wsq('&')), api('/favs')]);
  pipeData = { jobs, runs, flags: [], favs };
  const byPipe = {};
  for (const r of runs) (byPipe[r.pipeline] ??= []).push(r);
  const jm = h.match(/^#\/jk\/j\/([a-f0-9]{12})(?:\/(.+))?$/);
  if (jm) return jkJob(jobs.find(j => j.id === jm[1]), jm[2] ? decodeURIComponent(jm[2]) : null, favs);
  const path = h.startsWith('#/jk/f/') ? decodeURIComponent(h.slice(7)) : '';
  const names = [...new Set([...jobs.map(j => j.name), ...Object.keys(byPipe)])];
  const folderOf = n => jobs.find(j => j.name === n)?.folder || '';
  const sub = new Set(), here = [];
  for (const n of names) {
    const f = folderOf(n);
    if (f === path) here.push(n);
    else if (!path || f.startsWith(path + '/')) { const rest = path ? f.slice(path.length + 1) : f; if (rest) sub.add(rest.split('/')[0]); }
  }
  const folderRow = k => {
    const p = path ? `${path}/${k}` : k, inside = names.filter(n => { const f = folderOf(n); return f === p || f.startsWith(p + '/'); });
    const rs = inside.flatMap(n => byPipe[n] || []).sort((a, b) => b.created - a.created);
    return `<tr data-go="#/jk/f/${encodeURIComponent(p)}"><td>📁</td><td>${weather(rs)}</td><td><a href="#/jk/f/${encodeURIComponent(p)}">${esc(k)}</a> <span class="sub">${inside.length} job${inside.length === 1 ? '' : 's'}</span> ${star(favs, 'folder', p)}</td><td class="wide">${since(lastOf(rs, true))}</td><td class="wide">${since(lastOf(rs, false))}</td><td class="wide">${took(rs.find(r => r.finished))}</td><td></td></tr>`;
  };
  const jobRow = n => {
    const j = jobs.find(x => x.name === n), rs = byPipe[n] || [];
    const link = j ? `#/jk/j/${j.id}` : (rs[0] ? `#/runs/${rs[0].id}` : '#/jk');
    return `<tr data-go="${link}"><td>${ball(rs[0])}</td><td>${weather(rs)}</td><td><a href="${link}">${esc(n)}</a>${j?.branches ? ' <span class="tag">multibranch</span>' : ''} ${star(favs, 'pipeline', n)}</td><td class="wide">${since(lastOf(rs, true))}</td><td class="wide">${since(lastOf(rs, false))}</td><td class="wide">${took(rs.find(r => r.finished))}</td><td>${j ? `<button class="btn sm ghost" data-act="trigger" data-id="${j.id}" title="Build">▶</button>` : ''}</td></tr>`;
  };
  shell('#/', `<div class="head"><h1>${esc(path.split('/').pop() || 'Dashboard')}</h1><span class="sp"></span>${layoutSwitch()}<button class="btn pri" data-act="newjob">+ New job</button></div>
    ${crumbs(path ? path.split('/').map((seg, i, a) => [seg, i < a.length - 1 ? '#/jk/f/' + encodeURIComponent(a.slice(0, i + 1).join('/')) : null]) : [])}
    ${jkTable(HEAD, [...[...sub].sort().map(folderRow), ...here.sort().map(jobRow)])}
    <div class="sub jklegend">S: last build · W: weather, share of failures in the last 5 builds</div>`);
  timer = setInterval(() => { if (location.hash.startsWith('#/jk') || location.hash === '#/' || !location.hash) if (!document.hidden && !document.querySelector('.drawer')) viewJenkins(location.hash || '#/jk'); }, 15000);
}
async function jkJob(j, branch, favs) {
  if (!j) { shell('#/', crumbs([['unknown job']]) + '<div class="empty">This job does not exist (any more).</div>'); return; }
  const rs = await api(`/runs?limit=200&pipeline=${encodeURIComponent(j.name)}`);
  const path = j.folder ? j.folder.split('/').map((seg, i, a) => [seg, '#/jk/f/' + encodeURIComponent(a.slice(0, i + 1).join('/'))]) : [];
  const mine = j.branches ? (branch ? rs.filter(r => (r.meta.ref || '') === branch) : null) : rs;
  if (!mine) {   // multibranch job: the branches table
    const by = {};
    for (const r of rs) (by[r.meta.ref || '?'] ??= []).push(r);
    for (const b of j.known_branches || []) by[b] ??= [];
    const row = b => { const l = `#/jk/j/${j.id}/${encodeURIComponent(b)}`, x = by[b]; return `<tr data-go="${l}"><td>${ball(x[0])}</td><td>${weather(x)}</td><td><a href="${l}">⎇ ${esc(b)}</a></td><td class="wide">${since(lastOf(x, true))}</td><td class="wide">${since(lastOf(x, false))}</td><td class="wide">${took(x.find(r => r.finished))}</td><td><button class="btn sm ghost" data-act="trigger" data-id="${j.id}" data-ref="${esc(b)}" title="Build ${esc(b)}">▶</button></td></tr>`; };
    shell('#/', `<div class="head"><h1>${esc(j.name)} ${star(favs, 'pipeline', j.name)}</h1><span class="sp"></span><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn sm ghost" data-act="editjob" data-id="${j.id}">Configure</button>${layoutSwitch()}</div></div>
      ${crumbs([...path, [j.name]])}<div class="sub" style="margin:0 0 8px">Branches matching <code>${esc(j.branches)}</code> · ${esc(j.file)}</div>
      ${jkTable(HEAD, Object.keys(by).sort((a, b) => (by[b][0]?.created || 0) - (by[a][0]?.created || 0) || a.localeCompare(b)).map(row))}`);
  } else {   // one branch (or a single-branch job): build history + stage view
    const builds = mine.slice(0, 20);
    const stages = [];
    for (const r of [...builds].reverse()) for (const s of r.steps || []) if (!stages.includes(s.name)) stages.push(s.name);
    const avg = n => { const d = builds.flatMap(r => (r.steps || []).filter(s => s.name === n && s.status === 'success' && s.duration != null).map(s => s.duration)); return d.length ? dur(d.reduce((a, b) => a + b, 0) / d.length) : '–'; };
    const cell = (r, n) => { const s = (r.steps || []).find(x => x.name === n); if (!s) return '<td class="stc none"></td>'; return `<td class="stc" style="--c:${COL[s.status] || (s.status === 'error' ? 'var(--err)' : 'var(--dim)')}" title="${esc(ST[s.status] || s.status)}"><a href="#/runs/${r.id}">${s.duration != null ? dur(s.duration) : esc(ST[s.status] || s.status)}</a></td>`; };
    const title = branch || j.name;
    shell('#/', `<div class="head"><h1>${branch ? '⎇ ' : ''}${esc(title)}</h1><span class="sp"></span><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn sm pri" data-act="trigger" data-id="${j.id}"${branch ? ` data-ref="${esc(branch)}"` : ''}>▶ Build${branch ? '' : ' now'}</button><button class="btn sm ghost" data-act="editjob" data-id="${j.id}">Configure</button>${layoutSwitch()}</div></div>
      ${crumbs(branch ? [...path, [j.name, `#/jk/j/${j.id}`], [branch]] : [...path, [j.name]])}
      <div class="jkjob"><div class="card jkstage"><div class="sub" style="margin-bottom:6px">Stage view</div>${stages.length ? `<div class="scroll"><table class="stv"><thead><tr><th></th>${stages.map(n => `<th>${esc(n)}</th>`).join('')}</tr><tr class="avg"><td class="sub">Average stage times</td>${stages.map(n => `<td>${avg(n)}</td>`).join('')}</tr></thead>
        <tbody>${builds.map(r => `<tr><td class="bh"><a href="#/runs/${r.id}">${ball(r)} #${r.number}</a><span class="sub">${new Date(r.created * 1000).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}${r.meta.commit ? ' · ' + esc(String(r.meta.commit).slice(0, 7)) : ''}</span></td>${stages.map(n => cell(r, n)).join('')}</tr>`).join('')}</tbody></table></div>` : '<div class="empty">No stages yet: build once.</div>'}</div></div>`);
  }
  timer = setInterval(() => { if (location.hash.startsWith('#/jk/j/') && !document.hidden && !document.querySelector('.drawer')) viewJenkins(location.hash); }, 15000);
}

// ---------- Pipelines (folders, tags, grouping) ----------
const view = { group: localStorage.getItem('conduit.group') || 'folder', tag: '', q: '' };
const NOFOLDER = '(no folder)';
let pipeData = null;
async function viewPipelines() {
  shell('#/', `<div class="head"><h1>Pipelines</h1>${layoutSwitch()}</div><div class="empty">loading …</div>`);
  const [jobs, runs, flags, favs] = await Promise.all([api('/jobs' + wsq()), api('/runs?limit=200' + wsq('&')), api('/monitor/flags'), api('/favs')]);
  pipeData = { jobs, runs, flags, favs };
  drawPipelines();
}
function drawPipelines() {
  const { jobs, runs, flags, favs } = pipeData;
  const byPipe = {};
  for (const r of runs) (byPipe[r.pipeline] ??= []).push(r);
  const items = [...new Set([...jobs.map(j => j.name), ...Object.keys(byPipe)])].sort().map(n => {
    const job = jobs.find(j => j.name === n);
    return { n, job, folder: job?.folder || '', tags: job?.tags || [], rs: byPipe[n] || [] };
  });
  const allTags = [...new Set(items.flatMap(i => i.tags))].sort();
  const q = view.q.toLowerCase();
  const curWs = WSLIST.find(w => w.name === WS);
  const shown = items.filter(i => (!view.tag || i.tags.includes(view.tag)) && (!q || (i.n + ' ' + i.folder).toLowerCase().includes(q)));
  const tagChip = (t, on) => `<button class="tag${on ? ' on' : ''}" data-act="tagfilter" data-id="${esc(t)}">#${esc(t)}</button>`;
  const card = i => {
    const { n, job, rs } = i, last = rs[0];
    const spark = rs.slice(0, 20).reverse().map(r => `<i style="--c:${COL[r.status] || 'var(--dim)'};height:${30 + Math.min(70, ((r.finished || 0) - (r.started || 0)) * 8)}%"></i>`).join('');
    return `<div class="card pipe" data-go="${last ? `#/runs/${last.id}` : '#/'}">
      <div class="top"><span class="name">${esc(n)}</span>${star(favs, 'pipeline', n)}${last ? st(rst(last)) : '<span class="st pending">never</span>'}</div>
      <div class="spark">${spark || '<span class="sub">no runs yet</span>'}</div>
      ${i.tags.length || (i.folder && view.group !== 'folder') ? `<div class="tags">${i.folder && view.group !== 'folder' ? `<span class="fold">📁 ${esc(i.folder)}</span>` : ''}${i.tags.map(t => tagChip(t, t === view.tag)).join('')}</div>` : ''}
      ${job?.branch_runs?.length ? `<div class="brs">${job.branch_runs.slice(0, 12).map(r => `<a href="#/runs/${r.id}" title="${esc(ST[r.status] || r.status)} · #${r.number}"><i style="--c:${COL[r.status] || 'var(--dim)'}"></i>${esc(r.meta.ref || '?')}</a>`).join('')}</div>` : ''}
      <div class="meta"><span>${job ? `⎇ ${job.branches ? `<code>${esc(job.branches)}</code>` : esc(job.ref)} · ${esc(job.file)}` : 'local runs only'}</span>${last ? `<span>#${last.number} ${ago(last.created)}</span><span>${esc(last.meta.commit || '')}</span>` : ''}</div>
      ${job ? `<div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn sm pri" data-act="trigger" data-id="${job.id}">▶ Build</button><button class="btn sm ghost" data-act="editjob" data-id="${job.id}">Edit</button></div>` : ''}
    </div>`;
  };
  const summary = list => { const c = {}; for (const i of list) { const s = i.rs[0]?.status; if (s) c[s] = (c[s] || 0) + 1; } return Object.entries(c).map(([s, k]) => `<span class="dot" style="--c:${COL[s] || 'var(--dim)'}" title="${esc(ST[s] || s)}">${k}</span>`).join(''); };
  const grid = list => `<div class="grid g2">${list.map(card).join('')}</div>`;
  const section = (key, title, list, inner, depth = 0) => {
    const closed = localStorage.getItem('conduit.closed.' + key) === '1';
    return `<details class="grp" data-key="${esc(key)}" ${closed ? '' : 'open'} style="--d:${depth}"><summary><span class="gt">${title}</span>${key.startsWith('f:') ? star(favs, 'folder', key.slice(2)) : ''}<span class="sub">${list.length}</span>${summary(list)}</summary>${inner}</details>`;
  };
  let body;
  if (view.group === 'folder') {
    const tree = { kids: {}, items: [] };   // folder tree from paths
    for (const i of shown) { let node = tree; for (const seg of i.folder ? i.folder.split('/') : []) node = node.kids[seg] ??= { kids: {}, items: [] }; node.items.push(i); }
    const all = node => [...node.items, ...Object.values(node.kids).flatMap(all)];
    const render = (node, path, depth) => Object.keys(node.kids).sort().map(k => {
      const p = path ? `${path}/${k}` : k, c = node.kids[k];
      return section('f:' + p, `📁 ${esc(k)}`, all(c), render(c, p, depth + 1) + (c.items.length ? grid(c.items) : ''), depth);
    }).join('');
    body = render(tree, '', 0) + (tree.items.length ? (Object.keys(tree.kids).length ? section('f:', NOFOLDER, tree.items, grid(tree.items)) : grid(tree.items)) : '');
  } else if (view.group === 'tag') {
    const tags = view.tag ? [view.tag] : [...new Set(shown.flatMap(i => i.tags))].sort();
    body = tags.map(t => { const l = shown.filter(i => i.tags.includes(t)); return section('t:' + t, `#${esc(t)}`, l, grid(l)); }).join('');
    const none = shown.filter(i => !i.tags.length);
    if (none.length) body += section('t:', '(no tag)', none, grid(none));
  } else body = grid(shown);
  const seg = (v, t) => `<button class="${view.group === v ? 'on' : ''}" data-act="groupby" data-id="${v}">${t}</button>`;
  document.getElementById('main').innerHTML = `<div class="head"><h1>Pipelines${curWs ? ` <span class="sub">· ${esc(curWs.title || curWs.name)}</span>` : ''}</h1><span class="sub">${items.length} Pipelines · ${runs.length} Runs</span><span class="sp"></span>${layoutSwitch()}<button class="btn pri" data-act="newjob">+ New job</button></div>
    ${items.length ? `<div class="filters"><div class="seg" role="group" aria-label="Group by">${seg('folder', 'Folders')}${seg('tag', 'Tags')}${seg('none', 'List')}</div>
      <input type="search" id="pq" placeholder="Search …" value="${esc(view.q)}" aria-label="Search pipelines">
      ${allTags.length ? `<div class="tags">${allTags.map(t => tagChip(t, t === view.tag)).join('')}${view.tag ? `<button class="tag clr" data-act="tagfilter" data-id="">× Filter</button>` : ''}</div>` : ''}</div>
      ${shown.length ? body : '<div class="card empty">Nothing found.</div>'}`
      : `<div class="card empty">Nothing here yet. Create a job or report a local run:<br><br><code>python -m conduit run --report</code></div>`}`;
  const pq = document.getElementById('pq');
  if (pq) pq.addEventListener('input', () => { view.q = pq.value; const pos = pq.selectionStart; drawPipelines(); const n = document.getElementById('pq'); n.focus(); n.setSelectionRange(pos, pos); });
  document.querySelectorAll('details.grp').forEach(d => d.addEventListener('toggle', () => localStorage.setItem('conduit.closed.' + d.dataset.key, d.open ? '0' : '1')));
}
function jobForm(j = {}) {
  api('/secrets').then(l => { const d = document.getElementById('dl-secrets'); if (d) d.innerHTML = [...new Set(l.filter(x => ['key', 'token', 'login'].includes(x.type)).map(x => x.name.split('/').pop()))].map(n => `<option value="${esc(n)}">`).join(''); }).catch(() => {});
  const folders = [...new Set((pipeData?.jobs || []).map(x => x.folder).filter(Boolean))].sort();
  return `${j.id ? '' : `<p class="sub">Workspace: <b>${esc(wsTitle(WS || 'default'))}</b> (switch in the menu)</p>`}<label>Multibranch: build all branches matching this regex (optional; empty = only the branch above)</label><input name="branches" value="${esc(j.branches || '')}" placeholder="main|release/.*|feature/.*">
    <p class="sub">With a filter, "watch branch" and the webhook build every matching branch (new branches too); the branch above is the default for "Build". Use <code>{branch}</code> and <code>{branch~REGEX}</code> in parameter defaults.</p><label>Folder (optional, nest with /)</label><input name="folder" list="dl-folders" value="${esc(j.folder || '')}" placeholder="team-a/backend">
    <datalist id="dl-folders">${folders.map(f => `<option value="${esc(f)}">`).join('')}</datalist>
    <label>Tags (comma-separated)</label><input name="tags" value="${esc((j.tags || []).join(', '))}" placeholder="java, nomad, demo">
    <label>Agent labels (comma-separated; only agents with all of them take this job)</label><input name="labels" value="${esc((j.labels || []).join(', '))}" placeholder="docker, arm64">
    <label>Max. parallel runs (empty = no limit; 1 = one after the other, e.g. for deploys)</label><input name="max_parallel" type="number" min="0" max="1000" value="${j.max_parallel || ''}">
    <label>Git credentials (optional: name of a secret with an SSH private key or an HTTPS access token)</label><input name="git_secret" list="dl-secrets" value="${esc(j.git_secret || '')}" placeholder="GIT_DEPLOY_KEY" pattern="[A-Za-z0-9_]{1,64}">
    <datalist id="dl-secrets"></datalist><p class="sub">SSH key → use a <code>git@host:owner/repo.git</code> URL; the host key is accepted on first contact. Token → https URL; "watch branch" uses it too (SSH repositories need a webhook instead).</p>
    <input type="hidden" name="poll" value="0"><label class="check"><input type="checkbox" name="poll" value="1"${j.poll ? ' checked' : ''}> Watch branch: run automatically on a new commit (http(s) repositories only)</label>
    <label>Build parameters (<code>ctx.params</code>)</label><p class="sub">Defaults may use placeholders: <code>{next}</code> new build number, <code>{last}</code>, <code>{date}</code>, <code>{datetime}</code>, <code>{ref}</code>, <code>{prev:NAME}</code> last value, <code>{inc:NAME|R-1}</code> last value + 1. Example: <code>R-{next}</code>.</p>
    ${j.id ? `<p class="sub">From the pipeline file (<code>p.param(...)</code>): ${j.pipe_params?.length ? j.pipe_params.map(p => `<code>${esc(p.name)}</code>`).join(' ') : 'none yet'}. Updated by every run; a parameter below with the same name wins. <button class="btn sm scan" type="button" data-act="scan" data-id="${j.id}">↻ Scan pipeline file</button></p>` : ''}
    <div id="prows">${(j.params || []).map(paramRow).join('')}</div><button class="btn sm ghost" type="button" data-pact="add">+ Parameter</button>`;
}
let PSEQ = 0;
// parameter editor buttons (no inline onclick: the CSP forbids inline scripts)
document.addEventListener('click', e => {
  const b = e.target.closest('[data-pact]'); if (!b) return;
  if (b.dataset.pact === 'add') document.getElementById('prows').insertAdjacentHTML('beforeend', paramRow());
  else b.closest('.prow').remove();
});
function paramRow(p = {}) {
  const i = PSEQ++, o = (v, l) => `<option value="${v}"${(p.type || 'text') === v ? ' selected' : ''}>${l}</option>`;
  return `<div class="prow"><input name="p${i}_name" placeholder="name (e.g. revision)" value="${esc(p.name || '')}" pattern="[A-Za-z_][A-Za-z0-9_]*">
    <select name="p${i}_type">${o('text', 'Text')}${o('textarea', 'Multi-line text')}${o('choice', 'Dropdown')}${o('number', 'Number')}${o('bool', 'Checkbox (true/false)')}</select>
    <input name="p${i}_label" placeholder="label" value="${esc(p.label || '')}"><input name="p${i}_default" placeholder="default, e.g. R-{next}, {branch~main}" value="${esc(p.default || '')}">
    <input name="p${i}_choices" placeholder="dropdown choices, comma-separated" value="${esc((p.choices || []).join(', '))}">
    <span style="display:flex;gap:6px"><input name="p${i}_min" type="number" step="any" placeholder="min" value="${p.min ?? ''}"><input name="p${i}_max" type="number" step="any" placeholder="max" value="${p.max ?? ''}"></span>
    <input class="full" name="p${i}_help" placeholder="help text" value="${esc(p.help || '')}">
    <span class="full" style="display:flex;gap:10px;align-items:center"><label class="check" style="margin:0"><input type="checkbox" name="p${i}_required" value="1"${p.required ? ' checked' : ''}> required</label><span class="sp" style="flex:1"></span><button class="btn sm ghost danger" type="button" data-pact="del">Remove</button></span></div>`;
}
// Form fields p<i>_<key> → definitions (rows without a name are dropped); removes them from d.
function paramDefs(d) {
  const by = {};
  for (const k of Object.keys(d)) { const m = /^p(\d+)_(\w+)$/.exec(k); if (m) { (by[m[1]] ??= {})[m[2]] = d[k]; delete d[k]; } }
  return Object.keys(by).sort((a, b) => a - b).map(i => by[i]).filter(p => p.name?.trim())
    .map(p => ({ ...p, name: p.name.trim(), required: !!p.required, choices: p.choices || '' }));
}
async function buildForm(id, ref, from, fromNumber) {   // from: params of an earlier run (its ▶ Build) instead of the defaults
  const j = pipeData?.jobs.find(x => x.id === id); ref = ref || j?.ref || '';
  const { params, next } = await api(`/jobs/${id}/params?ref=${encodeURIComponent(ref)}`);
  if (from) for (const p of params) if (p.name in from && (p.type !== 'choice' || p.choices.includes(String(from[p.name])))) p.value = String(from[p.name]);
  const field = p => {
    const n = `v_${esc(p.name)}`, req = p.required ? ' required' : '', v = esc(p.value);
    if (p.type === 'bool') return `<input type="hidden" name="${n}" value="false"><label class="check"><input type="checkbox" name="${n}" value="true"${p.value === 'true' ? ' checked' : ''}> ${esc(p.label || p.name)} <span class="sub mono">${esc(p.name)}</span></label>${p.help ? `<p class="sub">${esc(p.help)}</p>` : ''}`;
    const inp = p.type === 'choice' ? `<select name="${n}"${req}>${p.choices.map(c => `<option${c === p.value ? ' selected' : ''}>${esc(c)}</option>`).join('')}</select>`
      : p.type === 'textarea' ? `<textarea name="${n}" rows="4"${req}>${v}</textarea>`
      : `<input name="${n}"${/secret$/i.test(p.name) ? ' list="dl-psec" placeholder="pick a secret …"' : ''}${p.type === 'number' ? ` type="number" step="any"${p.min != null ? ` min="${p.min}"` : ''}${p.max != null ? ` max="${p.max}"` : ''}` : ''} value="${v}"${req}>`;
    return `<label>${esc(p.label || p.name)}${p.required ? ' *' : ''} <span class="sub mono">${esc(p.name)}</span></label>${inp}${p.help ? `<p class="sub">${esc(p.help)}</p>` : ''}`;
  };
  drawer(`<h1>Build ${esc(j?.name || '')} #${next}</h1>${from ? `<p class="sub">Parameters of #${esc(fromNumber)}</p>` : ''}<div class="scanbar"><span class="sub">Values reach the pipeline as <code>ctx.params</code>.<br>Parameters missing or outdated?</span><button class="btn sm scan" type="button" data-act="scan" data-id="${id}">↻ Scan pipeline file</button></div>
    ${j?.branches ? `<label>Branch <span class="sub">(defaults below follow it)</span></label><input name="ref" id="bref" list="dl-br" value="${esc(ref)}" required><datalist id="dl-br">${(j.known_branches || []).map(b => `<option value="${esc(b)}">`).join('')}</datalist>` : ''}${params.map(field).join('')}<datalist id="dl-psec"></datalist>`, async d => {
    const body = Object.fromEntries(Object.entries(d).filter(([k]) => k.startsWith('v_')).map(([k, v]) => [k.slice(2), v]));
    const r = await api(`/jobs/${id}/trigger`, { method: 'POST', body: { params: body, ...(d.ref ? { ref: d.ref } : {}) } }); location.hash = `#/runs/${r.id}`;
  }).querySelector('[type=submit]').textContent = 'Build';
  // parameters named …secret get the stored secret names (login secrets first; values never reach the UI)
  if (params.some(p => /secret$/i.test(p.name))) api('/secrets').then(l => { const d = document.getElementById('dl-psec'); if (d) d.innerHTML = [...new Set(l.sort((a, b) => (b.type === 'login') - (a.type === 'login')).map(x => x.name.split('/').pop()))].map(n => `<option value="${esc(n)}">`).join(''); }).catch(() => {});
  if (j?.branches) api(`/jobs/${id}/branches`).then(r => { const d = document.getElementById('dl-br'); if (d) d.innerHTML = r.branches.map(b => `<option value="${esc(b)}">`).join(''); }).catch(() => {});
  document.getElementById('bref')?.addEventListener('change', e => { if (e.target.value && e.target.value !== ref) { e.target.closest('.scrim').remove(); buildForm(id, e.target.value).catch(err => toast(err.message)); } });
}
function newJob() {
  drawer(`<h1>New job</h1><p class="sub">An agent clones the repository and runs the pipeline file.</p>
    <label>Name</label><input name="name" required pattern="[A-Za-z0-9_.\\-]+" placeholder="my-project">
    <label>Repository (Git URL or path on the agent)</label><input name="repo" required placeholder="https://github.com/me/app.git">
    <label>Branch</label><input name="ref" value="main">
    <label>Pipeline file</label><input name="file" value="pipeline.py">${jobForm()}`, async d => { d.params = paramDefs(d); d.workspace = WS || 'default'; await api('/jobs', { method: 'POST', body: d }); toast('Job created'); route(); });
}
function editJob(id) {
  const j = pipeData.jobs.find(x => x.id === id);
  drawer(`<h1>${esc(j.name)}</h1><p class="sub">The name stays fixed, its runs are attached to it.</p>
    <label>Repository</label><input name="repo" required value="${esc(j.repo)}">
    <label>Branch</label><input name="ref" value="${esc(j.ref)}">
    <label>Pipeline file</label><input name="file" value="${esc(j.file)}">${jobForm(j)}
    <input type="hidden" name="monitor" value="0"><label class="check"><input type="checkbox" name="monitor" value="1"${pipeData.flags?.includes(j.name) ? ' checked' : ''}> Show on the build monitor</label>
    ${ROLE === 'admin' ? `<label>GitHub webhook</label><div class="acts" style="justify-content:flex-start">${j.hook ? '<span class="sub">active</span>' : '<span class="sub">off</span>'}
      <button class="btn sm" type="button" data-act="hook" data-id="${id}" data-on="${j.hook ? 1 : 0}">${j.hook ? 'Rotate secret' : 'Create webhook'}</button>
      ${j.hook ? `<button class="btn sm ghost danger" type="button" data-act="delhook" data-id="${id}">Remove</button>` : ''}</div>` : ''}
    <label>Danger zone</label><div class="acts" style="justify-content:flex-start"><button class="btn sm ghost danger" type="button" data-act="deljob" data-id="${id}">Delete job</button></div>`, async d => { d.params = paramDefs(d); const mon = d.monitor === '1'; delete d.monitor; await api(`/jobs/${id}`, { method: 'PATCH', body: d }); if (mon !== !!pipeData.flags?.includes(j.name)) await api('/monitor/flags', { method: 'PUT', body: { pipeline: j.name, on: mon } }); toast('Saved'); route(); });
}
function hookShow(id, r) {
  const url = location.href.split('#')[0].replace(/[^/]*$/, '') + r.url.replace(/^\//, '');
  drawer(`<h1>GitHub webhook</h1><p class="sub">Shown only now. In GitHub: Settings → Webhooks → Add webhook, content type <code>application/json</code>, event "Just the push event". Commits with <code>[skip ci]</code> do not run.</p>
    <label>Payload URL</label><div class="secret">${esc(url)}</div><label>Secret</label><div class="secret">${esc(r.secret)}</div>`, () => { route(); return true; })
    .querySelector('[type=submit]').textContent = 'Done';
}

// ---------- Runs ----------
// ---------- Workspaces ----------
async function loadWs() { WSLIST = await api('/workspaces'); if (!WSLIST.some(w => w.name === WS)) { WS = WSLIST.some(w => w.name === 'default') ? 'default' : (WSLIST[0]?.name || ''); localStorage.setItem('conduit.ws', WS); } }
// ---------- Runs ----------
async function viewRuns() {
  shell('#/runs', '<div class="head"><h1>Runs</h1></div><div class="empty">loading …</div>');
  const runs = await api('/runs?limit=100' + wsq('&'));
  document.getElementById('main').innerHTML = `<div class="head"><h1>Runs</h1><span class="sub" id="runcount">the last ${runs.length} · live</span><span style="flex:1"></span>
    <form id="logsearch" class="row" style="gap:6px"><input name="q" minlength="3" maxlength="200" placeholder="Search logs (last 500 runs)" value="${esc(LOGQ)}" style="width:280px"><button class="btn">Search</button></form></div>
    <div id="loghits"></div><div class="card" style="padding:4px 8px" id="runlist"></div>`;
  drawRunList(runs);
  const f = document.getElementById('logsearch');
  f.addEventListener('submit', e => { e.preventDefault(); LOGQ = f.q.value.trim(); searchLogs(); });
  if (LOGQ) searchLogs();
}
function drawRunList(runs) {
  const box = document.getElementById('runlist'); if (!box) return;
  document.getElementById('runcount').textContent = `the last ${runs.length} · live`;
  box.innerHTML = runs.length ? `<table class="runs"><thead><tr><th>Status</th><th>Pipeline</th><th>Source</th><th>Commit</th><th>Duration</th><th>Started</th></tr></thead><tbody>
    ${runs.map(r => `<tr class="click" data-go="#/runs/${r.id}"><td>${st(rst(r))}</td><td><b>${esc(r.pipeline)}</b> <span class="sub">#${r.number}</span></td>
      <td>${esc(r.source)}${r.meta.route ? ` · <b>${esc(ROUTE[r.meta.route] || r.meta.route)}</b>` : ''}${r.agent ? ` · <span class="sub">${esc(r.agent)}</span>` : r.meta.host ? ` · <span class="sub">${esc(r.meta.host)}</span>` : ''}</td>
      <td class="mono">${r.meta.ref ? `<span class="tag">⎇ ${esc(r.meta.ref)}</span> ` : ''}${esc(r.meta.commit || '')} <span class="sub">${esc((r.meta.message || '').slice(0, 50))}</span></td>
      <td class="nw">${r.finished && r.started ? dur(r.finished - r.started) : r.started && ACTIVE.includes(r.status) ? dur(Date.now() / 1000 - r.started) + '…' : '–'}</td><td class="nw">${ago(r.created)}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">No runs yet.</div>';
}
// ---------- Activity: running and queued runs in the sidebar, live Runs list (polled, paused in background tabs) ----------
const ACTIVE = ['running', 'starting', 'waiting', 'queued'];
const ACT = { runs: [], sig: '', busy: false };
function actHtml() {
  const a = ACT.runs.filter(r => ACTIVE.includes(r.status));
  if (!a.length) return '<div class="sub">Idle</div>';
  const q = a.filter(r => r.status === 'queued').length, run = a.length - q;
  return `<div class="sub">${run} running${q ? ` · ${q} queued` : ''}</div>` + a.slice(0, 6).map(r =>
    `<a href="#/runs/${r.id}" title="${esc(ST[r.status] || r.status)}"><i class="dot ${esc(r.status)}"></i><span>${esc(r.pipeline)}</span><span class="sub">#${r.number}</span></a>`).join('') +
    (a.length > 6 ? `<a href="#/runs" class="sub">+${a.length - 6} more</a>` : '');
}
async function activity() {
  if (!me || ACT.busy || document.hidden) return;
  ACT.busy = true;
  try {
    const runs = await api('/runs?limit=100' + wsq('&'));
    const sig = JSON.stringify(runs.map(r => [r.id, r.status, r.finished]));
    ACT.runs = runs;
    const box = document.getElementById('activity'); if (box) box.innerHTML = actHtml();
    if (location.hash === '#/runs') { if (sig !== ACT.sig) drawRunList(runs); else if (runs.some(r => ACTIVE.includes(r.status))) drawRunList(runs); }
    ACT.sig = sig;
  } catch { /* offline or logged out: next tick */ } finally { ACT.busy = false; }
}
setInterval(activity, 3000);
document.addEventListener('visibilitychange', activity);
let LOGQ = '';
async function searchLogs() {
  const box = document.getElementById('loghits');
  if (!box) return;
  if (LOGQ.length < 3) { box.innerHTML = ''; return; }
  box.innerHTML = '<div class="empty">searching …</div>';
  const hits = await api('/search/logs?limit=100&q=' + encodeURIComponent(LOGQ) + wsq('&')).catch(e => { toast(e.message); return []; });
  const mark = t => esc(t).replace(new RegExp(esc(LOGQ).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'), m => `<mark>${m}</mark>`);
  box.innerHTML = `<div class="card" style="padding:4px 8px;margin-bottom:16px"><h2 style="padding:10px 8px 0">${hits.length}${hits.length === 100 ? '+' : ''} log line${hits.length === 1 ? '' : 's'} with “${esc(LOGQ)}”</h2>${hits.length ? `<table class="runs"><tbody>${hits.map(h => `<tr class="click" data-go="#/runs/${h.run}"><td>${st(rst(h))}</td><td><b>${esc(h.pipeline)}</b> #${h.number}</td><td class="sub">${esc(h.step || '')}</td><td class="mono" style="white-space:pre-wrap;word-break:break-all">${mark(h.text)}</td><td class="sub">${ago(h.t)}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">Nothing found.</div>'}</div>`;
}

const RUN = { id: null, after: 0, events: [], step: null, run: null, open: {} };
let es = null, drawQ = false;   // live stream of the run view (SSE); polling only as a fallback
function stopStream() { if (es) { es.close(); es = null; } }
function redraw() { if (drawQ) return; drawQ = true; requestAnimationFrame(() => { drawQ = false; if (RUN.run && location.hash === '#/runs/' + RUN.id) drawRun(RUN.run); }); }
async function viewRun(id) {
  if (RUN.id !== id) Object.assign(RUN, { id, after: 0, events: [], step: null, run: null, tests: [], trend: null, flaky: [], trendKey: '', times: null, timesFor: '', act: [], actKey: '', open: {} });
  shell('#/runs', '<div class="empty">loading …</div>');
  stopStream();
  if (!window.EventSource) return pollRun();
  const src = new EventSource(`api/runs/${id}/stream?after=${RUN.after}`);
  es = src;
  src.addEventListener('events', e => { if (es !== src) return; const evs = JSON.parse(e.data); RUN.events.push(...evs); RUN.after = evs.at(-1).seq; redraw(); });
  src.addEventListener('run', e => { if (es !== src) return; const d = JSON.parse(e.data); RUN.run = d.run; RUN.appr = d.approvals; RUN.kids = d.kids; RUN.arts = d.artifacts || []; RUN.tests = d.tests || []; loadTrend(d.run); loadTimes(d.run); redraw(); });
  src.addEventListener('end', () => { if (es === src) stopStream(); });
  src.onerror = () => {   // dropped connection: the browser reconnects by itself (Last-Event-ID); closed for good (401/503): polling
    if (es === src && src.readyState === EventSource.CLOSED) { stopStream(); pollRun(); }
  };
}
async function pollRun() { await refreshRun(); clearInterval(timer); timer = setInterval(refreshRun, 1500); }
async function refreshRun(force = false) {
  const id = RUN.id;
  const [run, evs, appr, kids, arts, tests] = await Promise.all([api(`/runs/${id}`), api(`/runs/${id}/events?after=${RUN.after}`), api(`/runs/${id}/approvals`), api(`/runs?parent=${id}`), api(`/runs/${id}/artifacts`), api(`/runs/${id}/tests`)]);
  if (RUN.id !== id) return;
  RUN.appr = appr; RUN.kids = kids; RUN.run = run; RUN.arts = arts; RUN.tests = tests; loadTrend(run); loadTimes(run);
  RUN.events.push(...evs); if (evs.length) RUN.after = evs.at(-1).seq;
  const done = ['success', 'failed', 'cancelled'].includes(run.status) && !kids.some(k => !['success', 'failed', 'cancelled'].includes(k.status));
  if (done && !evs.length && !force && document.getElementById('log')) { clearInterval(timer); return; }
  drawRun(run);
  if (done) clearInterval(timer);
}
function levels(steps) {
  const lv = {}, by = Object.fromEntries(steps.map(s => [s.name, s]));
  const L = n => lv[n] ??= Math.max(-1, ...[...(by[n]?.needs || []), ...(by[n]?.after || [])].filter(d => by[d]).map(L)) + 1;
  steps.forEach(s => L(s.name));
  const cols = [];
  steps.forEach(s => (cols[lv[s.name]] ??= []).push(s));
  return cols;
}
// Redrawing replaces the page's nodes: a selection (or a drag that is making one) would lose its anchor and the
// browser stretches it over the new content. So while the reader selects text in the page, the redraw waits.
let SEL_DRAG = false;
const selecting = () => { const s = getSelection(), m = document.getElementById('main');
  return SEL_DRAG || !!(s && !s.isCollapsed && m && (m.contains(s.anchorNode) || m.contains(s.focusNode))); };
document.addEventListener('mousedown', e => { if (e.button === 0 && e.target.closest?.('#main')) SEL_DRAG = true; });
document.addEventListener('mouseup', () => { SEL_DRAG = false; setTimeout(flushRun, 0); });
document.addEventListener('selectionchange', () => flushRun());
function flushRun() { if (RUN.deferred && !selecting() && RUN.run && location.hash.startsWith('#/runs/')) drawRun(RUN.run); }
function drawRun(run) {
  if (selecting()) { RUN.deferred = true; return; }
  RUN.deferred = false;
  const theme = RUN.events.filter(e => e.kind === 'ui' && e.widget.type === 'theme').map(e => e.widget).reduce((a, w) => ({ ...a, ...Object.fromEntries(Object.entries(w).filter(([, v]) => v)) }), {});
  const main = document.getElementById('main');
  if (theme.accent && CSS.supports('color', theme.accent)) main.style.setProperty('--acc', theme.accent); else main.style.removeProperty('--acc');
  const scroll = {};   // per step log: keep following the end, or keep the reader's position
  for (const el of document.querySelectorAll('.slog[data-s]')) scroll[el.dataset.s] = el.scrollTop + el.clientHeight >= el.scrollHeight - 30 ? null : el.scrollTop;
  const now = Date.now() / 1000, runtime = run.started ? dur((run.finished || now) - run.started) : '–', eta = runEta(run, now);
  const nodeTime = s => {
    const [el, med] = stepEta(s, now);
    if (el == null) return s.duration != null ? dur(s.duration) : s.reason ? esc(s.reason) : '–';
    return dur(el) + (med ? (el > med * 1.2 ? ` <span class="eta" title="usually ${dur(med)}">⚠ usually ${dur(med)}</span>` : ` <span class="eta">/ ~${dur(med)}</span>`) : '');
  };
  const nodeBar = s => { const [el, med] = stepEta(s, now); return el != null && med ? ` style="width:${Math.min(97, 100 * el / med).toFixed(1)}%"` : ''; };
  const graph = levels(run.steps).map(col => `<div class="col">${col.map(s => `<div class="node ${esc(s.status)} ${RUN.step === s.name ? 'sel' : ''}" data-step="${esc(s.name)}">
      <div class="n"><span title="${esc(s.name)}">${esc(s.title || s.name)}</span>${st(s.status || 'pending')}</div>${s.description ? `<div class="desc" title="${esc(s.description)}">${esc(s.description)}</div>` : ''}${s.when ? `<div class="cond" title="runs only ${esc(s.when)}">⎇ ${esc(s.when)}</div>` : ''}<div class="img" title="${esc(s.image)}${s.after?.length ? ' · after: ' + esc(s.after.join(', ')) : ''}">${esc(s.image || '')} · ${nodeTime(s)}</div><div class="bar"${nodeBar(s)}></div></div>`).join('')}</div>`).join('');
  const byStep = {};
  for (const e of RUN.events) if (e.kind === 'log' || e.kind === 'step_end') (byStep[e.step] ??= []).push(e);
  const t0 = run.started || run.created;
  const ts = e => e.t ? `<span class="ts" title="+${dur(Math.max(0, e.t - t0))} after start">${new Date(e.t * 1000).toLocaleTimeString([], { hour12: false })}</span>` : '<span class="ts"></span>';
  const logHtml = L => { let ln = 0; return L.map(e => {
    if (e.kind === 'step_end') return `<div class="l">${ts(e)}<span class="ln"></span><span class="ev">■ ${esc(ST[e.status] || e.status)}${e.duration ? ` in ${dur(e.duration)}` : ''}${e.reason ? ` (${esc(e.reason)})` : ''}</span></div>`;
    const cls = e.cmd ? 'cmd' : e.text.startsWith('✗') ? 'bad' : '';
    return `<div class="l">${ts(e)}<span class="ln">${++ln}</span><span class="${cls}">${esc(e.text)}</span></div>`;
  }).join(''); };
  actFor(run);
  const isOpen = x => RUN.open[x.name] ?? ['failed', 'waiting'].includes(x.status);   // running logs stay closed until opened
  const stepList = run.steps.map(x => {
    const L = byStep[x.name] || [], n = L.filter(e => e.kind === 'log').length, open = isOpen(x);
    const panels = RUN.act.filter(([n]) => n === x.name).map(([, a]) => actPanel('', a, x.status === 'running')).join('');
    return `<div class="sblock ${esc(x.status || 'pending')}${open ? ' open' : ''}" id="sb-${esc(x.name)}">
      <div class="shead">${st(x.status || 'pending')}<b title="${esc(x.name)}">${esc(x.title || x.name)}</b>${x.title ? `<span class="sub mono">${esc(x.name)}</span>` : ''}${x.description ? `<span class="sub desc">${esc(x.description)}</span>` : ''}<span class="sp" style="flex:1"></span><span class="sub">${n ? n + ' lines · ' : ''}${nodeTime(x)}</span>${n ? `<button type="button" class="logbtn" data-act="scopy" data-s="${esc(x.name)}" title="Copy the log (${n} lines)"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg></button>` : ''}<button type="button" class="logbtn${open ? ' on' : ''}" data-act="stoggle" data-s="${esc(x.name)}" title="${open ? 'Hide' : 'Show'} log"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h9l4 4v14H6zM9 9h6M9 13h6M9 17h4"/></svg></button></div>
      ${panels}
      ${open ? `<div class="log slog" data-s="${esc(x.name)}">${logHtml(L) || '<div class="l"><span></span><span></span><span class="ev">no output yet</span></div>'}</div>` : ''}</div>`;
  }).join('');
  // Lines of the agent/server outside any step (clone failed, pipeline.py did not load, agent lost): otherwise invisible.
  const known = new Set(run.steps.map(s => s.name));
  const other = RUN.events.filter(e => e.kind === 'log' && !known.has(e.step));
  const otherLog = other.length ? `<div class="sblock ${other.some(e => e.text.startsWith('✗')) ? 'failed' : ''} open" id="sb-agent">
      <div class="shead"><b>Agent</b><span class="sub desc">outside the pipeline's steps</span><span class="sp" style="flex:1"></span><span class="sub">${other.length} lines</span></div>
      <div class="log slog" data-s="agent">${logHtml(other)}</div></div>` : '';
  const widgets = testWidget() + RUN.events.filter(e => e.kind === 'ui' && e.widget.type !== 'theme' && (!RUN.step || e.widget.step === RUN.step)).map(e => widget(e.widget)).join('');
  const m = run.meta;
  main.innerHTML = `<div class="runhead"><div class="row"><a href="${esc(BACK[0])}" class="sub">← ${BACK[1]}</a></div>
    <div class="row" style="margin-top:8px"><h1>${esc(theme.title || run.pipeline)} <span class="sub">#${run.number}</span></h1>${st(rst(run))}<span class="sp" style="flex:1"></span>
    ${run.status === 'queued' ? `<button class="btn sm danger" data-act="cancel" data-id="${run.id}">Cancel</button>` : ['starting', 'running'].includes(run.status) ? (run.cancel_req ? '<span class="sub">aborting…</span>' : `<button class="btn sm danger" data-act="cancel" data-id="${run.id}">■ Abort</button>`) : ''}
    ${run.job && ['failed', 'cancelled'].includes(run.status) && (run.steps || []).some(s => s.status === 'success') ? `<button class="btn sm" data-act="rerun" data-id="${run.id}" title="New run of the same commit that skips the steps that passed">↻ From failed step</button>` : ''}
    ${run.job ? `<button class="btn sm pri" data-act="trigger" data-id="${run.job}" data-from="${run.id}"${Object.keys(m.params || {}).length ? ' title="Build again with the parameters of this run"' : ''}>▶ Build</button>` : ''}</div>
    ${runMeta(run, runtime, eta)}</div>
    ${(RUN.appr || []).filter(a => a.status === 'approved' && String(a.by || '').startsWith('auto:')).map(a => `<div class="sub" style="margin:6px 0">✓ ${esc(a.step)} auto-approved (${esc(a.by.slice(5).trim())})</div>`).join('')}
    ${(RUN.appr || []).filter(a => a.status === 'pending').map(a => `<div class="card approval"><b>⏸ ${esc(a.step)}</b> awaits approval: ${esc(a.message)}${a.approvers?.length ? ` <span class="sub">(approvers: ${esc(a.approvers.join(', '))})</span>` : ''} <span class="sp" style="flex:1"></span><button class="btn sm pri" data-act="approve" data-id="${run.id}" data-step="${esc(a.step)}">✓ Approve</button> <button class="btn sm danger" data-act="reject" data-id="${run.id}" data-step="${esc(a.step)}">Reject</button></div>`).join('')}
    ${RUN.kids?.length ? `<div class="card" style="margin-bottom:16px"><h2>Triggered pipelines</h2><table class="runs"><tbody>${RUN.kids.map(k => `<tr class="click" data-go="#/runs/${k.id}"><td>${st(rst(k))}</td><td><b>${esc(k.pipeline)}</b> #${k.number}</td><td class="mono">${esc(Object.entries(k.meta.params || {}).map(([a, b]) => a + '=' + b).join(' '))}</td><td>${k.finished && k.started ? dur(k.finished - k.started) : '–'}</td></tr>`).join('')}</tbody></table></div>` : ''}
    <div class="card" style="margin-bottom:16px"><h2>Flow</h2><div class="graph">${graph || `<span class="sub">${['failed', 'cancelled'].includes(run.status) ? 'No steps: the run ended before the pipeline was loaded (see Agent below).' : 'Steps appear once an agent picks up the run …'}</span>`}</div></div>
    <div class="split"><div class="steplist">${otherLog}${stepList || (otherLog ? '' : '<div class="sub">Steps appear once an agent picks up the run …</div>')}</div>
      <div class="widgets${widgets || artCard(run) ? '' : ' none'}"><h2>Results</h2>${widgets || '<div class="sub">The pipeline can show badges, metrics, links, tables and text here with <code>ctx.ui.*</code>.</div>'}${artCard(run)}</div></div>`;
  for (const el of document.querySelectorAll('.slog[data-s]')) { const v = scroll[el.dataset.s]; el.scrollTop = v == null ? el.scrollHeight : v; }
}
document.addEventListener('click', e => {   // a node in the flow graph opens its step block and scrolls to it
  const s = e.target.closest('.node[data-step]'); if (!s || !RUN.run || !location.hash.startsWith('#/runs/')) return;
  RUN.open[s.dataset.step] = true; getSelection().removeAllRanges(); drawRun(RUN.run); document.getElementById('sb-' + s.dataset.step)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
});
async function copyText(text) {   // the Clipboard API needs HTTPS or localhost; otherwise the old execCommand way
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  const ta = Object.assign(document.createElement('textarea'), { value: text, readOnly: true });
  ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0'; document.body.append(ta); ta.select();
  try { if (!document.execCommand('copy')) throw new Error('copy refused'); } finally { ta.remove(); }
}
document.addEventListener('click', async e => {   // copy a step's whole log (also the lines not drawn), as plain text
  const b = e.target.closest('[data-act="scopy"]'); if (!b || !RUN.run) return; e.stopPropagation();
  const lines = RUN.events.filter(x => x.kind === 'log' && x.step === b.dataset.s).map(x => x.text);
  try { await copyText(lines.join('\n') + '\n'); toast(`Log of ${b.dataset.s} copied (${lines.length} lines)`); }
  catch (err) { toast(`Copy failed: ${err.message || err}`); }
}, true);
document.addEventListener('click', e => {
  const h = e.target.closest('[data-act="stoggle"]'); if (!h || !RUN.run) return; e.stopPropagation();
  const x = RUN.run.steps.find(y => y.name === h.dataset.s); if (!x) return;
  const was = h.closest('.sblock').classList.contains('open'); RUN.open[x.name] = !was; getSelection().removeAllRanges(); drawRun(RUN.run);
}, true);

async function loadTrend(run) {   // once per run view, and again when the run's test count changes
  const key = run.pipeline + ':' + (RUN.tests || []).length + ':' + run.status;
  if (RUN.trendKey === key || !(RUN.tests || []).length) return;
  RUN.trendKey = key;
  const id = RUN.id, p = encodeURIComponent(run.pipeline);
  const [t, fl] = await Promise.all([api(`/pipelines/${p}/tests?limit=30`).catch(() => null), api(`/pipelines/${p}/flaky?limit=30`).catch(() => [])]);
  if (RUN.id === id) { RUN.trend = t; RUN.flaky = fl; redraw(); }
}
// Run facts under the title: what ran (time, branch, commit, who, where), then parameters and links as chips.
function runMeta(run, runtime, eta) {
  const m = run.meta, usual = RUN.times?.total && !['running', 'starting'].includes(run.status);
  const facts = [
    `<span title="${usual ? `median of the last ${RUN.times.runs} successful runs: ${dur(RUN.times.total)}` : ''}">⏱ ${runtime}${eta != null ? ` · ETA ~${dur(eta)}` : usual ? ` <span class="sub">(usually ${dur(RUN.times.total)})</span>` : ''}</span>`,
    m.branch ? `<span>⎇ ${esc(m.branch)}</span>` : '',
    m.commit ? `<span class="commit" title="${esc(m.message || '')}"><span class="mono">${esc(String(m.commit).slice(0, 10))}</span> ${esc((m.message || '').split('\n')[0])}</span>` : '',
    `<span>${esc(m.by || '?')} · ${ago(run.created)}</span>`,
    `<span class="sub">${esc(run.source)}${run.agent ? ' on ' + esc(run.agent) : ''}${m.host ? ' · 🖥 ' + esc(m.host) : ''}</span>`,
  ];
  const links = [
    m.route ? `<span class="kv"><i>route</i>${esc(ROUTE[m.route] || m.route)}</span>` : '',
    m.parent ? `<a class="kv" href="#/runs/${esc(m.parent)}"><i>↖</i>release run</a>` : '',
    m.rerun_of ? `<a class="kv" href="#/runs/${esc(m.rerun_of)}"><i>↻</i>re-run of #${esc(m.rerun_number)}</a>` : '',
    ...Object.entries(m.params || {}).map(([k, v]) => `<span class="kv" title="${esc(k)}=${esc(v)}"><i>${esc(k)}</i>${esc(v) || '<span class="sub">empty</span>'}</span>`),
  ].filter(Boolean);
  return `<div class="meta" style="margin-top:8px">${facts.join('')}</div>${links.length ? `<div class="kvs">${links.join('')}</div>` : ''}`;
}
const testSum = (T, k) => T.reduce((a, t) => a + t[k], 0);
function testPills(T) {
  const pill = (n, label, c) => n ? `<span class="st" style="--c:${c}">${n} ${label}</span>` : '';
  return `<b>${testSum(T, 'passed')}/${testSum(T, 'total')} passed</b>${pill(testSum(T, 'failed'), 'failed', 'var(--err)')}${pill(testSum(T, 'errors'), 'errors', 'var(--err)')}${pill(testSum(T, 'skipped'), 'skipped', 'var(--dim)')}`;
}
function testTrend() {   // pass/fail bars of the pipeline's last runs, each a link to its run
  const tr = RUN.trend || [], max = Math.max(1, ...tr.map(x => x.total));
  return tr.length > 1 ? `<div class="trend" title="last ${tr.length} runs">${tr.map(x => `<a href="#/runs/${x.run}" title="#${x.number}: ${x.passed} passed, ${x.failed + x.errors} failed, ${x.skipped} skipped" class="${x.run === RUN.id ? 'cur' : ''}" style="height:${Math.max(8, 100 * x.total / max)}%"><i style="flex:${x.failed + x.errors};background:var(--err)"></i><i style="flex:${x.skipped};background:var(--dim)"></i><i style="flex:${x.passed};background:var(--ok)"></i></a>`).join('')}</div>` : '';
}
function flakyBox(open) {
  const FL = RUN.flaky || [];
  return FL.length ? `<details class="cases"${open ? ' open' : ''}><summary><span class="st" style="--c:var(--warn)">${FL.length} flaky</span> <span class="sub">passed and failed within the last ${(RUN.trend || []).length || 30} runs</span></summary><table class="runs"><tbody>${FL.map(f => `<tr class="click" data-go="#/runs/${f.last_failed_run}"><td><b>${esc(f.name)}</b> <span class="sub mono">${esc(f.classname)}</span></td><td>${f.fails}/${f.runs} failed</td><td>${f.flips} changes${f.same_commit ? ' · <b>same commit</b>' : ''}</td><td class="sub">${esc(f.message)}</td></tr>`).join('')}</tbody></table></details>` : '';
}
// Tests summary at the top of Results (all reports of the run, or of the selected step): counts, trend, flaky;
// a click on the counts opens every case in the side panel. Per-report widgets (kit.maven) open their own.
function testWidget() {
  const T = (RUN.tests || []).filter(t => !RUN.step || t.step === RUN.step);
  if (!T.length) return '';
  const bad = testSum(T, 'failed') + testSum(T, 'errors'), FL = (RUN.flaky || []).length;
  return `<div class="w tests ${bad ? 'err' : 'ok'}"><div class="lb"><span>Tests</span><span>${esc(T.map(t => t.label || t.step).join(', '))}</span></div>
    <div class="click" data-act="tests" data-id="*" title="show the test cases"><div class="row" style="gap:6px;flex-wrap:wrap;align-items:center">${testPills(T)}</div>
    <div class="sub">${dur(testSum(T, 'time'))}${FL ? ` · <span style="color:var(--warn)">${FL} flaky</span>` : ''}</div></div>${testTrend()}</div>`;
}
// failed/error/skipped cases (with their output), then all cases by class: the test panels
function testCases(T) {
  const sum = k => T.reduce((a, t) => a + t[k], 0), bad = sum('failed') + sum('errors');
  const all = T.flatMap(t => t.cases.map(c => ({ ...c, step: t.step, label: t.label || t.step })));
  const cases = all.filter(c => c.status !== 'passed');   // failed/error/skipped, as before (older runs store only these)
  const byClass = {};
  for (const c of all) (byClass[(T.length > 1 ? c.label + ' · ' : '') + (c.classname || '–')] ??= []).push(c);
  const stored = all.length < sum('total') ? ` <span class="sub">(${all.length} of ${sum('total')} stored)</span>` : '';
  const allBox = all.some(c => c.status === 'passed') ? `<details class="cases" open><summary><b>All ${all.length} cases</b>${stored}</summary>
    <table class="runs tcases"><tbody>${Object.keys(byClass).sort().map(k => `<tr class="grp"><td colspan="3"><b class="mono">${esc(k)}</b> <span class="sub">${byClass[k].length} · ${dur(byClass[k].reduce((a, c) => a + (c.time || 0), 0))}</span></td></tr>`
      + byClass[k].sort((x, y) => x.name.localeCompare(y.name)).map(c => `<tr><td><span class="st ${c.status === 'passed' ? 'success' : c.status === 'skipped' ? 'skipped' : 'failed'}">${esc(c.status)}</span></td><td>${esc(c.name)}${c.message ? ` <span class="sub">${esc(c.message)}</span>` : ''}</td><td class="sub mono">${(c.time || 0).toFixed(2)} s</td></tr>`).join('')).join('')}</tbody></table></details>` : '';
  const FL = RUN.flaky || [], isFlaky = c => FL.find(f => f.name === c.name && f.classname === c.classname && f.label === (c.label || ''));
  return `${cases.length ? `<div class="cases">${cases.map(c => `<details${bad && c.status !== 'skipped' && cases.length < 6 ? ' open' : ''}><summary><span class="st ${c.status === 'skipped' ? 'skipped' : 'failed'}">${esc(c.status)}</span> <b>${esc(c.name)}</b>${isFlaky(c) ? ' <span class="st" style="--c:var(--warn, #d9a400)" title="passed and failed in recent runs">flaky</span>' : ''} <span class="sub mono">${esc(c.classname)}</span> <span class="sub">${esc(c.message)}</span></summary>${c.output ? `<pre class="mono">${esc(c.output)}</pre>` : ''}</details>`).join('')}</div>` : ''}${allBox}`;
}
function testReports(label, step) {   // the reports behind a test widget (label "Unit-Tests", "Unit-Tests: 12/12", …); "*": all
  if (label === '*') return (RUN.tests || []).filter(t => !RUN.step || t.step === RUN.step);
  return (RUN.tests || []).filter(t => t.step === step && label.startsWith(t.label || t.step));
}
function testsPanel(label, step) {
  const T = testReports(label, step), all = label === '*';
  if (!T.length) return;
  panel(`<h1>${all ? 'Tests' : esc(T.map(t => t.label || t.step).join(', '))}</h1><div class="row" style="gap:10px;align-items:center;flex-wrap:wrap"><span class="sub">${all ? esc(T.map(t => t.label || t.step).join(', ')) : 'step ' + esc(step)}</span>
    ${testPills(T)}<span class="sub">${dur(testSum(T, 'time'))}</span>${all ? `<span style="flex:1"></span>${testTrend()}` : ''}</div>
    ${testCases(T)}${all ? flakyBox(false) : ''}`);
}
function fsize(n) { return n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : n < 1073741824 ? (n / 1048576).toFixed(1) + ' MB' : (n / 1073741824).toFixed(2) + ' GB'; }
function artCard(run) {
  const a = (RUN.arts || []).filter(x => !RUN.step || x.step === RUN.step);
  if (!a.length) return '';
  return `<h2 style="margin-top:16px">Artifacts</h2><table class="arts"><tbody>${a.map(x => `<tr><td class="mono">${/\.html?$/i.test(x.name) ? `<a href="api/runs/${run.id}/artifacts/${x.id}?view=1" target="_blank" rel="noopener" title="open in a new tab">${esc(x.name)} ↗</a> <a class="sub" href="api/runs/${run.id}/artifacts/${x.id}" download title="download">⤓</a>` : `<a href="api/runs/${run.id}/artifacts/${x.id}" download>${esc(x.name)}</a>`}${x.copied ? ` <span class="sub" title="taken over from run ${esc(x.copied)}">↺</span>` : ''}</td><td class="sub">${esc(x.step)}</td><td class="sub mono">${fsize(x.size || 0)}</td></tr>`).join('')}</tbody></table>`;
}
function md(t) { // deliberately small: escape, then **bold**, `code`, lines
  return esc(t).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>').replace(/`([^`]+)`/g, '<code>$1</code>').split(/\n{2,}/).map(p => `<p>${p.replace(/\n/g, '<br>')}</p>`).join('');
}
function widget(w) {
  const isTests = ['metric', 'progress'].includes(w.type) && testReports(w.label, w.step).length;
  if (isTests) return widgetBody(w).replace('<div class="w ', `<div title="show the test cases" data-act="tests" data-id="${esc(w.label)}" data-step="${esc(w.step)}" class="w click `);
  return widgetBody(w);
}
const SEV_SHORT = { critical: 'C', high: 'H', medium: 'M', low: 'L' };
function sevChips(counts) {   // C 12 | H 28 | M 39 | L 3, coloured; zero counts dimmed
  return `<div class="sevs">${Object.entries(counts || {}).map(([k, n]) => `<span class="sev ${esc(k)}${n ? '' : ' zero'}" title="${esc(k)}">${esc(SEV_SHORT[k] || k)} ${n}</span>`).join('')}</div>`;
}
function findingsPanel(label, step) {
  const w = RUN.events.filter(e => e.kind === 'ui' && e.widget.type === 'findings' && e.widget.label === label && e.widget.step === step).pop()?.widget;
  if (!w) return;
  const rows = w.rows || [], cols = [...new Set(rows.flatMap(r => Object.keys(r)))];
  const total = Object.values(w.counts || {}).reduce((a, n) => a + n, 0);
  const cell = (c, v) => c === 'Severity' ? `<span class="sev ${esc(v)}">${esc(v)}</span>` : esc(v);
  panel(`<h1>${esc(w.label)}</h1><div class="row" style="gap:10px;align-items:center"><span class="sub">step ${esc(w.step)}</span>${sevChips(w.counts)}</div>
    ${rows.length < total ? `<p class="sub">${rows.length} of ${total} findings shown, see the report artifact for all</p>` : ''}
    <table class="findings"><thead><tr>${cols.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${rows.map(r => `<tr>${cols.map(c => `<td>${cell(c, r[c])}</td>`).join('')}</tr>`).join('')}</tbody></table>`);
}
function widgetBody(w) {
  const tone = esc(w.tone || 'info'), lb = `<div class="lb"><span>${esc(w.label)}</span><span>${esc(w.step)}</span></div>`;
  switch (w.type) {
    case 'badge': return `<div class="w ${tone}">${lb}<div class="val">${esc(w.value)}</div></div>`;
    case 'metric': return `<div class="w ${tone}">${lb}<div class="val">${esc(w.value)} <small>${esc(w.unit)}</small></div></div>`;
    case 'progress': return `<div class="w ${tone}">${lb}<div class="val">${Math.round(w.value * 100)} <small>%</small></div><div class="pb"><i style="width:${w.value * 100}%"></i></div></div>`;
    case 'link': return /^https?:\/\//.test(w.value) ? `<div class="w">${lb}<a href="${esc(w.value)}" target="_blank" rel="noopener noreferrer">${esc(w.value)} ↗</a></div>` : '';
    case 'markdown': return `<div class="w">${lb}<div class="md">${md(w.text)}</div></div>`;
    case 'findings': {
      const total = Object.values(w.counts || {}).reduce((a, n) => a + n, 0);
      return `<div class="w ${tone}${total ? ' click' : ''}"${total ? ` data-act="findings" data-id="${esc(w.label)}" data-step="${esc(w.step)}" title="show the findings"` : ''}>${lb}<div class="val">${total} <small>findings</small></div>${sevChips(w.counts)}</div>`;
    }
    case 'table': { const cols = [...new Set((w.rows || []).flatMap(r => Object.keys(r)))]; return `<div class="w">${lb}<table><tr>${cols.map(c => `<th>${esc(c)}</th>`).join('')}</tr>${(w.rows || []).map(r => `<tr>${cols.map(c => `<td>${esc(r[c])}</td>`).join('')}</tr>`).join('')}</table></div>`; }
    default: return '';
  }
}

// ---------- Secrets ----------
const SECRET_TYPES = { key: 'Private key', token: 'Token', login: 'Username / password', file: 'Config file', '': 'Text' };
let SECRET_FILTER = null;
async function viewSecrets() {
  shell('#/secrets', '<div class="empty">loading …</div>');
  const all = await api('/secrets');
  const rows = all.filter(r => !r.name.includes('/') || (WS ? r.name.startsWith(WS + '/') : true))
    .map(r => ({ ...r, ws: r.name.includes('/') ? r.name.split('/')[0] : '', short: r.name.split('/').pop() }))
    .sort((a, b) => a.short.localeCompare(b.short) || a.ws.localeCompare(b.ws));
  const shadowed = r => !r.ws && rows.some(x => x.ws && x.short === r.short);
  const counts = Object.fromEntries(Object.keys(SECRET_TYPES).map(t => [t, rows.filter(r => (r.type || '') === t).length]));
  const shown = rows.filter(r => SECRET_FILTER == null || (r.type || '') === SECRET_FILTER);
  document.getElementById('main').innerHTML = `<div class="head"><h1>Secrets</h1><span class="sub">Values are never readable here; only runners with a token fetch them: <code>ctx.secret("NAME")</code></span><span class="sp"></span><button class="btn pri" data-act="newsecret">+ Secret</button></div>
    <div class="tags" style="margin:0 0 10px">${[[null, 'All', rows.length], ...Object.entries(SECRET_TYPES).map(([t, l]) => [t, l, counts[t]])].filter(x => x[2] || x[0] == null).map(([t, l, n]) => `<button class="tag ${SECRET_FILTER === t ? 'on' : ''}" data-act="secfilter" data-id="${t ?? '*'}">${esc(l)} <span class="sub">${n}</span></button>`).join(' ')}</div>
    <div class="card" style="padding:4px 8px">${shown.length ? `<table><thead><tr><th>Name</th><th>Type</th><th>Scope</th><th>Changed</th><th class="wide">by</th><th>Last used</th><th class="wide">Used by</th><th></th></tr></thead><tbody>${shown.map(r => `<tr><td class="mono">${esc(r.short)}</td><td class="sub">${esc({ key: 'Key', token: 'Token', login: 'Login', file: 'File', '': 'Text' }[r.type || ''] || r.type)}</td><td>${r.ws ? `<span class="tag on">${esc(r.ws)}</span>` : '<span class="sub">all workspaces</span>'}${shadowed(r) ? ' <span class="sub">(overridden in the workspace)</span>' : ''}</td><td>${ago(r.updated)}</td><td class="wide">${esc(r.updated_by)}</td><td>${r.last_used ? ago(r.last_used) : '<span class="sub">never</span>'}</td><td class="wide">${usedBy(r.uses)}</td>
      <td style="text-align:right"><button class="btn sm ghost" data-act="editsecret" data-id="${esc(r.name)}" data-type="${esc(r.type || '')}">Replace</button> <button class="btn sm ghost danger" data-act="delsecret" data-id="${esc(r.name)}">Delete</button></td></tr>`).join('')}</tbody></table>` : '<div class="empty">No secrets yet.</div>'}</div>`;
}
// pipelines that read a secret, newest first; the name links to the run of the last read
function usedBy(uses) {
  if (!uses?.length) return '';
  const one = u => `${u.run ? `<a href="#/runs/${encodeURIComponent(u.run)}">${esc(u.pipeline)}</a>` : esc(u.pipeline)} <span class="sub" title="${u.n} reads, last ${esc(new Date(u.last * 1000).toLocaleString())}">${ago(u.last)}</span>`;
  return uses.slice(0, 3).map(one).join('<br>') + (uses.length > 3 ? `<br><span class="sub" title="${esc(uses.slice(3).map(u => u.pipeline).join(', '))}">+${uses.length - 3} more</span>` : '');
}
function editSecret(name, type) {
  const [ws, short] = name?.includes('/') ? name.split('/') : ['', name || ''];
  const kind = name ? (type || '') : (SECRET_FILTER ?? 'token');
  const fields = t => t === 'login' ? `<label>Username</label><input name="username" required autocomplete="off"><label>Password</label><input name="password" type="password" required autocomplete="new-password">`
    : t === 'key' ? `<label>Private key (-----BEGIN … PRIVATE KEY-----)</label><textarea name="value" rows="6" required autocomplete="off" class="mono" placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"></textarea>`
    : t === 'file' ? `<label>File content (e.g. Maven settings.xml) <span class="sub">→ <code>ctx.secret_file("NAME")</code> gives a path</span></label><textarea name="value" rows="10" required autocomplete="off" class="mono" spellcheck="false"></textarea>`
    : t === 'token' ? `<label>Token</label><input name="value" type="password" required autocomplete="new-password">`
    : `<label>Value</label><textarea name="value" rows="4" required autocomplete="off"></textarea>`;
  const el = drawer(`<h1>${name ? 'Replace secret' : 'New secret'}</h1><label>Name (A-Z, 0-9, _)</label><input name="name" required pattern="[A-Za-z0-9_]+" value="${esc(short)}" ${name ? 'readonly' : ''}>
    <label>Scope (a secret of one workspace wins over one for all workspaces)</label><select name="ws" ${name ? 'disabled' : ''}><option value="">All workspaces</option>${WSLIST.map(w => `<option value="${esc(w.name)}" ${w.name === (name ? ws : WS) ? 'selected' : ''}>${esc(w.title || w.name)}</option>`).join('')}</select>
    <label>Type</label><select name="type" id="sec-type">${Object.entries(SECRET_TYPES).map(([t, l]) => `<option value="${t}" ${t === kind ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>
    <div id="sec-fields">${fields(kind)}</div>`, async d => {
    const sc = name ? ws : d.ws;
    const body = d.type === 'login' ? { type: 'login', username: d.username, password: d.password } : { type: d.type, value: d.value };
    await api(`/secrets/${sc ? sc + '/' : ''}${encodeURIComponent(d.name)}`, { method: 'PUT', body }); toast('saved'); route();
  });
  document.getElementById('sec-type').addEventListener('change', e => { document.getElementById('sec-fields').innerHTML = fields(e.target.value); });
  return el;
}

// ---------- Agents & Tokens ----------
async function viewAgents() {
  shell('#/agents', '<div class="empty">loading …</div>');
  const rows = await api('/agents');
  const origin = location.href.split('#')[0].replace(/\/$/, '');
  document.getElementById('main').innerHTML = `<div class="head"><h1>Agents & Tokens</h1><span class="sp"></span><button class="btn pri" data-act="newtoken">+ Token</button></div>
    <div class="grid two">
    <div class="card" style="grid-column:1/-1;display:flex;gap:14px;align-items:center;flex-wrap:wrap"><div style="flex:1;min-width:260px"><h2 style="margin:0 0 4px">Build monitor</h2><span class="sub">Full-screen view of the marked pipelines (checkbox in the job's edit view). For screens without a login: a link with a read key that opens only the monitor.</span></div>
      <a class="btn" href="monitor.html" target="_blank" rel="noopener">Open ↗</a><button class="btn pri" data-act="monkey">Create monitor link</button><button class="btn ghost danger" data-act="delmonkey">Revoke</button></div><div class="card" style="padding:4px 8px">${rows.length ? `<table><thead><tr><th>Token</th><th>Secrets</th><th>May start</th><th>Created</th><th>Last used</th><th></th></tr></thead><tbody>${rows.map(r => `<tr><td><b>${esc(r.name)}</b></td><td class="mono">${esc(r.secrets === '*' ? 'all' : r.secrets === '-' ? 'none' : r.secrets)}</td><td class="mono">${esc(r.trigger === '*' ? 'all' : r.trigger === '-' ? 'none' : r.trigger)}</td><td>${ago(r.created)}</td><td>${ago(r.last_used)}</td><td style="text-align:right"><button class="btn sm ghost danger" data-act="deltoken" data-id="${esc(r.name)}">Revoke</button></td></tr>`).join('')}</tbody></table>` : '<div class="empty">No tokens.</div>'}</div>
    <div class="card"><h2>Connect a machine</h2><p class="sub">A token works for local runs (report + secrets) and for agents that pick up jobs.</p>
<pre class="code"><span class="sx-c"># once</span>
pip install ./sdk            <span class="sx-c"># or PYTHONPATH=…/conduit/sdk</span>
python -m conduit login ${esc(origin)} &lt;token&gt;

<span class="sx-c"># pipeline locally, secrets from the server</span>
python -m conduit run pipeline.py
<span class="sx-c"># … and show it in the UI</span>
python -m conduit run --report
<span class="sx-c"># only some steps</span>
python -m conduit run -s test -s lint
<span class="sx-c"># as an agent for jobs from the UI</span>
python -m conduit agent
<span class="sx-c"># … and also report Nomad state (Deployments page)</span>
python -m conduit agent --nomad</pre></div></div>`;
}
async function monitorKey() {
  if (!confirm('Create a new monitor link? Any old link stops working.')) return;
  const r = await api('/monitor/key', { method: 'POST' });
  const url = location.href.split('#')[0].replace(/[^/]*$/, '') + 'monitor.html#key=' + r.key;
  drawer(`<h1>Monitor-Link</h1><p class="sub">Shown only now. Open it in the office browser (full screen: F11). The key is in the # part and never reaches server logs.</p><div class="secret">${esc(url)}</div>`, () => true)
    .querySelector('[type=submit]').textContent = 'Done';
}
function newToken() {
  drawer(`<h1>New token</h1><label>Name (e.g. laptop, agent-unraid)</label><input name="name" required pattern="[A-Za-z0-9_.\\-]+">
    <label>Secrets this token may read (names or globs, comma-separated; * = all, - = none)</label><input name="secrets" value="*" placeholder="NOMAD_*, DOCKER_TOKEN">
    <label>Pipelines this token may start (names or globs; * = all, - = none)</label><input name="trigger" value="-" placeholder="app-*, release">`, async (d, s) => {
    const r = await api('/tokens', { method: 'POST', body: d });
    s.querySelector('form').innerHTML = `<h1>Token "${esc(r.name)}"</h1><p class="sub">Shown only now. Whoever has it can read ${r.secrets === '*' ? 'every secret' : r.secrets === '-' ? 'no secrets' : 'the secrets ' + esc(r.secrets)} and start ${r.trigger === '*' ? 'every pipeline' : r.trigger === '-' ? 'no pipeline' : 'the pipelines ' + esc(r.trigger)}.</p><div class="secret">${esc(r.token)}</div><div class="acts"><button class="btn pri" type="button" data-close>Done</button></div>`;
    s.addEventListener('click', e => { if (e.target.closest('[data-close]')) route(); });
    return false;
  });
}

// ---------- Docs ----------
function viewDocs() {
  shell('#/docs', `<div class="head"><h1>Pipeline script</h1><span class="sub">A <code>pipeline.py</code> in the repository, plain Python. Build one below or look up a helper.</span></div><div id="pdoc"></div>`);
  pipeDocs(document.getElementById('pdoc'));
}

// ---------- Deployments (built images, live Nomad clusters) ----------
// Nomad states → colour classes of .st
const NJ = { running: 'success', pending: 'queued', dead: 'skipped', missing: 'failed', fehlt: 'failed' };
const ND = { successful: 'success', running: 'running', failed: 'failed', cancelled: 'cancelled', paused: 'allowed_failure', blocked: 'allowed_failure', pending: 'queued' };
const nst = (label, cls) => `<span class="st ${esc(cls || 'pending')}">${esc(label || '–')}</span>`;
const short = d => d ? esc(d.replace(/^sha256:/, '').slice(0, 12)) : '';
async function viewDeploy() {
  shell('#/deploy', '<div class="empty">loading …</div>');
  await refreshDeploy();
  timer = setInterval(() => refreshDeploy().catch(() => {}), 5000);
}
function allocs(a = {}) {
  const parts = [['running', 'running', 'ok'], ['starting', 'starting', 'run'], ['queued', 'queued', 'mute'], ['failed', 'failed', 'err'], ['lost', 'lost', 'err']]
    .filter(([k]) => a[k]).map(([k, t, c]) => `<span class="ac ${c}">${a[k]} ${t}</span>`);
  return parts.join(' ') || '<span class="sub">none</span>';
}
// deploy of a run whose agent was lost: checked in Nomad by an agent with --nomad
const VT = { pending: ['allowed_failure', 'agent lost · verifying…'], verified: ['success', 'agent lost · verified'], failed: ['failed', 'agent lost · deploy failed'], unverified: ['allowed_failure', 'agent lost · unverified'] };
function verifyTag(d) {
  const v = VT[d.verify];
  return v ? ` <span class="st ${v[0]}" title="${esc(d.verify_note || '')}">${v[1]}</span>` : '';
}
// Instances of parameterized/periodic jobs ("<parent>/dispatch-…", "<parent>/periodic-…"): one line on the parent.
// Current agents leave them out and send the parent's counts; this folds what older agents still report.
const CHILD = /^(.+)\/(dispatch|periodic)-[^/]+$/;
function foldChildren(jobs) {
  const by = Object.fromEntries(jobs.map(j => [`${j.namespace}/${j.id}`, j])), out = [];
  for (const j of jobs) {
    const m = CHILD.exec(j.id || ''), p = m && by[`${j.namespace}/${m[1]}`];
    if (!m) { out.push(j); continue; }
    if (!p) continue;   // parent not listed: drop the leftover anyway
    const k = p.children ||= { pending: 0, running: 0, dead: 0 };
    k[j.status === 'running' || j.status === 'pending' ? j.status : 'dead']++;
  }
  return out;
}
function kidsLine(k) {
  if (!k) return '';
  const parts = [['running', 'running'], ['pending', 'pending'], ['dead', 'finished']].filter(([n]) => k[n]).map(([n, t]) => `${k[n]} ${t}`);
  return parts.length ? ` <span class="sub">· instances: ${parts.join(' · ')}</span>` : '';
}
// Expanded clusters (by name): survives the 5 s redraw and reloads; collapsed shows a summary line only.
const DEPLOY_OPEN = new Set(JSON.parse(localStorage.getItem('conduit.deployOpen') || '[]'));
let DEPLOY_LAST = null;   // last /deployments response: a toggle redraws without waiting for the next poll
function toggleCluster(name) {
  DEPLOY_OPEN.has(name) ? DEPLOY_OPEN.delete(name) : DEPLOY_OPEN.add(name);
  localStorage.setItem('conduit.deployOpen', JSON.stringify([...DEPLOY_OPEN]));
  if (DEPLOY_LAST) drawDeploy(DEPLOY_LAST);
}
const mismatch = (j, d) => d && d.image && j.images && !j.images.includes(d.image);
function clusterSummary(c, jobs, ci) {
  const n = k => jobs.filter(k).length, chip = (cnt, txt, cls) => cnt ? `<span class="ac ${cls}">${cnt} ${txt}</span>` : '';
  const tracked = n(j => j.tracked), states = ['running', 'pending', 'dead'].map(st => chip(n(j => !j.stop && j.status === st), st, { running: 'ok', pending: 'run', dead: 'mute' }[st])).join(' ');
  const problems = [chip(n(j => j.stop), 'stopped', 'mute'), chip(n(j => j.deployment?.status === 'failed'), 'rollout failed', 'err'),
    chip(n(j => j.deployment?.status === 'running'), 'rolling out', 'run'), chip(n(j => j.allocs?.failed || j.allocs?.lost), 'with failed allocations', 'err'),
    chip(n(j => mismatch(j, ci[`${j.namespace}/${j.id}`])), 'image ≠ CI', 'warn'), chip(n(j => j.error), 'with errors', 'err')].join(' ');
  const last = [...c.deploys].sort((a, b) => b.t - a.t)[0];
  return `<b>${jobs.length} jobs</b>${tracked ? ` <span class="sub">(${tracked} via conduit)</span>` : ''} ${states} ${problems}
    ${last ? `<span class="sub">· last CI deploy</span> <b>${esc(last.job)}</b> <span class="sub">${esc(last.pipeline)} #${last.number}, ${ago(last.t)}</span>` : ''}`;
}
function clusterCard(c, now) {
  const s = c.status, age = c.reported ? now - c.reported : null, stale = age == null || age > 60;
  const ci = Object.fromEntries(c.deploys.map(d => [`${d.namespace}/${d.job}`, d]));
  const jobs = foldChildren(s?.jobs || []);
  const open = DEPLOY_OPEN.has(c.name), canOpen = jobs.length || (c.deploys.length && !c.reported);
  const head = `<div class="row" style="gap:10px;flex-wrap:wrap">${canOpen ? `<button class="chev" data-act="ctoggle" data-id="${esc(c.name)}" title="${open ? 'Collapse' : 'Show all jobs'}">${open ? '▾' : '▸'}</button>` : ''}<h2 style="margin:0">⬡ ${esc(c.name)}</h2>${!WS && c.workspace ? `<span class="tag">${esc(c.workspace)}</span>` : ''}
    ${!c.reported ? '<span class="st pending">no report yet</span>' : !s.ok ? `<span class="st failed">query failed</span>` : stale ? `<span class="st allowed_failure">stale</span>` : '<span class="st running">live</span>'}
    <span class="sub">${c.reported ? `as of ${ago(c.reported)} · ${esc(c.reporter)}` : ''} · Secrets <code>${esc(c.addr_secret)}</code>${c.token_secret ? ` / <code>${esc(c.token_secret)}</code>` : ' · no ACL token'}${Object.keys(c.props || {}).length ? ` · ${Object.keys(c.props).length} properties` : ''}</span><span class="sp"></span>
    <button class="btn sm ghost" data-act="editcluster" data-c="${esc(JSON.stringify({ name: c.name, addr_secret: c.addr_secret, token_secret: c.token_secret, workspace: c.workspace, props: c.props }))}">Edit</button>
    <button class="btn sm ghost danger" data-act="delcluster" data-id="${esc(c.name)}">Remove</button></div>`;
  const hint = !c.reported ? `<p class="sub">An agent running <code>python -m conduit agent --nomad</code> reports the state (it needs network access to Nomad and reads both secrets).</p>`
    : s && !s.ok ? `<p class="err" style="margin:8px 0 0">${esc(s.error)}</p>` : '';
  const rows = jobs.map(j => {
    const d = ci[`${j.namespace}/${j.id}`], dep = j.deployment;
    return `<tr class="${j.tracked ? '' : 'other'}"><td><b>${esc(j.id)}</b>${j.namespace !== 'default' ? ` <span class="sub">${esc(j.namespace)}</span>` : ''}${j.type && j.type !== 'service' ? ` <span class="sub">${esc(j.type)}</span>` : ''}</td>
      <td>${nst(j.stop ? 'stopped' : j.status, j.stop ? 'cancelled' : NJ[j.status])}${j.version != null ? ` <span class="sub">v${j.version}</span>` : ''}${j.error ? ` <span class="err">${esc(j.error)}</span>` : ''}</td>
      <td${dep?.description ? ` title="${esc(dep.description)}"` : ''}>${dep ? `${nst(dep.status, ND[dep.status])} <span class="sub">${dep.healthy}/${dep.desired} healthy${dep.unhealthy ? `, ${dep.unhealthy} unhealthy` : ''}</span>` : '<span class="sub">–</span>'}</td>
      <td>${allocs(j.allocs)}${kidsLine(j.children)}</td>
      <td class="mono img" title="${esc((j.images || []).join('\n'))}">${esc((j.images || [])[0] || '')}${(j.images || []).length > 1 ? ` <span class="sub">+${j.images.length - 1}</span>` : ''}${mismatch(j, d) ? ` <span class="warn" title="CI deployed ${esc(d.image)}">≠ CI</span>` : ''}</td>
      <td>${d ? `<a href="#/runs/${d.run}">${esc(d.pipeline)} #${d.number}</a> <span class="sub">${ago(d.t)}</span>${verifyTag(d)}` : '<span class="sub">–</span>'}</td></tr>`;
  }).join('');
  const nOther = jobs.filter(j => !j.tracked).length;
  const body = !open ? (jobs.length ? `<div class="csum" data-act="ctoggle" data-id="${esc(c.name)}">${clusterSummary(c, jobs, ci)}</div>` : c.deploys.length && !c.reported ? `<div class="csum" data-act="ctoggle" data-id="${esc(c.name)}"><b>${c.deploys.length} CI deploys</b> <span class="sub">(cluster not reported yet)</span></div>` : '')
    : jobs.length ? `<div class="tw"><table class="djobs"><thead><tr><th>Job</th><th>Status</th><th>Rollout</th><th>Allocations</th><th>Image</th><th>Last CI deploy</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${nOther ? `<p class="sub" style="margin:6px 0 0">${nOther} more jobs in the cluster (grey), not deployed through conduit.</p>` : ''}` : c.deploys.length && !c.reported ? `<table class="djobs"><tbody>${c.deploys.map(d => `<tr><td><b>${esc(d.job)}</b></td><td class="mono">${esc(d.image || '')}</td><td><a href="#/runs/${d.run}">${esc(d.pipeline)} #${d.number}</a> <span class="sub">${ago(d.t)}</span></td></tr>`).join('')}</tbody></table>` : '';
  return `<div class="card deploy${stale && c.reported ? ' stale' : ''}">${head}${hint}${body}</div>`;
}
async function refreshDeploy() {
  const v = await api('/deployments' + wsq());
  if (location.hash === '#/deploy') drawDeploy(v);
}
function drawDeploy(v) {
  const main = document.getElementById('main');
  if (!main || location.hash !== '#/deploy') return;
  DEPLOY_LAST = v;
  main.innerHTML = `<div class="head"><h1>Deployments</h1><span class="sub">Live Nomad clusters (every 5 s), built images</span><span class="sp"></span><button class="btn" data-act="newcluster">+ Cluster</button></div>
    <div class="stack">${v.clusters.map(c => clusterCard(c, v.now)).join('') || `<div class="card empty">No cluster yet. Add one with "+ Cluster"; pipelines deploy to it with <code>kit.nomad_deploy(ctx, …, cluster="prod")</code>.</div>`}
    <div class="card"><h2>Built containers</h2>${v.artifacts.length ? `<div class="tw"><table class="arts"><thead><tr><th>Image</th><th>Digest</th><th>Run</th><th>Step</th><th>Built</th></tr></thead><tbody>
      ${v.artifacts.map(a => `<tr><td class="mono"><b>${esc(a.name)}</b></td><td class="mono sub">${short(a.digest)}</td><td><a href="#/runs/${a.run}">${esc(a.pipeline)} #${a.number}</a></td><td>${esc(a.step)}</td><td>${ago(a.t)}</td></tr>`).join('')}</tbody></table></div>`
      : '<div class="empty">Nothing built yet. <code>ctx.docker_build(…)</code> reports images itself, anything else with <code>ctx.artifact(name)</code>.</div>'}</div></div>`;
}
function editCluster(c) {
  drawer(`<h1>${c ? 'Edit cluster' : 'New Nomad cluster'}</h1><label>Name (as in <code>cluster=</code> in the pipeline)</label><input name="name" required pattern="[A-Za-z0-9_.\-]+" value="${esc(c?.name || '')}" ${c ? 'readonly' : ''}>
    <p class="sub">Workspace: <b>${esc(wsTitle(c?.workspace || WS || 'default'))}</b> (${c ? 'fixed' : 'switch in the menu'}; secrets are looked up there first)</p><input type="hidden" name="workspace" value="${esc(c?.workspace || WS || 'default')}">
    <label>Secret holding the address (e.g. https://nomad.example:4646)</label><input name="addr_secret" required pattern="[A-Za-z0-9_]+" value="${esc(c?.addr_secret || 'NOMAD_ADDR')}">
    <label>Secret holding the ACL token (deploys need submit-job; empty = Nomad without ACLs)</label><input name="token_secret" pattern="[A-Za-z0-9_]*" value="${esc(c ? c.token_secret : 'NOMAD_TOKEN')}">
    <label>Properties (key=value per line; not secret: shown here and in logs). Pipelines read them with <code>ctx.cluster(name)["props"]</code>; <code>kit.nomad_deploy(…, fill=…)</code> fills placeholders in the job file from them</label><textarea name="props" rows="6" class="mono" placeholder="datacenter=dc1&#10;domain=app.example.com&#10;count=2">${esc(Object.entries(c?.props || {}).map(([k, v]) => `${k}=${v}`).join('\n'))}</textarea>`,
    async d => { await api(`/clusters/${encodeURIComponent(d.name)}`, { method: 'PUT', body: d }); toast('saved'); route(); });
}

// ---------- Admin ----------

const ROLE_TXT = { admin: 'Admin: everything, including users, tokens, secrets, workspaces', dev: 'Developer: run, edit and approve pipelines', viewer: 'Viewer: read only' };
async function viewAdmin() {
  shell('#/admin', '<div class="empty">loading …</div>');
  const [users, cfg, cap, aud] = await Promise.all([api('/users'), api('/config'), api('/admin/capacity').catch(() => null), api('/audit?limit=100').catch(() => [])]);
  const src = { env: 'Environment', file: 'YAML', default: 'Default' };
  document.getElementById('main').innerHTML = `<div class="head"><h1>Admin</h1><span class="sp"></span><button class="btn pri" data-act="newuser">+ User</button></div>
    <div class="card" style="padding:4px 8px;margin-bottom:16px"><h2 style="padding:10px 8px 0">Users & roles</h2><table><thead><tr><th>User</th><th>Type</th><th>Role</th><th>Last login</th><th></th></tr></thead><tbody>
    ${users.map(u => `<tr><td><b>${esc(u.name)}</b>${u.name === me ? ' <span class="sub">(you)</span>' : ''}</td><td>${u.sso ? 'SSO' : 'local'}</td>
      <td><select class="rolesel" data-user="${esc(u.name)}" title="${esc(ROLE_TXT[u.role] || '')}">${['admin', 'dev', 'viewer'].map(r => `<option ${r === u.role ? 'selected' : ''}>${r}</option>`).join('')}</select></td>
      <td>${u.last_login ? ago(u.last_login) : '–'}</td><td style="text-align:right">${u.sso ? '' : `<button class="btn sm ghost" data-act="pwuser" data-id="${esc(u.name)}">Set password</button>`}${u.name === me ? '' : ` <button class="btn sm ghost danger" data-act="deluser" data-id="${esc(u.name)}">Delete</button>`}</td></tr>`).join('')}</tbody></table>
    <p class="sub" style="padding:0 8px">${Object.entries(ROLE_TXT).map(([r, t]) => `<b>${r}</b>: ${esc(t.split(': ')[1] || t)}`).join(' · ')}. SSO users appear after their first login with the default role (<code>oidc.default_role</code>). API tokens and the monitor link are managed under <a href="#/agents">Agents & Tokens</a>.</p></div>
    ${cap ? capacityCard(cap) : ''}
    <div class="card" style="padding:4px 8px;margin-bottom:16px"><h2 style="padding:10px 8px 0">Audit</h2><p class="sub" style="padding:0 8px">Secret reads by tokens, changes to secrets, tokens and users (newest 100, kept <code>security.audit_days</code>; no IP addresses).</p>
    ${aud.length ? `<table><thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>Detail</th></tr></thead><tbody>${aud.map(e => `<tr><td title="${esc(new Date(e.t * 1000).toLocaleString())}">${ago(e.t)}</td><td>${esc(e.who)}</td><td class="mono${e.action.endsWith('denied') ? ' danger' : ''}">${esc(e.action)}</td><td class="mono">${esc(e.target)}</td><td class="mono sub">${esc(e.detail || '')}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">No entries yet.</div>'}</div>
    <div class="card" style="padding:4px 8px"><h2 style="padding:10px 8px 0">Server configuration</h2><p class="sub" style="padding:0 8px">Read only: the values come from the YAML file or the environment and deliberately cannot be changed here (env &gt; YAML &gt; default).</p>
    <table><thead><tr><th>Key</th><th>Variable</th><th>Value</th><th>Source</th></tr></thead><tbody>${cfg.map(e => `<tr><td class="mono">${esc(e.key)}</td><td class="mono sub">${esc(e.env)}</td><td class="mono">${esc(e.value || '–')}</td><td><span class="pill src-${esc(e.source)}">${esc(src[e.source] || e.source)}</span></td></tr>`).join('')}</tbody></table></div>`;
  document.querySelectorAll('.rolesel').forEach(s => s.addEventListener('change', async () => {
    try { await api(`/users/${encodeURIComponent(s.dataset.user)}`, { method: 'PUT', body: { role: s.value } }); toast(`${s.dataset.user}: ${s.value}`); }
    catch (e) { toast(e.message); }
    route();
  }));
}
// connection capacity: in memory since the server start, sampled every 5 s
function capacityCard(c) {
  const W = ['5m', '1h', '24h'], cell = (w, k) => c.windows[w] ? `${c.windows[w][k].avg} <span class="sub">/ ${c.windows[w][k].peak}</span>` : '<span class="sub">–</span>';
  const row = (label, k, now, hint) => `<tr><td><b>${label}</b><div class="sub">${hint}</div></td><td class="mono">${now}</td>${W.map(w => `<td class="mono">${cell(w, k)}</td>`).join('')}</tr>`;
  const agents = c.agents.map(a => `<tr><td class="mono">${esc(a.agent)}</td><td>${a.streams ? `<span class="st running">live channel</span> <span class="sub">since ${ago(a.since)}</span>` : '<span class="st pending">polling / offline</span>'}</td><td>${a.seen ? ago(a.seen) : '–'}</td></tr>`).join('');
  return `<div class="card" style="padding:4px 8px;margin-bottom:16px"><h2 style="padding:10px 8px 0">Connection capacity</h2>
    <p class="sub" style="padding:0 8px">Average / peak, sampled every 5 s and kept in memory only (since the server start ${ago(c.since)}). Every open connection holds one HTTP thread; streams are limited to <code>max_streams</code>.</p>
    <table><thead><tr><th>Metric</th><th>Now</th>${W.map(w => `<th>${w}</th>`).join('')}</tr></thead><tbody>
    ${row('HTTP threads', 'connections', c.current.connections, 'open connections, one thread each')}
    ${row('Requests in flight', 'in_flight', c.current.in_flight, 'being answered right now')}
    ${row('Streams', 'streams', `${c.current.streams} / ${c.max_streams}`, 'run views and agent channels (SSE)')}
    <tr><td><b>Requests/s</b></td><td></td>${W.map(w => `<td class="mono">${c.windows[w] ? c.windows[w].requests_per_s : '–'}</td>`).join('')}</tr>
    </tbody></table>
    <h3 style="padding:6px 8px 0;margin:0">Agents</h3>${agents ? `<table><thead><tr><th>Agent</th><th>Connection</th><th>Last sign of life</th></tr></thead><tbody>${agents}</tbody></table>` : '<p class="sub" style="padding:0 8px">No agent seen since the server start.</p>'}</div>`;
}
function editUser(name, pwOnly) {
  drawer(pwOnly ? `<h1>Password for ${esc(name)}</h1><p class="sub">The user's open sessions are ended.</p><label>New password (at least 12 characters)</label><input name="password" type="password" minlength="12" required autocomplete="new-password">`
    : `<h1>New local user</h1><label>Name</label><input name="name" required pattern="[A-Za-z0-9_.\\-]+"><label>Role</label><select name="role"><option>dev</option><option>viewer</option><option>admin</option></select><label>Password (at least 12 characters)</label><input name="password" type="password" minlength="12" required autocomplete="new-password">`,
    async d => { await api(`/users/${encodeURIComponent(name || d.name)}`, { method: 'PUT', body: pwOnly ? { password: d.password } : { role: d.role, password: d.password } }); toast('saved'); route(); });
}
function myPassword() {
  drawer(`<h1>Change your password</h1><label>Current password</label><input name="old" type="password" required autocomplete="current-password"><label>New password (at least 12 characters)</label><input name="new" type="password" minlength="12" required autocomplete="new-password">`,
    async d => { await api('/me/password', { method: 'POST', body: d }); toast('Password changed'); });
}

// ---------- Router ----------
async function route() {
  clearInterval(timer); stopStream();
  const h = location.hash || '#/home';
  try {
    const m = h.match(/^#\/runs\/([a-f0-9]{12})$/);
    if (m) return await viewRun(m[1]);
    if (h === '#/home') return await viewHome();
    if (h.startsWith('#/jk') || (h === '#/' && LAYOUT === 'jenkins')) return await viewJenkins(h === '#/' ? '#/jk' : h);
    if (h === '#/runs') return await viewRuns();
    if (h === '#/ws') { location.hash = '#/'; return; }
    if (h === '#/deploy') return await viewDeploy();
    if (h === '#/secrets') return await viewSecrets();
    if (h === '#/agents') return await viewAgents();
    if (h === '#/docs') return viewDocs();
    if (h === '#/admin' && ROLE === 'admin') return await viewAdmin();
    return await viewPipelines();
  } catch (e) { if (me) toast(e.message); }
}
async function boot() {
  try { const w = await api('/whoami'); me = w.name; ROLE = w.role; VER = w.version || ''; } catch { return; }
  await loadWs();
  route(); activity();
}
// where "←" in a run goes: the last list page the user came from (not another run)
let BACK = ['#/runs', 'Runs'];
const BACK_NAMES = { '': 'Pipelines', jk: 'Pipelines', runs: 'Runs', home: 'Home', deploy: 'Deployments' };
window.addEventListener('hashchange', e => {
  const old = new URL(e.oldURL).hash || '#/';
  const top = old.replace(/^#\/?/, '').split(/[/?]/)[0];
  if (!/^#\/runs\/./.test(old) && top in BACK_NAMES) BACK = [old, BACK_NAMES[top]];
  route();
});
boot();

// ---------- Progress panels from the log (docker build, Maven, Nomad, Apidog CLI, Terraform) and ETA from recent step times ----------
const RX = {
  bk: /^#(\d+) \[(?:([^\]\s]+) )?(\d+)\/(\d+)\] (.*)$/, bkDone: /^#(\d+) (DONE ([\d.]+)s|CACHED|ERROR.*)$/, legacy: /^Step (\d+)\/(\d+) : (.*)$/,
  mvnMod: /^\[INFO\] Building (.+?) (\S+)\s+\[(\d+)\/(\d+)\]$/, mvnGoal: /^\[INFO\] --- (.+?) @ (\S+) ---$/,
  mvnTests: /^\[(?:INFO|WARNING|ERROR)\] Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)$/,
  mvnReactor: /^\[INFO\] (.+?) [. ]{2,}(SUCCESS|FAILURE|SKIPPED)(?: \[\s*([^\]]+)\])?$/, mvnEnd: /^\[(?:INFO|ERROR)\] BUILD (SUCCESS|FAILURE)/,
  adReq: /^\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(\S+)(?:\s+\[(\d{3}[^\]]*|errored)\])?/,
  adSum: /^\s*│?\s*(Iterations|Http Requests|Socket Requests|Assertions)\s*│\s*(\d+)\s*│\s*(\d+)\s*│/,
  tfRes: /^\s*# (\S+) (?:will be|must be) (created|updated in-place|destroyed|replaced|read during apply)/, tfPlan: /^Plan: (\d+) to add, (\d+) to change, (\d+) to destroy/,
  tfAct: /^(\S+): (Creating|Modifying|Destroying|Reading)\.\.\.(?: \[id=.*\])?$/, tfDone: /^(\S+): (Creation|Modifications|Destruction|Read) complete after (\S+)/,
  tfStill: /^(\S+): Still \w+\.\.\. \[(?:id=[^,]*, )?(\S+) elapsed\]/, tfApplied: /^(?:Apply|Destroy) complete! Resources: (\d+) added, (\d+) changed, (\d+) destroyed/,
  nmd: /^\s*(?:==>\s*)?(?:\d{4}-\d\d-\d\dT[\d:.]+\S*:\s*)?(.*)$/, nmdTg: /^\s*(\S+)\s+(?:(true|false)\s+)?(\d+)\s+(\d+)\s+(\d+)\s+(\d+)(?:\s+(\S.*))?$/,
};
function parseActivity(lines) {   // lines: [{text, cmd}] of one step
  const out = [];
  let dk = null, mv = null, nm = null, ad = null, tf = null;
  for (const { text, cmd, t: at } of lines) {
    const mark = o => { if (o) o.since = at; };
    let m0;
    if (cmd) {
      if (/\bdocker (buildx )?build\b/.test(text)) out.push(dk = { t0: at, since: at, kind: 'docker', cmd: text, stages: {}, total: 0, legacy: 0, done: null });
      else if (/(^|[\s/])(mvnw?|mvn)\s/.test(text)) out.push(mv = { t0: at, since: at, kind: 'maven', cmd: text, modules: [], total: 0, goal: '', tests: null, result: null });
      else if (/\bapidog(-cli(@\S+)?)? run\b/.test(text)) out.push(ad = { t0: at, since: at, kind: 'apidog', cmd: text, items: [], folder: '', iter: null, sum: {}, done: false });
      else if ((m0 = /\bterraform\b(?:\s+-\S+)*\s+(plan|apply|destroy)\b/.exec(text))) out.push(tf = { t0: at, since: at, kind: 'terraform', cmd: text, mode: m0[1], res: {}, plan: null, applied: null, noChanges: false, err: null });
      else if (/\bnomad job (run|plan)\b/.test(text)) out.push(nm = { t0: at, since: at, kind: 'nomad', cmd: text, mode: /job plan/.test(text) ? 'plan' : 'run', phase: 'starting', allocs: 0, groups: {}, status: '', changes: [] });
      continue;
    }
    let m;
    if (dk && !dk.done) {
      if ((m = RX.bk.exec(text))) { const s = dk.stages[m[1]] ??= { n: +m[3], of: +m[4], stage: m[2] || '', what: m[5], st: 'run' }; dk.total = Math.max(dk.total, +m[4]); mark(dk); }
      else if ((m = RX.bkDone.exec(text)) && dk.stages[m[1]]) Object.assign(dk.stages[m[1]], { st: m[2].startsWith('DONE') ? 'ok' : m[2] === 'CACHED' ? 'cached' : 'err', secs: m[3] ? +m[3] : null }), mark(dk);
      else if ((m = RX.legacy.exec(text))) { dk.legacy = +m[1]; dk.total = +m[2]; dk.cur = m[3]; mark(dk); }
      else if (/naming to |^Successfully (built|tagged)/.test(text)) dk.done = 'ok';
      else if (/^ERROR: |failed to solve/.test(text)) dk.done = 'err';
    }
    if (mv && !mv.result) {
      if ((m = RX.mvnMod.exec(text))) { mv.modules.push({ name: m[1], n: +m[3] }); mv.total = +m[4]; mv.goal = ''; mark(mv); }
      else if ((m = RX.mvnGoal.exec(text))) mv.goal = m[1];
      else if ((m = RX.mvnTests.exec(text))) { const t = mv.tests ??= { run: 0, fail: 0, err: 0, skip: 0 }; t.run += +m[1]; t.fail += +m[2]; t.err += +m[3]; t.skip += +m[4]; }
      else if ((m = RX.mvnReactor.exec(text))) { const x = mv.modules.find(o => o.name === m[1]); if (x) Object.assign(x, { st: m[2], took: m[3] }); }
      else if ((m = RX.mvnEnd.exec(text))) mv.result = m[1];
    }
    if (ad && !ad.link && (m = /https:\/\/\S*\/test-report\/\d+/.exec(text))) ad.link = m[0];   // --upload-report, after the export lines
    if (ad && !ad.done) {   // newman-style CLI reporter (apidog-cli 2.x), colours stripped
      const t = text.replace(/\x1b\[[\d;]*m/g, ''), it = ad.items.at(-1);
      // one summary table per scenario (a test suite or folder prints several): totals over all of them
      if ((m = RX.adSum.exec(t))) { const k = m[1].toLowerCase(), s = ad.sum[k] ??= { run: 0, fail: 0 }; s.run += +m[2]; s.fail += +m[3]; ad.inSum = true; }
      else if (ad.inSum && /^\s*[└+]/.test(t)) { ad.inSum = false; ad.tables = (ad.tables || 0) + 1; mark(ad); }
      else if (ad.inSum || /^\s*┌/.test(t)) ad.inSum = true;
      else if (/^\s*Export of \w+ (folder )?report/.test(t) && ad.tables) ad.done = true;
      else if ((m = /^\s*Iteration (\d+)\/(\d+)/.exec(t))) ad.iter = [+m[1], +m[2]], mark(ad);
      else if ((m = /^\s*[❏□]\s+(.+)$/.exec(t))) ad.folder = m[1].trim();
      else if ((m = /^\s*[→↳└]\s+(.+)$/.exec(t))) { ad.items.push({ name: m[1].trim(), folder: ad.folder, ok: 0, fail: [] }); mark(ad); }
      else if (it && (m = RX.adReq.exec(t))) { Object.assign(it, { method: m[1], url: m[2] }); if (m[3]) { it.res = m[3]; it.code = parseInt(m[3]) || 0; } mark(ad); }
      else if (it && /^\s*\[errored\]/.test(t)) it.res = 'errored', it.code = 0;
      else if (it && /^\s*[✓√]\s/.test(t)) it.ok++;
      else if (it && (m = /^\s*\d+[.⠄]\s+(.+)$/.exec(t)) && it.fail.length < 10) it.fail.push(m[1].trim());
    }
    if (tf && !tf.applied) {   // -no-color text output of plan / apply
      const t = text.replace(/\x1b\[[\d;]*m/g, '').trim(), R = a => tf.res[a] ??= { addr: a, act: '', st: 'plan' };
      if ((m = RX.tfRes.exec(t))) R(m[1]).act = m[2].split(' ')[0];
      else if ((m = RX.tfPlan.exec(t))) { tf.plan = { add: +m[1], change: +m[2], destroy: +m[3] }; mark(tf); }
      else if (/^No changes\./.test(t)) { tf.noChanges = true; tf.plan = { add: 0, change: 0, destroy: 0 }; }
      else if ((m = RX.tfAct.exec(t))) { Object.assign(R(m[1]), { st: 'run', act: R(m[1]).act || { Creating: 'created', Modifying: 'updated', Destroying: 'destroyed', Reading: 'read' }[m[2]] }); mark(tf); }
      else if ((m = RX.tfStill.exec(t))) R(m[1]).took = m[2];
      else if ((m = RX.tfDone.exec(t))) { Object.assign(R(m[1]), { st: 'ok', took: m[3] }); mark(tf); }
      else if ((m = RX.tfApplied.exec(t))) tf.applied = { add: +m[1], change: +m[2], destroy: +m[3] };
      else if (/^(│\s*)?Error: /.test(t) && !tf.err) tf.err = t.replace(/^│\s*/, '');
    }
    if (nm) {
      const t = RX.nmd.exec(text)[1];
      if (/^Monitoring evaluation/.test(t)) { nm.phase = 'evaluating'; mark(nm); }
      else if (/^Allocation ".+" created/.test(t)) nm.allocs++;
      else if (/^Monitoring deployment/.test(t)) { nm.phase = 'deploying'; mark(nm); }
      else if ((m = /^(?:✓|!|✗)?\s*Deployment ".+" (successful|failed|cancelled)/i.exec(t))) { nm.status = m[1].toLowerCase(); nm.phase = 'done'; }
      else if ((m = /^Status\s+=\s+(\S+)/.exec(t))) nm.status = nm.phase === 'done' ? nm.status : m[1];
      else if (/^Job registration successful/.test(t) && !nm.status) nm.submitted = true;   // -detach: no deployment to follow
      else if ((m = /^Evaluation status changed: "(\w+)" -> "(\w+)"/.exec(t))) nm.eval = m[2];
      else if (nm.mode === 'plan' && !nm.planEnd && (m = /^([+\-~]\/?[+\-]?)\s*(Job|Task Group|Task): "([^"]+)"(.*)$/.exec(t))) {
        nm.changes.push({ op: m[1], what: m[2], name: m[3], rest: m[4].trim().replace(/^\((.*)\)$/, '$1') });
        nm.ctx = m[2] === 'Job' ? [] : [m[3]]; nm.blocks = [];   // a task's fields are shown under the task's name
      }
      else if (nm.mode === 'plan' && /^Scheduler dry-run/.test(t)) nm.planEnd = true;
      else if (nm.blocks && !nm.planEnd && (m = /^(?:(\+\/-|[+\-~])\s+)?([A-Z][\w ]*?) \{$/.exec(t.trim()))) {
        nm.blocks.push(m[2]);   // "+/- Config {", "+ Service {", "Resources {"
        if (m[1] === '+' || m[1] === '-') nmField(nm, m[1], m[2] + ' block', '', '');
      }
      else if (nm.blocks && !nm.planEnd && t.trim() === '}') nm.blocks.pop();
      else if (nm.blocks && !nm.planEnd && (m = /^(\+\/-|[+\-~])\s+([^:{}]+?): (.*)$/.exec(t.trim()))) {
        const v = /^(".*"|\S+) => (".*"|\S+)$/.exec(m[3]), uq = x => x.replace(/^"(.*)"$/, '$1');
        nmField(nm, m[1], m[2], v ? uq(v[1]) : m[1] === '-' ? uq(m[3]) : '', v ? uq(v[2]) : m[1] === '-' ? '' : uq(m[3]));
      }
      else if (/^Task Group\s+/.test(t)) nm.cols = /Auto Revert/.test(t);
      else if (nm.cols !== undefined && (m = RX.nmdTg.exec(text))) { const g = { desired: +m[3], placed: +m[4], healthy: +m[5], unhealthy: +m[6] }; if (nm.groups[m[1]]?.healthy !== g.healthy) mark(nm); nm.groups[m[1]] = g; }
      else if (/^Error /.test(t)) nm.err = t;
      else if (/^Job Warnings/.test(t)) nm.warnNext = true;
      else if (nm.warnNext && /^\*\s/.test(t) && (nm.warns ??= []).length < 5) nm.warns.push(t.slice(2));
      else if (/^Job Modify Index|^To submit/.test(t)) nm.warnNext = false;
    }
  }
  return out;
}
// "Fake" progress between log milestones: approaches the next one exponentially (never past 90 % of the gap),
// so the bar keeps moving through quiet phases (image pull, mvn test, waiting for healthy allocations).
function creep(base, next, since, tau = 30) {
  if (since == null || next <= base) return base;
  return base + (next - base) * 0.9 * (1 - Math.exp(-Math.max(0, Date.now() / 1000 - since) / tau));
}
const ago2 = since => since ? dur(Math.max(0, Date.now() / 1000 - since)) : '';
function bar(frac, tone = 'run') { const [c, live] = tone.split(' '); return `<div class="pbar"><i class="${live || ''}" style="width:${Math.max(0, Math.min(100, frac * 100)).toFixed(1)}%;--c:var(--${c})"></i></div>`; }
function actPanel(step, a, running) {
  if (a.kind === 'docker') {
    const S = Object.values(a.stages).sort((x, y) => x.stage.localeCompare(y.stage) || x.n - y.n);
    const done = a.legacy ? a.legacy - (a.done ? 0 : 1) : S.filter(s => s.st !== 'run').length, of = a.legacy ? a.total : Math.max(S.length, Object.values(Object.fromEntries(S.map(s => [s.stage, s.of]))).reduce((x, y) => x + y, 0));
    const tone = a.done === 'err' || S.some(s => s.st === 'err') ? 'err' : a.done ? 'ok' : 'run';
    return `<div class="act"><div class="row"><b>🐳 docker build</b><span class="sub">${step ? esc(step) : ''}</span><span style="flex:1"></span><span>${a.done ? (a.done === 'ok' ? '✓ built' : '✗ failed') : running ? `${done}/${of || '?'} steps` : 'stopped'}</span></div>
      ${bar(a.done === 'ok' ? 1 : !of ? (running ? creep(0, .3, a.t0, 20) : 0) : running && tone === 'run' ? creep(done / of, (done + 1) / of, a.since, 20) : done / of, tone + (running && !a.done ? ' live' : ''))}
      ${running && !a.done ? `<div class="sub">${ago2(a.since)} since the last output · ${ago2(a.t0)} total</div>` : ''}
      ${a.legacy ? `<div class="mono sub">${esc(a.cur || '')}</div>` : `<table class="acts">${S.map(s => `<tr class="${s.st}"><td>${s.st === 'ok' ? '✓' : s.st === 'cached' ? '⟳' : s.st === 'err' ? '✗' : '…'}</td><td class="sub">${esc(s.stage)} ${s.n}/${s.of}</td><td class="mono">${esc(s.what.slice(0, 120))}</td><td class="sub">${s.st === 'cached' ? 'cached' : s.secs != null ? dur(s.secs) : ''}</td></tr>`).join('')}</table>`}</div>`;
  }
  if (a.kind === 'maven') {
    const cur = a.modules.at(-1), doneN = a.modules.filter(m => m.st).length || (cur ? cur.n - (a.result ? 0 : 1) : 0);
    const t = a.tests, tone = a.result === 'FAILURE' ? 'err' : a.result ? 'ok' : 'run';
    return `<div class="act"><div class="row"><b>☕ Maven</b><span class="sub">${step ? esc(step) : ''}</span><span style="flex:1"></span><span>${a.result ? (a.result === 'SUCCESS' ? '✓ BUILD SUCCESS' : '✗ BUILD FAILURE') : cur ? `module ${cur.n}/${a.total}` : running ? 'starting …' : 'stopped'}</span></div>
      ${bar(a.result === 'SUCCESS' ? 1 : !a.total ? (running ? creep(0, .15, a.t0, 30) : 0) : running && !a.result ? creep(doneN / a.total, (doneN + 1) / a.total, a.since, 45) : doneN / a.total, tone + (running && !a.result ? ' live' : ''))}
      ${!a.result && cur ? `<div class="sub">${esc(cur.name)}${a.goal ? ` · <span class="mono">${esc(a.goal)}</span>` : ''}${running ? ` · ${ago2(a.since)}` : ''}</div>` : ''}
      ${t ? `<div class="row" style="gap:6px;margin-top:4px"><span class="st" style="--c:var(--ok)">${t.run - t.fail - t.err - t.skip} passed</span>${t.fail + t.err ? `<span class="st" style="--c:var(--err)">${t.fail + t.err} failed</span>` : ''}${t.skip ? `<span class="st" style="--c:var(--dim)">${t.skip} skipped</span>` : ''}</div>` : ''}
      ${a.modules.length > 1 ? `<table class="acts">${a.modules.map(m => `<tr class="${m.st === 'SUCCESS' ? 'ok' : m.st === 'FAILURE' ? 'err' : m.st ? 'cached' : 'run'}"><td>${m.st === 'SUCCESS' ? '✓' : m.st === 'FAILURE' ? '✗' : m.st ? '–' : m === cur && !a.result ? '…' : '·'}</td><td>${esc(m.name)}</td><td class="sub">${esc(m.took || '')}</td></tr>`).join('')}</table>` : ''}</div>`;
  }
  if (a.kind === 'apidog') {
    if (!running && a.tables) a.done = true;   // the log ended after the last scenario's table
    const I = a.items, bad = I.filter(i => i.fail.length || i.res === 'errored' || i.code >= 400), asr = I.reduce((s, i) => s + i.ok, 0);
    const req = a.sum['http requests'], as = a.sum.assertions, failed = a.done ? (req?.fail || 0) + (as?.fail || 0) > 0 : bad.length > 0, cur = I.at(-1);
    const tone = failed ? 'err' : a.done ? 'ok' : 'run', it = a.iter;
    const frac = a.done ? 1 : it ? creep((it[0] - 1) / it[1], it[0] / it[1], a.since, 30) : running ? creep(0, .9, a.t0, 60) : 0;
    return `<div class="act"><div class="row"><b>🧪 Apidog</b><span class="sub">${step ? esc(step) : ''}</span><span style="flex:1"></span><span>${a.done ? (failed ? '✗ failures' : '✓ passed') : running ? `${I.length} request${I.length === 1 ? '' : 's'}${it ? ` · iteration ${it[0]}/${it[1]}` : ''}` : 'stopped'}</span></div>
      ${bar(frac, tone + (running && !a.done ? ' live' : ''))}
      <div class="row" style="gap:6px;margin-top:4px">${a.done && req ? `<span class="st" style="--c:var(--ok)">${req.run - req.fail} requests ok</span>${req.fail ? `<span class="st" style="--c:var(--err)">${req.fail} request${req.fail === 1 ? '' : 's'} failed</span>` : ''}` : `<span class="st" style="--c:var(--ok)">${I.length - bad.length} ok</span>${bad.length ? `<span class="st" style="--c:var(--err)">${bad.length} failed</span>` : ''}`}<span class="st" style="--c:var(--dim)">${as ? `${as.run - as.fail}/${as.run}` : asr} assertions passed</span>${a.tables > 1 ? `<span class="sub">${a.tables} scenarios</span>` : ''}${a.link ? `<a class="sub" href="${esc(a.link)}" target="_blank" rel="noopener">Apidog report ↗</a>` : ''}</div>
      ${running && !a.done && cur ? `<div class="sub">${cur.folder ? esc(cur.folder) + ' › ' : ''}${esc(cur.name)}${cur.method ? ` · <span class="mono">${esc(cur.method)} ${esc(cur.url.slice(0, 100))}</span>` : ''} · ${ago2(a.since)}</div>` : ''}
      ${I.length ? `<table class="acts">${I.slice(-15).map(i => { const st = i.fail.length || i.res === 'errored' || i.code >= 400 ? 'err' : i.res ? 'ok' : 'run'; return `<tr class="${st}"><td>${st === 'ok' ? '✓' : st === 'err' ? '✗' : '…'}</td><td class="mono">${esc(i.method || '')} <span style="font-family:inherit">${esc(i.name)}</span>${i.fail.map(f => `<div class="sub bad">${esc(f.slice(0, 160))}</div>`).join('')}</td><td class="sub">${esc((i.res || '').split(/[ ,]/)[0])}</td></tr>`; }).join('')}</table>${I.length > 15 ? `<div class="sub">… ${I.length - 15} earlier</div>` : ''}` : ''}</div>`;
  }
  if (a.kind === 'terraform') {
    const R = Object.values(a.res).filter(r => r.act !== 'read'), p = a.plan, apply = a.mode !== 'plan';
    const want = p ? p.add + p.change + p.destroy : R.length, done = R.filter(r => r.st === 'ok').length;
    const tone = a.err ? 'err' : a.applied || (!apply && p) ? 'ok' : 'run', fin = a.applied || (!apply && p) || a.err;
    const frac = a.applied || (!apply && p) ? 1 : !running ? (want ? done / want : 0) : apply && want ? creep(done / want, Math.min(want, done + 1) / want, a.since, 30) : creep(0, .9, a.t0, 40);
    const head = a.err ? '✗ error' : a.applied ? `✓ ${a.mode === 'destroy' ? 'destroyed' : 'applied'}` : !apply && p ? (a.noChanges ? '✓ no changes' : `${want} change${want === 1 ? '' : 's'} planned`) : running ? (apply && want ? `${done}/${want} resources` : 'planning …') : 'stopped';
    const ic = { created: '+', updated: '~', destroyed: '−', replaced: '±' }, col = { created: 'ok', updated: 'warn', destroyed: 'err', replaced: 'warn' };
    const chips = p ? [['add', 'ok', 'to add'], ['change', 'warn', 'to change'], ['destroy', 'err', 'to destroy']].filter(([k]) => p[k]).map(([k, c, l]) => `<span class="st" style="--c:var(--${c})">${p[k]} ${l}</span>`).join('') : '';
    return `<div class="act"><div class="row"><b>▦ Terraform ${esc(a.mode)}</b><span class="sub">${step ? esc(step) : ''}</span><span style="flex:1"></span><span>${head}</span></div>
      ${bar(frac, tone + (running && !fin ? ' live' : ''))}
      ${chips ? `<div class="row" style="gap:6px;margin-top:4px">${chips}</div>` : ''}
      ${running && !fin ? `<div class="sub">${ago2(a.since)} since the last output · ${ago2(a.t0)} total</div>` : ''}
      ${R.length ? `<table class="acts">${R.slice(0, 40).map(r => `<tr class="${r.st === 'ok' ? 'ok' : r.st === 'run' ? 'run' : ''}"><td style="color:var(--${col[r.act] || 'dim'})">${r.st === 'ok' ? '✓' : r.st === 'run' ? '…' : ic[r.act] || '·'}</td><td class="mono">${esc(r.addr)}</td><td class="sub" style="white-space:nowrap">${esc(r.act)}${r.took ? ' · ' + esc(r.took) : ''}</td></tr>`).join('')}</table>${R.length > 40 ? `<div class="sub">… ${R.length - 40} more</div>` : ''}` : ''}
      ${a.err ? `<div class="bad">${esc(a.err)}</div>` : ''}</div>`;
  }
  const G = Object.entries(a.groups), tone = a.status === 'successful' || a.submitted ? 'ok' : ['failed', 'cancelled'].includes(a.status) || a.err ? 'err' : 'run';
  const want = G.reduce((s, [, g]) => s + g.desired, 0), ok = G.reduce((s, [, g]) => s + g.healthy, 0);
  return `<div class="act"><div class="row"><b>◆ Nomad ${a.mode}</b><span class="sub">${step ? esc(step) : ''}</span><span style="flex:1"></span><span>${a.mode === 'plan' ? nPlan(a) : a.status ? esc(a.status) : running ? esc(a.phase) : a.submitted ? 'submitted' : 'stopped'}</span></div>
    ${a.mode === 'run' ? bar(nomadFrac(a, want, ok, running), tone + (running && !a.status ? ' live' : '')) : ''}
    ${a.mode === 'run' && running && a.phase !== 'done' ? `<div class="sub">${esc(a.phase)} for ${ago2(a.since)} · ${ago2(a.t0)} total</div>` : ''}
    ${a.changes.length ? planChanges(a) : ''}
    ${G.length ? `<table class="acts"><tr class="sub"><td>Group</td><td>desired</td><td>placed</td><td>healthy</td><td>unhealthy</td></tr>${G.map(([n, g]) => `<tr><td>${esc(n)}</td><td>${g.desired}</td><td>${g.placed}</td><td>${g.healthy}</td><td>${g.unhealthy || ''}</td></tr>`).join('')}</table>` : a.allocs ? `<div class="sub">${a.allocs} allocation(s) created</div>` : ''}
    ${a.warns ? a.warns.map(w => `<div class="sub" style="color:var(--warn,#c90)">⚠ ${esc(w)}</div>`).join('') : ''}${a.err ? `<div class="bad">${esc(a.err)}</div>` : ''}</div>`;
}
function nPlan(a) { const n = (a.fields?.length || 0) + (a.more || 0) || a.changes.length; return `${n} change${n === 1 ? '' : 's'}`; }
function planChanges(a) {   // the changed fields; the Job/Group/Task lines only as one line of notes ("1 canary", "forces create/destroy update")
  const notes = a.changes.filter(c => c.rest).map(c => `${c.what} ${c.name}: ${c.rest}`).join(' · ');
  const opc = { '+': 'ok', '-': 'err', '+/-': 'warn', '~': 'warn' };
  if (!a.fields?.length) return `<div class="mono sub">${a.changes.map(c => `${esc(c.op)} ${esc(c.what)} "${esc(c.name)}"`).join('<br>')}</div>${notes ? `<div class="sub">${esc(notes)}</div>` : ''}`;
  return `<table class="acts plan">${a.fields.map(f => `<tr><td style="color:var(--${opc[f.op] || 'dim'})">${esc(f.op)}</td><td class="mono"><span class="sub">${f.path ? esc(f.path) + ' › ' : ''}</span>${esc(f.field)}</td>`
    + `<td class="mono">${f.from && f.to ? `<s class="sub" title="${esc(f.from)}">${esc(shortFrom(f.from, f.to))}</s> → <b>${esc(f.to)}</b>` : f.op === '-' ? `<s class="sub">${esc(f.from)}</s>` : esc(f.to)}</td></tr>`).join('')}</table>`
    + `${a.more ? `<div class="sub">… ${a.more} more</div>` : ''}${notes ? `<div class="sub">${esc(notes)}</div>` : ''}`;
}
function nmField(nm, op, field, from, to) {   // one changed field of a nomad plan, under its task and block
  const F = nm.fields ??= [];
  if (F.length < 40) F.push({ op, path: [...nm.ctx, ...nm.blocks.filter(b => b + ' block' !== field)].join(' › '), field, from, to });
  else nm.more = (nm.more || 0) + 1;
}
function shortFrom(from, to) {   // the old value without the prefix it shares with the new one ("…:1.2649.2785")
  let i = 0; while (i < from.length && from[i] === to[i]) i++;
  const cut = Math.max(from.lastIndexOf('/', i - 1), from.lastIndexOf(':', i - 1));   // an image keeps its ":tag"
  return i > 12 && cut > 0 ? '…' + from.slice(cut) : from;
}
function nomadFrac(a, want, ok, running) {   // milestones: start .05, evaluating .2, deploying .4, healthy share of the rest
  if (a.status === 'successful' || (a.submitted && !running)) return 1;
  const M = { starting: [0, .2], evaluating: [.2, .4], deploying: want ? [.4 + .6 * ok / want, .4 + .6 * Math.min(want, ok + 1) / want] : [.4, 1] }[a.phase] || [0, 0];
  return running && !a.status ? creep(M[0], M[1], a.since, a.phase === 'deploying' ? 40 : 15) : M[0];
}
function actFor(run) {   // progress panels parsed from each step's log, cached until new events arrive
  if (RUN.actKey === RUN.events.length) return;
  RUN.actKey = RUN.events.length;
  const by = {};
  for (const e of RUN.events) if (e.kind === 'log') (by[e.step] ??= []).push(e);
  RUN.act = Object.entries(by).flatMap(([s, L]) => parseActivity(L).map(a => [s, a]));
}
async function loadTimes(run) {   // once per run view
  if (RUN.timesFor === run.pipeline) return;
  RUN.timesFor = run.pipeline;
  const id = RUN.id, t = await api(`/pipelines/${encodeURIComponent(run.pipeline)}/steptimes?limit=10`).catch(() => null);
  if (RUN.id === id) { RUN.times = t; redraw(); }
}
function stepEta(s, now) {   // [elapsed, expected] of a step, expected from the median of recent successful runs
  const med = RUN.times?.steps?.[s.name]?.median;
  return [s.status === 'running' && s.started ? now - s.started : null, med ?? null];
}
function runEta(run, now) {   // steps of one level run in parallel: sum over levels of the slowest remaining step
  if (!RUN.times?.runs || !['running', 'starting'].includes(run.status)) return null;
  let rest = 0;
  for (const col of levels(run.steps)) rest += Math.max(0, ...col.map(s => {
    if (['success', 'failed', 'skipped', 'allowed_failure', 'cancelled'].includes(s.status)) return 0;
    const [el, med] = stepEta(s, now);
    return med == null ? 0 : Math.max(0, med - (el || 0));
  }));
  return rest;
}
setInterval(() => { if (RUN.run && ['running', 'starting'].includes(RUN.run.status)) redraw(); }, 1000);   // live timers and ETA

// Searchable dropdown for every <input list=…>: the native datalist shows nothing on most mobile browsers.
// The datalist stays the source of options (filled later is fine); the list opens below the input, filtered as you type.
(() => {
  let box = null;
  const close = () => { box?.remove(); box = null; };
  const show = inp => {
    const dl = document.getElementById(inp.dataset.list);
    const q = inp.value.trim().toLowerCase();
    const all = dl ? [...dl.options].map(o => o.value) : [];
    const hits = all.filter(v => v.toLowerCase().includes(q) && v !== inp.value).slice(0, 50);
    if (!hits.length) return close();
    if (!box || box.previousElementSibling !== inp) { close(); box = document.createElement('div'); box.className = 'combo'; inp.after(box); }
    box.style.cssText = `top:${inp.offsetTop + inp.offsetHeight + 2}px;left:${inp.offsetLeft}px;width:${inp.offsetWidth}px`;
    box.innerHTML = hits.map(v => `<button type="button" data-v="${esc(v)}">${esc(v)}</button>`).join('');
  };
  document.addEventListener('focusin', e => {
    const inp = e.target;
    if (!(inp instanceof HTMLInputElement)) return close();
    if (inp.hasAttribute('list')) { inp.dataset.list = inp.getAttribute('list'); inp.removeAttribute('list'); inp.autocomplete = 'off'; }
    if (inp.dataset.list) { const v = inp.value; inp.value = ''; show(inp); inp.value = v; } else close();
  });
  document.addEventListener('input', e => { if (e.target.dataset?.list) show(e.target); });
  document.addEventListener('pointerdown', e => {
    const b = e.target.closest?.('.combo button');
    if (b) { e.preventDefault(); const inp = box.previousElementSibling; inp.value = b.dataset.v; close(); inp.dispatchEvent(new Event('change', { bubbles: true })); return; }
    if (box && !e.target.closest('.combo') && e.target !== box.previousElementSibling) close();
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && box) close(); });
  document.addEventListener('scroll', e => { if (box && !box.contains(e.target)) close(); }, true);   // it floats: don't leave it behind
})();
