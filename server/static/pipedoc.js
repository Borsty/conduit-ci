// Pipeline script page: reference of the SDK (Pipeline, ctx, ctx.ui, kit) and a small pipeline.py builder.
// One table (REF) feeds both: the reference lists every entry with its parameters, the builder inserts its snippet.
'use strict';
const GH = 'https://github.com/Borsty/conduit-ci/blob/main/docs/';
// [group, link to docs, entries: {s: signature, d: description, p: [[param, description]], x: snippet for the builder}]
const REF = [
  ['Pipeline', 'pipelines.md#steps', [
    { s: 'Pipeline(name, image=None, env=None, caches=None, parallel=4)', d: 'The pipeline object; one per file, named p by convention.',
      p: [['name', 'Pipeline name shown in the UI'], ['image', 'Default image of all steps ("host" = no container)'], ['env', 'Environment variables for every step'],
        ['caches', '{"m2": "/root/.m2"}: named Docker volume, kept between runs'], ['parallel', 'Max. concurrent steps, 1 = one after another']] },
    { s: '@p.step(name=None, *, needs=(), after=(), image=None, allow_failure=False, when=None, title="", description=None)', d: 'Declares a step; the function gets ctx.',
      p: [['name', 'Defaults to the function name'], ['needs', 'Dependencies; skipped if one fails'], ['after', 'Order only; runs even after a failure (cleanup)'],
        ['image', 'Own image for this step'], ['allow_failure', 'A failure does not fail the run'], ['when', 'Callable(ctx) → bool, a parameter name ("publish") or {"env": "prod"}'],
        ['title / description', 'Shown in the run view']] },
    { s: 'p.param(name, type="text", default="", label="", help="", choices=None, required=False, min=None, max=None)', d: 'Build parameter, shown in the Build form after a run or a scan.',
      p: [['type', 'text, textarea, choice, number, bool'], ['default', 'May use placeholders: {next}, {date}, {yy}, {week}, {branch}, {inc:NAME|R-1}, {prev:NAME}, {branch~REGEX}'],
        ['choices', 'List for choice'], ['required', 'Run refused when empty'], ['min / max', 'Bounds for number']], a: 'pipelines.md#build-parameters' }]],
  ['ctx', 'pipelines.md#the-context-ctx', [
    { s: 'ctx.sh(cmd, env=None, check=True, image=None)', d: 'Shell command in the step container, workspace at /workspace. Returns the exit code.',
      p: [['env', 'Extra variables'], ['check', 'False: do not fail on non-zero exit'], ['image', 'Run in another image\'s container']], x: 'ctx.sh("make test")' },
    { s: 'ctx.secret(name)', d: 'Secret value (CONDUIT_SECRET_NAME locally, else from the server); masked in logs.', x: 'tok = ctx.secret("DEPLOY_TOKEN")' },
    { s: 'ctx.secret_file(name)', d: 'Writes a file secret (e.g. settings.xml) into the workspace and returns its path.', x: 'path = ctx.secret_file("MAVEN_SETTINGS")' },
    { s: 'ctx.login(name)', d: 'Username/password secret as a (user, password) tuple.', x: 'user, pw = ctx.login("REGISTRY")' },
    { s: 'ctx.params / ctx.vars / ctx.local', d: 'Run parameters (dict) · values shared between steps (dict) · True for local runs without a server.', x: 'version = ctx.params.get("version", "dev")' },
    { s: 'ctx.log(text)', d: 'Line in the step log.', x: 'ctx.log("hello")' },
    { s: 'ctx.path(rel, image=None)', d: 'Path of a workspace file as seen inside the container.' },
    { s: 'ctx.docker_build(tag, context=".", dockerfile=None, build_args=None)', d: 'Builds an image from the workspace, reports it as an artifact, returns the tag.',
      p: [['build_args', 'dict of --build-arg']], x: 'ctx.vars["img"] = ctx.docker_build("app:ci")', a: 'pipelines.md#containers' },
    { s: 'ctx.service(name, image, env=None, port=None, wait_http=None, wait_log=None, timeout=180, args=None)', d: 'Helper container in the run network, reachable as http://name:port; removed at the end.',
      p: [['wait_http', 'Path polled until 2xx'], ['wait_log', 'Text awaited in its log'], ['args', 'Extra command arguments']],
      x: 'ctx.service("db", "postgres:17-alpine", env={"POSTGRES_PASSWORD": "test"}, wait_log="ready to accept")', a: 'pipelines.md#service-containers' },
    { s: 'ctx.upload(*patterns, required=True)', d: 'Uploads files as run artifacts (download in the run view).', x: 'ctx.upload("dist/*.tar.gz")' },
    { s: 'ctx.download(name, run=None, dest=None)', d: 'Fetches an artifact of this or another run.' },
    { s: 'ctx.test_report(*patterns, label="", fail=True, upload=False)', d: 'Reads JUnit XML: test widgets, trend, flaky detection.',
      p: [['fail', 'Fail the step on failed cases'], ['upload', 'Also upload the XML']], x: 'ctx.test_report("reports/**/*.xml", label="Unit tests")', a: 'pipelines.md#finding-things-in-logs-and-flaky-tests' },
    { s: 'ctx.trigger(*jobs, params=None, wait=True, timeout=3600)', d: 'Starts other pipelines; fails if one of them fails.', x: 'ctx.trigger("service-a", "service-b", params={"target": "test"})', a: 'pipelines.md#release-flows' },
    { s: 'ctx.approve(message="Approve this step?", timeout=86400)', d: 'Waits for a human click in the run view (users only, never tokens).', x: 'ctx.approve("Deploy to prod?")', a: 'pipelines.md#release-flows' },
    { s: 'ctx.id_token(audience, environment=None, ttl=None)', d: 'Short-lived OIDC token of the run for cloud roles.', a: 'cloud-auth.md' },
    { s: 'ctx.artifact(name, type="image", digest=None) / ctx.deployed(job, cluster="default", image=None, namespace="default")', d: 'Report an artifact or a deploy for the Deployments page (the kit does this for you).', a: 'pipelines.md#deployments-and-nomad' }]],
  ['ctx.ui', 'pipelines.md#ui-widgets', [
    { s: 'ctx.ui.badge(label, value, tone="info")', d: 'Small labelled value. tone: ok, warn, err, info.', x: 'ctx.ui.badge("Tests", "green", tone="ok")' },
    { s: 'ctx.ui.metric(label, value, unit="", tone="info")', d: 'Number with unit.', x: 'ctx.ui.metric("Coverage", 87, unit="%")' },
    { s: 'ctx.ui.progress(label, value, tone="info")', d: 'Bar, value 0–1.', x: 'ctx.ui.progress("Migrated", 0.5)' },
    { s: 'ctx.ui.link(label, url)', d: 'Link in the run view.', x: 'ctx.ui.link("Live", "https://example.org")' },
    { s: 'ctx.ui.table(label, rows)', d: 'Table from a list of dicts.', x: 'ctx.ui.table("Images", [{"name": "app", "size": "40 MB"}])' },
    { s: 'ctx.ui.markdown(text, label="")', d: 'Text block.', x: 'ctx.ui.markdown("**Done**")' },
    { s: 'ctx.ui.theme(accent=None, title=None)', d: 'Accent colour and title of the run page.', x: 'ctx.ui.theme(accent="#7c5cff", title="Release")' }]],
  ['kit', 'pipelines.md#the-kit', [
    { s: 'kit.maven(ctx, goals="verify", args="", reports=True, image=None)', d: 'Runs Maven with progress panel; Surefire reports become test widgets.', x: 'kit.maven(ctx, "verify")', img: 'kit.MAVEN_IMAGE' },
    { s: 'kit.gradle(ctx, tasks="build", args="", reports=True, image=None)', d: 'Same for Gradle.', x: 'kit.gradle(ctx, "build")', img: 'kit.GRADLE_IMAGE' },
    { s: 'kit.junit(ctx, pattern, label="Tests")', d: 'JUnit widgets from a glob (older form of ctx.test_report).', x: 'kit.junit(ctx, "**/TEST-*.xml")' },
    { s: 'kit.nomad_deploy(ctx, jobfile, vars=None, addr_secret="NOMAD_ADDR", token_secret="NOMAD_TOKEN", image=NOMAD_IMAGE, plan_only=False, cluster="default", job=None, namespace=None)',
      d: 'Plan + run on Nomad with a progress panel; reports the deploy.', p: [['vars', '-var values; vars["image"] is shown as the image'], ['plan_only', 'Plan, do not run'], ['cluster', 'Name on the Deployments page']],
      x: 'kit.nomad_deploy(ctx, "deploy/app.nomad.hcl", vars={"image": ctx.vars["img"]})', img: 'kit.NOMAD_IMAGE', a: 'deployment.md' },
    { s: 'kit.snyk(ctx, mode="test", target="", threshold="high", image=None, token_secret="SNYK_TOKEN", org=None, args="", monitor=False, check=True, fake=False)',
      d: 'Snyk scan with findings as widgets.', p: [['mode', 'test (deps), code, container, iac'], ['threshold', 'Lowest severity that fails'], ['fake', '"auto": sample report when the token is missing']],
      x: 'kit.snyk(ctx, "code", threshold="high")', img: 'kit.SNYK_IMAGE' },
    { s: 'kit.apidog(ctx, scenario=None, folder=None, environment=None, env_vars=None, token_secret="APIDOG_ACCESS_TOKEN", …, suite=None, project=None, branch=None)',
      d: 'Apidog CLI test run, JUnit results, progress panel.', p: [['env_vars', 'Variables, e.g. {"baseUrl": "http://app:8080"}'], ['fake', '"auto": checks from apidog/cases.json without a token']],
      x: 'kit.apidog(ctx, scenario="123456", environment="7890", env_vars={"baseUrl": "http://app:8080"})', img: 'kit.NODE_IMAGE', a: 'apidog.md' },
    { s: 'kit.terraform(ctx, dir=".", auth=None, apply_auth=None, env=None, vars=None, var_files=(), backend_config=None, workspace=None, approve=True, plan_only=False, destroy=False)',
      d: 'Plan → summary → approval → apply of the saved plan.', p: [['auth / apply_auth', 'kit.cloud_auth(...) for plan and apply'], ['approve', 'True or a message: ask before apply']],
      x: 'kit.terraform(ctx, "infra", auth=kit.cloud_auth(ctx, "aws", role_arn="arn:aws:iam::123:role/ci"))', img: 'kit.TERRAFORM_IMAGE', a: 'cloud-auth.md' },
    { s: 'kit.cloud_auth(ctx, provider, *, image=None, **options)', d: 'Environment for cloud CLIs via the run\'s OIDC token (aws: role_arn, region, environment).', a: 'cloud-auth.md' },
    { s: 'kit.route(ctx, stage=None, change=None) / kit.gate(ctx, what="prod deploy") / kit.not_manual', d: 'Decision matrix: manual, button, dark or continuous deployment; gate asks if needed; use not_manual as when=.',
      x: 'kit.gate(ctx, "prod deploy")', a: 'pipelines.md#release-flows' },
    { s: 'kit.MAVEN_IMAGE, GRADLE_IMAGE, NODE_IMAGE, PYTHON_IMAGE, NOMAD_IMAGE, SNYK_*_IMAGE, TERRAFORM_IMAGE', d: 'Image constants that fit the helpers.' }]]];

