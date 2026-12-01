"""Offline regression tests: no browser, no network, no Flow account.

    python3 -m unittest discover -s tests -v      (from the skill folder)

They pin down the parts that decide what gets paid for and what gets written to disk: price parsing, which
answer belongs to our submission, file saving, exit codes, redaction, argument checks. Fixtures are synthetic,
shaped like Flow's answers observed on 2026-11-26.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

os.environ['HAJIMI_BROWSER'] = 'opencli'  # the tests below mock OpenCLI's answers; the ego backend has its own tests
SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts')
sys.path.insert(0, SCRIPTS)
import _bridge as bridge  # noqa: E402
import _flowrpc as api  # noqa: E402
import flow  # noqa: E402
import music  # noqa: E402

_real_run = bridge.subprocess.run


def _no_browser(cmd, *a, **kw):
    if cmd and cmd[0] in ('opencli', 'ego-browser'):
        raise AssertionError(f'an offline test reached the browser: {" ".join(map(str, cmd[:3]))}')
    return _real_run(cmd, *a, **kw)


def setUpModule():  # nothing in this file may drive a real browser
    patcher = mock.patch.object(bridge.subprocess, 'run', side_effect=_no_browser)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)

MEDIA = '0f5e2c1a-1111-4222-8333-444455556666'
OTHER = '9a9a9a9a-aaaa-4bbb-8ccc-dddddddddddd'
PROJECT = '12345678-90ab-4cde-8f01-234567890abc'
FRAME_A = 'aaaaaaaa-1111-4222-8333-000000000001'
FRAME_B = 'bbbbbbbb-1111-4222-8333-000000000002'
SIGNED = f'https://flow-content.google/image/{MEDIA}?Expires=1&KeyName=k&Signature=abc'


def request_body(rpc, payload):
    """the f.req field of the form the Flow page posts to batchexecute (what the request watcher keeps)"""
    return json.dumps([[[rpc, json.dumps(payload), None, 'generic']]])


def answer(rpc, payload, error_code=3):
    """a batchexecute response carrying one RPC answer (payload=None gives the server's error frame)"""
    frame = ['wrb.fr', rpc, None if payload is None else json.dumps(payload), None, None,
             [error_code] if payload is None and error_code is not None else None, 'generic']
    line = json.dumps([frame])
    return f")]}}'\n\n{len(line)}\n{line}\n25\n[[\"e\",4,null,null,123]]\n"


def variant(key, *tiers):
    return [key, None, None, None, list(tiers)]


def priced(tier, credits):
    return [tier, [[None, credits]]]


def unusable(tier):
    return [tier, [None, []]]


def family(name, fid, variants):
    return {'name': name, 'family': fid, 'variants': [{'key': v[0], 'prices': api._prices(v)} for v in variants]}


class Prices(unittest.TestCase):
    def test_price_is_the_highest_over_every_plan_and_variant(self):
        fams = [family('Veo 3.1 - Lite', 'veo_3_1_lite', [
            variant('8s_720p', priced(1, 10), unusable(2)),
            variant('8s_1080p', priced(1, 10), priced(2, 15))])]
        fam, price = api.find_model(fams, 'veo 3.1 lite')
        self.assertEqual((fam['family'], price), ('veo_3_1_lite', 15))

    def test_free_model_costs_zero(self):
        fams = [family('🍌 Nano Banana Pro', 'nano_banana_pro', [variant('img', priced(1, 0), priced(2, 0))])]
        self.assertEqual(api.find_model(fams, 'Nano Banana Pro')[1], 0)

    def test_anything_unexpected_makes_the_price_unknown(self):
        bad_tiers = [
            [[1, [[None, '10']]]],            # price is a string
            [[1, [[None, -1]]]],              # negative
            [[True, [[None, 10]]]],           # tier is a bool
            [[1, [[None, 10], [None, 20]]]],  # two prices for one tier
            [[1, [[None, 10]]], [1, [[None, 20]]]],  # the same tier twice, disagreeing
            [],                               # no tiers at all
        ]
        for tiers in bad_tiers:
            with self.subTest(tiers=tiers):
                fams = [family('Veo 3.1 - Fast', 'veo_3_1_fast', [variant('v', *tiers)])]
                self.assertIsNone(api.find_model(fams, 'Veo 3.1 - Fast')[1])

    def test_a_variant_silent_about_a_plan_makes_the_price_unknown(self):
        fams = [family('Veo 3.1 - Lite', 'l', [variant('a', priced(1, 10), priced(2, 10)), variant('b', priced(1, 0))])]
        self.assertIsNone(api.find_model(fams, 'Veo 3.1 - Lite')[1])

    def test_one_bad_variant_spoils_the_family(self):
        fams = [family('Veo 3.1 - Fast', 'f', [variant('a', priced(1, 20)), ['b', None, None, None, 'junk']])]
        self.assertIsNone(api.find_model(fams, 'Veo 3.1 - Fast')[1])

    def test_no_usable_plan_means_no_price(self):
        fams = [family('Omni', 'o', [variant('a', unusable(1), unusable(2))])]
        self.assertIsNone(api.find_model(fams, 'Omni')[1])

    def test_unknown_model_lists_the_real_names(self):
        fams = [family('Veo 3.1 - Lite', 'l', [variant('a', priced(1, 10))])]
        with self.assertRaisesRegex(bridge.ToolError, 'Veo 3.1 - Lite'):
            api.find_model(fams, 'Veo 4')

    def test_name_must_match_exactly_after_normalising(self):
        fams = [family('Veo 3.1 - Lite', 'l', [variant('a', priced(1, 10))])]
        with self.assertRaises(bridge.ToolError):
            api.find_model(fams, 'Veo 3.1')


class Decode(unittest.TestCase):
    def test_reads_the_payload_of_the_right_rpc(self):
        self.assertEqual(api.decode(answer('nzlxg', [832, 1]), 'nzlxg'), [832, 1])

    def test_error_frame_and_missing_answer(self):
        with self.assertRaises(api.FlowRefused):
            api.decode(answer('nzlxg', None), 'nzlxg')
        with self.assertRaises(api.FlowApiError):
            api.decode(answer('nzlxg', None, error_code=None), 'nzlxg')
        with self.assertRaisesRegex(api.FlowApiError, 'not found'):
            api.decode(answer('as29s', []), 'nzlxg')
        with self.assertRaises(api.FlowApiError):
            api.decode('<html>500</html>', 'nzlxg')


class Claim(unittest.TestCase):
    PROMPT = '一只橘猫趴在窗台上晒太阳，水彩画风'

    def entry(self, rpc, prompt, text):
        payload = [['ctx', None], [[None, [prompt, None]], 'IMAGE']]
        return {'rpc': rpc, 'at': 1, 'req': request_body(rpc, payload), 'text': text}

    def test_chinese_prompt_is_matched_inside_the_json_in_json_body(self):
        e = self.entry('ogiZ0b', self.PROMPT, answer('ogiZ0b', [[MEDIA, 'wf', OTHER]]))
        self.assertEqual(api.claim([e], self.PROMPT, known={OTHER}), ('accepted', [MEDIA]))

    def test_whitespace_differences_do_not_matter(self):
        e = self.entry('ogiZ0b', 'a  red\nkite', answer('ogiZ0b', [MEDIA]))
        self.assertEqual(api.claim([e], 'a red kite', set()), ('accepted', [MEDIA]))

    def test_a_longer_prompt_containing_ours_is_not_ours(self):
        e = self.entry('ogiZ0b', 'a paper crane on a desk', answer('ogiZ0b', [MEDIA]))
        self.assertEqual(api.claim([e], 'a paper crane', set()), ('none', []))

    def test_read_only_rpcs_are_never_a_submission(self):
        e = self.entry('as29s', self.PROMPT, answer('as29s', [MEDIA]))
        self.assertEqual(api.claim([e], self.PROMPT, set()), ('none', []))

    def test_states(self):
        self.assertEqual(api.claim([self.entry('ogiZ0b', self.PROMPT, None)], self.PROMPT, set()), ('sent', []))
        self.assertEqual(api.claim([self.entry('ogiZ0b', self.PROMPT, answer('ogiZ0b', None))], self.PROMPT, set()),
                         ('rejected', []))
        for text in ('', '<html>502</html>', answer('ogiZ0b', None, error_code=None),
                     answer('ogiZ0b', [1]).replace('[1]', '{not json')):
            with self.subTest(text=text):
                self.assertEqual(api.claim([self.entry('ogiZ0b', self.PROMPT, text)], self.PROMPT, set()),
                                 ('lost', []))

    def test_two_requests_with_our_prompt_are_ambiguous(self):
        a = self.entry('ogiZ0b', self.PROMPT, answer('ogiZ0b', [MEDIA]))
        b = self.entry('ogiZ0b', self.PROMPT, answer('ogiZ0b', [OTHER]))
        self.assertEqual(api.claim([a, b], self.PROMPT, set()), ('ambiguous', []))

    def test_only_whole_uuid_strings_count_as_new_ids(self):
        e = self.entry('ogiZ0b', self.PROMPT, answer('ogiZ0b', [f'projects/x/{OTHER}', MEDIA]))
        self.assertEqual(api.claim([e], self.PROMPT, set()), ('accepted', [MEDIA]))

    def test_requests_must_carry_the_images_we_placed(self):
        payload = [[[None, None, [[OTHER, None, None, None, 1]]], [[[self.PROMPT]]]]]
        e = {'rpc': 'ogiZ0b', 'at': 1, 'req': request_body('ogiZ0b', payload), 'text': answer('ogiZ0b', [MEDIA])}
        self.assertEqual(api.claim([e], self.PROMPT, set(), needs=[OTHER]), ('accepted', [MEDIA]))
        self.assertEqual(api.claim([e], self.PROMPT, set(), needs=[OTHER, PROJECT]), ('unverified', []))
        self.assertEqual(api.claim([e], 'another prompt', set(), needs=[OTHER]), ('none', []))
        self.assertEqual(api.claim([e], self.PROMPT, set()), ('accepted', [MEDIA]))

    def test_garbage_request_bodies_are_ignored(self):
        e = {'rpc': 'ogiZ0b', 'at': 1, 'req': '[[', 'text': answer('ogiZ0b', [MEDIA])}
        self.assertEqual(api.claim([e], self.PROMPT, set()), ('none', []))


def media_answer(media_id=MEDIA, project=PROJECT, prompt='a red kite', url=SIGNED, size=366339, extra_url=None,
                 rewritten=None):
    """as29s: Flow keeps the rewritten prompt it used at [5][6][2][0][0] and the typed one at [5][6][2][0][2][0][0][0]"""
    head = [None] * 6 + [[None, None, [[rewritten or prompt, None, [[[prompt]]]]]]]
    head.append(size)
    z = [media_id, project, None, None, None, head, [url] if url else []]
    if extra_url:
        z.append([extra_url])
    return z


def upload_answer(media_id=MEDIA, project=PROJECT, size=655905):
    """as29s of an image the user uploaded (layout seen 2026-11-27): no generation part, so no prompt"""
    url = f'https://flow-content.google/image/{media_id}?Expires=1&Signature=abc'
    head = [[1795765510, 245861000], None, None, None, None, None, [None, None, None, None, 1], None, None, 1, url,
            None, None, size]
    return [media_id, project, 'cccccccc-1111-4222-8333-000000000003', None, None, head,
            [None, [None, None, None, url, 0, None, 'image/jpeg'], [896, 1200], None, None, [None, url]]]


class Media(unittest.TestCase):
    def test_an_uploaded_image_has_no_prompt(self):
        with mock.patch.object(api, 'rpc', return_value=upload_answer()):
            info = api.get_media(MEDIA)
        self.assertEqual((info['kind'], info['prompt'], info['size']), ('image', None, 655905))

    def get(self, z):
        with mock.patch.object(api, 'rpc', return_value=z):
            return api.get_media(MEDIA)

    def test_finished_image(self):
        self.assertEqual(self.get(media_answer(prompt='a  red\nkite')), {
            'media_id': MEDIA, 'project': PROJECT, 'kind': 'image', 'prompt': 'a red kite', 'size': 366339,
            'url': SIGNED})

    def test_the_typed_prompt_is_used_not_flows_rewrite(self):
        m = self.get(media_answer(prompt='一只橘猫趴在窗台上', rewritten='A ginger cat lying on a windowsill.'))
        self.assertEqual(m['prompt'], '一只橘猫趴在窗台上')

    def test_item_still_being_made(self):
        m = self.get(media_answer(url=None))
        self.assertEqual((m['kind'], m['url'], m['size']), (None, None, None))

    def test_refuses_ambiguous_or_incomplete_answers(self):
        two = media_answer(extra_url=f'https://flow-content.google/video/{MEDIA}?Expires=2')
        for z in (two, media_answer(size=None), media_answer(size=True), media_answer(media_id=OTHER), [MEDIA]):
            with self.subTest(z=str(z)[:60]):
                with self.assertRaises(api.FlowApiError):
                    self.get(z)

    def test_a_url_inside_the_prompt_is_not_the_file(self):
        m = self.get(media_answer(prompt=SIGNED, url=None))
        self.assertIsNone(m['url'])

    def test_bad_ids_never_reach_the_page(self):
        with mock.patch.object(api, 'rpc') as rpc:
            with self.assertRaises(api.FlowApiError):
                api.get_media('../../etc')
            rpc.assert_not_called()

    def test_project_listing_is_newest_first(self):
        rows = [['wf1', None, None, ['t1', [100, 0], None, None, OTHER, 'u'], PROJECT],
                ['wf2', None, None, ['t2', [200, 0], None, None, MEDIA, 'u'], PROJECT]]
        with mock.patch.object(api, 'rpc', return_value=[None, rows]):
            self.assertEqual([m['media_id'] for m in api.list_media(PROJECT)], [MEDIA, OTHER])
        with mock.patch.object(api, 'rpc', return_value=[None, [['wf', None, None, ['t', 'x']]]]):
            with self.assertRaises(api.FlowApiError):
                api.list_media(PROJECT)


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.d = self.dir.name
        self.src = os.path.join(self.d, 'src.jpg')
        with open(self.src, 'wb') as f:
            f.write(b'\xff\xd8\xff' + b'new' * 10)

    def tearDown(self):
        self.dir.cleanup()

    def path(self, name, content=None):
        p = os.path.join(self.d, name)
        if content is not None:
            with open(p, 'wb') as f:
                f.write(content)
        return p

    def read(self, p):
        with open(p, 'rb') as f:
            return f.read()

    def test_never_replaces_without_overwrite_and_keeps_the_source(self):
        dst = self.path('out.jpg', b'old')
        with self.assertRaises(bridge.ToolError):
            bridge.save(self.src, dst, overwrite=False)
        self.assertEqual(self.read(dst), b'old')
        self.assertTrue(os.path.exists(self.src))

    def test_overwrite_replaces(self):
        dst = self.path('out.jpg', b'old')
        bridge.save(self.src, dst, overwrite=True)
        self.assertEqual(self.read(dst), self.read(self.src))

    def test_overwrite_keeps_a_private_file_private(self):
        dst = self.path('private.jpg', b'old')
        os.chmod(dst, 0o600)
        old_umask = os.umask(0o022)
        try:
            bridge.save(self.src, dst, overwrite=True)
        finally:
            os.umask(old_umask)
        self.assertEqual(os.stat(dst).st_mode & 0o777, 0o600)

    def test_dangling_symlink_is_kept(self):
        dst = self.path('link.jpg')
        os.symlink(os.path.join(self.d, 'nowhere'), dst)
        with self.assertRaises(bridge.ToolError):
            bridge.check_output(dst, False, ('.jpg',))
        with self.assertRaises(bridge.ToolError):
            bridge.save(self.src, dst, overwrite=False)
        self.assertTrue(os.path.islink(dst))

    def test_filesystem_without_hard_links_fails_cleanly(self):
        dst = self.path('out.jpg')
        with mock.patch.object(bridge.os, 'link', side_effect=PermissionError('no links')):
            with self.assertRaisesRegex(bridge.ToolError, 'hard links'):
                bridge.save(self.src, dst, overwrite=False)
        self.assertFalse(os.path.lexists(dst))
        self.assertEqual([n for n in os.listdir(self.d) if n.startswith('.hajimi-')], [])

    def test_saving_a_file_onto_itself(self):
        self.assertEqual(bridge.save(self.src, self.src, overwrite=False), self.src)
        self.assertTrue(os.path.exists(self.src))

    def test_output_checks(self):
        with self.assertRaises(bridge.ToolError):
            bridge.check_output(self.path('x.png'), False, ('.mp4',))
        with self.assertRaises(bridge.ToolError):
            bridge.check_output(self.d, False, ('.jpg',))
        with self.assertRaises(bridge.ToolError):
            bridge.check_output(os.path.join(self.d, 'missing', 'x.jpg'), False, ('.jpg',))
        self.assertEqual(bridge.check_output(self.src, True, ('.jpg',)), self.src)

    def test_format_comes_from_the_bytes_not_the_name(self):
        cases = {b'\xff\xd8\xff\xe0': 'jpeg', b'\x89PNG\r\n\x1a\n': 'png', b'RIFF\0\0\0\0WEBP': 'webp',
                 b'RIFF\0\0\0\0WAVE': 'wav', b'\0\0\0\x20ftypisom': 'mp4', b'\0\0\0\x20ftypM4A ': 'm4a',
                 b'<html>': None}
        for head, fmt in cases.items():
            with self.subTest(fmt=fmt):
                self.assertEqual(bridge.sniff(self.path('f.bin', head + b'\0' * 16)), fmt)
        png = self.path('p.bin', b'\x89PNG\r\n\x1a\n' + b'\0' * 16)
        with self.assertRaisesRegex(bridge.ToolError, '.png'):
            bridge.check_format(png, '/x/out.jpg', ('jpeg', 'png'))


class Output(unittest.TestCase):
    def test_redaction(self):
        text = (f'user me.name+x@gmail.com got {SIGNED} with token {"A" * 48}')
        out = bridge.redact(text)
        self.assertNotIn('gmail', out)
        self.assertNotIn('Signature', out)
        self.assertNotIn('A' * 48, out)
        self.assertIn(f'https://flow-content.google/image/{MEDIA}?<redacted>', out)

    def test_result_line_drops_email_addresses(self):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            bridge.emit({'ok': True, 'title': f'Song for me@example.com {SIGNED}', 'file': '/x/me@example.com.mp4'})
        self.assertEqual(json.loads(out.getvalue()), {
            'ok': True, 'title': f'Song for <email> https://flow-content.google/image/{MEDIA}?<redacted>',
            'file': '/x/me@example.com.mp4'})  # paths stay exact: agents open them

    def test_opencli_errors_keep_only_the_code(self):
        env = json.dumps({'ok': False, 'error': {'code': 'selector_not_found', 'message': 'page text: me@x.com tok'}})
        done = subprocess.CompletedProcess([], 1, stdout=env, stderr='')
        with mock.patch.object(bridge.subprocess, 'run', return_value=done):
            with self.assertRaises(bridge.BridgeError) as cm:
                bridge.ob('click', '#x')
        self.assertEqual(cm.exception.code, 'selector_not_found')
        self.assertNotIn('page text', str(cm.exception))

    def ego_answer(self, answer, stderr='', rc=0):
        """a fake `ego-browser nodejs` run: writes `answer` where _ego.mjs would (the out path is in the script)"""
        def run(cmd, *a, **kw):
            self.assertEqual(cmd, ['ego-browser', 'nodejs'])
            req = json.loads(kw['input'].split('await main(', 1)[1].rsplit(', { taskSpace', 1)[0])
            with open(req['out'], 'w') as f:
                f.write(answer if isinstance(answer, str) else json.dumps(answer))
            self.requests.append(req)
            return subprocess.CompletedProcess(cmd, rc, stdout='', stderr=stderr)
        self.requests = []
        self.cache = tempfile.mkdtemp()
        return mock.patch.multiple(bridge, EGO=True, BACKEND='ego', _PKG='/opencli', _SWEPT=False, CACHE=self.cache), \
            mock.patch.object(bridge.subprocess, 'run', side_effect=run)

    def test_ego_answers_like_opencli(self):
        a, b = self.ego_answer({'ok': True, 'data': 'visible'})
        with a, b:
            self.assertEqual(bridge.evaljs('document.visibilityState'), 'visible')
            bridge.ob('click', '#x', '--nth', 2)
        self.assertEqual(self.requests[0]['args'], ['eval', 'document.visibilityState'])
        self.assertEqual(self.requests[1]['args'], ['click', '#x', '--nth', '2'])
        self.assertTrue(self.requests[0]['state'].endswith('.ego-space.json'))

    def test_ego_failing_exit_is_not_trusted(self):
        a, b = self.ego_answer({'ok': True, 'data': 'Pressed: Enter'}, rc=1)
        with a, b, self.assertRaises(bridge.BridgeError) as cm:
            bridge.ob('keys', 'Enter')
        self.assertEqual(cm.exception.code, 'exit')

    def stale_session(self, name, space_id):
        state = os.path.join(self.cache, f'{name}.ego-space.json')
        with open(state, 'w') as f:
            json.dump({'spaceId': space_id}, f)
        old = __import__('time').time() - bridge.IDLE_SECONDS - 60
        os.utime(state, (old, old))
        return state

    def test_ego_idle_sessions_are_closed_once_per_command(self):
        a, b = self.ego_answer({'ok': True, 'data': 'closed'})
        with a, b:
            state = self.stale_session('old-session', 41)
            bridge.ob('get', 'url')
            bridge.ob('get', 'url')
        self.assertEqual([r['args'] for r in self.requests], [['close-space', '41'], ['get', 'url'], ['get', 'url']])
        self.assertFalse(os.path.exists(state))

    def test_ego_busy_session_is_never_closed(self):
        import fcntl
        a, b = self.ego_answer({'ok': True, 'data': 'closed'})
        with a, b:
            state = self.stale_session('busy', 42)
            with open(os.path.join(self.cache, 'busy.lock'), 'a+') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # that session is running a command
                bridge.ob('get', 'url')
        self.assertEqual([r['args'] for r in self.requests], [['get', 'url']])
        self.assertTrue(os.path.exists(state))

    def test_ego_errors_keep_only_the_code(self):
        a, b = self.ego_answer({'ok': False, 'error': {'code': 'selector_not_found', 'message': 'page text: me@x.com'}})
        with a, b, self.assertRaises(bridge.BridgeError) as cm:
            bridge.ob('click', '#x')
        self.assertEqual(cm.exception.code, 'selector_not_found')
        self.assertNotIn('page text', str(cm.exception))

    def test_ego_refusal_before_the_script_ran(self):
        a, b = self.ego_answer('', stderr='EGO_PROFILE_MISMATCH: page text me@x.com', rc=1)
        with a, b, self.assertRaises(bridge.BridgeError) as cm:
            bridge.ob('get', 'url')
        self.assertEqual(cm.exception.code, 'EGO_PROFILE_MISMATCH')
        self.assertNotIn('me@x.com', str(cm.exception))

    def test_ego_download_must_match_and_be_the_right_type(self):
        folder = tempfile.mkdtemp()
        png = os.path.join(folder, 'a.png')
        with open(png, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + b'0' * 8)
        a, b = self.ego_answer({'ok': True, 'data': {'filename': png, 'suggested': 'other-name.png', 'state': 'complete'}})
        with a, b, self.assertRaises(bridge.ToolError):
            bridge.click_download('.item', 0, 'abc12345', ('png',))
        self.assertFalse(os.path.exists(png))  # an unexpected download is not left behind
        with open(png, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + b'0' * 8)
        a, b = self.ego_answer({'ok': True, 'data': {'filename': png, 'suggested': 'abc12345-x.png', 'state': 'complete'}})
        with a, b:
            self.assertEqual(bridge.click_download('.item', 0, 'abc12345', ('png',)), png)
        self.assertEqual(self.requests[0]['args'][:2], ['click-download', '.item'])

    def test_opencli_envelope_with_update_notice(self):
        env = bridge._envelope('{"ok":true,"data":"visible"}\n\n  Update available: v2.0.0 -> v2.0.3\n')
        self.assertEqual(env, {'ok': True, 'data': 'visible'})
        self.assertIsNone(bridge._envelope('Error: daemon not running'))

    def exit_code(self, exc, submitted=False):
        def main():
            if submitted:
                bridge.mark_submitted()
            raise exc
        err = io.StringIO()
        with mock.patch.object(bridge, '_submitted', False), redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                bridge.run(main)
        return cm.exception.code, err.getvalue()

    def test_exit_codes(self):
        self.assertEqual(self.exit_code(bridge.ToolError('x'))[0], 1)
        self.assertEqual(self.exit_code(bridge.ToolError('x'), submitted=True)[0], 3)
        self.assertEqual(self.exit_code(bridge.SubmitUnknown('x'))[0], 3)
        self.assertEqual(self.exit_code(bridge.Settled('x'), submitted=True)[0], 1)
        self.assertEqual(self.exit_code(KeyboardInterrupt())[0], 130)

    def test_bugs_never_print_page_data(self):
        code, err = self.exit_code(KeyError('secret page data'), submitted=True)
        self.assertEqual(code, 3)
        self.assertNotIn('secret', err)
        self.assertIn('KeyError', err)


class Generate(unittest.TestCase):
    """flow.generate() with only the browser replaced: the real setup check, claim() and await_item() run"""
    LITE = family('Veo 3.1 - Lite', 'veo_3_1_lite', [variant('8s', priced(1, 10), priced(2, 10))])
    PROMPT = 'slow push-in on a desk, no text'
    VIDEO = {'media_id': MEDIA, 'project': PROJECT, 'kind': 'video', 'prompt': PROMPT, 'size': 9,
             'url': 'https://flow-content.google/video/x?s'}

    def request(self, payload_answer, prompt=None):
        return {'rpc': 'genVid', 'at': 10, 'req': request_body('genVid', [[None, [prompt or self.PROMPT]]]),
                'text': payload_answer}

    def run_generate(self, fams, max_credits=10, traffic=None, media=None, settings=None, out='/x.mp4', timeout=600,
                     images=(), leftover=None, hidden=0):
        """traffic: what the page has sent after Enter, as one list per look (the last one repeats);
        hidden: how many visibility checks find the page hidden"""
        self.submits, self.reloads, self.looks, self.hidden, self.windows = 0, 0, 0, hidden, []
        self.uploads, self.placed_names, self.project = [], [], []
        self.box = dict(leftover or {'refs': 0, 'start': False, 'end': False, 'busy': False})
        stored = dict(settings or {})
        traffic = traffic or [[self.request(answer('genVid', [[MEDIA, 'workflow']]))]]

        def chip():
            icon = {v: flow.ICON[k] for k, v in api.ASPECTS.items()}[stored.get('aspectRatio')]
            return f'视频 · 720p · 8 秒 {icon} x1' if stored.get('mode') == 'VIDEO_FRAMES' else f'Nano {icon} x1'

        def reload_page():
            self.reloads += 1

        def submit(prompt, still_ok):
            still_ok()
            self.submits += 1

        def upload(path, slot, stored, check, where):
            self.assertEqual(where, f'/project/{PROJECT}')
            check()
            self.uploads.append(slot)
            name = f'hajimi-{slot}-{len(self.uploads)}.jpg'
            self.project.append({'media_id': [FRAME_A, FRAME_B][len(self.uploads) - 1], 'created': 0, 'title': name})
            return name, stored(name)  # the real flow.upload_images() check against the project list

        def place(name, slot):
            self.placed_names.append(name)
            if slot == 'ref':
                self.box['refs'] += 1
            else:
                self.box[slot] = True

        def evaljs(js):
            if 'location.href' in js:
                return f'https://flow.google.com/project/{PROJECT}'
            self.hidden -= 1
            return 'hidden' if self.hidden >= 0 else 'visible'

        def tapped(since):
            self.looks += 1
            return [e for e in traffic[min(self.looks, len(traffic)) - 1] if e['at'] >= since]

        patches = [
            mock.patch.object(flow, 'require_curl'),
            mock.patch.object(flow, 'session_lock', mock.MagicMock()),
            mock.patch.object(flow, 'open_project', return_value=PROJECT),
            mock.patch.object(flow, 'reload_page', side_effect=reload_page),
            mock.patch.object(flow, 'balance', side_effect=lambda: 90 if self.submits else 100),
            mock.patch.object(flow, 'evaljs', side_effect=evaljs),
            mock.patch.object(flow, 'emit'),
            mock.patch.object(flow, 'log'),
            mock.patch.object(bridge, 'log'),
            mock.patch.object(flow.time, 'sleep'),
            mock.patch.object(flow.ui, 'chip', side_effect=chip),
            mock.patch.object(flow.ui, 'submit', side_effect=submit),
            mock.patch.object(flow.ui, 'placed', side_effect=lambda: dict(self.box)),
            mock.patch.object(flow.ui, 'upload', side_effect=upload),
            mock.patch.object(flow.ui, 'place', side_effect=place),
            mock.patch.object(flow, 'download_url', return_value=('/x.mp4', 'mp4')),
            mock.patch.object(api, 'catalog', return_value=fams),
            mock.patch.object(api, 'read_settings', side_effect=lambda: dict(stored)),
            mock.patch.object(api, 'write_settings', side_effect=stored.update),
            mock.patch.object(api, 'install_tap'),
            mock.patch.object(api, 'clear_tap'),
            mock.patch.object(api, 'list_media', side_effect=lambda pid: list(self.project)),
            mock.patch.object(api, 'page_now_ms', return_value=5),
            mock.patch.object(api, 'tapped', side_effect=tapped),
            mock.patch.object(api, 'get_media', side_effect=lambda i: dict(media or self.VIDEO, media_id=i)),
        ]
        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)
        flow.generate('video', self.PROMPT, out, '9:16', 'Veo 3.1 - Lite', max_credits, timeout, False, list(images))
        return flow.emit.call_args[0][0]

    def test_success(self):
        out = self.run_generate([self.LITE])
        self.assertEqual(self.submits, 1)
        self.assertEqual((out['media_id'], out['price_cap'], out['credits_spent']), (MEDIA, 10, 10))
        api.clear_tap.assert_called_once()

    def test_frames_are_uploaded_placed_and_required_in_the_request(self):
        # the answer names the frames too; they are project items already, so only the new video is ours
        req = {'rpc': 'genVid', 'at': 10, 'text': answer('genVid', [[FRAME_A, FRAME_B, MEDIA]]),
               'req': request_body('genVid', [[None, [self.PROMPT]], [[FRAME_A], [FRAME_B]]])}
        out = self.run_generate([self.LITE], images=[('start', '/a.jpg'), ('end', '/b.jpg')], traffic=[[req]])
        self.assertEqual(self.uploads, ['start', 'end'])
        self.assertEqual(self.placed_names, ['hajimi-start-1.jpg', 'hajimi-end-2.jpg'])
        self.assertEqual(out['media_id'], MEDIA)
        self.assertEqual(out['inputs'], [{'slot': 'start', 'media_id': FRAME_A}, {'slot': 'end', 'media_id': FRAME_B}])
        self.assertGreaterEqual(self.reloads, 2)  # after the uploads too: Flow refuses a page it finds modified

    def test_a_request_without_our_frames_is_reported_at_once(self):
        req = self.request(answer('genVid', [[MEDIA]]))  # our prompt, but no frame ids in it
        with self.assertRaises(bridge.SubmitUnknown) as cm:
            self.run_generate([self.LITE], images=[('start', '/a.jpg')], traffic=[[req]])
        self.assertIn('uploaded images cannot be found', str(cm.exception))
        self.assertNotIn(MEDIA, str(cm.exception))
        flow.download_url.assert_not_called()

    def test_a_page_hidden_at_the_last_check_is_never_submitted(self):
        with self.assertRaises(bridge.PageHidden) as cm:
            self.run_generate([self.LITE], hidden=99)
        self.assertEqual(self.submits, 0)
        self.assertIn('safe to run again', str(cm.exception))

    def test_never_submits_when_the_box_holds_other_images(self):
        with self.assertRaises(bridge.ToolError) as cm:
            self.run_generate([self.LITE], leftover={'refs': 0, 'start': True, 'end': False, 'busy': False})
        self.assertNotIsInstance(cm.exception, bridge.SubmitUnknown)
        self.assertEqual(self.submits, 0)

    def test_video_settings_are_always_reloaded(self):
        want = api.wanted_settings('video', '9:16', 'veo_3_1_lite')
        self.run_generate([self.LITE], settings=want)  # already "right" in storage: the tab may still lag behind
        self.assertEqual(self.reloads, 1)

    def test_never_submits_when_the_price_is_unknown_or_too_high(self):
        broken = family('Veo 3.1 - Lite', 'veo_3_1_lite', [variant('8s', [1, 'junk'])])
        for fams, cap in (([broken], 100), ([self.LITE], 9)):
            with self.subTest(cap=cap):
                with self.assertRaises(bridge.ToolError):
                    self.run_generate(fams, max_credits=cap)
                self.assertEqual(self.submits, 0)
                mock.patch.stopall()

    def test_requests_from_before_enter_are_not_ours(self):
        old = dict(self.request(answer('genVid', [[OTHER]])), at=1)
        out = self.run_generate([self.LITE], traffic=[[old, self.request(answer('genVid', [[MEDIA]]))]])
        self.assertEqual(out['media_id'], MEDIA)

    def test_a_late_second_request_with_our_prompt_downloads_nothing(self):
        ours = self.request(answer('genVid', [[MEDIA]]))
        late = self.request(answer('genVid', [[OTHER]]))
        with self.assertRaises(bridge.SubmitUnknown):
            self.run_generate([self.LITE], traffic=[[ours], [ours, late]])
        flow.download_url.assert_not_called()

    def test_someone_elses_item_is_not_taken(self):
        with self.assertRaises(bridge.SubmitUnknown):
            self.run_generate([self.LITE], media=dict(self.VIDEO, prompt='someone else'))
        flow.download_url.assert_not_called()

    def run_cli(self, **kw):
        """run_generate through bridge.run(), like the command line: (exit code, stderr)"""
        err = io.StringIO()
        with mock.patch.object(bridge, '_submitted', False), redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                bridge.run(lambda: self.run_generate([self.LITE], **kw))
        return cm.exception.code, err.getvalue()

    def test_recovery_hint_names_the_item_not_the_path(self):
        # paths can contain anything (spaces, long hashes that redaction would mangle): the hint never repeats them
        out = '/tmp/my clip --overwrite ' + 'a' * 48 + '.mp4'
        code, err = self.run_cli(media=dict(self.VIDEO, url=None, size=None), out=out, timeout=0.01)
        self.assertEqual(code, 3)
        self.assertIn(f'--media-id {MEDIA} -o <the same file>', err)
        self.assertNotIn('my clip', err)
        flow.download_url.assert_not_called()

    def test_no_recovery_id_unless_the_claim_still_holds(self):
        ours = self.request(answer('genVid', [[MEDIA]]))
        late = self.request(answer('genVid', [[OTHER]]))
        code, err = self.run_cli(media=dict(self.VIDEO, url=None, size=None), timeout=0.01,
                                 traffic=[[ours], [ours, late]])
        self.assertEqual(code, 3)
        self.assertNotIn(MEDIA, err)  # the unconfirmed id appears nowhere: not in the hint, not in progress lines
        self.assertFalse([c for c in flow.log.call_args_list if MEDIA in str(c)])
        self.assertIn('by --media-id', err)

    def test_a_request_whose_body_never_arrives_blocks_saving(self):
        ours = self.request(answer('genVid', [[MEDIA]]))
        unread = dict(self.request(None), req=None)
        with mock.patch.object(flow, 'Deadline', side_effect=lambda s: bridge.Deadline(min(s, 0.05))):
            code, err = self.run_cli(traffic=[[ours], [ours, unread]])
        self.assertEqual(code, 3)
        self.assertIn('could not be read', err)
        flow.download_url.assert_not_called()

    def test_error_answers_are_never_reported_as_settled(self):
        for code in (3, 0, None):
            with self.subTest(code=code):
                with self.assertRaises(bridge.SubmitUnknown):
                    self.run_generate([self.LITE], traffic=[[self.request(answer('genVid', None, error_code=code))]])
                self.assertEqual(self.submits, 1)
                mock.patch.stopall()


