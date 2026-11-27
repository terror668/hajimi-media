"""Flow's own data API, called from inside the signed-in Flow page.

The Flow web app talks to its server through Google's batchexecute endpoint on flow.google.com
(`/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=<id>`). We send the same read-only requests from the page,
so they carry the user's session exactly like the app's own.

Generating is NOT done through this API: the page's own prompt box submits it, so Flow itself produces the
reCAPTCHA token each generation carries. To know which item that submission created, install_tap() keeps a copy
of the page's batchexecute responses (a read-only tee on window.fetch), and claim() picks the response that
answers our submission.

RPC ids and layouts are undocumented (observed 2026-11-26). Every parser checks shapes and raises FlowApiError on
anything unexpected; callers then stop instead of guessing.
"""
import json
import re

from _bridge import ToolError, evaljs, evaljson

RPC_JS = r"""(async () => {
  const w = window.WIZ_global_data || {};
  if (!w.SNlM0e) return JSON.stringify({error: 'no_session_token'});
  const rpc = %(rpc)s, payload = %(payload)s;
  const q = new URLSearchParams({rpcids: rpc, 'source-path': location.pathname, bl: w.cfb2h || '', rt: 'c'});
  const body = new URLSearchParams({'f.req': JSON.stringify([[[rpc, payload, null, 'generic']]]), at: w.SNlM0e});
  const r = await fetch('/_/AiSandboxAngularFrontend/data/batchexecute?' + q, {
    method: 'POST', credentials: 'include', body,
    headers: {'content-type': 'application/x-www-form-urlencoded;charset=utf-8', 'x-same-domain': '1'}});
  return JSON.stringify({status: r.status, text: await r.text()});
})()"""

# Keep a copy of the page's own batchexecute traffic: the RPC id, the request's f.req payload (not the rest of the
# form, which carries the page's anti-forgery token) and the response text. Read-only: the page gets the original
# response; we read a clone. Installed after the last reload, so it sees our submission; cleared when we are done.
TAP_JS = r"""(() => {
  if (window.__hajimiTap2) {  // one a crashed run left behind: switch it off, take it out of the chain if we can
    if (window.__hajimiTapState) window.__hajimiTapState.on = false;
    if (window.fetch === window.__hajimiTapFn) window.fetch = window.__hajimiTapOrig;
    window.__hajimiTap2.length = 0;
  }
  const log = window.__hajimiTap2 = [];
  const state = window.__hajimiTapState = {on: true};  // off: the wrapper just passes requests through
  const until = window.__hajimiTapUntil = Date.now() + %(ttl_ms)d;  // records nothing after this
  const orig = window.__hajimiTapOrig = window.fetch;
  window.fetch = window.__hajimiTapFn = function (input, init) {
    let e = null, body = null;
    try {
      const url = String((input && input.url) || input);
      if (state.on && url.includes('/data/batchexecute') && Date.now() < until) {
        e = {rpc: (url.match(/rpcids=([^&]+)/) || [])[1] || '', at: Date.now(), req: null, text: null};
        // the body fetch will send: init.body if given, else the Request's own (Flow passes a Request object);
        // the Request is cloned before fetch consumes the original
        if (init && init.body != null) body = Promise.resolve(String(init.body));
        else if (input instanceof Request) body = input.clone().text();
        else body = Promise.resolve('');
      }
    } catch (err) { e = null; }
    const p = orig.apply(this, arguments);
    if (e) {
      log.push(e);
      if (log.length > 100) log.shift();
      // a body that cannot be read stays null: callers treat that as "unclear", never as "not ours"
      body.then((t) => { if (state.on) e.req = new URLSearchParams(t).get('f.req') || ''; }).catch(() => {});
      p.then((r) => (state.on ? r.clone().text() : null))
        .then((t) => { if (state.on && t !== null) e.text = t; }).catch(() => { if (state.on) e.text = ''; });
    }
    return p;
  };
  return 'ok';
})()"""

