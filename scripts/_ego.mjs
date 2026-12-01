// ego lite backend for _bridge.ob(): runs ONE browser operation inside an ego lite TaskSpace.
// _bridge.py starts `ego-browser nodejs` with a two-line script that imports this file and calls
// main(request, { taskSpace, listTaskSpaces }); the answer is written to request.out as an OpenCLI-style
// envelope ({ok, data} or {ok:false, error:{code, message}}), because ego prints a script's console on stderr.
//
// The page operations (find / click / type / fill / hover / focus / keys / upload) are OpenCLI's own
// implementations (its CDPBasePage), so they behave exactly like `opencli browser ...` did; only the transport
// differs: CDP goes to the ego Page instead of through the OpenCLI extension. No extension, no extra window.
//
// One TaskSpace per FLOW_SESSION name. Its id is kept in request.state, so later commands drive the same tab
// (like OpenCLI's session tab). If that space is gone or the user took it over, a new one is started; a space
// the user is currently controlling is never touched. Every operation touches the state file, so _bridge.py can
// close sessions that have been idle for 30 minutes (op `close-space`; OpenCLI also let idle session tabs go).
import fs from 'node:fs';
import path from 'node:path';

const coded = (code, message) => Object.assign(new Error(message), { code });
// ego's embedded runtime reports the same process.pid for every script, so it cannot tell two runs apart
const unique = () => `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

async function loadOpenCli(pkg) {
  const imp = (rel) => import(`file://${pkg}/${rel}`);
  const [{ CDPBasePage }, { buildEvaluateExpression }, { buildFindJs, isFindError }] = await Promise.all([
    imp('dist/src/browser/base-page.js'), imp('dist/src/browser/utils.js'), imp('dist/src/browser/find.js'),
  ]);

  class EgoPage extends CDPBasePage {
    constructor(page) { super(); this.ego = page; }
    async goto(url) {
      await this.ego.goto(url, { timeout: 45_000 });
      await this.wait(2).catch(() => {}); // `opencli browser open` waits 2 s too
    }
    async evaluate(input, ...args) { return this.ego.evaluate(buildEvaluateExpression(input, args)); }
    async evaluateOnce(js) { return this.evaluate(js); }
    async cdp(method, params = {}) { return this.ego.cdp(method, params); }
    async getCurrentUrl() { return this.ego.url(); }
    async setFileInput(files, selector) {
      for (const f of files) if (!fs.existsSync(f)) throw coded('file_not_found', 'upload: a file does not exist');
      await this.ego.setInputFiles(selector || 'input[type="file"]', files);
    }
    async insertText(text) { await this.ego.cdp('Input.insertText', { text }); }
    async tabs() { return [{ index: 0, page: this.ego.label, url: await this.ego.url(), active: true }]; }
    async selectTab() {}
  }
  return { EgoPage, buildFindJs, isFindError };
}

function readSpaceId(file) {
  try {
    const id = JSON.parse(fs.readFileSync(file, 'utf8')).spaceId;
    return Number.isInteger(id) ? id : null;
  } catch { return null; }
}

function writeSpaceId(file, spaceId) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${unique()}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify({ spaceId }));
  fs.renameSync(tmp, file);
}

const NAME_PREFIX = 'hajimi-media ';

// close one idle session's space. _bridge.py decides what is idle and holds that session's lock while asking,
// so a session that is running a command (it holds its own lock throughout) is never closed under it.
async function closeSpace(id, api) {
  const s = (await api.listTaskSpaces()).find((x) => x.id === id);
  if (s?.ownership === 'agent' && String(s.name).startsWith(NAME_PREFIX)) {
    await (await api.taskSpace(id)).finish({ keep: [] });
    return 'closed';
  }
  return s ? `left (${s.ownership})` : 'gone';
}

async function sessionPage(req, api) {
  let task = null;
  const id = readSpaceId(req.state);
  if (id !== null) {
    const entry = (await api.listTaskSpaces()).find((s) => s.id === id);
    if (entry?.ownership === 'agentDelegatedToUser')
      throw coded('user_has_control', `the user is controlling ego space ${id}; wait until they hand it back`);
    if (entry?.ownership === 'agent') task = await api.taskSpace(id);
    // gone, or finished / taken over by the user: leave it alone and start a new one
  }
  if (!task) {
    const stamp = new Date().toISOString().slice(5, 16);
    task = await api.taskSpace(`${NAME_PREFIX}${req.session} ${stamp} ${unique()}`);
    writeSpaceId(req.state, task.spaceId);
  } else {
    const now = new Date();
    fs.utimesSync(req.state, now, now);  // in use: keeps the idle sweep away
  }
  // the first Page whose tab the agent opened; otherwise adopt an agent tab, otherwise a new Page
  const tabs = await task.tabs();
  const mine = new Set(tabs.filter((t) => t.openedBy === 'agent' && t.label).map((t) => t.label));
  const page = (await task.pages()).find((p) => mine.has(p.label));
  if (page) return page;
  const tab = tabs.find((t) => t.openedBy === 'agent');
  return tab ? task.adopt(tab.page) : task.newPage();
}