class Chip(unittest.TestCase):
    def check(self, chip, kind='image', model='Nano Banana Pro', aspect='3:4'):
        want = api.wanted_settings(kind, aspect, 'fam')
        with mock.patch.object(api, 'read_settings', return_value=dict(want)), \
                mock.patch.object(flow.ui, 'chip', return_value=chip):
            return flow.setup_ok(kind, aspect, model, want)

    def test_image_chip_must_name_exactly_this_model(self):
        self.assertTrue(self.check('🍌 Nano Banana Pro crop_portrait x1'))
        self.assertFalse(self.check('🍌 Nano Banana Pro crop_portrait x1', model='Nano Banana'))
        self.assertFalse(self.check('🍌 Nano Banana Pro crop_portrait x2'))
        self.assertFalse(self.check('🍌 Nano Banana Pro crop_9_16 x1'))

    def test_video_chip(self):
        self.assertTrue(self.check('视频 · 720p · 8 秒 crop_9_16 x1', 'video', 'Veo 3.1 - Lite', '9:16'))
        self.assertTrue(self.check('Video · 720p · 8s crop_16_9 x1', 'video', 'Veo 3.1 - Lite', '16:9'))
        self.assertFalse(self.check('🍌 Nano Banana Pro crop_9_16 x1', 'video', 'Veo 3.1 - Lite', '9:16'))