PROJECT_ID = re.compile(r'/project/([0-9a-f-]{36})')
UUID_RE = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
UUID = re.compile(f'^{UUID_RE}$')
READ_ONLY = {'as29s', 'Zzl0ze', 'nzlxg', 'HTrJv', 'WuwhI', 'ngNC2', 'QLXvEd', 'NfrxTb'}  # never a submission


class FlowApiError(ToolError):
    """the page API answered in a way we do not understand"""


class FlowRefused(FlowApiError):
    """the server answered the RPC with batchexecute's own error frame (e.g. 'no such item')"""


def squash(s):
    return ' '.join(s.split())


# ---------- transport ----------

def rpc(rpc_id, payload, timeout=40):
    """call one read-only batchexecute RPC from the Flow page; returns the decoded inner payload"""
    raw = evaljs(RPC_JS % {'rpc': json.dumps(rpc_id), 'payload': json.dumps(json.dumps(payload))}, timeout=timeout)
    try:
        res = json.loads(raw)
    except (TypeError, ValueError):
        raise FlowApiError(f'{rpc_id}: unexpected page answer')
    if not isinstance(res, dict):
        raise FlowApiError(f'{rpc_id}: unexpected page answer')
    if res.get('error'):
        raise FlowApiError(f'{rpc_id}: no session token in the page (signed out?)')
    if res.get('status') != 200 or not isinstance(res.get('text'), str):
        raise FlowApiError(f'{rpc_id}: HTTP {res.get("status")}')
    return decode(res['text'], rpc_id)


def decode(text, rpc_id):
    """batchexecute answer (")]}'" + length-prefixed JSON chunks) -> the JSON payload of `rpc_id`"""
    for item in _frames(text):
        if item[1] == rpc_id:
            if _error_frame(item):
                raise FlowRefused(f'{rpc_id}: the server returned an error')
            if not isinstance(item[2], str):
                raise FlowApiError(f'{rpc_id}: unexpected answer frame')
            try:
                return json.loads(item[2])
            except ValueError:
                raise FlowApiError(f'{rpc_id}: payload is not JSON')
    raise FlowApiError(f'{rpc_id}: answer not found in the response')


def _error_frame(item):
    """['wrb.fr', rpc, null, null, null, [code, ...], ...]: the server refused the call"""
    return (item[2] is None and len(item) > 5 and isinstance(item[5], list) and item[5]
            and isinstance(item[5][0], int) and not isinstance(item[5][0], bool))


def _frames(text):
    """every ['wrb.fr', rpc, payload, ...] frame in a batchexecute response"""
    for line in (text or '').splitlines():
        if '"wrb.fr"' not in line:
            continue
        try:
            chunk = json.loads(line)
        except ValueError:
            continue
        if isinstance(chunk, list):
            for item in chunk:
                if isinstance(item, list) and len(item) >= 3 and item[0] == 'wrb.fr' and isinstance(item[1], str):
                    yield item


# ---------- reading ----------

def project_id(url):
    m = PROJECT_ID.search(url or '')
    if not m:
        raise FlowApiError('not on a Flow project page')
    return m.group(1)


def list_media(pid):
    """Zzl0ze: media ids of every item in the project, newest first"""
    z = rpc('Zzl0ze', [f'projects/{pid}', None, None, None, [1]])
    if not isinstance(z, list) or len(z) < 2 or not (z[1] is None or isinstance(z[1], list)):
        raise FlowApiError('Zzl0ze: unexpected project listing layout')
    out = []
    for w in z[1] or []:
        try:
            meta = w[3]
            media_id, created = meta[4], meta[1][0]
        except (TypeError, IndexError, KeyError):
            raise FlowApiError('Zzl0ze: unexpected item layout')
        if not (isinstance(media_id, str) and UUID.fullmatch(media_id) and isinstance(created, int)):
            raise FlowApiError('Zzl0ze: unexpected item layout')
        out.append({'media_id': media_id, 'created': created, 'title': meta[0] if isinstance(meta[0], str) else ''})
    return sorted(out, key=lambda m: m['created'], reverse=True)


