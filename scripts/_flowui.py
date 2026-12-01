"""The parts of Flow's UI we still drive: the prompt box (submitting) and, as a fallback, an image tile's menu.

Submitting goes through the page on purpose: Flow attaches a reCAPTCHA token to every generation, and the page
should produce it, not us. Flow only sends a generation from a visible page, so submit() refuses on a hidden one.

download_image() is the fallback for when the page API cannot hand us the original file of an item we already
identified by media id. Menus are overlays that only open in a visible page.
"""
import json
import os
import re
import shutil
import tempfile
import time
import uuid

from _bridge import (EGO, HIDDEN_HINT, Deadline, PageHidden, ToolError, evaljs, find, mark_submitted, need_visible, ob, save, check_format, sniff,
                     click_download)

SEL_TRIGGER = 'button.settings-trigger-button'
SEL_PROMPT = 'div[role=textbox][contenteditable=true]'
SEL_GENERATE = 'button[aria-label="开始生成"], button[aria-label="Start generation"]'
SEL_MORE = ('flow-grid-tile-container button[aria-label="更多选项"], '
            'flow-grid-tile-container button[aria-label="More options"]')
SEL_MENUITEM = '[role=menuitem]'
L_VIDEO = ('视频', 'Video')
L_ORIGINAL = ('原始', 'Original')
L_DOWNLOAD = ('下载', 'Download')
SEL_ADD = 'button.add-menu-trigger'  # image mode: add a reference image
SEL_FRAME = '.frame-trigger'  # video mode: [start frame, end frame]
SEL_CHIP = 'flow-image-ingredient-chip'  # an image placed in the prompt box
SEL_PICKER = '[role=listbox]'
SEL_OPTION = '[role=option]'
SEL_UPLOAD_INPUT = 'input[data-hajimi-upload]'
L_UPLOAD = ('上传媒体', 'uploadmedia')  # compared without spaces, lower case
SEL_ADD_TO_PROMPT = 'button.detail-add-to-prompt-btn'
IMAGE_EXT = {'jpeg': '.jpg', 'png': '.png', 'webp': '.webp'}
# Flow opens its (detached) file input with input.click(). In one page call: catch that one click (no native dialog),
# keep the input findable, then press the picker's upload button. OpenCLI's upload then clicks the input again with
# Chrome's file chooser intercepted. The catch removes itself after one file click, or after 20 s at the latest.
TRAP_JS = r"""(async () => {
  const proto = HTMLInputElement.prototype, orig = HTMLElement.prototype.click, where = %(where)s;
  const moved = () => !!where && !location.pathname.includes(where);  // the tab left the project we upload into
  if (moved()) return 'moved';
  if (Object.prototype.hasOwnProperty.call(proto, 'click') && proto.click !== window.__hajimiTrap) return 'taken';
  const flat = (t) => (t || '').replace(/\s+/g, '').toLowerCase();
  const buttons = [...document.querySelectorAll('button')].filter((b) => %(labels)s.some((l) => flat(b.innerText).endsWith(l)));
  if (buttons.length !== 1) return 'no-button';
  document.querySelectorAll('input[data-hajimi-upload]').forEach((el) => el.removeAttribute('data-hajimi-upload'));
  const trap = window.__hajimiTrap = function () {
    if (this.type !== 'file') return orig.apply(this, arguments);
    if (proto.click === trap) delete proto.click;  // one file click only: back to the native click()
    this.setAttribute('data-hajimi-upload', '1');
    if (!this.isConnected) { this.style.display = 'none'; document.body.appendChild(this); }
  };
  proto.click = trap;
  setTimeout(() => { if (proto.click === trap) delete proto.click; }, 20000);  // never outlives a stalled run
  buttons[0].click();
  for (let i = 0; i < 30 && !document.querySelector('input[data-hajimi-upload]'); i++)  // Flow may open it a bit later
    await new Promise((r) => setTimeout(r, 100));
  if (moved()) return 'moved';
  return document.querySelector('input[data-hajimi-upload]') ? 'ok' : 'no-input';
})()"""
UNTRAP_JS = ("(() => { if (HTMLInputElement.prototype.click === window.__hajimiTrap) "
             "delete HTMLInputElement.prototype.click; delete window.__hajimiTrap; return 'ok'; })()")
DANGER = re.compile(r'trash|delete|remove|删除|移除|回收站|垃圾', re.I)  # menu items we never click