class MusicArguments(unittest.TestCase):
    def music(self, *args):
        env = {**os.environ, 'FLOW_SESSION': 'hajimi-offline-test', 'PATH': '/usr/bin:/bin'}
        with tempfile.TemporaryDirectory() as d:
            return subprocess.run([sys.executable, os.path.join(SCRIPTS, 'music.py'), *args], capture_output=True,
                                  text=True, env=env, cwd=d, timeout=30)

    def test_recovery_never_sends_again(self):
        url = 'https://www.flowmusic.app/session/dddddddd-1111-4222-8333-000000000004'
        for args in (['calm piano', '--session-url', '', '-o', 's.m4a'],    # empty url + prompt: must not send
                     ['calm piano', '--session-url', url, '-o', 's.m4a'],
                     ['--session-url', '', '-o', 's.m4a'],
                     ['--session-url', url + '\n', '-o', 's.m4a'],
                     ['-o', 's.m4a'],
                     ['calm piano', '-o', 's.wav']):
            with self.subTest(args=args):
                p = self.music(*args)
                self.assertEqual(p.returncode, 2 if '.wav' not in args[-1] else 1, p.stderr)


class UploadTrap(unittest.TestCase):
    def test_the_trap_is_removed_even_when_installing_it_times_out(self):
        calls = []

        def evaljs(js, timeout=30):
            calls.append(js)
            if 'HTMLElement.prototype.click' in js:  # the trap (installed together with the upload click)
                raise bridge.BridgeError('timeout', '`eval` did not answer')
            return 'ok'

        with tempfile.TemporaryDirectory() as d:
            img = os.path.join(d, 'a.jpg')
            with open(img, 'wb') as f:
                f.write(b'\xff\xd8\xff\xe0' + b'0' * 16)
            with mock.patch.object(flow.ui, 'evaljs', side_effect=evaljs), \
                    mock.patch.object(flow.ui, 'need_visible'), \
                    mock.patch.object(flow.ui, '_open_picker'), \
                    mock.patch.object(flow.ui.tempfile, 'mkdtemp', return_value=os.path.join(d, 'up')) as mk:
                os.mkdir(mk.return_value)
                with self.assertRaises(bridge.BridgeError):
                    flow.ui.upload(img, 'start', stored=lambda name: None)
            self.assertEqual(calls[-1], flow.ui.UNTRAP_JS)
            self.assertFalse(os.path.exists(mk.return_value))  # the copy is gone too

    def run_upload(self, evaljs, stored, ob=None):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(d, ignore_errors=True))
        img = os.path.join(d, 'a.jpg')
        with open(img, 'wb') as f:
            f.write(b'\xff\xd8\xff\xe0' + b'0' * 16)
        up = os.path.join(d, 'up')
        os.mkdir(up)
        with mock.patch.object(flow.ui, 'evaljs', side_effect=evaljs), \
                mock.patch.object(flow.ui, 'need_visible'), \
                mock.patch.object(flow.ui, '_open_picker'), mock.patch.object(flow.ui, 'ob', ob or mock.MagicMock()), \
                mock.patch.object(flow.ui, '_option', return_value=0), mock.patch.object(flow.ui.time, 'sleep'), \
                mock.patch.object(flow.ui.tempfile, 'mkdtemp', return_value=up):
            try:
                return flow.ui.upload(img, 'ref', stored=stored, seconds=0)
            finally:
                self.assertFalse(os.path.exists(up))  # the temporary copy never outlives upload()

    def test_a_failing_cleanup_does_not_hide_the_first_error(self):
        def evaljs(js, timeout=30):
            raise bridge.BridgeError('timeout', 'first' if 'HTMLElement.prototype.click' in js else 'cleanup')
        with self.assertRaises(bridge.BridgeError) as cm:
            self.run_upload(evaljs, stored=lambda name: None)
        self.assertIn('first', str(cm.exception))

    def test_an_upload_flow_never_stores_fails_and_cleans_up(self):
        with self.assertRaises(bridge.ToolError) as cm:
            self.run_upload(lambda js, timeout=30: 'ok', stored=lambda name: None)
        self.assertIn('did not store', str(cm.exception))


