#!/usr/bin/env python3
"""Generate images / videos in Google Flow with your own Google AI subscription, from the terminal or an agent.

How it works: ego lite (or OpenCLI's Chrome extension; HAJIMI_BROWSER) drives your signed-in browser.
  1. The model list, prices, prompt-box settings, results, downloads and the balance come from Flow's own page
     API (_flowrpc.py), called from inside the Flow page.
  2. Submitting types into Flow's prompt box and presses Enter once, so Flow produces the reCAPTCHA token itself.
     Flow only submits from a visible page: a hidden one is waited for (FLOW_VISIBLE_WAIT), never reloaded.
  3. The result is the item named in Flow's answer to that very request, checked again by project and prompt.
  4. The original file is downloaded from its signed URL and checked (type, extension, size).
     Images fall back to the tile's Download menu if that fails.

usage:
  flow.py image "<prompt>" -o out.jpg [--aspect 9:16] [--model "Nano Banana Pro"] [--max-credits 0]
                [--ref character.png ...]                 # reference images (repeat --ref)
  flow.py video "<prompt>" -o out.mp4 [--aspect 9:16] [--model "Veo 3.1 - Lite"] [--max-credits 10]
                [--start first.jpg] [--end last.jpg]      # first / last frame (image-to-video)
  flow.py credits                                 # remaining Flow credits + reset time
  flow.py fetch-video --media-id <id> -o x.mp4    # download one item again (the id is in every result, and in
                                                  # an error message whenever the run had confirmed it)
  flow.py fetch-image --nth 0 -o x.jpg            # or by position, 0 = newest image Flow made (uploads skipped)
env:
  FLOW_SESSION   session name: ego task space / OpenCLI session (default hajimi-media)
  HAJIMI_BROWSER auto (default: ego if ego-browser is installed) / ego / opencli
  FLOW_PROJECT   Flow project URL, e.g. https://flow.google.com/project/<id> (default: the project the session's
                 tab is on, i.e. whichever project it was left on; a new session: first project on the home page)
  FLOW_WINDOW    opencli only: background (default) or foreground
  FLOW_VISIBLE_WAIT  seconds to wait for a hidden Flow page to be shown before giving up (default 90)
exit codes: 0 ok (one JSON line on stdout) · 1 failed, outcome known · 2 bad arguments ·
            3 submitted but outcome unknown: do NOT retry, look at the project or use fetch-* · 130 interrupted
Tested 2026-11-26 on the Chinese and English Flow UI.
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _flowrpc as api  # noqa: E402
import _flowui as ui  # noqa: E402
from _bridge import (HIDDEN_HINT, Deadline, PageHidden, Settled, SubmitUnknown, ToolError, check_output,  # noqa: E402
                     current_url, download_url, emit, evaljs, find, log, ob, require_curl, run,
                     session_lock, sniff)

HOME = 'https://flow.google.com/'  # labs.google/fx/tools/flow redirects here
EXT = {'image': ('.jpg', '.jpeg'), 'video': ('.mp4',)}  # Flow's originals are JPEG / MP4 (2026-11-26)
FORMATS = {'image': ('jpeg', 'png', 'webp'), 'video': ('mp4',)}
DEFAULT_MODEL = {'image': 'Nano Banana Pro', 'video': 'Veo 3.1 - Lite'}
DEFAULT_MAX = {'image': 0, 'video': 10}
ICON = {'16:9': 'crop_16_9', '4:3': 'crop_landscape', '1:1': 'crop_square', '3:4': 'crop_portrait', '9:16': 'crop_9_16'}
REQUEST_WAIT = 30  # seconds for the generation request to leave the page after Enter
MAX_REFS = 3
UNCONFIRMED = 'check the project and fetch only an item you confirmed is this one, by --media-id'


# ---------- page ----------

def wait_prompt_bar():
    for _ in range(14):
        time.sleep(1.5)
        if find(ui.SEL_TRIGGER) and find(ui.SEL_PROMPT):
            return
    raise ToolError('Flow prompt bar not found (signed out?): open https://flow.google.com in the browser and sign in')


def open_project():
    """go to FLOW_PROJECT (unset: the project the session's tab is on, else the first one on the home page);
    returns the project id. A tab that is already there is used as it is, not opened again."""
    url = os.environ.get('FLOW_PROJECT')
    if url and not re.match(r'^https://flow\.google\.com/project/[0-9a-f-]{36}(\?[\w=&-]*)?$', url):
        raise ToolError('FLOW_PROJECT must look like https://flow.google.com/project/<id>')
    here = current_url()
    on_project = here.startswith(f'{HOME}project/') and api.PROJECT_ID.search(here)
    # an explicit FLOW_PROJECT with a query (e.g. ?hl=en) must match exactly; without one, the same project will do
    same = not url or (here == url if '?' in url else on_project and api.project_id(here) == api.project_id(url))
    if on_project and same:
        pass  # the session's tab is already there: keep working in it instead of opening it again
    elif url:
        ob('open', url)
    else:
        ob('open', HOME)
        time.sleep(4)
        if not find("a[href*='/project/']"):
            raise ToolError('no Flow project found (signed out?): open https://flow.google.com in the browser, sign in, '
                            'create a project, or set FLOW_PROJECT')
        ob('click', "a[href*='/project/']", '--nth', 0)
    wait_prompt_bar()
    final = str(evaljs('(() => location.href)()'))
    pid = api.project_id(final)
    if url and pid != api.project_id(url):  # e.g. someone switched projects in this tab meanwhile
        raise ToolError('the tab is not on FLOW_PROJECT (did someone switch projects in it?); nothing submitted')
    if url and '?' in url:  # every parameter given in FLOW_PROJECT (e.g. hl=en) must still be in the address
        given = set(url.split('?', 1)[1].split('&'))
        have = set(final.split('?', 1)[1].split('&')) if '?' in final else set()
        if not given <= have:
            raise ToolError('the tab is not on FLOW_PROJECT as given (its ?parameters differ); nothing submitted')
    return pid


def reload_page():
    """reload in place (opening the same URL again does nothing) and wait for the prompt box"""
    evaljs("(() => { setTimeout(() => location.reload(), 50); return 'ok'; })()")
    time.sleep(2)
    wait_prompt_bar()


def setup_ok(kind, aspect, model, want):
    """does the page use exactly these settings now? (saved settings + what the chip shows)"""
    if any(api.read_settings().get(k) != v for k, v in want.items()):
        return False
    text = ui.chip()
    if kind == 'image':  # e.g. '🍌 Nano Banana Pro crop_portrait x1': the model, the aspect, one output
        return api.norm(text) == api.norm(f'{model} {ICON[aspect]} x1')
    # e.g. '视频 · 720p · 8 秒 crop_9_16 x1'; video chips do not name the model, the saved settings above do
    return text.startswith(ui.L_VIDEO) and text.endswith(f' {ICON[aspect]} x1')


def upload_images(pid, images, done):
    """upload [(slot, path)] into the project, appending (slot, unique title, media id) to `done` once Flow has
    stored each (the picker shows an upload before the server has it, and a reload would cancel it)"""
    def stored(name):
        hits = [m['media_id'] for m in api.list_media(pid) if m['title'] == name]
        if len(hits) > 1:
            raise ToolError('more than one project item has the uploaded image\'s name')
        return hits[0] if hits else None

    def same_project():  # never hand a local file to another project
        if api.project_id(str(evaljs('(() => location.href)()'))) != pid:
            raise ToolError('the tab left the Flow project before uploading; nothing uploaded or submitted')

    for slot, path in images:
        same_project()
        name, media_id = ui.upload(path, slot, stored, check=same_project, where=f'/project/{pid}')
        log(f'uploaded {slot} image')
        done.append((slot, name, media_id))


def images_ok(placed, images):
    """does the prompt box hold exactly the images we put there (and nothing left over from before)?"""
    slots = [s for s, *_ in images]
    return (not placed['busy'] and placed['refs'] == slots.count('ref')
            and placed['start'] == ('start' in slots) and placed['end'] == ('end' in slots))


def is_video_model(fam):
    """Flow's video models are the Veo and Omni families (2026-11 menu); everything else makes images"""
    return api.norm(fam['name']).startswith(('veo', 'omni', 'gemini omni'))


def balance():
    try:
        return api.credits()[0]
    except ToolError:
        return None


# ---------- commands ----------

def generate(kind, prompt, out, aspect, model, max_credits, timeout, overwrite, images=()):
    require_curl()
    with session_lock():
        pid = open_project()
        fam, price = api.find_model(api.catalog(), model)
        if is_video_model(fam) != (kind == 'video'):
            raise ToolError(f'"{fam["name"]}" is {"a video" if is_video_model(fam) else "an image"} model; '
                            f'use it with flow.py {"video" if is_video_model(fam) else "image"}')
        if price is None:
            raise ToolError(f'Flow\'s price list for "{fam["name"]}" is missing or not understood; refusing to submit')
        log(f'{kind} · {fam["name"]} · {aspect} · up to {price} credits')
        if price > max_credits:
            raise ToolError(f'"{fam["name"]}" can cost up to {price} credits, above --max-credits {max_credits}; '
                            'refusing to submit')
        want = api.wanted_settings(kind, aspect, fam['family'])
        uploads = []
        sent = {}

        def still_ok():
            if api.project_id(str(evaljs('(() => location.href)()'))) != pid:
                raise ToolError('the tab left the Flow project before submitting; nothing submitted')
            if not setup_ok(kind, aspect, fam['name'], want):
                raise ToolError('the prompt box settings changed before submitting; nothing submitted')
            if not images_ok(ui.placed(), uploads):
                raise ToolError('the images in the prompt box changed before submitting; nothing submitted')
            if evaljs('(() => document.visibilityState)()') != 'visible':  # check only: submit() just waited for it
                raise PageHidden(f'not submitted (safe to run again): {HIDDEN_HINT}')
            sent['t_ms'] = api.page_now_ms()  # only requests from here on can be ours

        def prepare_and_submit():
            """everything up to the one Enter"""
            # Flow reads its settings when the page loads. Video chips do not show the model, so for videos the
            # page is always reloaded with the settings just written: what the tab loaded earlier cannot linger.
            # Uploading patches the page for a moment and Flow refuses to generate from a page it finds modified,
            # so after uploads the page is reloaded too (which also empties the prompt box of leftovers).
            if len(uploads) < len(images):
                api.write_settings(want)
                reload_page()
                upload_images(pid, images[len(uploads):], uploads)
            if kind == 'video' or images or not setup_ok(kind, aspect, fam['name'], want) or not images_ok(ui.placed(), []):
                for attempt in range(3):  # the page can save its own settings while unloading, over ours: write again
                    api.write_settings(want)
                    reload_page()
                    if setup_ok(kind, aspect, fam['name'], want):
                        break
                else:
                    raise ToolError(f'Flow did not take the settings (prompt box shows "{ui.chip()[:60]}"); '
                                    'nothing submitted')
            for slot, name, _ in uploads:
                ui.place(name, slot)
            if not images_ok(ui.placed(), uploads):
                raise ToolError('the prompt box does not hold exactly the given images; nothing submitted')
            sent['known'] = {m['media_id'] for m in api.list_media(pid)}
            sent['credits0'] = balance()
            api.install_tap(timeout + 300)
            ui.submit(prompt, still_ok)  # one Enter; from here on, failures exit 3 unless settled

        try:
            prepare_and_submit()
            needs = [media_id for *_, media_id in uploads]
            item, t0 = await_item(kind, prompt, pid, sent['known'], sent['t_ms'], out, timeout, needs)
        finally:
            api.clear_tap()
        if item['kind'] != kind:
            raise Settled(f'Flow made a {item["kind"]}, not a {kind} (media id {item["media_id"]})')
        path, fmt, via = save_item(item, out, overwrite)
        credits1 = balance()
        credits0 = sent['credits0']
        emit({'ok': True, 'kind': kind, 'file': path, 'format': fmt, 'media_id': item['media_id'], 'via': via,
              'price_cap': price, 'inputs': [{'slot': slot, 'media_id': media_id} for slot, _, media_id in uploads] or None,
              'credits_spent': credits0 - credits1 if None not in (credits0, credits1) else None,
              'credits_left': credits1, 'seconds': round(time.time() - t0)})


def await_item(kind, prompt, pid, known, t_ms, out, timeout, needs=()):
    """after Enter: (the one item our request created, once its file is ready; when the wait started)"""
    t0 = time.time()
    deadline = Deadline(timeout)
    while True:
        status, ids = api.claim(api.tapped(t_ms), prompt, known, needs)
        if status in ('accepted', 'rejected'):
            break
        if status == 'unverified':
            raise SubmitUnknown('a request holding this prompt left the page, but the uploaded images cannot be found '
                                'in it, so it cannot be checked (did Flow change?); ' + UNCONFIRMED)
        if status == 'lost':
            raise SubmitUnknown(f'the page could not read Flow\'s answer to the generation request; {UNCONFIRMED}')
        if status == 'ambiguous':
            raise SubmitUnknown('more than one generation request with this prompt left the page (is someone else '
                                f'using this tab?); {UNCONFIRMED}')
        if status == 'none' and time.time() - t0 > REQUEST_WAIT:
            raise SubmitUnknown(f'no generation request was seen leaving the page within {REQUEST_WAIT}s of '
                                f'pressing Enter; {UNCONFIRMED}')
        if deadline.left() <= 0:
            raise SubmitUnknown(f'Flow has not answered the generation request after {timeout}s; {UNCONFIRMED}')
        time.sleep(max(0.0, min(2, deadline.left())))
    if status == 'rejected':  # error codes are undocumented, so we cannot promise that nothing was made
        raise SubmitUnknown('Flow answered the generation request with an error (content policy, quota or a changed '
                            f'API). Usually nothing is made; {UNCONFIRMED}')
    mine = []
    for media_id in ids:
        if deadline.left() <= 0:
            raise SubmitUnknown(f'Flow answered, but checking the new items took longer than {timeout}s; {UNCONFIRMED}')
        try:
            info = api.get_media(media_id)
        except api.FlowRefused:
            continue  # ids of other things (workflow, project) in the answer
        except ToolError as e:
            raise SubmitUnknown(f'Flow answered, but checking a new item failed ({e}); {UNCONFIRMED}')
        if info['project'] == pid and info['prompt'] == api.squash(prompt):
            mine.append(info)
    if deadline.left() <= 0:
        raise SubmitUnknown(f'Flow answered, but checking the new items took longer than {timeout}s; {UNCONFIRMED}')
    if len(mine) != 1:
        raise SubmitUnknown(f'Flow answered, but {len(mine)} new items match this prompt; {UNCONFIRMED}')
    item = mine[0]
    log('submitted; Flow is making it')  # the id is printed only once the claim is confirmed (result or hint)
    errors = 0
    while not item['url']:  # videos: the answer comes first, the file later
        if deadline.left() <= 0:
            confirm_only_ours(item, prompt, known, t_ms, needs)
            raise SubmitUnknown(f'media {item["media_id"]} is not ready after {timeout}s; later run: '
                                f'flow.py fetch-{kind} --media-id {item["media_id"]} -o <the same file>')
        time.sleep(max(0.0, min(6, deadline.left())))
        if deadline.left() <= 0:
            continue
        try:
            item = api.get_media(item['media_id'])
            errors = 0
        except ToolError as e:
            errors += 1
            if errors >= 3:
                confirm_only_ours(item, prompt, known, t_ms, needs)
                raise SubmitUnknown(f'cannot read media {item["media_id"]} any more ({e}); later run: '
                                    f'flow.py fetch-{kind} --media-id {item["media_id"]} -o <the same file>')
    confirm_only_ours(item, prompt, known, t_ms, needs)
    return item, t0


def confirm_only_ours(item, prompt, known, t_ms, needs=()):
    """last look before saving or naming the item to fetch: still exactly one request with this prompt (another one,
    e.g. typed by hand in this tab, would make it unclear which item is ours). Request bodies still being read (or
    that could not be read) count as unclear after a short wait."""
    settle = Deadline(5)
    while True:
        entries = api.tapped(t_ms)
        if all(e.get('req') is not None for e in entries if e['rpc'] not in api.READ_ONLY):
            break
        if settle.left() <= 0:
            raise SubmitUnknown(f'a request from this tab could not be read, so it is unclear which item is ours; '
                                f'{UNCONFIRMED}')
        time.sleep(0.5)
    status, again = api.claim(entries, prompt, known, needs)
    if status != 'accepted' or item['media_id'] not in again:
        raise SubmitUnknown(f'the generation request could not be confirmed as the only one with this prompt; '
                            f'{UNCONFIRMED}')


def save_item(item, out, overwrite):
    """original file of a known item -> (path, format, 'api' | 'ui'); raises Settled if it cannot be saved"""
    try:
        path, fmt = download_url(item['url'], out, overwrite, FORMATS[item['kind']], item['size'])
        return path, fmt, 'api'
    except (ToolError, OSError) as e:
        if item['kind'] != 'image':
            raise Settled(f'made media {item["media_id"]}, but saving it failed ({e}); '
                          f'run: flow.py fetch-video --media-id {item["media_id"]} -o <file>')
        log(f'direct download failed ({e}); trying the tile menu')
    try:
        path, fmt, _ = ui.download_image(item['media_id'], out, overwrite)
        return path, fmt, 'ui'
    except (ToolError, OSError) as e:
        raise Settled(f'made media {item["media_id"]}, but saving it failed ({e}); '
                      f'run: flow.py fetch-image --media-id {item["media_id"]} -o <file>')


def fetch(kind, nth, media_id, out, overwrite):
    require_curl()
    with session_lock():
        pid = open_project()
        if media_id is not None:
            try:
                item = api.get_media(media_id)
            except api.FlowApiError as e:
                if kind != 'image':
                    raise
                log(f'page API: {e}; trying the tile menu')
                path, fmt, _ = ui.download_image(media_id, out, overwrite)
                return emit({'ok': True, 'kind': kind, 'file': path, 'format': fmt, 'media_id': media_id, 'via': 'ui'})
            if item['project'] != pid:
                raise ToolError('that media id belongs to another Flow project; set FLOW_PROJECT to it')
            if item['kind'] != kind or not item['url']:
                raise ToolError(f'media {media_id} is not a finished {kind}')
        else:
            item, seen = None, 0
            for m in api.list_media(pid):
                info = api.get_media(m['media_id'])
                if info['project'] == pid and info['kind'] == kind and info['url'] and info['prompt'] is not None:
                    if seen == nth:
                        item = info
                        break
                    seen += 1
            if item is None:
                raise ToolError(f'the project has {seen} finished {kind}(s); --nth {nth} is out of range')
        try:
            path, fmt, via = save_item(item, out, overwrite)
        except Settled as e:
            raise ToolError(str(e))
        emit({'ok': True, 'kind': kind, 'file': path, 'format': fmt, 'media_id': item['media_id'], 'via': via})


def credits():
    with session_lock():
        open_project()
        left, reset = api.credits()
        emit({'ok': True, 'credits': left,
              'resets_at': time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(reset)) if reset else None})