def chip():
    """the settings chip next to the prompt box, e.g. '🍌 Nano Banana Pro crop_portrait x1', '视频 · 720p · 8 秒 crop_16_9 x1'"""
    found = find(SEL_TRIGGER)
    if len(found) != 1:
        raise ToolError('Flow prompt bar not found')
    return re.sub(r'\s+', ' ', found[0]['text']).strip()


def submit(prompt, still_ok):
    """type the prompt, check it arrived intact, re-check the setup with still_ok(), press Enter once.
    Nothing before the key press can start a generation; from the key press on, failures are 'unknown'.
    Typing works on a hidden page; only the key press needs a visible one, so visibility is checked just before."""
    def holds_prompt():
        typed = evaljs(f"(() => document.querySelector({json.dumps(SEL_PROMPT)})?.innerText ?? '')()")
        return ' '.join(str(typed).split()) == ' '.join(prompt.split())

    ob('type', SEL_PROMPT, prompt)  # replaces the editor's content
    time.sleep(1)
    if not holds_prompt():
        raise ToolError('the prompt box does not hold the prompt (input was altered); nothing was submitted')
    state = 'missing'
    for i in range(40):  # the arrow stays disabled until Flow has processed the text
        state = evaljs(f"(() => {{ const b = document.querySelector({json.dumps(SEL_GENERATE)}); "
                       "return b ? (b.disabled || b.getAttribute('aria-disabled') === 'true' ? 'disabled' : 'ready') : 'missing'; })()")
        if state == 'ready':
            break
        if i == 19:
            need_visible('not submitted (safe to run again)')  # hidden pages may lag: wait to be shown, look again
        time.sleep(0.5)
    else:
        raise ToolError(f'the generate button is {state}; nothing was submitted')
    need_visible('not submitted (safe to run again)')  # may make the session tab the active one of its window
    page_url = str(evaljs('(() => location.href)()'))  # still_ok() checks this is the project; it must not move
    if not holds_prompt():  # again: the wait for visibility gave people time to touch the page
        raise ToolError('the prompt box no longer holds the prompt (edited meanwhile?); nothing was submitted')
    ob('focus', SEL_PROMPT)
    still_ok()  # project, settings, images and visibility, as late as possible
    # one last look in a single page call, so nothing can change between its parts: same tab URL, the prompt,
    # the keyboard focus. Then the key press, with nothing in between but the bridge round trip.
    last = evaljs(f"(() => {{ const p = document.querySelector({json.dumps(SEL_PROMPT)}); return JSON.stringify("
                  "[location.href, p ? p.innerText : null, !!p && document.activeElement === p, document.visibilityState]); })()")
    try:
        href, text, focused, vis = json.loads(last)
    except (TypeError, ValueError):
        raise ToolError('unexpected page answer before submitting; nothing was submitted')
    if href != page_url:
        raise ToolError('the tab moved before submitting; nothing was submitted')
    if ' '.join(str(text).split()) != ' '.join(prompt.split()):
        raise ToolError('the prompt box no longer holds the prompt (edited meanwhile?); nothing was submitted')
    if focused is not True:
        raise ToolError('the prompt box lost the keyboard focus; nothing was submitted')
    if vis != 'visible':
        raise PageHidden(f'not submitted (safe to run again): {HIDDEN_HINT}')
    mark_submitted()
    ob('keys', 'Enter')


