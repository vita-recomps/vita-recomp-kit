"""Offline unit tests for build_fingerprint.py and incremental desktop/Android update guards."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
KIT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import build_fingerprint  # noqa: E402
from gameproject import Project  # noqa: E402


def make_fake_project(root, eboot_override='{"features": ["a"]}'):
    (root / 'overrides').mkdir(parents=True, exist_ok=True)
    (root / 'overrides' / 'eboot.json').write_text(eboot_override, encoding='utf-8')
    (root / 'game.json').write_text(json.dumps({
        'id': 'ss-delta',
        'name': 'Soul Sacrifice Delta',
        'title_id': 'PCSA00152',
        'other_title_ids': ['PCSF00532'],
        'eboot_sha256': {'0' * 64: '1.30 (US)'},
        'modules': {'eboot': 'eboot', 'libc': 'libc', 'sysmodule': 'fw_sysmodule'},
        'load_bases': {'sysmodule': '80757000'},
        'recomp_overrides': {'eboot': 'overrides/eboot.json'},
    }), encoding='utf-8')
    return Project(str(root))


class BuildFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.lock = {'zig': '0.14.0', 'sha256': 'abc'}

    def test_per_module_isolation_on_override_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = Path(tmp) / 'proj'
            proj = make_fake_project(proj_dir, '{"features": ["a"]}')
            m1 = build_fingerprint.from_kit_dir(str(KIT), proj, self.lock, 'windows')

            # Changing overrides/eboot.json changes overall + eboot only, NOT libc or sysmodule.
            (proj_dir / 'overrides' / 'eboot.json').write_text('{"features": ["a", "b"]}', encoding='utf-8')
            m2 = build_fingerprint.from_kit_dir(str(KIT), proj, self.lock, 'windows')

            self.assertNotEqual(m1['native_build_sha256'], m2['native_build_sha256'])
            self.assertNotEqual(m1['modules']['eboot']['sha256'], m2['modules']['eboot']['sha256'])
            self.assertEqual(m1['modules']['libc']['sha256'], m2['modules']['libc']['sha256'])
            self.assertEqual(m1['modules']['sysmodule']['sha256'], m2['modules']['sysmodule']['sha256'])

    def test_stale_modules_desktop_and_android_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = make_fake_project(root / 'proj')
            m1 = build_fingerprint.from_kit_dir(str(KIT), proj, self.lock, 'windows')

            out = root / 'out'
            out.mkdir()
            record_mods = {}
            for mod, info in m1['modules'].items():
                f = out / info['filename']
                f.write_bytes(b'module-' + mod.encode())
                record_mods[info['filename']] = {'size': f.stat().st_size, 'input_sha256': info['sha256']}

            record = {
                'schema': 2,
                'abi': m1['abi'],
                'title': 'PCSA00152',
                'native_build_sha256': m1['native_build_sha256'],
                'modules': record_mods,
            }
            self.assertTrue(build_fingerprint.is_up_to_date(m1, record, str(out), title='PCSA00152'))
            self.assertEqual(build_fingerprint.stale_modules(m1, record, str(out), title='PCSA00152'), [])

            # Override change -> only eboot is stale.
            (root / 'proj' / 'overrides' / 'eboot.json').write_text('{"features": ["a", "b"]}', encoding='utf-8')
            m2 = build_fingerprint.from_kit_dir(str(KIT), proj, self.lock, 'windows')
            self.assertFalse(build_fingerprint.is_up_to_date(m2, record, str(out), title='PCSA00152'))
            self.assertEqual(build_fingerprint.stale_modules(m2, record, str(out), title='PCSA00152'), ['eboot'])

            # Android-style record (int sizes in modules + module_hashes dict) also diffs per module.
            android_record = {
                'abi': m1['abi'],
                'title': 'PCSA00152',
                'native_build_sha256': m1['native_build_sha256'],
                'modules': {k: v['size'] for k, v in record_mods.items()},
                'module_hashes': {k: v['input_sha256'] for k, v in record_mods.items()},
            }
            self.assertEqual(build_fingerprint.stale_modules(m2, android_record, str(out), title='PCSA00152'), ['eboot'])

            # Truncated module file -> stale.
            (out / m1['modules']['libc']['filename']).write_bytes(b'x')
            self.assertEqual(build_fingerprint.stale_modules(m1, record, str(out), title='PCSA00152'), ['libc'])

            # Incomplete record -> all stale.
            bad = dict(record, incomplete=True)
            self.assertEqual(build_fingerprint.stale_modules(m1, bad, str(out), title='PCSA00152'),
                             ['eboot', 'libc', 'sysmodule'])

            # ABI mismatch -> all stale.
            wrong_abi = dict(record, abi=m1['abi'] + 1)
            self.assertEqual(build_fingerprint.stale_modules(m1, wrong_abi, str(out), title='PCSA00152'),
                             ['eboot', 'libc', 'sysmodule'])

            # Legacy exe_sha256-only record -> all stale.
            self.assertEqual(build_fingerprint.stale_modules(m1, {'exe_sha256': 'deadbeef'}, str(out)),
                             ['eboot', 'libc', 'sysmodule'])


if __name__ == '__main__':
    unittest.main()