class OpenProject(unittest.TestCase):
    URL = f'https://flow.google.com/project/{PROJECT}'

    def run_open(self, here, env, lands=None):
        """here: where the tab is at the start; lands: where it ends up whatever we open (default: what we open)"""
        where = {'url': here}

        def go(*args):
            if args[0] == 'open':
                where['url'] = lands or args[1]
        ob = mock.MagicMock(side_effect=go)
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(flow, 'ob', ob), \
                mock.patch.object(flow, 'current_url', return_value=here), mock.patch.object(flow, 'wait_prompt_bar'), \
                mock.patch.object(flow, 'evaljs', side_effect=lambda js: where['url']):
            if 'FLOW_PROJECT' not in env:
                os.environ.pop('FLOW_PROJECT', None)
            pid = flow.open_project()
        self.assertEqual(pid, PROJECT)
        return [c.args for c in ob.call_args_list]

    def test_a_tab_already_on_the_project_is_not_opened_again(self):
        self.assertEqual(self.run_open(self.URL + '?x=1', {'FLOW_PROJECT': self.URL}), [])
        self.assertEqual(self.run_open(self.URL, {}), [])

    def test_an_explicit_query_must_match_exactly(self):
        self.assertEqual(self.run_open(self.URL + '?hl=zh', {'FLOW_PROJECT': self.URL + '?hl=en'}),
                         [('open', self.URL + '?hl=en')])
        self.assertEqual(self.run_open(self.URL + '?hl=en', {'FLOW_PROJECT': self.URL + '?hl=en'}), [])
        with self.assertRaises(bridge.ToolError):  # Flow sent the tab elsewhere: the given parameters are gone
            self.run_open('about:blank', {'FLOW_PROJECT': self.URL + '?hl=en'}, lands=self.URL + '?hl=zh')

    def test_an_explicit_project_must_be_where_the_tab_ends_up(self):
        other = 'https://flow.google.com/project/00000000-0000-0000-0000-000000000000'
        with self.assertRaises(bridge.ToolError) as cm:
            self.run_open('about:blank', {'FLOW_PROJECT': other}, lands=self.URL)  # lands on PROJECT, not `other`
        self.assertIn('not on FLOW_PROJECT', str(cm.exception))

    def test_a_blank_or_other_tab_is_navigated(self):
        self.assertEqual(self.run_open('about:blank', {'FLOW_PROJECT': self.URL}), [('open', self.URL)])
        other = 'https://flow.google.com/project/00000000-0000-0000-0000-000000000000'
        self.assertEqual(self.run_open(other, {'FLOW_PROJECT': self.URL}), [('open', self.URL)])