def get_media(media_id):
    """as29s with an empty view list: one item. Returns
    {media_id, project, kind ('image'|'video'), prompt, size, url}; url and size are None while it is being made.
    prompt is the prompt as typed when Flow kept it (it does; 2026-11-26), else the rewritten one it used;
    None for an image the user uploaded."""
    if not UUID.fullmatch(media_id or ''):
        raise FlowApiError('bad media id')
    z = rpc('as29s', [media_id, None, []])
    try:
        if z[0] != media_id:
            raise FlowApiError('as29s: answered for another item')
        project, head = z[1], z[5]
        # an uploaded image has no generation part at all: no prompt (2026-11-27)
        used = None if head[6][2] is None else head[6][2][0][0]  # the prompt as Flow rewrote it (it translates too)
    except (TypeError, IndexError, KeyError):
        raise FlowApiError('as29s: unexpected media layout')
    try:
        typed = head[6][2][0][2][0][0][0]  # the prompt exactly as it was typed
    except (TypeError, IndexError, KeyError):
        typed = None
    if not isinstance(project, str) or not isinstance(used, (str, type(None))):
        raise FlowApiError('as29s: unexpected media layout')
    prompt = None if used is None else typed if isinstance(typed, str) else used
    # the original file's signed URL is a string of its own somewhere in the answer, outside the prompt part
    url_re = re.compile(r'https://flow-content\.google/(image|video)/' + re.escape(media_id) + r'\?[^"\s\\]+')
    found = {(m.group(1), m.group(0)) for x in _walk([v for i, v in enumerate(z) if i != 5] + [
        v for i, v in enumerate(head) if i != 6]) if isinstance(x, str) for m in [url_re.fullmatch(x)] if m}
    if len(found) > 1:
        raise FlowApiError('as29s: more than one original-file URL')
    kind, url = next(iter(found)) if found else (None, None)
    size = head[-1] if url and isinstance(head[-1], int) and not isinstance(head[-1], bool) and head[-1] > 0 else None
    if url and size is None:
        raise FlowApiError('as29s: file size missing')
    return {'media_id': media_id, 'project': project, 'kind': kind, 'prompt': None if prompt is None else squash(prompt),
            'size': size, 'url': url}


def credits():
    """nzlxg: [credits, ..., [reset unix time, nanos]]"""
    d = rpc('nzlxg', [])
    try:
        balance = d[0]
        reset = d[6][0] if len(d) > 6 and isinstance(d[6], list) and d[6] else None
    except (TypeError, IndexError, KeyError):
        raise FlowApiError('nzlxg: unexpected layout')
    if not isinstance(balance, int) or isinstance(balance, bool) or balance < 0:
        raise FlowApiError('nzlxg: balance is not a number')
    return balance, reset if isinstance(reset, int) and not isinstance(reset, bool) and reset > 0 else None


# ---------- models and prices ----------

def catalog():
    """HTrJv: the model menu -> [{name, family, variants: [{key, prices: {plan tier: credits | None}}]}].
    A tier entry is either [tier, [[null, credits]]] (priced) or [tier, [null, []]] (that plan cannot use the
    variant: None). Anything else makes the whole family's price unknown (prices = 'malformed')."""
    fams = []
    for x in _walk(rpc('HTrJv', [])):
        if not (isinstance(x, list) and len(x) >= 4 and isinstance(x[0], str) and isinstance(x[2], bool)
                and isinstance(x[3], str)):
            continue
        if isinstance(x[1], list) and x[1] and all(isinstance(v, list) and v and isinstance(v[0], str) for v in x[1]):
            variants = [{'key': v[0], 'prices': _prices(v)} for v in x[1]]
        else:  # a model record whose variant list we do not understand: its price is unknown, not skipped
            variants = [{'key': '?', 'prices': 'malformed'}]
        fams.append({'name': x[0], 'family': x[3], 'variants': variants})
    if not fams:
        raise FlowApiError('HTrJv: no models found')
    return fams


