"""Shared plumbing for flow.py and music.py.

- ob() runs one browser command and returns its `data` (the only place that talks to the browser). Two backends,
  same commands and answers (HAJIMI_BROWSER):
    ego      ego lite (https://lite.ego.app): each command runs in an ego TaskSpace through `ego-browser nodejs`
             and scripts/_ego.mjs, using OpenCLI's own page code. No extension, no extra window, no focus steal.
    opencli  `opencli browser ... --session` through the OpenCLI Chrome extension.
    auto     (default) ego when `ego-browser` is installed, else opencli.
- session_lock() lets one command at a time drive a browser session.
- check_output() / save() / download_url() validate the target before anything is generated and never
  replace an existing file unless asked to.
- Exit codes: 1 failed (nothing was submitted, or the outcome is known), 2 bad arguments,
  3 submission state unknown (a generation request may have gone out: do not retry), 130 interrupted.
  Every printed message goes through redact(), so e-mail addresses, tokens and signed-URL queries are not shown.
"""
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

try:
    import fcntl
except ImportError:  # Windows (untested)
    fcntl = None
    import msvcrt

SESSION = os.environ.get('FLOW_SESSION', 'hajimi-media')
BACKEND = os.environ.get('HAJIMI_BROWSER', 'auto')
if BACKEND not in ('ego', 'opencli'):
    BACKEND = 'ego' if shutil.which('ego-browser') else 'opencli'
EGO = BACKEND == 'ego'
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(os.path.expanduser('~'), '.cache', 'hajimi-media')
# background: OpenCLI's own unfocused window. Pages in a minimized or covered window, or one in a macOS Space that
# is not on screen, are "hidden", and Flow does not submit from a hidden page. foreground brings the window up.
WINDOW = os.environ.get('FLOW_WINDOW', 'background')
if WINDOW not in ('background', 'foreground'):
    WINDOW = 'background'

EXIT_FAILED, EXIT_USAGE, EXIT_UNKNOWN = 1, 2, 3


# ---------- errors and output ----------

class ToolError(Exception):
    """an expected failure: run() prints the message and exits 1 (or 3 once something was submitted)"""


class BridgeError(ToolError):
    def __init__(self, code, message=''):
        super().__init__(f'{BACKEND} {code}' + (f': {message}' if message else ''))
        self.code = code


class Settled(ToolError):
    """a failure whose outcome is known even after submitting (Flow refused it, or it was made but not saved):
    exit 1, with the message saying what to do"""


class SubmitUnknown(ToolError):
    """a generation request may have left the page and we could not confirm what happened"""


_EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
_QUERY = re.compile(r'(https?://[^\s"\'?]+)\?[^\s"\']*', re.I)
_TOKEN = re.compile(r'[A-Za-z0-9_\-]{40,}')


def redact(text):
    """drop e-mail addresses, URL query strings (signatures) and long opaque tokens"""
    text = _EMAIL.sub('<email>', str(text))
    text = _QUERY.sub(r'\1?<redacted>', text)
    return _TOKEN.sub('<token>', text)


def log(msg):
    print(f'[hajimi] {redact(msg)}', file=sys.stderr)


DISPLAY_FIELDS = ('title',)  # text that comes from the page; everything else in a result is ours (paths, ids)


def emit(obj):
    """the one machine-readable line agents parse (stdout). Text taken from the page is redacted like log lines;
    file paths and ids are printed exactly, so they stay usable."""
    clean = {k: redact(v) if k in DISPLAY_FIELDS and isinstance(v, str) else v for k, v in obj.items()}
    print(json.dumps(clean, ensure_ascii=False))


_submitted = False


def mark_submitted():
    """call right before the action that can start a paid generation; any later failure exits 3"""
    global _submitted
    _submitted = True