class NeedVisible(unittest.TestCase):
    def run_wait(self, looks):
        seen = iter(looks)
        with mock.patch.object(bridge, 'ensure_visible', return_value=False), mock.patch.object(bridge, 'log'), \
                mock.patch.object(bridge.time, 'sleep'), mock.patch.object(bridge, 'ob') as ob, \
                mock.patch.object(bridge, 'evaljs', side_effect=lambda js: next(seen)):
            try:
                bridge.need_visible('not submitted', seconds=3600)
            finally:
                self.assertFalse([c for c in ob.call_args_list if c.args[:1] in (('open',), ('close',))])

    def test_waits_for_the_page_to_be_shown_without_reopening_it(self):
        self.run_wait(['hidden', 'hidden', 'visible'])

    def test_gives_up_after_the_wait(self):
        with mock.patch.object(bridge.time, 'time', side_effect=[0, 1, 4000]):
            with self.assertRaises(bridge.PageHidden):
                self.run_wait(['hidden'] * 5)


class SubmitAfterWait(unittest.TestCase):
    def test_a_prompt_edited_while_waiting_is_never_submitted(self):
        box = {'text': ''}
        keys = []

        def ob(*args):
            if args[0] == 'type':
                box['text'] = args[2]
            if args[0] == 'keys':
                keys.append(args[1])

        def evaljs(js):
            return 'ready' if 'disabled' in js else box['text']

        def need_visible(what):  # someone edits the box while the script waits for the window
            box['text'] = 'something else'

        with mock.patch.object(flow.ui, 'ob', side_effect=ob), mock.patch.object(flow.ui, 'evaljs', side_effect=evaljs), \
                mock.patch.object(flow.ui, 'need_visible', side_effect=need_visible), \
                mock.patch.object(flow.ui.time, 'sleep'), mock.patch.object(flow.ui, 'mark_submitted') as marked:
            with self.assertRaises(bridge.ToolError) as cm:
                flow.ui.submit('calm sea at dawn', still_ok=lambda: None)
        self.assertIn('no longer holds the prompt', str(cm.exception))
        self.assertEqual(keys, [])
        marked.assert_not_called()