def download_image(media_id, out, overwrite):
    """tile ⋮ -> Download -> original size for the image tile showing media_id; returns (path, format, variant).
    The download is claimed only if Chrome's file name contains the media id prefix Flow puts there and the file
    really is an image that finished after our click. With OpenCLI, Chrome's own copy stays in the downloads folder.
    Visibility is checked only when the menu does not open."""
    tile = f"[...document.querySelectorAll('flow-grid-tile-container')].find((t) => t.querySelector('img[data-media-id=\"{media_id}\"]'))"
    for _ in range(3):
        idx = evaljs(f"(() => {{ const t = {tile}; return t ? [...document.querySelectorAll('flow-grid-tile-container')].indexOf(t) : -1; }})()")
        more = evaljs(f"(() => {{ const t = {tile}; return t ? [...document.querySelectorAll({json.dumps(SEL_MORE)})].findIndex((b) => b.closest('flow-grid-tile-container') === t) : -1; }})()")
        if not isinstance(idx, int) or idx < 0 or not isinstance(more, int) or more < 0:
            raise ToolError('the image tile is not on the page')
        try:
            ob('hover', 'flow-grid-tile-container', '--nth', idx)
            time.sleep(0.6)
            ob('click', SEL_MORE, '--nth', more)
        except ToolError:
            need_visible('cannot open the tile menu')
            continue
        time.sleep(1.2)
        items = [e for e in find(SEL_MENUITEM) if not DANGER.search(e['text'])]
        dl = [e for e in items if re.sub(r'\s+', ' ', e['text']).strip().endswith(L_DOWNLOAD)]
        if len(dl) == 1:
            break
        need_visible('cannot open the tile menu')  # hidden: wait to be shown, then try again
        ob('keys', 'Escape')
        time.sleep(0.5)
    else:
        raise ToolError('could not open the tile menu')
    try:
        ob('hover', SEL_MENUITEM, '--nth', dl[0]['nth'])
    except ToolError:
        need_visible('cannot open the tile menu')
        ob('hover', SEL_MENUITEM, '--nth', dl[0]['nth'])
    time.sleep(1.2)
    def originals():
        return [e for e in find(SEL_MENUITEM) if any(x in e['text'] for x in L_ORIGINAL) and not DANGER.search(e['text'])]

    original = originals()
    if len(original) != 1:
        need_visible('cannot open the tile menu')
        original = originals()  # look again once the page is shown
    if len(original) != 1:
        ob('keys', 'Escape')
        raise ToolError('expected exactly one "original size" download option')
    variant = re.sub(r'\s+', ' ', original[0]['text']).strip()
    src = click_download(SEL_MENUITEM, original[0]['nth'], media_id[:8], ('jpeg', 'png', 'webp'))
    try:
        fmt = check_format(src, out, ('jpeg', 'png', 'webp'))
        path = save(src, out, overwrite)
    finally:
        if EGO and os.path.isfile(src):
            os.unlink(src)  # our own copy; Chrome's (opencli backend) stays in the downloads folder
    try:
        ob('keys', 'Escape')
    except ToolError:
        pass  # cosmetic; the file is saved
    return path, fmt, variant


# ---------- images in the prompt box ----------

def _flat(text):
    return re.sub(r'\s+', '', text or '').lower()


def _wait(js, what, seconds):
    deadline = Deadline(seconds)
    while deadline.left() > 0:
        if evaljs(js) is True:
            return
        time.sleep(0.5)
    raise ToolError(f'{what} did not happen within {seconds}s')


def placed():
    """images now in the prompt box: {'refs': n, 'start': bool, 'end': bool}; ready ones only"""
    return evaljs(f"""(() => {{
      const ready = (el) => !!el && !!el.querySelector('{SEL_CHIP}') &&
        !el.querySelector('{SEL_CHIP} [aria-busy=true]');
      // 2026-11-29: grid tiles now show their ingredients with the same chip element, so count inside the prompt box only
      let box = document.querySelector('{SEL_PROMPT}');
      while (box && !box.querySelector('{SEL_ADD}, {SEL_FRAME}')) box = box.parentElement;
      box = box || document;
      const frames = [...box.querySelectorAll('{SEL_FRAME}')];
      const all = box.querySelectorAll('{SEL_CHIP}').length;
      return {{refs: all - frames.filter((f) => f.querySelector('{SEL_CHIP}')).length,
               start: ready(frames[0]), end: ready(frames[1]), busy: !!box.querySelector('{SEL_CHIP} [aria-busy=true]')}};
    }})()""")


def _picker_button(slot):
    if slot == 'ref':
        return (SEL_ADD, 0)
    if len(find(SEL_FRAME)) != 2:
        raise ToolError('the start / end frame slots are not in the prompt box (not in frames-to-video mode?)')
    i = 0 if slot == 'start' else 1
    # the slot's own empty button, counted among the empty-slot buttons (a filled slot has none)
    nth = evaljs(f"(() => {{ const b = document.querySelectorAll('{SEL_FRAME}')[{i}]"
                 f"?.querySelector('button.empty-chip'); return b ? [...document.querySelectorAll("
                 f"'{SEL_FRAME} button.empty-chip')].indexOf(b) : -1; }})()")
    if not isinstance(nth, int) or nth < 0:
        raise ToolError(f'the {slot} frame slot is not empty')
    return (f'{SEL_FRAME} button.empty-chip', nth)