def run(main):
    """call main(); turn failures into one redacted line on stderr and an exit code"""
    unknown = 'error (submission state unknown, do NOT generate again): '
    try:
        main()
    except Settled as e:
        print(f'error: {redact(e)}', file=sys.stderr)
        sys.exit(EXIT_FAILED)
    except ToolError as e:
        if _submitted or isinstance(e, SubmitUnknown):
            print(unknown + redact(e), file=sys.stderr)
            sys.exit(EXIT_UNKNOWN)
        print(f'error: {redact(e)}', file=sys.stderr)
        sys.exit(EXIT_FAILED)
    except KeyboardInterrupt:
        print('error: interrupted' + (' after submitting; do NOT generate again, find the result first' if _submitted else ''),
              file=sys.stderr)
        sys.exit(130)
    except Exception as e:  # a bug, or a page shape we did not foresee: never dump raw page data
        if _submitted:
            print(unknown + f'internal {type(e).__name__}', file=sys.stderr)
            sys.exit(EXIT_UNKNOWN)
        print(f'error: internal {type(e).__name__}; nothing was submitted', file=sys.stderr)
        sys.exit(EXIT_FAILED)


# ---------- OpenCLI ----------

def _envelope(stdout):
    """OpenCLI prints one JSON envelope, sometimes followed by an 'Update available' notice"""
    text = (stdout or '').lstrip()
    if not text.startswith('{'):
        return None
    try:
        env, _ = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return None
    return env if isinstance(env, dict) and isinstance(env.get('ok'), bool) else None


def _opencli_pkg():
    """the installed @jackwener/opencli package (the ego backend imports its page code)"""
    cands = [os.path.join(os.path.expanduser('~'), '.opencli', 'node_modules', '@jackwener', 'opencli')]
    try:
        root = subprocess.run(['npm', 'root', '-g'], capture_output=True, text=True, timeout=15).stdout.strip()
        if root:
            cands.append(os.path.join(root, '@jackwener', 'opencli'))
    except (OSError, subprocess.TimeoutExpired):
        pass
    for c in cands:
        if os.path.isfile(os.path.join(c, 'dist', 'src', 'browser', 'base-page.js')):
            return os.path.realpath(c)
    raise ToolError('OpenCLI is not installed (npm install -g @jackwener/opencli); the ego backend uses its page code')


_PKG = None
_SWEPT = False  # the first operation of each command closes this tool's idle ego spaces (_sweep_idle)
IDLE_SECONDS = 30 * 60
_TL = threading.local()


def _held():
    """lock fds this thread holds; its ego-browser children inherit them, so a killed parent does not free the lock
    early. Per thread, so another thread's unrelated child never carries our lock."""
    if not hasattr(_TL, 'fds'):
        _TL.fds = []
    return _TL.fds


def _ob_ego(args, timeout):
    """one operation in this session's ego TaskSpace (scripts/_ego.mjs); returns the same envelope as opencli"""
    global _PKG
    if _PKG is None:
        _PKG = _opencli_pkg()
    os.makedirs(CACHE, exist_ok=True)
    fd, out = tempfile.mkstemp(prefix='ego-', suffix='.json', dir=CACHE)
    os.close(fd)
    req = {'args': [str(a) for a in args], 'session': SESSION, 'pkg': _PKG, 'out': out,
           'state': os.path.join(CACHE, _session_file(SESSION) + '.ego-space.json')}
    script = (f"const {{ main }} = await import({json.dumps('file://' + os.path.join(HERE, '_ego.mjs'))});\n"
              f"await main({json.dumps(req)}, {{ taskSpace, listTaskSpaces }});\n")
    try:
        p = subprocess.run(['ego-browser', 'nodejs'], input=script, capture_output=True, text=True, pass_fds=tuple(_held()),
                           timeout=max(5.0, timeout))
        with open(out) as f:
            text = f.read()
    except FileNotFoundError:
        raise ToolError('ego-browser not found: install ego lite (https://lite.ego.app), or set HAJIMI_BROWSER=opencli')
    except subprocess.TimeoutExpired:
        raise BridgeError('timeout', f'`{args[0]}` did not answer within {timeout:.0f}s')
    finally:
        with contextlib.suppress(OSError):
            os.unlink(out)
    if not text:
        # ego refused the script before it ran (not connected, policy, ...): pass on only its error code
        m = re.search(r'\b(EGO_[A-Z_]+)\b', p.stderr or '')
        raise BridgeError(m.group(1) if m else 'bad_output', f'`{args[0]}` exited {p.returncode} without an answer')
    return text, p.returncode