class SubmitLastLook(unittest.TestCase):
    URL = f'https://flow.google.com/project/{PROJECT}'

    def run_submit(self, still_ok):
        self.box, self.keys = {'text': '', 'url': self.URL}, []

        def ob(*args):
            if args[0] == 'type':
                self.box['text'] = args[2]
            if args[0] == 'keys':
                self.keys.append(args[1])

        def evaljs(js):
            if 'JSON.stringify' in js:
                return json.dumps([self.box['url'], self.box['text'], self.box.get('focused', True),
                                   self.box.get('vis', 'visible')])
            if 'location.href' in js:
                return self.box['url']
            return 'ready' if 'disabled' in js else self.box['text']

        with mock.patch.object(flow.ui, 'ob', side_effect=ob), mock.patch.object(flow.ui, 'evaljs', side_effect=evaljs), \
                mock.patch.object(flow.ui, 'need_visible'), mock.patch.object(flow.ui.time, 'sleep'), \
                mock.patch.object(flow.ui, 'mark_submitted'):
            flow.ui.submit('calm sea at dawn', still_ok=still_ok)

    def test_submits_once_when_everything_holds(self):
        self.run_submit(lambda: None)
        self.assertEqual(self.keys, ['Enter'])

    def test_an_edit_after_the_checks_is_caught_by_the_last_look(self):
        for change in ({'text': 'calm sea at dusk'}, {'url': self.URL + '?other'}, {'focused': False},
                       {'vis': 'hidden'}):
            with self.subTest(change=change):
                with self.assertRaises(bridge.ToolError):
                    self.run_submit(lambda: self.box.update(change))
                self.assertEqual(self.keys, [])