def _open_picker(slot):
    """works on a hidden page as a rule; visibility is checked only when the picker does not open"""
    for _ in range(4):  # a click sometimes only shows the tooltip, more so right after a reload
        time.sleep(1)
        if find(SEL_PICKER):
            return
        target = _picker_button(slot)  # looked up again each time: the page may have changed while we waited
        try:
            ob('click', target[0], '--nth', target[1])
            _wait(f"(() => !!document.querySelector('{SEL_PICKER}'))()", 'the image picker opening', 5)
            return
        except ToolError:
            need_visible('cannot add images')  # a hidden page does not open it: wait to be shown, then try again
    if find(SEL_PICKER):  # it may have opened during the last wait
        return
    raise ToolError('the image picker did not open')


def _option(name, seconds):
    deadline = Deadline(seconds)
    while True:  # an item shows up in the picker under its unique name, e.g. '<icon> <name> <type>'
        opts = [e for e in find(SEL_OPTION) if name.lower() in _flat(e.get('text'))]
        if len(opts) == 1:
            return opts[0]['nth']
        if deadline.left() <= 0:
            raise ToolError(f'the uploaded image is not in the picker ({len(opts)} matches)')
        time.sleep(1)


def upload(path, slot, stored, seconds=180, check=lambda: None, where=None):
    """upload the local image `path` into the project under a fresh unique name; returns (name, stored(name)) once
    stored(name) (the caller's check that Flow has the file) returns something truthy. The picker lists an upload
    before Flow has read the file, so the copy we hand over stays on disk until then.
    Uploading briefly patches the page (to catch Flow's file dialog) and Flow refuses to generate from a page it
    finds modified, so the caller reloads the page before place() and submitting.
    check() runs right before the file is handed over (e.g. "is the tab still on the project?"), and the page itself
    refuses to open the upload field when its path no longer contains `where` (e.g. '/project/<id>')."""
    fmt = sniff(path)
    if fmt not in IMAGE_EXT:
        raise ToolError(f'{os.path.basename(path)} is not a JPEG / PNG / WebP image')
    name = f'hajimi-{slot}-{uuid.uuid4().hex[:12]}{IMAGE_EXT[fmt]}'
    tmpdir = tempfile.mkdtemp(prefix='hajimi-up-')
    try:
        tmp = os.path.join(tmpdir, name)
        shutil.copyfile(path, tmp)
        _open_picker(slot)
        check()  # opening the picker may have waited for the page to be shown: look again before giving the file
        try:  # the trap is removed whatever happens; if even that fails, the page drops it by itself after 20 s,
              # and the caller reloads the page before anything is submitted
            state = evaljs(TRAP_JS % {'labels': json.dumps(list(L_UPLOAD)), 'where': json.dumps(where)})
            if state == 'moved':
                raise ToolError('the tab left the Flow project before uploading; nothing uploaded or submitted')
            if state != 'ok':
                raise ToolError(f'could not open the upload field ({state})')
            ob('upload', SEL_UPLOAD_INPUT, tmp)
        finally:
            try:
                evaljs(UNTRAP_JS)
            except ToolError:
                pass  # keep the original error
        _option(name, 90)
        deadline = Deadline(seconds)
        while True:
            found = stored(name)
            if found:
                return name, found
            if deadline.left() <= 0:
                raise ToolError(f'Flow did not store the uploaded {slot} image within {seconds}s (if the tab was '
                                'switched to another project meanwhile, the image may be there); nothing submitted')
            time.sleep(2)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def place(name, slot):
    """put the project image titled `name` into the prompt box (slot 'ref', 'start' or 'end') and check it landed"""
    before = placed()
    _open_picker(slot)
    ob('click', SEL_OPTION, '--nth', _option(name, 20))
    for _ in range(3):  # "add to prompt" ignores clicks until the preview has loaded; it closes the picker
        time.sleep(2)
        if find(SEL_ADD_TO_PROMPT):
            ob('click', SEL_ADD_TO_PROMPT)
        deadline = Deadline(10)
        while deadline.left() > 0:
            now = placed()
            if ((now['refs'] == before['refs'] + 1) if slot == 'ref' else now[slot]) and not now['busy']:
                return
            time.sleep(1)
        if not find(SEL_PICKER):
            break
    raise ToolError(f'the image did not land in the {slot} slot')