const pesc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
const ent = (e, i, j) => `<div class="ref"><code class="sig">${pesc(e.s)}</code>${e.x ? `<button type="button" class="btn ghost sm" data-ins="${i}.${j}" title="Insert into the selected step">+ insert</button>` : ''}
  <div class="sub">${pesc(e.d)}${e.a ? ` <a href="${GH}${e.a}" target="_blank" rel="noopener">docs ↗</a>` : ''}</div>
  ${e.p ? `<table class="pt">${e.p.map(([n, d]) => `<tr><td><code>${pesc(n)}</code></td><td>${pesc(d)}</td></tr>`).join('')}</table>` : ''}</div>`;
function refHtml(q) {
  q = (q || '').toLowerCase();
  return REF.map(([g, a, es], i) => {
    const hit = es.map((e, j) => [e, j]).filter(([e]) => !q || (e.s + e.d + (e.p || []).flat().join(' ')).toLowerCase().includes(q));
    return hit.length ? `<h3>${g} <a class="sub" href="${GH}${a}" target="_blank" rel="noopener">docs ↗</a></h3>${hit.map(([e, j]) => ent(e, i, j)).join('')}` : '';
  }).join('') || '<div class="empty">nothing found</div>';
}

// ---------- builder state ----------
const B = { name: 'app', image: 'python:3.13-slim', parallel: 4, caches: '', params: [], steps: [{ name: 'build', image: '', needs: '', when: '', body: 'ctx.sh("make test")' }], sel: 0 };
const py = s => JSON.stringify(String(s));
const ident = s => String(s).trim().replace(/[^A-Za-z0-9_]/g, '_').replace(/^(\d)/, '_$1') || 'step';
function gen() {
  const body = B.steps.map(s => s.body).join('\n');
  const kit = /\bkit\./.test(body) || B.steps.some(s => /^kit\./.test(s.image) || /kit\./.test(s.when));
  const a = [py(B.name)];
  if (B.image) a.push(`image=${/^kit\./.test(B.image) ? B.image : py(B.image)}`);
  const caches = B.caches.split(',').map(c => c.split('=').map(x => x.trim())).filter(c => c[0] && c[1]);
  if (caches.length) a.push(`caches={${caches.map(([k, v]) => `${py(k)}: ${py(v)}`).join(', ')}}`);
  if (+B.parallel && +B.parallel !== 4) a.push(`parallel=${+B.parallel}`);
  const out = [`from conduit import Pipeline${kit ? ', kit' : ''}`, '', `p = Pipeline(${a.join(', ')})`];
  for (const p of B.params) {
    if (!p.name) continue;
    const pa = [py(ident(p.name))];
    if (p.type !== 'text') pa.push(`type=${py(p.type)}`);
    if (p.default) pa.push(`default=${py(p.default)}`);
    if (p.type === 'choice' && p.choices) pa.push(`choices=[${p.choices.split(',').map(c => py(c.trim())).join(', ')}]`);
    if (p.help) pa.push(`help=${py(p.help)}`);
    out.push(`p.param(${pa.join(', ')})`);
  }
  const names = new Set(B.steps.map(s => ident(s.name)));
  for (const s of B.steps) {
    const sa = [], needs = s.needs.split(',').map(x => ident(x)).filter(n => n !== 'step' && names.has(n) && n !== ident(s.name));
    if (needs.length) sa.push(`needs=[${needs.join(', ')}]`);
    if (s.image) sa.push(`image=${/^kit\.|^host$/.test(s.image) ? (s.image === 'host' ? '"host"' : s.image) : py(s.image)}`);
    if (s.when === 'remote') sa.push('when=lambda ctx: not ctx.local');
    else if (s.when === 'notmanual') sa.push('when=kit.not_manual');
    else if (s.when) sa.push(`when=${py(s.when)}`);
    const lines = (s.body.trim() || 'pass').split('\n').map(l => '    ' + l);
    out.push('', '', `@p.step(${sa.join(', ')})`, `def ${ident(s.name)}(ctx):`, ...lines);
  }
  return out.join('\n') + '\n';
}
const inp = (k, v, ph = '', w = '') => `<input data-b="${k}" value="${pesc(v)}" placeholder="${pesc(ph)}"${w ? ` style="width:${w}"` : ''}>`;
function builderHtml() {
  const pt = ['text', 'textarea', 'choice', 'number', 'bool'];
  const whens = [['', 'always'], ['remote', 'not locally'], ['notmanual', 'kit.not_manual']].concat(B.params.filter(p => p.name).map(p => [ident(p.name), `param ${ident(p.name)}`]));
  return `<div class="grid g2 bld"><div>
    <div class="card"><h2>Pipeline</h2><div class="frow">
      <label>Name ${inp('name', B.name)}</label><label>Default image ${inp('image', B.image, 'python:3.13-slim or kit.MAVEN_IMAGE')}</label>
      <label>Parallel ${inp('parallel', B.parallel, '4', '60px')}</label><label>Caches ${inp('caches', B.caches, 'm2=/root/.m2, npm=/root/.npm')}</label></div></div>
    <div class="card"><h2>Parameters <button type="button" class="btn ghost sm" data-bact="addp">+ parameter</button></h2>
      ${B.params.map((p, i) => `<div class="frow">${inp(`p.${i}.name`, p.name, 'name')}
        <select data-b="p.${i}.type">${pt.map(t => `<option${t === p.type ? ' selected' : ''}>${t}</option>`).join('')}</select>
        ${inp(`p.${i}.default`, p.default, 'default, e.g. {inc:version|1.0.0}')}${p.type === 'choice' ? inp(`p.${i}.choices`, p.choices || '', 'a, b, c') : ''}
        <button type="button" class="btn ghost sm" data-bact="delp" data-i="${i}">✕</button></div>`).join('') || '<p class="sub">None. Placeholders: {next} {date} {branch} {inc:NAME|R-1} {prev:NAME} {branch~main}</p>'}</div>
    <div class="card"><h2>Steps <button type="button" class="btn ghost sm" data-bact="adds">+ step</button></h2>
      ${B.steps.map((s, i) => `<div class="bstep${i === B.sel ? ' on' : ''}" data-bsel="${i}"><div class="frow">
        ${inp(`s.${i}.name`, s.name, 'name')}${inp(`s.${i}.image`, s.image, 'image (default)')}
        ${inp(`s.${i}.needs`, s.needs, 'needs: build, test')}
        <select data-b="s.${i}.when" title="when">${whens.map(([v, t]) => `<option value="${v}"${v === s.when ? ' selected' : ''}>${t}</option>`).join('')}</select>
        <button type="button" class="btn ghost sm" data-bact="dels" data-i="${i}">✕</button></div>
        <textarea data-b="s.${i}.body" rows="${Math.max(2, s.body.split('\n').length + 1)}" spellcheck="false">${pesc(s.body)}</textarea></div>`).join('')}
      <p class="sub">The highlighted step receives helpers from the reference on the right (<b>+ insert</b>).</p></div>
    <div class="card"><h2>pipeline.py <button type="button" class="btn ghost sm" data-bact="copy">Copy</button></h2><pre class="code" id="bout">${pesc(gen())}</pre>
      <p class="sub">Put it in the repository, try it with <code>python -m conduit run</code>, then press <i>Scan</i> on the job so its parameters show up.</p></div>
  </div><div class="card"><h2>Helpers</h2><input data-refq placeholder="search methods and parameters" style="width:100%;margin-bottom:8px"><div id="refl">${refHtml('')}</div></div></div>`;
}