class UploadCheck(unittest.TestCase):
    def test_nothing_is_handed_over_when_the_tab_left_the_project(self):
        calls = []

        def ob(*args):
            calls.append(args[0])

        def check():
            raise bridge.ToolError('the tab left the Flow project before uploading')
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(d, ignore_errors=True))
        img = os.path.join(d, 'a.jpg')
        with open(img, 'wb') as f:
            f.write(b'\xff\xd8\xff\xe0' + b'0' * 16)
        for evaljs, chk in ((lambda js, timeout=30: 'ok', check), (lambda js, timeout=30: 'moved', lambda: None)):
            with self.subTest(by='check' if chk is check else 'page'):
                calls.clear()
                with mock.patch.object(flow.ui, 'evaljs', side_effect=evaljs), mock.patch.object(flow.ui, 'ob', side_effect=ob), \
                        mock.patch.object(flow.ui, '_open_picker'):
                    with self.assertRaises(bridge.ToolError) as cm:
                        flow.ui.upload(img, 'ref', stored=lambda n: None, check=chk, where='/project/x')
                self.assertIn('left the Flow project', str(cm.exception))
                self.assertNotIn('upload', calls)


class MusicLastLook(unittest.TestCase):
    PROMPT = 'calm piano'

    def run_prepare(self, looks):
        seen = iter(looks)
        clicks = []
        with mock.patch.object(music, 'current_url', return_value=music.HOME), mock.patch.object(music, 'ob'), \
                mock.patch.object(music, 'wait_box'), mock.patch.object(music, 'need_visible'), \
                mock.patch.object(music.time, 'sleep'), mock.patch.object(music, 'evaljs', return_value=True), \
                mock.patch.object(music, 'state', side_effect=lambda *a: next(seen)):
            music.prepare(self.PROMPT)
        return clicks

    def look(self, **kw):
        return {'url': music.HOME, 'box': self.PROMPT, 'send': True, 'vis': 'visible', 'songs': [], 'busy': False, **kw}

    def test_a_box_that_settles_is_sent(self):
        # fill check, start-page check, then: one transient draft, two good looks
        self.run_prepare([self.look(), self.look(), self.look(box='x'), self.look(), self.look()])

    def test_never_ready_is_refused(self):
        for bad, error in (({'box': 'x'}, bridge.ToolError), ({'send': False}, bridge.ToolError),
                           ({'vis': 'hidden'}, bridge.PageHidden)):
            with self.subTest(bad=bad):
                with self.assertRaises(error):
                    self.run_prepare([self.look(), self.look()] + [self.look(**bad)] * 20)

    def test_a_session_page_is_refused(self):
        with self.assertRaises(bridge.ToolError) as cm:
            self.run_prepare([self.look(), self.look(), self.look(url='https://www.flowmusic.app/session/abc')])
        self.assertIn('left the start page', str(cm.exception))


