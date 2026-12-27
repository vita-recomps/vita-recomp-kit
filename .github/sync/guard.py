"""Guard a rolling game pin. Only the read-only validation job runs candidate code."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

GAMES = {'ss-delta': 'ss-delta', 'utakata': 'shinobido2', 're-nova': 're-nova'}
SOURCES = {'vita3k': ('Vita3K', 'games'), 'recomp': ('vita-recomp-kit', 'main')}
ORG = 'vita-recomps'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def git(repo, *args, **kwargs):
    return subprocess.check_output(['git', *args], cwd=repo, encoding='utf-8', **kwargs).strip()


def ancestor(repo, old, new):
    result = subprocess.run(['git', 'merge-base', '--is-ancestor', old, new], cwd=repo)
    require(result.returncode in (0, 1), f'Cannot compare {old} and {new}')
    return result.returncode == 0


def branch(repo, name):
    ref = 'refs/remotes/origin/' + name
    entries = git(repo, 'for-each-ref', '--format=%(refname) %(objectname)', ref)
    return dict(line.split() for line in entries.splitlines()).get(ref, '')


def pin(game, ref, path):
    entry = git(game, 'ls-tree', ref, path).split()
    require(entry[:2] == ['160000', 'commit'], f'Missing gitlink {ref}:{path}')
    return entry[2]


def identity(repo):
    git(repo, 'config', 'user.name', 'vita-recomps-sync[bot]')
    git(repo, 'config', 'user.email', 'vita-recomps-sync[bot]@users.noreply.github.com')


def integrate(repo, old, tip, upstream):
    """Preserve both the installed revision and any newer game-specific work."""
    base = tip or old
    require(ancestor(repo, old, base), 'Game branch diverged from pin. Reconcile manually.')
    if ancestor(repo, upstream, old):
        return None
    git(repo, 'checkout', '-q', '--detach', base)
    if not ancestor(repo, upstream, base):
        git(repo, 'merge', '--no-edit', '--no-ff', upstream,
            '-m', f'Merge shared changes through {upstream[:12]} into the game branch')
    new = git(repo, 'rev-parse', 'HEAD')
    for parent in (old, base, upstream):
        require(ancestor(repo, parent, new), f'Candidate lost history from {parent}')
    return new


def profile_guard(repo, base, game_id):
    prefix = f'vita3k/games/{game_id}/'
    removed = git(repo, 'diff', '--no-renames', '--diff-filter=D', '--name-only', base, 'HEAD', '--', prefix)
    require(not removed, f'Game files removed. Review manually: {removed}')
    main = prefix + 'main.cpp'
    before = git(repo, 'show', f'{base}:{main}')
    after = git(repo, 'show', f'HEAD:{main}')
    # A clean merge can still explicitly turn off an existing feature.
    def fields(text):
        text = re.sub(r'//[^\n]*|/\*.*?\*/', '', text, flags=re.S)
        return set(re.findall(r'\bprofile\.(\w+)\s*=(?!=)\s*(?!\s*(?:false|nullptr|0|\{\s*\})\s*;)', text))

    lost = fields(before) - fields(after)
    require(not lost, f'Disabled or missing profile settings: {sorted(lost)}')
    for flag in ('--import-save', '--export-save', 'apply_cheats(', 'set_local_adhoc('):
        require(flag not in before or flag in after, f'Lost game hook {flag}')


def validate(game, repo, kind, game_id, bases, tmp):
    def run(*args):
        subprocess.run(args, cwd=game, check=True)

    python = (sys.executable, '-I')
    if kind == 'vita3k':
        for base in set(bases):
            profile_guard(repo, base, game_id)
        source = repo / 'vita3k'
        exe = tmp / 'profile-parity'
        run('g++', '-std=c++20', f'-DVITA3K_PROFILE_H="{source}/game-frontend/profile.h"',
            f'-DVITA3K_GAMES_DIR="{source}/games"', source / 'util/tests/profile_parity_tests.cpp',
            '-o', exe)
        run(exe)
        if game_id == 'ss-delta':
            for test in ('override_features', 'quest_aspect', 'slash_hit_timing'):
                run(*python, f'tools/test_{test}.py')
    else:
        run(*python, '-m', 'unittest', 'discover', '-s', 'third_party/recomp/tools/tests')
        run(*python, Path(__file__).with_name('check_package.py').resolve(), tmp / 'package')
    if game_id == 're-nova' or (game / 'tests').is_dir():
        run(*python, '-m', 'unittest', 'discover', '-s', 'tests')


def push(repo, sha, name, token):
    # Never embed credentials in a clone URL, a saved remote or a command line.
    git(repo, '-c', 'credential.helper=!gh auth git-credential', 'push', 'origin',
        f'{sha}:refs/heads/{name}', env={**os.environ, 'GH_TOKEN': token})


def check_remote(repo, refs):
    current = git(repo, 'ls-remote', '--heads', 'origin', *('refs/heads/' + key for key in refs))
    remote = {ref.removeprefix('refs/heads/'): sha for sha, ref in
              (line.split() for line in current.splitlines())}
    for ref, sha in refs.items():
        require(remote.get(ref, '') == sha, f'{ref} moved during sync')


def sync(tmp, target, kind, upstream, approved=None):
    source, shared = SOURCES[kind]
    game_id = GAMES[target]
    dest = f'{ORG}/{target}'
    path = 'third_party/' + kind
    lane = 'codex/' + target
    rolling = 'sync/' + kind
    game = tmp / 'game'
    repo = game / path
    git(tmp, 'clone', '-q', '--filter=blob:none', f'https://github.com/{dest}.git', str(game))
    git(tmp, 'clone', '-q', '-c', 'core.autocrlf=false', '--filter=blob:none', '--no-checkout',
        f'https://github.com/{ORG}/{source}.git', str(repo))
    identity(repo)
    identity(game)
    main = branch(game, 'main')
    require(main == git(game, 'rev-parse', 'HEAD'), 'Unexpected game default branch')
    require(branch(repo, shared) == upstream, 'Stale upstream run')
    old = pin(game, main, path)
    tip = branch(repo, lane)
    prior = branch(game, rolling)
    candidate = integrate(repo, old, tip, upstream)
    if not candidate:
        print(f'{target} already includes {upstream}')
        return
    if prior and not ancestor(game, prior, main):
        changed = git(game, 'diff', '--name-only', f'{main}...{prior}').splitlines()
        require(changed == [path], 'Rolling branch contains unrelated work')
        require(ancestor(repo, pin(game, prior, path), candidate), 'Would overwrite a newer rolling pin')
    tree = git(repo, 'rev-parse', 'HEAD^{tree}')
    state = [target, kind, main, old, tip, prior, upstream, tree]
    digest = hashlib.sha256(json.dumps(state).encode()).hexdigest()
    print(f'{target} {path}: {old} + {tip or old} + {upstream} -> tree {tree}', flush=True)
    if approved is None:
        if kind == 'vita3k':
            # SS Delta's override harness and Nova's catalog use the paired kit.
            kit = game / 'third_party/recomp'
            revision = pin(game, main, 'third_party/recomp')
            git(game, 'init', '-q', str(kit))
            git(kit, 'fetch', '-q', '--depth=1', f'https://github.com/{ORG}/vita-recomp-kit.git', revision)
            git(kit, 'checkout', '-q', '--detach', revision)
        validate(game, repo, kind, game_id, [old, tip or old], tmp)
        if 'GITHUB_OUTPUT' in os.environ:
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
                print(f'validated={digest}', file=output)
        return

    require(approved == digest, 'Inputs or merged tree changed since validation')
    require(os.environ.get('SYNC_TOKEN') and os.environ.get('SOURCE_TOKEN'), 'Missing sync credentials')
    git(game, 'update-index', '--cacheinfo', f'160000,{candidate},{path}')
    require(git(game, 'diff', '--cached', '--name-only') == path, 'Unexpected game diff')
    title = f'Sync {source} for {target} ({candidate[:9]})'
    parents = ['-p', main]
    if prior and not ancestor(game, prior, main):
        parents += ['-p', prior]
    head = git(game, 'commit-tree', git(game, 'write-tree'), *parents, '-m', title)
    gh = ['gh', 'pr']
    env = {**os.environ, 'GH_TOKEN': os.environ['SYNC_TOKEN']}
    existing = subprocess.check_output(gh + ['list', '-R', dest, '--head', rolling, '--base', 'main',
                                           '--state', 'open', '--json', 'number', '--jq', '.[0].number // empty'],
                                       env=env, text=True).strip()
    check_remote(repo, {shared: upstream, lane: tip})
    check_remote(game, {'main': main, rolling: prior})
    if existing and prior and pin(game, prior, path) == candidate:
        print(f'{rolling} already proposes {candidate}')
        return
    if candidate != tip:
        push(repo, candidate, lane, os.environ['SOURCE_TOKEN'])
    push(game, head, rolling, os.environ['SYNC_TOKEN'])
    action = ['edit', existing] if existing else ['create', '--base', 'main', '--head', rolling]
    body = (f'Validated {path} on {lane}.\n\nPrevious pin {old}\n\nShared revision {upstream}\n\n'
            f'Candidate {candidate}\n\nTested tree {tree}\n\n'
            f'Checks: https://github.com/{ORG}/{source}/actions/runs/{os.environ["GITHUB_RUN_ID"]}\n\n'
            'Review platform builds and gameplay before merging.')
    subprocess.run(gh + action + ['-R', dest, '--title', title, '--body', body], env=env, check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', choices=GAMES)
    parser.add_argument('kind', choices=SOURCES)
    parser.add_argument('upstream')
    parser.add_argument('--approved')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        sync(Path(work), args.game, args.kind, args.upstream, args.approved)