def main():
    ap = argparse.ArgumentParser(description='Generate images / videos in Google Flow with your Google AI subscription.')
    ap.add_argument('kind', choices=['image', 'video', 'credits', 'fetch-image', 'fetch-video'])
    ap.add_argument('prompt', nargs='?')
    ap.add_argument('-o', '--out', help='output file: .jpg for images (Flow makes JPEG), .mp4 for videos')
    ap.add_argument('--aspect', default='9:16', help='image: 16:9 4:3 1:1 3:4 9:16; video: 16:9 9:16 (default 9:16)')
    ap.add_argument('--model', help='name as in Flow\'s model menu (default: Nano Banana Pro / Veo 3.1 - Lite)')
    ap.add_argument('--max-credits', type=int,
                    help='refuse if the model can cost more than this (default: image 0, video 10)')
    ap.add_argument('--timeout', type=int, default=600,
                    help='seconds to wait for the result after submitting (default 600)')
    ap.add_argument('--nth', type=int, help='fetch-*: which finished item, 0 = newest (default 0)')
    ap.add_argument('--media-id', help='fetch-*: the media id to download (printed whenever a run knows it)')
    ap.add_argument('--overwrite', action='store_true', help='replace -o if it already exists')
    ap.add_argument('--ref', action='append', metavar='IMAGE',
                    help=f'image: a reference image (JPEG / PNG / WebP) to upload; repeat for up to {MAX_REFS}')
    ap.add_argument('--start', metavar='IMAGE', help='video: the first frame (JPEG / PNG / WebP), uploaded')
    ap.add_argument('--end', metavar='IMAGE', help='video: the last frame (JPEG / PNG / WebP), uploaded')
    a = ap.parse_args()
    fetching = a.kind.startswith('fetch-')
    # recovery options never turn into a new (paid) generation, and a prompt never turns into a fetch
    if not fetching and (a.media_id is not None or a.nth is not None):
        ap.error('--media-id / --nth only work with fetch-image / fetch-video')
    if fetching and a.prompt is not None:
        ap.error('fetch-* takes no prompt; it downloads an existing item')
    if fetching and a.media_id is not None and a.nth is not None:
        ap.error('give --media-id or --nth, not both')
    if a.kind == 'credits' and (a.prompt is not None or a.out is not None):
        ap.error('credits takes no prompt or -o')
    if a.ref is not None and a.kind != 'image':
        ap.error('--ref only works with image')
    if (a.start is not None or a.end is not None) and a.kind != 'video':
        ap.error('--start / --end only work with video')
    images = [('ref', p) for p in a.ref or []] + [(s, p) for s, p in (('start', a.start), ('end', a.end)) if p is not None]
    if len(a.ref or []) > MAX_REFS:
        ap.error(f'at most {MAX_REFS} --ref images')
    for slot, path in images:  # before any browser work
        if not os.path.isfile(path):
            ap.error(f'--{slot}: no such file: {path}')
        try:
            fmt = sniff(path)
        except OSError as e:
            ap.error(f'--{slot}: cannot read {path} ({e.strerror})')
        if fmt not in ('jpeg', 'png', 'webp'):
            ap.error(f'--{slot}: {path} is not a JPEG / PNG / WebP image')
    if a.timeout <= 0:
        ap.error('--timeout must be > 0')
    if a.nth is not None and a.nth < 0:
        ap.error('--nth must be >= 0')
    if a.max_credits is not None and a.max_credits < 0:
        ap.error('--max-credits must be >= 0')
    if a.media_id is not None and not api.UUID.fullmatch(a.media_id):  # an empty value is an error, not "newest"
        ap.error('--media-id must be a Flow media id (a UUID)')
    if a.kind == 'credits':
        return credits()
    kind = a.kind.removeprefix('fetch-')
    if a.aspect not in api.ASPECTS:
        ap.error(f'--aspect must be one of {" ".join(api.ASPECTS)}')
    if kind == 'video' and a.aspect not in ('16:9', '9:16'):
        ap.error('videos support --aspect 16:9 or 9:16')
    if not a.out:
        ap.error('-o/--out is required')
    out = check_output(a.out, a.overwrite, EXT[kind])  # before any browser work
    if fetching:
        return fetch(kind, a.nth or 0, a.media_id, out, a.overwrite)
    if not a.prompt or not a.prompt.strip():
        ap.error('a prompt is required')
    max_credits = DEFAULT_MAX[kind] if a.max_credits is None else a.max_credits
    generate(kind, a.prompt.strip(), out, a.aspect, a.model or DEFAULT_MODEL[kind], max_credits, a.timeout, a.overwrite,
             [(slot, os.path.abspath(path)) for slot, path in images])


if __name__ == '__main__':
    run(main)
