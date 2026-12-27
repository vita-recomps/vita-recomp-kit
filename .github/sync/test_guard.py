import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import guard
from guard import ancestor, git, integrate, profile_guard


class MergeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, 'init', '-q', '-b', 'shared')
        guard.identity(self.repo)
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        self.main = self.repo / 'vita3k/games/re-nova/main.cpp'
        self.main.parent.mkdir(parents=True)
        self.main.write_text('profile.multiplayer = true;\napply_cheats(ctx);\n')
        self.base = self.commit('base')
        git(self.repo, 'checkout', '-q', '-b', 'codex/re-nova')
        self.save = self.main.with_name('saves.cpp')
        self.save.write_text('save transfer\n')
        self.old = self.commit('game pin')
        (self.repo / 'setup_extension').touch()
        self.tip = self.commit('new game work')
        git(self.repo, 'checkout', '-q', 'shared')
        (self.repo / 'trophies').touch()
        self.shared = self.commit('upstream')

    def commit(self, msg):
        git(self.repo, 'add', '.')
        git(self.repo, 'commit', '-qm', msg)
        return git(self.repo, 'rev-parse', 'HEAD')

    def test_merge_keeps_both_histories_and_new_game_work(self):
        new = integrate(self.repo, self.old, self.tip, self.shared)
        for ref in self.old, self.tip, self.shared:
            self.assertTrue(ancestor(self.repo, ref, new))
        for name in 'setup_extension', 'trophies':
            self.assertTrue((self.repo / name).is_file())
        profile_guard(self.repo, self.old, 're-nova')
        self.assertIsNone(integrate(self.repo, new, new, self.shared))

    def test_bootstrap_from_pin(self):
        new = integrate(self.repo, self.old, '', self.shared)
        self.assertTrue(ancestor(self.repo, self.old, new))
        self.assertTrue(self.save.exists())

    def test_unrelated_or_rewound_branch_blocks(self):
        with self.assertRaises(RuntimeError):
            integrate(self.repo, self.old, self.shared, self.shared)
        with self.assertRaises(RuntimeError):
            integrate(self.repo, self.old, self.base, self.shared)

    def test_conflict_blocks(self):
        self.main.write_text('conflicting change')
        upstream = self.commit('edit')
        git(self.repo, 'checkout', '-q', '--detach', self.tip)
        self.main.write_text('local edit')
        tip = self.commit('local')
        with self.assertRaises(subprocess.CalledProcessError):
            integrate(self.repo, self.old, tip, upstream)

    def test_clean_merge_cannot_disable_multiplayer(self):
        self.main.write_text('// profile.multiplayer = true;\nprofile.multiplayer = false;\napply_cheats(ctx);\n')
        integrate(self.repo, self.old, self.tip, self.commit('regression'))
        with self.assertRaisesRegex(RuntimeError, 'multiplayer'):
            profile_guard(self.repo, self.old, 're-nova')

    def test_file_loss_blocks(self):
        with self.assertRaisesRegex(RuntimeError, 'saves.cpp'):
            profile_guard(self.repo, self.old, 're-nova')

    def test_missing_hook_blocks(self):
        self.main.write_text('profile.multiplayer = true;\n')
        integrate(self.repo, self.old, self.tip, self.commit('remove cheats'))
        with self.assertRaisesRegex(RuntimeError, 'apply_cheats'):
            profile_guard(self.repo, self.old, 're-nova')

    def test_remote_movement_blocks_publication(self):
        git(self.repo, 'remote', 'add', 'origin', str(self.repo))
        guard.check_remote(self.repo, {'shared': self.shared, 'sync/test': ''})
        git(self.repo, 'branch', 'sync/test')
        with self.assertRaisesRegex(RuntimeError, 'moved'):
            guard.check_remote(self.repo, {'shared': self.shared, 'sync/test': ''})

    def test_validation_and_publish_are_bound_to_the_same_inputs(self):
        game = self.repo / 'parent'
        game.mkdir()
        git(game, 'init', '-q', '-b', 'main')
        guard.identity(game)
        git(game, 'update-index', '--add', '--cacheinfo', f'160000,{self.old},third_party/recomp')
        git(game, 'commit', '--no-gpg-sign', '-qm', 'pin')
        git(self.repo, 'branch', 'main', self.shared)
        output = self.repo / 'output'
        env = {'GITHUB_OUTPUT': str(output), 'GIT_ALLOW_PROTOCOL': 'file'}
        remotes = {'https://github.com/vita-recomps/re-nova.git': str(game),
                   'https://github.com/vita-recomps/vita-recomp-kit.git': str(self.repo)}

        def local_git(repo, *args, **kwargs):
            return git(repo, '-c', 'commit.gpgsign=false', *(remotes.get(arg, arg) for arg in args), **kwargs)

        def run(approved=None):
            with tempfile.TemporaryDirectory() as work:
                guard.sync(Path(work), 're-nova', 'recomp', self.shared, approved)

        with mock.patch.dict(guard.os.environ, env), mock.patch.object(guard, 'push') as push, \
                mock.patch.object(guard, 'git', local_git):
            with mock.patch.object(guard, 'validate', side_effect=RuntimeError('test failed')):
                with self.assertRaisesRegex(RuntimeError, 'test failed'):
                    run()
            self.assertFalse(output.exists())
            with mock.patch.object(guard, 'validate'):
                run()
            digest = output.read_text().strip().split('=')[1]
            git(game, 'commit', '--no-gpg-sign', '--allow-empty', '-qm', 'changed base')
            with self.assertRaisesRegex(RuntimeError, 'changed since validation'):
                run(digest)
            push.assert_not_called()