def _session_file(session):
    return re.sub(r'[^\w.-]', '_', session)


def _sweep_idle():
    """close this tool's ego spaces whose session has not been used for IDLE_SECONDS. A session is only closed
    while we hold its lock (session_lock): a session running a command holds its own lock throughout, so it is
    skipped, and it cannot start using its space while we close it. The idle time is checked again under the lock."""
    global _SWEPT
    _SWEPT = True
    if not fcntl:
        return
    mine = _session_file(SESSION)
    for f in os.listdir(CACHE):
        if not f.endswith('.ego-space.json') or f[:-len('.ego-space.json')] == mine:
            continue
        state = os.path.join(CACHE, f)
        try:
            if time.time() - os.stat(state).st_mtime < IDLE_SECONDS:
                continue
        except OSError:
            continue
        with open(os.path.join(CACHE, f[:-len('.ego-space.json')] + '.lock'), 'a+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                continue  # that session is running a command right now
            try:
                if time.time() - os.stat(state).st_mtime < IDLE_SECONDS:
                    continue
                with open(state) as fh:
                    space_id = json.load(fh).get('spaceId')
                if isinstance(space_id, int):
                    _held().append(lock.fileno())
                    try:
                        stdout, rc = _ob_ego(('close-space', space_id), 60)
                    finally:
                        _held().remove(lock.fileno())
                    env = _envelope(stdout)
                    if not (env and env.get('ok')) or rc != 0:
                        continue  # try again next time
                os.unlink(state)
            except (OSError, ValueError, ToolError):
                continue  # best effort


def ob(*args, timeout=60):
    """run one browser command (`opencli browser <args> --session SESSION`, or the same in ego) and return `data`"""
    if EGO:
        if not _SWEPT:
            try:
                _sweep_idle()
            except Exception:  # never let housekeeping fail a command
                pass
        stdout, rc = _ob_ego(args, timeout)
        env = _envelope(stdout)
        if env is None:
            raise BridgeError('bad_output', f'`{args[0]}` gave no JSON answer')
        if not env['ok']:
            err = env.get('error') if isinstance(env.get('error'), dict) else {}
            raise BridgeError(re.sub(r'[^\w-]', '', str(err.get('code', 'error')))[:40], f'`{args[0]}` failed')
        if rc != 0:  # same as the opencli branch: an answer with a failing exit is not trusted
            raise BridgeError('exit', f'`{args[0]}` exited {rc}')
        return env.get('data')
    cmd = ['opencli', 'browser', *[str(a) for a in args], '--session', SESSION]
    if args[0] == 'open':
        cmd += ['--window', WINDOW]
    try:
        # OPENCLI_WINDOW covers commands without a --window option (e.g. the first `get url` of a new session)
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=max(5.0, timeout),
                           env={**os.environ, 'OPENCLI_WINDOW': WINDOW})
    except FileNotFoundError:
        raise ToolError('opencli not found: install OpenCLI and its Chrome extension, then run `opencli doctor`')
    except subprocess.TimeoutExpired:
        raise BridgeError('timeout', f'`{args[0]}` did not answer within {timeout:.0f}s')
    env = _envelope(p.stdout)
    if env is None:
        raise BridgeError('bad_output', f'`{args[0]}` exited {p.returncode} without a JSON answer')
    if not env['ok']:
        err = env.get('error') if isinstance(env.get('error'), dict) else {}
        # only OpenCLI's error code: its free-text message can quote page content
        raise BridgeError(re.sub(r'[^\w-]', '', str(err.get('code', 'error')))[:40], f'`{args[0]}` failed')
    if p.returncode != 0:
        raise BridgeError('exit', f'`{args[0]}` exited {p.returncode}')
    return env.get('data')


