"""Offline end-to-end unit tests for desktop auto-update, kept elfdumps, and RecompLauncher fast-path."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
KIT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import build_fingerprint  # noqa: E402
import setup as setup_mod  # noqa: E402
from gameproject import MODULE_SUFFIX, Project  # noqa: E402


def make_release_folder(root, eboot_override='{"features": ["a"]}'):
    """Build a minimal synthetic release folder with setup/kit/game and native-build.json."""
    out = root / 'game'
    game_dir = out / 'setup' / 'kit' / 'game'
    (game_dir / 'overrides').mkdir(parents=True)
    (game_dir / 'overrides' / 'eboot.json').write_text(eboot_override, encoding='utf-8')
    (game_dir / 'game.json').write_text(json.dumps({
        'id': 'ss-delta',
        'name': 'Soul Sacrifice Delta',
        'title_id': 'PCSA00152',
        'other_title_ids': ['PCSF00532'],
        'eboot_sha256': {'0' * 64: '1.30 (US)'},
        'modules': {'eboot': 'eboot', 'libc': 'libc'},
        'recomp_overrides': {'eboot': 'overrides/eboot.json'},
    }), encoding='utf-8')

    # Installed game in fs/
    app = out / 'fs' / 'ux0' / 'app' / 'PCSA00152'
    app.mkdir(parents=True)
    (app / 'eboot.bin').write_bytes(b'fake-eboot')

    exe = out / 'ss-delta.exe'
    exe.write_bytes(b'exe-v1')
    lock = {'zig': '0.14.0', 'sha256': 'abc'}
    manifest = build_fingerprint.from_kit_dir(str(KIT), Project(str(game_dir)), lock, 'windows')
    (out / 'setup' / 'native-build.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    return out, game_dir, exe, lock, manifest


class AutoUpdateTests(unittest.TestCase):
    def test_already_built_skips_rebuild_when_only_exe_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out, game_dir, exe, lock, manifest = make_release_folder(root)
            dump = root / 'dump.zip'
            dump.write_bytes(b'zip')
            parts = ['--install', str(dump)]

            game = json.loads((game_dir / 'game.json').read_text(encoding='utf-8'))
            for info in manifest['modules'].values():
                (out / info['filename']).write_bytes(b'compiled-module-bytes')
            setup_mod.write_stamp(game, str(out), str(exe), parts, manifest=manifest, title='PCSA00152')

            # Simulate a front-end-only release: executable changed, native-build.json unchanged.
            exe.write_bytes(b'exe-v2-shader-fix')
            self.assertTrue(setup_mod.already_built(game, str(out), str(exe), parts, manifest=manifest))
            self.assertTrue(setup_mod.built_by_this_release(game, str(out), str(exe), manifest=manifest))

            # Simulate a code-changing release: overrides/eboot.json changed.
            (game_dir / 'overrides' / 'eboot.json').write_text('{"features": ["a", "b"]}', encoding='utf-8')
            manifest2 = build_fingerprint.from_kit_dir(str(KIT), Project(str(game_dir)), lock, 'windows')
            self.assertFalse(setup_mod.already_built(game, str(out), str(exe), parts, manifest=manifest2))

    def test_update_installed_rebuilds_only_stale_module_and_keeps_elfdumps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out, game_dir, exe, lock, manifest1 = make_release_folder(root)
            game = json.loads((game_dir / 'game.json').read_text(encoding='utf-8'))

            for info in manifest1['modules'].values():
                (out / info['filename']).write_bytes(b'old-module')
            elfs = out / 'ss-delta' / 'elfdumps' / 'PCSA00152'
            elfs.mkdir(parents=True)
            (elfs / '0_eboot.elf').write_bytes(b'elf-eboot')
            (elfs / '1_libc.elf').write_bytes(b'elf-libc')

            dump = root / 'dump.zip'
            dump.write_bytes(b'zip')
            setup_mod.write_stamp(game, str(out), str(exe), ['--install', str(dump)],
                                  manifest=manifest1, title='PCSA00152')

            # Change overrides/eboot.json -> only eboot should be passed to --modules.
            (game_dir / 'overrides' / 'eboot.json').write_text('{"features": ["a", "b"]}', encoding='utf-8')
            manifest2 = build_fingerprint.from_kit_dir(str(KIT), Project(str(game_dir)), lock, 'windows')

            recorded_cmds = []

            def fake_run_logged(cmd, on_line=None):
                recorded_cmds.append(cmd)
                # Simulate install-game.py replacing only ssd_aot_eboot
                (out / f'ssd_aot_eboot{MODULE_SUFFIX}').write_bytes(b'new-eboot-module')
                return 0

            with mock.patch.object(setup_mod, 'OUT', str(out)), \
                 mock.patch.object(setup_mod, 'SETUP', str(out / 'setup')), \
                 mock.patch.object(setup_mod, 'GAME', str(game_dir)), \
                 mock.patch.object(setup_mod, 'pc_toolchain', return_value=str(out / 'setup' / 'toolchain')), \
                 mock.patch.object(setup_mod, 'run_logged', side_effect=fake_run_logged), \
                 mock.patch.object(setup_mod, 'start_log', return_value=False):
                rc = setup_mod.update_installed(game, {'--update': True, '--console': True},
                                                str(exe), 'windows', manifest2)

            self.assertEqual(rc, 0)
            self.assertEqual(len(recorded_cmds), 1)
            cmd = recorded_cmds[0]
            self.assertIn('--reuse-installed', cmd)
            idx = cmd.index('--modules')
            self.assertEqual(cmd[idx + 1], 'eboot')
            # elfdumps/ must still exist after update
            self.assertTrue((elfs / '0_eboot.elf').is_file())
            self.assertTrue((elfs / '1_libc.elf').is_file())
            # build.json must now be up to date and preserve copy signature
            new_stamp = setup_mod.read_stamp(game, str(out))
            self.assertEqual(new_stamp['native_build_sha256'], manifest2['native_build_sha256'])
            self.assertTrue(new_stamp['copy'])
            self.assertTrue(build_fingerprint.is_up_to_date(manifest2, new_stamp, str(out), title='PCSA00152'))


if __name__ == '__main__':
    unittest.main()
