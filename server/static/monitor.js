// Build monitor: shows every pipeline flagged in the UI. Access via login cookie or a monitor key
// in the URL fragment (monitor.html#key=mon_…); the fragment never reaches the server, only the X-Monitor-Key header.
'use strict';
const key = new URLSearchParams(location.hash.slice(1)).get('key') || localStorage.getItem('conduit-monitor-key') || '';
if (key) localStorage.setItem('conduit-monitor-key', key);
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const ST = { success: 'succeeded', failed: 'failed', running: 'running', starting: 'starting', queued: 'queued', cancelled: 'cancelled', waiting: 'awaiting approval' };
const dur = s => s == null ? '–' : s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')} min`;
const ago = s => s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 86400 ? `${Math.floor(s / 3600)} h ago` : `${Math.floor(s / 86400)} d ago`;
let data = null, skew = 0, lastOk = 0;

function tile(p, now) {
  const r = p.last, s = r ? (r.waiting ? 'waiting' : r.status) : 'none';
  const live = ['running', 'starting', 'waiting'].includes(s);
  const cur = r && (r.steps.find(x => x.status === 'waiting') || r.steps.find(x => x.status === 'running'));
  let info = 'no runs yet', bar = '';
  if (r) {
    const el = live ? now - (r.started || r.created) : (r.finished && r.started ? r.finished - r.started : null);
    const RT = { manual: 'Manual', button: 'Button', dark: 'Dark deployment', cd: 'CD', manuell: 'Manual', knopfdruck: 'Button' };
    const who = [r.meta.route && `Route <b>${esc(RT[r.meta.route] || r.meta.route)}</b>`, r.meta.branch && `⎇ ${esc(r.meta.branch)}`, r.meta.commit && `<b>${esc(r.meta.commit)}</b>`, esc((r.meta.message || '').slice(0, 60))].filter(Boolean).join(' · ');
    info = live ? `${cur ? `Step <b>${esc(cur.name)}</b> · ` : ''}${dur(el)}${p.typical ? ` of ~${dur(p.typical)}` : ''}`
                : `#${r.number} · ${ago(now - (r.finished || r.created))} · ${dur(el)}`;
    info = `<div class="info">${info}</div>${who ? `<div class="info">${who}</div>` : ''}`;
    if (live && p.typical) bar = `<div class="bar"><i style="width:${Math.min(100, el / p.typical * 100).toFixed(1)}%"></i></div>`;
  } else info = `<div class="info">${info}</div>`;
  const hist = p.history.slice(1, 8).map(h => `<i class="${esc(h)}"></i>`).join('');
  const steps = r ? r.steps.map(x => `<i class="${esc(x.status)}" title="${esc(x.name)}"></i>`).join('') : '';
  return `<div class="tile ${esc(s)}"><div class="hist">${hist}</div><div class="nm">${esc(p.pipeline)}</div>
    <div class="stt">${esc(ST[s] || (r ? s : '–'))}${r ? ` <span style="color:var(--mute);font-weight:500">#${r.number}</span>` : ''}</div>
    ${info}<div class="steps">${steps}</div>${bar}</div>`;
}

function draw() {
  const now = Date.now() / 1000 + skew;
  $('clock').textContent = new Date().toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
  if (!data) return;
  const ps = data.pipelines, n = ps.length;
  const cnt = s => ps.filter(p => p.last && (Array.isArray(s) ? s.includes(p.last.status) : p.last.status === s)).length;
  $('sum').innerHTML = `<span><b>${cnt('success')}</b> green</span><span><b>${cnt('failed')}</b> red</span><span><b>${cnt(['running', 'starting', 'queued'])}</b> active</span>`;
  const cols = n <= 1 ? 1 : n <= 4 ? 2 : n <= 9 ? 3 : n <= 16 ? 4 : 5;
  const tiles = $('tiles');
  tiles.style.setProperty('--cols', cols);
  tiles.style.setProperty('--fs', (3 / Math.max(cols, 2)).toFixed(2));
  // failed first, then running, then the rest alphabetically
  const rank = p => ({ failed: 0, running: 1, starting: 1, queued: 2 }[p.last?.status] ?? 3);
  tiles.innerHTML = n ? [...ps].sort((a, b) => rank(a) - rank(b) || a.pipeline.localeCompare(b.pipeline)).map(p => tile(p, now)).join('')
    : '<div class="bigmsg">No pipeline flagged.<br>Turn on “📺 Monitor” on a pipeline card in the UI.</div>';
  const stale = Date.now() - lastOk > 20000;
  $('foot').innerHTML = `<span>${stale ? '⚠ no connection to the server' : 'updates every 5 s'}</span><span>${new Date().toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' })}</span>`;
}

async function load() {
  try {
    const ws = new URLSearchParams(location.hash.slice(1)).get('ws');
    const r = await fetch('api/monitor' + (ws ? '?ws=' + encodeURIComponent(ws) : ''), { headers: key ? { 'X-Monitor-Key': key } : {}, cache: 'no-store' });
    if (r.status === 401) { $('tiles').innerHTML = '<div class="bigmsg">No access.<br>Create a monitor link in the UI under “Agents &amp; Tokens” or <a href="./">sign in</a>.</div>'; return; }
    if (!r.ok) throw new Error(r.status);
    data = await r.json(); skew = data.now - Date.now() / 1000; lastOk = Date.now();
  } catch { /* the display shows “no connection” after 20 s */ }
  draw();
}
load(); setInterval(load, 5000); setInterval(draw, 1000);