def find(css, limit=400):
    """entries matching css; [] when nothing matches (any other bridge error propagates)"""
    try:
        data = ob('find', '--css', css, '--limit', limit)
    except BridgeError as e:
        if e.code == 'selector_not_found':
            return []
        raise
    entries = data.get('entries') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise BridgeError('bad_output', '`find` returned no entries list')
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get('text', ''), str)]


def evaljs(js, timeout=30):
    return ob('eval', js, timeout=timeout)


def evaljson(js, want=dict, timeout=30):
    """eval a page expression that returns JSON.stringify(...); checks the decoded type"""
    raw = evaljs(js, timeout=timeout)
    try:
        val = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise ToolError('unexpected page answer (not JSON)')
    if not isinstance(val, want):
        raise ToolError('unexpected page answer (wrong type)')
    return val


def ensure_visible():
    """True when the page is visible. A session tab that is not the active tab of its window counts as hidden, so
    make it the active one first (this never touches the user's own tabs). A minimized or covered window, one in a
    Space that is not on screen, or a sleeping / locked screen also hide the page; that we cannot fix from here."""
    if evaljs('(() => document.visibilityState)()') == 'visible':
        return True
    if EGO:  # ego keeps a TaskSpace page rendered; hidden means the screen is asleep/locked or ego is minimized
        return False
    here = evaljs('(() => location.href)()')
    tabs = ob('tab', 'list')
    tabs = [t for t in tabs if isinstance(t, dict)] if isinstance(tabs, list) else []
    mine = [t for t in tabs if t.get('url') == here] or (tabs if len(tabs) == 1 else [])
    if len(mine) == 1 and not mine[0].get('active') and mine[0].get('page'):  # two candidates: pick none
        ob('tab', 'select', mine[0]['page'])
        time.sleep(1)
    return evaljs('(() => document.visibilityState)()') == 'visible'


HIDDEN_HINT = (('the page stayed hidden: the screen is asleep/locked, or ego lite is minimized or hidden. Wake the '
                'screen and un-minimize ego lite (it does not have to be in front)') if EGO else
               ('the page stayed hidden: its Chrome window is minimized, covered, in a Space/full-screen desktop '
                'that is not on screen, or the screen is asleep/locked. Show the Chrome window that holds the '
                '"OpenCLI Browser" tab group (a normal, non-full-screen window is best) and keep it uncovered'))
WHERE = 'ego lite (un-minimize it)' if EGO else 'the Chrome window that holds the "OpenCLI Browser" tab group'
VISIBLE_WAIT = int(os.environ.get('FLOW_VISIBLE_WAIT', '90'))  # seconds to wait for a hidden page to be shown


class PageHidden(ToolError):
    """the page stayed hidden while waiting for it; nothing has been submitted at the places that raise it"""


def current_url():
    """where this session's tab is now ('about:blank' for a session that has just been created)"""
    return str(ob('get', 'url'))


def need_visible(what, seconds=None):
    """return once the page is visible. Hidden: make the session tab the active one of its window; still hidden,
    ask (in the log) for the window to be shown and wait up to FLOW_VISIBLE_WAIT seconds, then carry on from
    where we are. The page is never reloaded or opened again for this: Chrome cannot bring itself to the front
    while another app is in use, and a reload would undo the work done so far."""
    if ensure_visible():
        return
    seconds = VISIBLE_WAIT if seconds is None else seconds
    log(f'the Flow page is hidden; show {WHERE} (waiting up to {seconds}s, nothing is lost meanwhile)')
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(2)
        if evaljs('(() => document.visibilityState)()') == 'visible':
            log('the page is visible; going on')
            return
    raise PageHidden(f'{what}: {HIDDEN_HINT}')