function pipeDocs(root) {
  let tab = localStorage.getItem('conduit.doctab') || 'build';
  const draw = () => {
    root.innerHTML = `<div class="tabs">${[['build', 'Builder'], ['ref', 'Reference']].map(([k, t]) => `<button type="button" data-tab="${k}" class="${tab === k ? 'on' : ''}">${t}</button>`).join('')}
      <a class="sub" style="margin-left:auto" href="${GH}pipelines.md" target="_blank" rel="noopener">Full documentation on GitHub ↗</a></div>
      ${tab === 'build' ? builderHtml() : `<div class="card"><input data-refq placeholder="search methods and parameters" style="width:100%;margin-bottom:8px"><div id="refl">${refHtml('')}</div></div>`}`;
  };
  const out = () => { const o = root.querySelector('#bout'); if (o) o.textContent = gen(); };
  root.addEventListener('input', e => {
    const t = e.target;
    if (t.matches('[data-refq]')) { root.querySelector('#refl').innerHTML = refHtml(t.value); return; }
    const k = t.dataset.b; if (!k) return;
    const [a, i, f] = k.split('.');
    if (f) B[a === 'p' ? 'params' : 'steps'][+i][f] = t.value; else B[a] = t.value;
    if (t.tagName === 'SELECT') draw(); else out();
  });
  root.addEventListener('focusin', e => { const s = e.target.closest('[data-bsel]'); if (s && +s.dataset.bsel !== B.sel) { B.sel = +s.dataset.bsel; root.querySelectorAll('.bstep').forEach((x, i) => x.classList.toggle('on', i === B.sel)); } });
  root.addEventListener('click', e => {
    const t = e.target.closest('[data-tab],[data-bact],[data-ins],[data-bsel]'); if (!t) return;
    if (t.dataset.tab) { tab = t.dataset.tab; localStorage.setItem('conduit.doctab', tab); return draw(); }
    if (t.dataset.ins) {
      const [i, j] = t.dataset.ins.split('.').map(Number), en = REF[i][2][j];
      if (tab !== 'build') { tab = 'build'; localStorage.setItem('conduit.doctab', tab); }
      const s = B.steps[B.sel] || B.steps[0];
      if (!s) return;
      s.body = (s.body.trim() ? s.body.replace(/\s+$/, '') + '\n' : '') + en.x;
      if (en.img && !s.image) s.image = en.img;
      return draw();
    }
    const a = t.dataset.bact, i = +t.dataset.i;
    if (a === 'addp') B.params.push({ name: '', type: 'text', default: '' });
    else if (a === 'delp') B.params.splice(i, 1);
    else if (a === 'adds') { B.steps.push({ name: `step${B.steps.length + 1}`, image: '', needs: B.steps.length ? ident(B.steps[B.steps.length - 1].name) : '', when: '', body: '' }); B.sel = B.steps.length - 1; }
    else if (a === 'dels') { B.steps.splice(i, 1); B.sel = Math.min(B.sel, B.steps.length - 1); }
    else if (a === 'copy') { navigator.clipboard?.writeText(gen()).then(() => { t.textContent = 'Copied'; setTimeout(() => t.textContent = 'Copy', 1200); }); return; }
    else if (t.dataset.bsel) return;
    else return;
    draw();
  });
  draw();
}