def _prices(variant):
    tiers = variant[4] if len(variant) > 4 else None
    if not isinstance(tiers, list) or not tiers:
        return 'malformed'
    out = {}
    for t in tiers:
        if not (isinstance(t, list) and len(t) == 2 and isinstance(t[0], int) and not isinstance(t[0], bool)
                and isinstance(t[1], list)):
            return 'malformed'
        tier, spec = t
        if spec == [None, []]:
            value = None
        elif (len(spec) == 1 and isinstance(spec[0], list) and len(spec[0]) == 2 and spec[0][0] is None
              and isinstance(spec[0][1], int) and not isinstance(spec[0][1], bool) and spec[0][1] >= 0):
            value = spec[0][1]
        else:
            return 'malformed'
        if tier in out and out[tier] != value:
            return 'malformed'
        out[tier] = value
    return out


def norm(name):
    """'🍌 Nano Banana Pro' -> 'nano banana pro', 'Veo 3.1 - Lite' -> 'veo 3.1 lite'"""
    return re.sub(r'[^a-z0-9.]+', ' ', name.lower()).strip()


def find_model(fams, name):
    """(family, price): the one family whose menu name equals `name` (case and emoji ignored), and the highest
    price any plan pays for any of its variants (durations, resolutions, modes). We cannot tell which plan the
    account is on or which variant Flow will pick, so the check uses that upper bound. None if any entry is
    malformed, if the variants do not all cover the same plans, or if nothing is priced."""
    hits = [f for f in fams if norm(f['name']) == norm(name)]
    if len(hits) != 1:
        names = sorted({f['name'] for f in fams})
        raise ToolError(f'model "{name}" is not in Flow\'s model list; available: {", ".join(names)}')
    fam = hits[0]
    if any(v['prices'] == 'malformed' for v in fam['variants']):
        return fam, None
    if len({frozenset(v['prices']) for v in fam['variants']}) != 1:
        return fam, None  # some variant does not say what some plan pays: the upper bound is unknown
    prices = [p for v in fam['variants'] for p in v['prices'].values() if p is not None]
    return fam, (max(prices) if prices else None)


# ---------- prompt-box settings ----------

SETTINGS_KEY = 'flow-prompt-box-settings'
# Flow's own names (front-end enum, 2026-11-26); videos only offer LANDSCAPE / PORTRAIT
ASPECTS = {'16:9': 'LANDSCAPE', '4:3': 'LANDSCAPE_4_3', '1:1': 'SQUARE', '3:4': 'PORTRAIT_3_4', '9:16': 'PORTRAIT'}


def wanted_settings(kind, aspect, family):
    if kind == 'image':
        return {'mode': 'IMAGE', 'aspectRatio': ASPECTS[aspect], 'imageModelFamilyId': family, 'outputCount': 1}
    return {'mode': 'VIDEO_FRAMES', 'aspectRatio': ASPECTS[aspect], 'videoModelFamilyId': family, 'outputCount': 1}


def read_settings():
    raw = evaljs(f"(() => localStorage.getItem({json.dumps(SETTINGS_KEY)}) || '{{}}')()")
    try:
        s = json.loads(raw)
    except (TypeError, ValueError):
        raise FlowApiError('prompt box settings are not JSON')
    if not isinstance(s, dict):
        raise FlowApiError('prompt box settings are not an object')
    return s


def write_settings(changes):
    """merge into the prompt-box settings Flow keeps in localStorage (what its settings panel saves). The page reads
    them when it loads, so the caller reloads afterwards. They stay for later manual use of Flow too."""
    js = (f"(() => {{ const k = {json.dumps(SETTINGS_KEY)}; let s = {{}}; "
          "try { s = JSON.parse(localStorage.getItem(k) || '{}') || {}; } catch (e) {} "
          f"Object.assign(s, {json.dumps(changes)}); localStorage.setItem(k, JSON.stringify(s)); return 'ok'; }})()")
    if evaljs(js) != 'ok':
        raise FlowApiError('could not save prompt box settings')


# ---------- which item did our submission create ----------

def install_tap(ttl_s):
    if evaljs(TAP_JS % {'ttl_ms': int(ttl_s * 1000)}) != 'ok':
        raise FlowApiError('could not watch the page\'s requests')