@contextlib.contextmanager
def session_lock():
    """one command per OpenCLI session name: a second process exits before touching the page.
    Sessions with different names still share the browser profile, including Flow's saved prompt-box settings."""
    os.makedirs(CACHE, exist_ok=True)
    f = open(os.path.join(CACHE, _session_file(SESSION) + '.lock'), 'a+')
    try:
        try:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ToolError(f'another hajimi-media command is using session "{SESSION}"; '
                            'wait for it, or set FLOW_SESSION to a different name')
        if fcntl:
            _held().append(f.fileno())  # an ego-browser child still running after we are killed keeps holding it
        yield
    finally:
        if fcntl and f.fileno() in _held():
            _held().remove(f.fileno())
        f.close()  # closing releases the lock (children that inherited it release it when they exit)


# ---------- files ----------

def check_output(path, overwrite, exts):
    """validate the target before anything is generated or downloaded; returns the absolute path"""
    if not path:
        raise ToolError('-o/--out is required')
    p = os.path.abspath(os.path.expanduser(path))
    if not p.lower().endswith(tuple(exts)):
        raise ToolError(f'{path}: the file name must end with {" or ".join(exts)}')
    if os.path.isdir(p):
        raise ToolError(f'{path} is a folder; give a file name')
    if os.path.lexists(p) and not overwrite:
        raise ToolError(f'{path} already exists; pass --overwrite to replace it')
    parent = os.path.dirname(p)
    if not os.path.isdir(parent):
        raise ToolError(f'folder {parent} does not exist')
    if not os.access(parent, os.W_OK):
        raise ToolError(f'folder {parent} is not writable')
    return p


def require_curl():
    if not shutil.which('curl'):
        raise ToolError('curl not found; install curl first')


def save(src, dst, overwrite):
    """copy src to dst so that dst is either complete or untouched; src is left as it is.
    The copy is written to a temporary file next to dst and only then moved into place in one step, so dst is
    never a half-written file. Without overwrite, dst must not exist: if anything is there (even a dangling
    symlink, even something that appeared meanwhile), it is kept and we fail."""
    if os.path.exists(dst) and os.path.samefile(src, dst):
        return dst  # Chrome already saved it exactly there
    fd, tmp = tempfile.mkstemp(prefix='.hajimi-', suffix=os.path.splitext(dst)[1], dir=os.path.dirname(dst))
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        if overwrite and os.path.isfile(dst):
            mode = stat.S_IMODE(os.stat(dst).st_mode)  # keep the replaced file's permission bits (not its ACL or owner)
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask  # mkstemp creates 0600; a new file gets the usual permissions
        os.chmod(tmp, mode)
        if overwrite:
            os.replace(tmp, dst)
            return dst
        try:
            os.link(tmp, dst)  # atomic "create only if absent"
        except FileExistsError:
            raise ToolError(f'{dst} appeared meanwhile; kept it and did not save')
        except OSError:
            raise ToolError('this folder\'s file system cannot create the file without a chance of replacing '
                            'another one (no hard links); save into another folder, or pass --overwrite')
        return dst
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            log('could not remove a temporary file next to the output')


