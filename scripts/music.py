#!/usr/bin/env python3
"""EXPERIMENTAL: generate a song in Flow Music (flowmusic.app) with your Google AI subscription and download it.

Same approach as flow.py: ego lite (or OpenCLI's Chrome extension) drives your signed-in browser.
Flow Music is a chat with a "Producer": we send the prompt once (from a visible page only) and wait for the first
finished song card of the new session.
Download: every card links to /song/<id>, and Flow Music plays that song from a public object
storage.googleapis.com/producer-app-public/clips/<id>.m4a (full length, AAC ~105 kbps, 48 kHz); we fetch that.
There is no WAV option: the card menu's WAV download cannot be tied to this song (Chrome reports every download of
the profile), so a same-named song downloaded elsewhere could be taken for ours. The m4a is fetched by song id.
Only the English UI has been tested (Flow Music had no other language on 2026-11-26).

usage:
  music.py "<prompt>" -o song.m4a [--timeout 600]
  music.py --session-url https://www.flowmusic.app/session/<id> -o song.m4a   # download what a session made
tips:
  write the prompt as mood + genre + tempo + instruments, and say "Instrumental only, no vocals" for BGM.
env:
  FLOW_SESSION   session name: ego task space / OpenCLI session (default hajimi-media)
  HAJIMI_BROWSER auto (default: ego if ego-browser is installed) / ego / opencli
  FLOW_WINDOW    opencli only: background (default) or foreground
  FLOW_VISIBLE_WAIT  seconds to wait for a hidden Flow page to be shown before giving up (default 90)
exit codes: 0 ok (one JSON line on stdout) · 1 failed, outcome known · 2 bad arguments ·
            3 sent but outcome unknown: do NOT resend, open the session or use --session-url · 130 interrupted
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _bridge import (HIDDEN_HINT, Deadline, PageHidden, current_url, Settled, SubmitUnknown, ToolError, check_output,  # noqa: E402
                     download_url, emit, evaljs, evaljson, find, log, mark_submitted, need_visible,
                     ob, require_curl,
                     run, session_lock)

HOME = 'https://www.flowmusic.app/'
SESSION_URL = re.compile(r'^https://www\.flowmusic\.app/session/[\w-]+$')
SONG_ID = re.compile(r'^[\w-]{6,80}$')
BOX = 'textarea[aria-label="Chat message"]'
SEND = 'button[aria-label="Send message"]'
CLIP = 'https://storage.googleapis.com/producer-app-public/clips/{}.m4a'
UNCONFIRMED = ('look for the session in Flow Music; once you know it is this one, download it with --session-url '
               '(never send the prompt again)')

# song cards of the open session, in page order: only inside <main> (the player bar at the bottom of the page also
# links to a song, usually another one), one entry per /song/<id>, with the title shown on the card.
# busy: a status line of its own inside <main> (not the player bar) that starts with "Generating " / 'Creating "',
# outside the song cards: a song title or a chat message that merely contains those words does not count.
# Our own message is skipped when we know it (a new song). Recovering with --session-url we do not: a prompt that
# itself starts with "Generating " then reads as busy and the wait runs into --timeout.
STATE_JS = r"""(() => {
  const CARD = '[role=button][aria-label^="Open details for"]', mine = %(prompt)s;
  const norm = (t) => (t || '').split(/\s+/).join(' ').trim();
  const busy = [...document.querySelectorAll('main *')].some((el) => el.children.length === 0 && !el.closest(CARD)
    && /^(Generating |Creating ")/.test(norm(el.innerText)) && norm(el.innerText) !== mine);
  const songs = [], seen = new Set();
  for (const a of document.querySelectorAll('main ' + CARD + ' a[href*="/song/"]')) {
    const id = (a.getAttribute('href').split('/song/')[1] || '').split(/[?#/]/)[0];
    if (!id || seen.has(id)) continue;
    seen.add(id);
    songs.push({id, title: (a.textContent || '').trim()});
  }
  const send = document.querySelector('button[aria-label="Send message"]');
  return JSON.stringify({url: location.href, busy, vis: document.visibilityState, send: !!send && !send.disabled,
                         box: (document.querySelector('textarea[aria-label="Chat message"]') || {}).value ?? null, songs});
})()"""


def state(prompt=None):
    return evaljson(STATE_JS % {'prompt': json.dumps(' '.join(prompt.split()) if prompt else None)})


def same_text(a, b):
    return ' '.join(str(a).split()) == ' '.join(str(b).split())


def wait_box():
    for _ in range(10):
        time.sleep(1.5)
        if find(BOX):
            return
    raise ToolError('Flow Music chat box not found (signed out? open https://www.flowmusic.app in the browser and sign in)')


def shows_prompt(prompt, url):
    """is the tab on session `url`, and does its chat hold a message whose whole text is our prompt? (one read)"""
    js = (f"(() => {{ const m = document.querySelector('main'); const want = {json.dumps(' '.join(prompt.split()))}; "
          f"if (!m || location.href.split('?')[0] !== {json.dumps(url)}) return false; "
          "return [...m.querySelectorAll('*')].some((el) => el.children.length === 0 "
          "&& (el.innerText || '').split(/\\s+/).join(' ').trim() === want); })()")
    return evaljs(js) is True


def prepare(prompt):
    """open the start page and fill in the prompt, up to the click; safe to run again while nothing is sent"""
    if current_url().split('?')[0].rstrip('/') != HOME.rstrip('/'):
        ob('open', HOME)  # a tab already on the start page is used as it is
    wait_box()
    ob('fill', BOX, prompt)  # exact replacement, verified by OpenCLI's fill code
    if not same_text(state()['box'], prompt):
        raise ToolError('the chat box does not hold the prompt; nothing was sent')
    for i in range(40):  # the app arms "send" only after its debounced state has caught up with the text
        ready = evaljs(f"(() => {{ const b = document.querySelector({json.dumps(SEND)}); return !!b && !b.disabled; }})()")
        if ready is True:
            break
        if i == 19:
            need_visible('not sent (safe to run again)')  # hidden pages may lag: wait to be shown, look again
        time.sleep(0.5)
    else:
        raise ToolError('the send button stayed disabled; nothing was sent')
    start = state()['url'].split('?')[0]
    if SESSION_URL.fullmatch(start):
        raise ToolError('the Flow Music tab is not on the start page; nothing was sent')
    need_visible('not sent (safe to run again)')
    # again, page, box, send button and visibility in one look each time: the wait for visibility gave people time
    # to touch the page, and the app re-syncs the box from its own debounced state for a moment. Two good looks in a
    # row (within a few seconds) before the click.
    good = 0
    for _ in range(12):
        st = state()
        if SESSION_URL.fullmatch(st['url'].split('?')[0]) or st['url'].split('?')[0].rstrip('/') != HOME.rstrip('/'):
            raise ToolError('the Flow Music tab left the start page; nothing was sent')
        good = good + 1 if same_text(st['box'], prompt) and st.get('send') and st.get('vis') == 'visible' else 0
        if good == 2:
            break
        time.sleep(0.5)
    else:
        if st.get('vis') != 'visible':
            raise PageHidden(f'not sent (safe to run again): {HIDDEN_HINT}')
        if not st.get('send'):
            raise ToolError('the send button is not ready; nothing was sent')
        raise ToolError(f'the chat box no longer holds the prompt (it has {len(str(st["box"] or ""))} characters; '
                        'edited meanwhile?); nothing was sent')


def send(prompt, timeout):
    """type the prompt, check it, send it once. Returns (session URL, Deadline of `timeout` s from the click)."""
    prepare(prompt)
    mark_submitted()
    deadline = Deadline(timeout)
    try:
        return await_session(prompt, deadline)
    except SubmitUnknown:
        raise
    except ToolError as e:  # e.g. the browser bridge timed out after the click
        raise SubmitUnknown(f'{e}; {UNCONFIRMED}')


def await_session(prompt, deadline):
    """click send once, then the new session that shows our message"""
    ob('click', SEND)  # exactly once
    t0 = time.time()
    while time.time() - t0 < 30 and deadline.left() > 0:
        time.sleep(max(0.0, min(2, deadline.left())))
        url = state()['url'].split('?')[0]
        if SESSION_URL.fullmatch(url):
            # the new session must show our message: a session the tab merely switched to does not
            checked = False
            for _ in range(8):
                if deadline.left() <= 0:
                    break
                checked = True
                if shows_prompt(prompt, url):
                    return url, deadline
                time.sleep(max(0.0, min(1.5, deadline.left())))
            if not checked:
                raise SubmitUnknown(f'a session opened ({url}) but the time ran out before it could be checked; '
                                    f'{UNCONFIRMED}')
            raise SubmitUnknown(f'a session opened ({url}) but it does not show the prompt; {UNCONFIRMED}')
    waited = round(time.time() - t0)
    st = state()  # one last look; a session that shows up only now was not checked
    url = st['url'].split('?')[0]
    if SESSION_URL.fullmatch(url):
        raise SubmitUnknown(f'a session opened ({url}) as the time ran out, so it was not checked; {UNCONFIRMED}')
    if same_text(st['box'], prompt):
        raise SubmitUnknown(f'no session opened within {waited}s of clicking send (the prompt is still in the chat '
                            f'box); {UNCONFIRMED}')
    raise SubmitUnknown(f'the chat box was cleared but no session opened within {waited}s; {UNCONFIRMED}')


def wait_song(session, deadline, prompt=None):
    """first finished song of this session (prompt: our own message, when we sent it)"""
    t0 = time.time()
    while True:
        if deadline.left() <= 0:
            raise ToolError(f'no finished song in {round(time.time() - t0)}s (the Producer may have asked a question; '
                            f'open the session in Flow Music), then download it with: --session-url {session}')
        try:
            st = state(prompt)
        except ToolError as e:  # keep the way back to this session in the message
            raise ToolError(f'reading the session failed ({e}); download the song later with: '
                            f'--session-url {session}')
        if st['url'].split('?')[0] != session:
            raise ToolError(f'the Flow Music tab left the session (did someone use it?); download the song with: '
                            f'--session-url {session}')
        if st['songs'] and not st['busy']:
            song = st['songs'][0]
            if not SONG_ID.match(song['id']):
                raise ToolError('unexpected song id on the page')
            return song
        time.sleep(max(0.0, min(6, deadline.left())))


def main():
    ap = argparse.ArgumentParser(description='EXPERIMENTAL: generate a song in Flow Music and download it.')
    ap.add_argument('prompt', nargs='?')
    ap.add_argument('--session-url', help='skip sending; download the first song of this Flow Music session')
    ap.add_argument('-o', '--out', help='output .m4a file')
    ap.add_argument('--timeout', type=int, default=600, help='seconds to wait for the song (default 600)')
    ap.add_argument('--overwrite', action='store_true', help='replace existing files')
    a = ap.parse_args()
    if a.timeout <= 0:
        ap.error('--timeout must be > 0')
    if not a.out:
        ap.error('-o/--out is required')
    # an explicitly given --session-url (even an empty one) means "recover": it never turns into a new song
    if a.session_url is not None and a.prompt is not None:
        ap.error('give either a prompt or --session-url, not both')
    if a.session_url is None and not (a.prompt and a.prompt.strip()):
        ap.error('give a prompt, or --session-url to download what a session made')
    if a.session_url is not None and not SESSION_URL.fullmatch(a.session_url):
        ap.error('--session-url must look like https://www.flowmusic.app/session/<id>')
    out = check_output(a.out, a.overwrite, ('.m4a',))  # before anything is generated

    require_curl()
    t0 = time.time()
    with session_lock():
        if a.session_url is not None:
            ob('open', a.session_url)
            wait_box()
            session = a.session_url
            deadline = Deadline(a.timeout)
        else:
            session, deadline = send(a.prompt.strip(), a.timeout)  # --timeout counts from the click
            log(f'sent: {session}')
        song = wait_song(session, deadline, None if a.session_url is not None else a.prompt.strip())
        log(f'song ready after {round(time.time() - t0)}s')
        result = {'ok': True, 'kind': 'music', 'title': song['title'], 'id': song['id'], 'session': session}
        try:
            path, _ = download_url(CLIP.format(song['id']), out, a.overwrite, ('m4a',))
        except (ToolError, OSError) as e:
            raise Settled(f'the song is made but saving it failed ({e}); rerun with --session-url {session}')
        emit({**result, 'format': 'm4a', 'file': path, 'seconds': round(time.time() - t0)})


if __name__ == '__main__':
    run(main)
