// Build-Monitor: zeigt alle in der UI markierten Pipelines. Zugang per Login-Cookie oder Monitor-Schlüssel
// im URL-Fragment (monitor.html#key=mon_…); das Fragment geht nie an den Server, nur der Header X-Monitor-Key.
'use strict';
const key = new URLSearchParams(location.hash.slice(1)).get('key') || localStorage.getItem('cicd-monitor-key') || '';
if (key) localStorage.setItem('cicd-monitor-key', key);
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const ST = { success: 'erfolgreich', failed: 'fehlgeschlagen', running: 'läuft', starting: 'startet', queued: 'wartet', cancelled: 'abgebrochen', waiting: 'wartet auf Freigabe' };
const dur = s => s == null ? '–' : s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')} min`;
const ago = s => s < 60 ? 'gerade eben' : s < 3600 ? `vor ${Math.floor(s / 60)} min` : s < 86400 ? `vor ${Math.floor(s / 3600)} h` : `vor ${Math.floor(s / 86400)} d`;
let data = null, skew = 0, lastOk = 0;

function tile(p, now) {
  const r = p.last, s = r ? r.status : 'none';
  const live = ['running', 'starting'].includes(s);
  const cur = r && (r.steps.find(x => x.status === 'waiting') || r.steps.find(x => x.status === 'running'));
  let info = 'noch keine Runs', bar = '';
  if (r) {
    const el = live ? now - (r.started || r.created) : (r.finished && r.started ? r.finished - r.started : null);
    const RT = { manuell: 'Manuell', knopfdruck: 'Knopfdruck', dark: 'Dark Deployment', cd: 'CD' };
    const who = [r.meta.route && `Weg <b>${esc(RT[r.meta.route] || r.meta.route)}</b>`, r.meta.branch && `⎇ ${esc(r.meta.branch)}`, r.meta.commit && `<b>${esc(r.meta.commit)}</b>`, esc((r.meta.message || '').slice(0, 60))].filter(Boolean).join(' · ');
    info = live ? `${cur ? `Step <b>${esc(cur.name)}</b> · ` : ''}${dur(el)}${p.typical ? ` von ~${dur(p.typical)}` : ''}`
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
  $('sum').innerHTML = `<span><b>${cnt('success')}</b> grün</span><span><b>${cnt('failed')}</b> rot</span><span><b>${cnt(['running', 'starting', 'queued'])}</b> aktiv</span>`;
  const cols = n <= 1 ? 1 : n <= 4 ? 2 : n <= 9 ? 3 : n <= 16 ? 4 : 5;
  const tiles = $('tiles');
  tiles.style.setProperty('--cols', cols);
  tiles.style.setProperty('--fs', (3 / Math.max(cols, 2)).toFixed(2));
  // fehlgeschlagene zuerst, dann laufende, dann Rest alphabetisch
  const rank = p => ({ failed: 0, running: 1, starting: 1, queued: 2 }[p.last?.status] ?? 3);
  tiles.innerHTML = n ? [...ps].sort((a, b) => rank(a) - rank(b) || a.pipeline.localeCompare(b.pipeline)).map(p => tile(p, now)).join('')
    : '<div class="bigmsg">Keine Pipeline markiert.<br>In der UI auf der Pipeline-Karte „📺 Monitor" einschalten.</div>';
  const stale = Date.now() - lastOk > 20000;
  $('foot').innerHTML = `<span>${stale ? '⚠ keine Verbindung zum Server' : 'aktualisiert alle 5 s'}</span><span>${new Date().toLocaleDateString('de-DE', { weekday: 'long', day: 'numeric', month: 'long' })}</span>`;
}

async function load() {
  try {
    const ws = new URLSearchParams(location.hash.slice(1)).get('ws');
    const r = await fetch('api/monitor' + (ws ? '?ws=' + encodeURIComponent(ws) : ''), { headers: key ? { 'X-Monitor-Key': key } : {}, cache: 'no-store' });
    if (r.status === 401) { $('tiles').innerHTML = '<div class="bigmsg">Kein Zugang.<br>Monitor-Link in der UI unter „Agents &amp; Tokens" erzeugen oder <a href="./">anmelden</a>.</div>'; return; }
    if (!r.ok) throw new Error(r.status);
    data = await r.json(); skew = data.now - Date.now() / 1000; lastOk = Date.now();
  } catch { /* Anzeige zeigt nach 20 s „keine Verbindung" */ }
  draw();
}
load(); setInterval(load, 5000); setInterval(draw, 1000);