def sniff(path):
    """container format from the first bytes: jpeg / png / webp / mp4 / m4a / wav, or None"""
    with open(path, 'rb') as f:
        h = f.read(16)
    if h[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if h[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if h[:4] == b'RIFF' and h[8:12] == b'WEBP':
        return 'webp'
    if h[:4] == b'RIFF' and h[8:12] == b'WAVE':
        return 'wav'
    if h[4:8] == b'ftyp':
        return 'm4a' if h[8:12] in (b'M4A ', b'M4B ') else 'mp4'
    return None


FORMAT_EXT = {'jpeg': ('.jpg', '.jpeg'), 'png': ('.png',), 'webp': ('.webp',), 'mp4': ('.mp4',),
              'm4a': ('.m4a',), 'wav': ('.wav',)}


def check_format(path, dst, formats):
    fmt = sniff(path)
    if fmt not in formats:
        raise ToolError(f'the file is {fmt or "of an unknown type"}, expected {"/".join(formats)}')
    if not dst.lower().endswith(FORMAT_EXT[fmt]):
        raise ToolError(f'the file is {fmt}; use a {"/".join(FORMAT_EXT[fmt])} name for -o')
    return fmt


def download_url(url, dst, overwrite, formats, size=None, timeout=300):
    """fetch a signed https URL with curl into dst. No browser cookies are sent; the URL reaches curl on stdin, not
    on its command line (so it does not show in `ps`). Checks the HTTP status, the real file type against `formats`
    and the extension of dst, and the byte count when `size` is known. Returns (path, format)."""
    if not url.startswith('https://') or any(c in url for c in '"\\\n\r'):
        raise ToolError('refusing an unexpected download URL')
    require_curl()
    fd, tmp = tempfile.mkstemp(prefix='.hajimi-dl-', dir=os.path.dirname(dst))
    os.close(fd)
    try:
        p = subprocess.run(['curl', '-sS', '--fail', '--location', '--proto', '=https', '--proto-redir', '=https',
                            '--max-time', str(timeout), '-o', tmp, '-K', '-'],
                           input=f'url = "{url}"\n', capture_output=True, text=True)
        if p.returncode != 0:
            raise ToolError(f'download failed (curl exit {p.returncode})')
        got = os.path.getsize(tmp)
        if size is not None and got != size:
            raise ToolError(f'download incomplete: {got} of {size} bytes')
        fmt = check_format(tmp, dst, formats)
        return save(tmp, dst, overwrite), fmt
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def wait_download(pattern, since, deadline, formats):
    """a Chrome download whose file name contains `pattern` (required), that finished after `since` (the moment
    right before the click that started it) and really is
    one of `formats`. OpenCLI's `wait download` can also report an older matching download; those are skipped.
    Returns the downloaded file's path (it stays where Chrome put it)."""
    if not pattern:
        raise ToolError('refusing to claim a download without a file name pattern')
    while deadline.left() > 0:
        ms = int(min(30.0, max(1.0, deadline.left())) * 1000)
        try:
            d = ob('wait', 'download', pattern, '--timeout', ms, timeout=ms / 1000 + 15)
        except BridgeError as e:
            if e.code == 'download_not_seen':
                continue
            raise
        f = d.get('filename') if isinstance(d, dict) else None
        if (isinstance(f, str) and pattern in os.path.basename(f) and d.get('state') == 'complete'
                and os.path.isfile(f) and os.path.getmtime(f) >= since and sniff(f) in formats):
            return f
        time.sleep(1)
    raise ToolError(f'the download did not arrive (looked for "{pattern}"); check Chrome\'s downloads')


def click_download(css, nth, pattern, formats, seconds=120):
    """click the nth match of css, which starts a browser download, and return the downloaded file's path.
    The file is claimed only if its name contains `pattern` and it really is one of `formats`.
    opencli: Chrome's own copy (it stays in the downloads folder). ego: a copy under ~/.cache/hajimi-media/downloads
    that the caller may delete once it has saved it (ego hands a download only to a waiter armed before the click)."""
    if not pattern:
        raise ToolError('refusing to claim a download without a file name pattern')
    if not EGO:
        since = time.time()
        ob('click', css, '--nth', nth)
        return wait_download(pattern, since, Deadline(seconds), formats)
    d = ob('click-download', css, os.path.join(CACHE, 'downloads'), '--nth', nth, '--timeout', int(seconds * 1000),
           timeout=seconds + 30)
    f = d.get('filename') if isinstance(d, dict) else None
    if not isinstance(f, str) or not os.path.isfile(f):
        raise ToolError('the download did not arrive')
    if pattern not in str(d.get('suggested', '')) or sniff(f) not in formats:
        os.unlink(f)
        raise ToolError(f'an unexpected file was downloaded (looked for "{pattern}")')
    return f


# ---------- timing ----------

class Deadline:
    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def left(self):
        return self.end - time.monotonic()