class MusicRecovery(unittest.TestCase):
    URL = 'https://www.flowmusic.app/session/dddddddd-1111-4222-8333-000000000004'

    def test_a_session_seen_only_at_the_last_look_is_reported_unchecked(self):
        # the 30 s polling window is already over; the session appears only at the final look
        with mock.patch.object(music, 'ob'), mock.patch.object(music.time, 'sleep'), \
                mock.patch.object(music, 'state', return_value={'url': self.URL, 'box': '', 'songs': [], 'busy': False}), \
                mock.patch.object(music.time, 'time', side_effect=[0] + [31] * 10):
            with self.assertRaises(bridge.SubmitUnknown) as cm:
                music.await_session('calm piano', bridge.Deadline(600))
        self.assertIn('not checked', str(cm.exception))
        self.assertIn(self.URL, str(cm.exception))

    def test_a_read_error_while_waiting_keeps_the_way_back(self):
        with mock.patch.object(music, 'state', side_effect=bridge.BridgeError('timeout', '`eval` timed out')):
            with self.assertRaises(bridge.ToolError) as cm:
                music.wait_song(self.URL, bridge.Deadline(600))
        self.assertIn(f'--session-url {self.URL}', str(cm.exception))


class Arguments(unittest.TestCase):
    """argument errors stop before any browser work (the opencli binary is not even needed)"""

    def flow(self, *args, cwd=None):
        env = {**os.environ, 'FLOW_SESSION': 'hajimi-offline-test', 'PATH': '/usr/bin:/bin'}
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, 'flow.py'), *args], capture_output=True,
                              text=True, env=env, cwd=cwd, timeout=30)

    def test_usage_errors_exit_2(self):
        for args in (['video', 'x', '-o', 'a.mp4', '--aspect', '4:3'],
                     ['image', 'x', '-o', 'a.jpg', '--aspect', '2:1'],
                     ['image', 'x'],
                     ['image', '   ', '-o', 'a.jpg'],
                     ['fetch-image', '-o', 'a.jpg', '--media-id', 'not-a-uuid'],
                     ['fetch-image', '-o', 'a.jpg', '--media-id', ''],
                     ['fetch-video', '-o', 'a.mp4', '--media-id', ''],
                     ['fetch-video', '-o', 'a.mp4', '--media-id', MEDIA + '\n'],
                     ['fetch-image', '-o', 'a.jpg', '--nth', '-1'],
                     ['video', 'x', '-o', 'a.mp4', '--max-credits', '-5'],
                     ['video', 'x', '-o', 'a.mp4', '--timeout', '0'],
                     ['video', 'x', '-o', 'a.mp4', '--media-id', MEDIA],  # a recovery id never means "generate"
                     ['image', 'x', '-o', 'a.jpg', '--nth', '0'],
                     ['fetch-image', 'x', '-o', 'a.jpg', '--media-id', MEDIA],
                     ['fetch-image', '-o', 'a.jpg', '--media-id', MEDIA, '--nth', '0'],
                     ['credits', 'x'],
                     ['credits', '-o', ''],
                     ['credits', '-o', 'a.jpg']):
            with self.subTest(args=args):
                with tempfile.TemporaryDirectory() as d:
                    self.assertEqual(self.flow(*args, cwd=d).returncode, 2)

    def test_image_inputs_are_checked_before_any_browser_work(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'f.jpg'), 'wb') as f:
                f.write(b'\xff\xd8\xff\xe0' + b'0' * 16)
            with open(os.path.join(d, 'notes.jpg'), 'w') as f:
                f.write('not an image at all')
            for args in (['video', 'x', '-o', 'a.mp4', '--ref', 'f.jpg'],      # refs are for images
                         ['image', 'x', '-o', 'a.jpg', '--start', 'f.jpg'],    # frames are for videos
                         ['image', 'x', '-o', 'a.jpg', '--end', 'f.jpg'],
                         ['image', 'x', '-o', 'a.jpg'] + ['--ref', 'f.jpg'] * 4,
                         ['image', 'x', '-o', 'a.jpg', '--ref', 'missing.jpg'],
                         ['image', 'x', '-o', 'a.jpg', '--ref', 'notes.jpg'],
                         ['video', 'x', '-o', 'a.mp4', '--start', d],
                         ['fetch-video', '-o', 'a.mp4', '--media-id', MEDIA, '--start', 'f.jpg']):
                with self.subTest(args=args):
                    self.assertEqual(self.flow(*args, cwd=d).returncode, 2)

    def test_existing_output_is_refused_before_generating(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, 'a.jpg'), 'w').close()
            p = self.flow('image', 'x', '-o', 'a.jpg', cwd=d)
            self.assertEqual(p.returncode, 1)
            self.assertIn('already exists', p.stderr)
            p = self.flow('video', 'x', '-o', 'a.jpg', cwd=d)
            self.assertEqual(p.returncode, 1)
            self.assertIn('.mp4', p.stderr)
            p = self.flow('image', 'x', '-o', 'a.png', cwd=d)  # Flow only makes JPEG: refuse before generating
            self.assertEqual(p.returncode, 1)
            self.assertIn('.jpg', p.stderr)


if __name__ == '__main__':
    unittest.main()
