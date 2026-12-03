"""Offline unit tests for setup version guards, failed-install cleanup, and GUI state."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import dumpinfo  # noqa: E402
import setupgui  # noqa: E402


def make_sfo(entries):
    """Build a minimal valid param.sfo binary from a {key: str} mapping."""
    keys = sorted(entries)
    key_table = bytearray()
    data_table = bytearray()
    index = bytearray()
    for key in keys:
        key_off = len(key_table)
        key_table += key.encode('ascii') + b'\0'
        val = entries[key].encode('utf-8') + b'\0'
        data_off = len(data_table)
        data_table += val
        index += struct.pack('<HHIII', key_off, 0x0204, len(val), len(val), data_off)
    while len(key_table) % 4:
        key_table += b'\0'
    header_size = 20 + len(index)
    key_table_off = header_size
    data_table_off = key_table_off + len(key_table)
    header = struct.pack('<4sIIII', b'\0PSF', 0x00000101, key_table_off, data_table_off, len(keys))
    return bytes(header + index + key_table + data_table)


UTAKATA_GAME = {
    'id': 'shinobido2',
    'name': 'Shinobido 2: Revenge of Zen',
    'title_id': 'PCSE00015',
    'other_title_ids': ['PCSH00001'],
    'update_versions': {'PCSE00015': '1.02', 'PCSH00001': '1.01'},
    'eboot_sha256': {
        '943a04c05234d1c8a0f1bdd694d3f715d01b643bc5361543366526909e8f4a7b': '1.02 (US)',
        '2eb579045c3bc1b374e20f3a351ff26df6ea8e8542f52f922cad6b2323cf2d2a': '1.01 (Asia)',
    },
    'eboot_sha256_other': {
        '27354474e5811ba2d539bebf34363bcaa1093c3ec872fa76bcf10ecaa20f31e7': '1.00',
    },
}


class MissingUpdateTests(unittest.TestCase):
    def _write_zip(self, path, members):
        with zipfile.ZipFile(path, 'w') as z:
            for name, data in members.items():
                z.writestr(name, data)

    def test_base_100_without_update_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'game_100.zip'
            self._write_zip(base, {
                'app/PCSE00015/sce_sys/param.sfo': make_sfo({
                    'CATEGORY': 'gd', 'TITLE_ID': 'PCSE00015', 'APP_VER': '01.00',
                }),
            })
            msg = dumpinfo.missing_update([str(base)], UTAKATA_GAME)
            self.assertIsNotNone(msg)
            self.assertIn('PCSE00015', msg)
            self.assertIn('1.00', msg)
            self.assertIn('1.02', msg)

    def test_base_100_with_separate_102_update_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'game_100.zip'
            patch = Path(tmp) / 'patch_102.zip'
            self._write_zip(base, {
                'app/PCSE00015/sce_sys/param.sfo': make_sfo({
                    'CATEGORY': 'gd', 'TITLE_ID': 'PCSE00015', 'APP_VER': '01.00',
                }),
            })
            self._write_zip(patch, {
                'patch/PCSE00015/sce_sys/param.sfo': make_sfo({
                    'CATEGORY': 'gp', 'TITLE_ID': 'PCSE00015', 'APP_VER': '01.02',
                }),
            })
            self.assertIsNone(dumpinfo.missing_update([str(base), str(patch)], UTAKATA_GAME))

    def test_combined_app_and_patch_zip_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            combined = Path(tmp) / 'combined.zip'
            self._write_zip(combined, {
                'app/PCSE00015/sce_sys/param.sfo': make_sfo({
                    'CATEGORY': 'gd', 'TITLE_ID': 'PCSE00015', 'APP_VER': '01.00',
                }),
                'patch/PCSE00015/sce_sys/param.sfo': make_sfo({
                    'CATEGORY': 'gp', 'TITLE_ID': 'PCSE00015', 'APP_VER': '01.02',
                }),
            })
            self.assertIsNone(dumpinfo.missing_update([str(combined)], UTAKATA_GAME))

    def test_asia_101_merged_dump_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            asia = Path(tmp) / 'asia_101.zip'
            self._write_zip(asia, {
                'app/PCSH00001/sce_sys/param.sfo': make_sfo({
                    'CATEGORY': 'gd', 'TITLE_ID': 'PCSH00001', 'APP_VER': '01.01',
                }),
            })
            self.assertIsNone(dumpinfo.missing_update([str(asia)], UTAKATA_GAME))

    def test_uninspectable_part_does_not_false_positive(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'game_100.zip'
            unknown = Path(tmp) / 'mystery.bin'
            self._write_zip(base, {
                'app/PCSE00015/sce_sys/param.sfo': make_sfo({
                    'CATEGORY': 'gd', 'TITLE_ID': 'PCSE00015', 'APP_VER': '01.00',
                }),
            })
            unknown.write_bytes(b'not a zip or pkg')
            self.assertIsNone(dumpinfo.missing_update([str(base), str(unknown)], UTAKATA_GAME))


class IsGameBuiltTests(unittest.TestCase):
    def test_half_installed_eboot_is_not_built(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            app = out / 'fs' / 'ux0' / 'app' / 'PCSE00015'
            app.mkdir(parents=True)
            (app / 'eboot.bin').write_bytes(b'1.00')
            self.assertFalse(setupgui.is_game_built(UTAKATA_GAME, str(out)))

            # Completing a build (build.json) marks it built.
            stamp_dir = out / 'shinobido2'
            stamp_dir.mkdir()
            (stamp_dir / 'build.json').write_text('{}', encoding='utf-8')
            self.assertTrue(setupgui.is_game_built(UTAKATA_GAME, str(out)))

            # Removing build.json while recompiled modules exist (upgraded legacy folder) stays built.
            (stamp_dir / 'build.json').unlink()
            (out / 'ssd_aot_eboot.dll').write_bytes(b'module')
            self.assertTrue(setupgui.is_game_built(UTAKATA_GAME, str(out)))

            # Without eboot.bin, modules alone don't count as built.
            (app / 'eboot.bin').unlink()
            self.assertFalse(setupgui.is_game_built(UTAKATA_GAME, str(out)))


class UnsupportedEbootCleanupTests(unittest.TestCase):
    def test_failed_version_check_removes_unsupported_app_and_keeps_saves(self):
        spec = importlib.util.spec_from_file_location('install_game', TOOLS / 'install-game.py')
        install_game = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(install_game)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / 'project'
            proj.mkdir()
            bad_eboot_bytes = b'unsupported-1.00-eboot'
            bad_hash = hashlib.sha256(bad_eboot_bytes).hexdigest()
            (proj / 'game.json').write_text(json.dumps({
                'id': 'shinobido2',
                'name': 'Shinobido 2: Revenge of Zen',
                'title_id': 'PCSE00015',
                'eboot_sha256': {'0' * 64: '1.02 (US)'},
                'eboot_sha256_other': {bad_hash: '1.00'},
                'modules': {'eboot': 'eboot'},
            }), encoding='utf-8')
            out = root / 'out'
            out.mkdir()
            pup = root / 'PSVUPDAT.PUP'
            pup.write_bytes(b'pup')
            dump = root / 'dump.zip'
            with zipfile.ZipFile(dump, 'w') as z:
                z.writestr('app/PCSE00015/sce_sys/param.sfo', make_sfo({
                    'CATEGORY': 'gd', 'TITLE_ID': 'PCSE00015', 'APP_VER': '01.00',
                }))
            fake_exe = out / 'shinobido2.exe'
            fake_exe.write_bytes(b'exe')
            save_file = out / 'fs' / 'ux0' / 'user' / '00' / 'savedata' / 'PCSE00015' / 'save.bin'
            save_file.parent.mkdir(parents=True)
            save_file.write_bytes(b'save-data')

            def fake_run(cmd, **kwargs):
                app_dir = out / 'fs' / 'ux0' / 'app' / 'PCSE00015'
                app_dir.mkdir(parents=True, exist_ok=True)
                (app_dir / 'eboot.bin').write_bytes(bad_eboot_bytes)
                return subprocess.CompletedProcess(cmd, 0)

            argv = [
                'install-game.py',
                '--project', str(proj),
                '--bin', str(out),
                '--exe', str(fake_exe),
                '--out', str(out),
                '--firmware', str(pup),
                '--install', str(dump),
            ]
            with mock.patch.object(sys, 'argv', argv), \
                 mock.patch.object(install_game.subprocess, 'run', side_effect=fake_run):
                with self.assertRaises(SystemExit) as ctx:
                    install_game.main()
            self.assertIn('version 1.00', str(ctx.exception))
            self.assertFalse((out / 'fs' / 'ux0' / 'app' / 'PCSE00015' / 'eboot.bin').exists())
            self.assertTrue(save_file.exists())


class SetupGuiTextTests(unittest.TestCase):
    def test_log_wraps_and_failure_points_below(self):
        src = (TOOLS / 'setupgui.py').read_text(encoding='utf-8')
        self.assertIn("wrap='word'", src)
        self.assertNotIn("wrap='none'", src)
        self.assertIn('see the messages below.', src)
        self.assertNotIn('see the messages above.', src)


if __name__ == '__main__':
    unittest.main()