def tapped(since_ms):
    """the page's batchexecute traffic recorded since `since_ms` (page clock, ms)"""
    js = (f"(() => JSON.stringify((window.__hajimiTap2 || null) && window.__hajimiTap2"
          f".filter((e) => e.at >= {int(since_ms)})))()")
    entries = evaljson(js, want=(list, type(None)))
    if entries is None:
        raise FlowApiError('the request watcher is gone (the page reloaded?)')
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get('rpc'), str)]


def page_now_ms():
    v = evaljs('(() => Date.now())()')
    if not isinstance(v, (int, float)):
        raise FlowApiError('page clock unavailable')
    return v


def clear_tap():
    """remove the watcher and what it recorded (best effort). The page's fetch is put back only if nobody wrapped
    it after us; otherwise our wrapper stays in the chain but records nothing any more."""
    try:
        evaljs("(() => { const t = window.__hajimiTap2; if (t) t.length = 0; "
               "if (window.__hajimiTapState) window.__hajimiTapState.on = false; "
               "if (window.fetch === window.__hajimiTapFn) window.fetch = window.__hajimiTapOrig; "
               "else if (t) t.push = () => 0; "
               "delete window.__hajimiTap2; delete window.__hajimiTapFn; delete window.__hajimiTapOrig; "
               "delete window.__hajimiTapUntil; delete window.__hajimiTapState; return 'ok'; })()")
    except ToolError:
        pass


def claim(entries, prompt, known, needs=()):
    """Find the answer to our submission in tapped traffic: the one non-read-only RPC request whose payload holds
    the prompt as one exact string, and every media id in `needs` (the images we put in the prompt box; Flow sends
    their ids along). Returns (status, ids):
      ('none', [])          no such request seen yet
      ('unverified', [])    a request holding the prompt left, but we cannot find the images in `needs` in it: it may
                            be ours (Flow naming images differently now) or some other request; we cannot tell
      ('ambiguous', [])     more than one such request: we cannot tell which one is ours
      ('sent', [])          the request left the page and is not answered yet
      ('rejected', [])      the server answered it with an error frame (it refused the call)
      ('lost', [])          the answer could not be read or understood: the outcome is unknown
      ('accepted', [ids])   UUIDs in the answer that were not in the project before (check with get_media)"""
    want = squash(prompt)

    def strings(e):
        if not isinstance(e.get('rpc'), str) or e['rpc'] in READ_ONLY:
            return []
        return [x for x in _walk(_request_payload(e.get('req'), e['rpc'])) if isinstance(x, str)]

    prompted = [(e, s) for e in entries for s in [strings(e)] if any(squash(x) == want for x in s)]
    mine = [e for e, s in prompted if all(n in s for n in needs)]
    if not mine:
        return ('unverified' if prompted else 'none'), []
    if len(mine) > 1:
        return 'ambiguous', []
    e = mine[0]
    if e.get('text') is None:
        return 'sent', []
    frames = [f for f in _frames(e['text']) if f[1] == e['rpc']]
    if len(frames) != 1:
        return 'lost', []  # no readable answer (network error, HTTP error page): the server may still be working
    if _error_frame(frames[0]):
        return 'rejected', []
    try:
        payload = json.loads(frames[0][2]) if isinstance(frames[0][2], str) else None
    except ValueError:
        payload = None
    if payload is None:
        return 'lost', []
    ids = [x for x in dict.fromkeys(x for x in _walk(payload) if isinstance(x, str)) if UUID.fullmatch(x) and x not in known]
    return 'accepted', ids


def _request_payload(freq, rpc_id):
    """f.req '[[["rpc","<payload json>",null,"generic"]]]' -> decoded payload of rpc_id"""
    try:
        for call in json.loads(freq or 'null')[0]:
            if isinstance(call, list) and len(call) >= 2 and call[0] == rpc_id and isinstance(call[1], str):
                return json.loads(call[1])
    except (TypeError, ValueError, IndexError, KeyError):
        pass
    return None


def _walk(x):
    if isinstance(x, list):
        yield x
        for v in x:
            yield from _walk(v)
    else:
        yield x