// `--name value` options OpenCLI's browser commands take; the rest are positional
const VALUE_OPTS = new Set(['--nth', '--css', '--limit', '--timeout', '--window', '--session']);
function parse(args) {
  const pos = [], opt = {};
  for (let i = 0; i < args.length; i++) {
    if (VALUE_OPTS.has(args[i])) opt[args[i].slice(2)] = args[++i];
    else pos.push(args[i]);
  }
  return { pos, opt };
}
const nth = (opt) => (opt.nth === undefined ? {} : { nth: Number(opt.nth) });

async function run(op, args, P, lib, req) {
  const { pos, opt } = parse(args);
  switch (op) {
    case 'open': await P.goto(pos[0]); return { url: await P.getCurrentUrl() };
    case 'get url': return P.getCurrentUrl();
    case 'eval': return P.evaluate(pos[0]);
    case 'find': {
      const r = await P.evaluate(lib.buildFindJs(opt.css, { limit: opt.limit ? Number(opt.limit) : undefined }));
      if (lib.isFindError(r)) throw coded(r.error?.code || 'find_failed', r.error?.message || 'find failed');
      return r;
    }
    case 'click': { const r = await P.click(pos[0], nth(opt)); return { clicked: true, matches_n: r?.matches_n }; }
    case 'hover': { const r = await P.hover(pos[0], nth(opt)); return { hovered: true, matches_n: r?.matches_n }; }
    case 'focus': { const r = await P.focus(pos[0], nth(opt)); return { focused: r?.focused ?? true, matches_n: r?.matches_n }; }
    case 'keys': await P.pressKey(pos[0]); return `Pressed: ${pos[0]}`;
    case 'type': { // same steps as `opencli browser type`: click to focus, then type (replaces the editor's text)
      await P.click(pos[0], nth(opt));
      await P.wait(0.3);
      const r = await P.typeText(pos[0], pos[1], nth(opt));
      return { typed: true, matches_n: r?.matches_n };
    }
    case 'fill': {
      const r = await P.fillText(pos[0], pos[1], nth(opt));
      if (!r.verified) throw coded('value_mismatch', 'The input did not retain the requested value.');
      return { filled: r.filled, verified: true, length: r.length };
    }
    case 'upload': return P.uploadFiles(pos[0], pos.slice(1).map((f) => path.resolve(f)), nth(opt));
    case 'click-download': { // ego delivers a download only to a waiter armed before the click, in the same script
      const [target, dir] = pos;
      const timeout = Number(opt.timeout || 120_000);
      const waiting = P.ego.waitForEvent('download', { timeout });
      waiting.catch(() => {});
      await P.click(target, nth(opt));
      let d;
      try { d = await waiting; } catch { throw coded('download_not_seen', 'no download started after the click'); }
      const name = path.basename(d.suggestedFilename() || 'download');
      fs.mkdirSync(dir, { recursive: true });
      const dest = path.join(dir, `${unique()}-${name}`);
      await d.saveAs(dest);
      return { filename: dest, suggested: name, state: 'complete' };
    }
    default: throw coded('usage_error', `unsupported operation ${op}`);
  }
}

export async function main(req, api) {
  let out;
  try {
    const [first, ...rest] = req.args;
    if (first === 'close-space') {
      fs.writeFileSync(req.out, JSON.stringify({ ok: true, data: await closeSpace(Number(rest[0]), api) }));
      return;
    }
    const lib = await loadOpenCli(req.pkg);
    const P = new lib.EgoPage(await sessionPage(req, api));
    const op = ['get', 'tab', 'wait'].includes(first) ? `${first} ${rest.shift()}` : first;
    out = { ok: true, data: (await run(op, rest, P, lib, req)) ?? null };
  } catch (err) {
    const msg = String(err?.message ?? err);
    const code = typeof err?.code === 'string' && err.code ? err.code
      : /target navigated or closed/i.test(msg) ? 'page_navigated'          // the page reloaded/left mid-call
        : /^JavaScript evaluation failed/.test(msg) ? 'js_exception'       // the page script threw
          : err?.name && err.name !== 'Error' ? err.name : 'error';
    out = { ok: false, error: { code, message: msg } };
  }
  fs.writeFileSync(req.out, JSON.stringify(out));
}
