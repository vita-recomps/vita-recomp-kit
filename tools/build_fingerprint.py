"""Deterministic native-module build fingerprints, shared by desktop and Android setups.

A release's native-build.json (desktop) or buildtools.json (Android) records:
  - abi: AOT_ABI_VERSION from recomp/runtime/aot_abi.h
  - native_build_sha256: overall hash of every input that affects recompiled modules
  - modules: per-module hash so updates that only touch one module (for example
    overrides/eboot.json) can skip recompiling and compiling the other modules.
"""
import hashlib
import json
import os
import re

SCHEMA = 1
PLATFORM_SUFFIX = {
    'windows': '.dll',
    'linux': '.so',
    'macos': '.dylib',
    'android': '.so',
}
ABI_RE = re.compile(r'\bAOT_ABI_VERSION\s*=\s*(\d+)\s*;')


def parse_aot_abi(text):
    """Extract AOT_ABI_VERSION from recomp/runtime/aot_abi.h."""
    m = ABI_RE.search(text)
    if not m:
        raise ValueError('AOT_ABI_VERSION not found in recomp/runtime/aot_abi.h')
    return int(m.group(1))


def _canonical_json(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':')).encode('utf-8')


def compute_manifest(project, lock, platform, read_bytes, recomp_files, abi=None):
    """Compute the native build manifest (overall + per-module SHA-256 hashes)."""
    if platform not in PLATFORM_SUFFIX:
        raise ValueError(f'unknown platform: {platform}')
    if abi is None:
        abi = parse_aot_abi(read_bytes('kit/recomp/runtime/aot_abi.h').decode('utf-8'))

    shared_meta = {
        'schema': SCHEMA,
        'platform': platform,
        'abi': abi,
        'toolchain': lock,
        'project': {
            'id': project.id,
            'title_ids': project.title_ids,
            'eboots': sorted(project.eboot_sha256),
        },
    }
    shared = hashlib.sha256(_canonical_json(shared_meta))
    shared_sources = {
        'kit/tools/build_fingerprint.py',
        'kit/tools/gameproject.py',
        'kit/tools/toolchain.py',
        'kit/tools/android-setup.py' if platform == 'android' else 'kit/tools/install-game.py',
        *recomp_files,
    }
    for name in sorted(shared_sources):
        shared.update(name.encode('utf-8') + b'\0')
        shared.update(hashlib.sha256(read_bytes(name)).digest())
    shared_hex = shared.hexdigest()

    suffix = PLATFORM_SUFFIX[platform]
    modules = {}
    for mod, target in project.modules.items():
        mod_meta = {
            'shared': shared_hex,
            'module': mod,
            'target': target,
            'load_base': project.load_bases.get(mod, ''),
        }
        mod_hash = hashlib.sha256(_canonical_json(mod_meta))
        override = project.recomp_overrides.get(mod)
        if override:
            rel = override.replace(os.sep, '/')
            mod_hash.update(rel.encode('utf-8') + b'\0')
            mod_hash.update(hashlib.sha256(read_bytes(rel)).digest())
        modules[mod] = {
            'target': target,
            'filename': f'ssd_aot_{target}{suffix}',
            'sha256': mod_hash.hexdigest(),
        }

    overall_meta = {
        'schema': SCHEMA,
        'platform': platform,
        'abi': abi,
        'shared': shared_hex,
        'modules': {m: info['sha256'] for m, info in modules.items()},
    }
    return {
        'schema': SCHEMA,
        'platform': platform,
        'abi': abi,
        'native_build_sha256': hashlib.sha256(_canonical_json(overall_meta)).hexdigest(),
        'modules': modules,
    }


def from_kit_dir(kit_dir, project, lock, platform):
    """Compute a desktop manifest from an unpacked kit directory (e.g. setup/kit or third_party/recomp)."""
    kit_dir = os.path.abspath(kit_dir)
    recomp_root = os.path.join(kit_dir, 'recomp')
    recomp_files = []
    for root, dirs, files in os.walk(recomp_root):
        dirs[:] = [d for d in dirs if d not in ('tests', '__pycache__') and not d.startswith('.')]
        for f in files:
            if f.endswith(('.pyc', '.ps1')):
                continue
            rel = os.path.relpath(os.path.join(root, f), kit_dir).replace(os.sep, '/')
            recomp_files.append('kit/' + rel)

    def read_bytes(name):
        if name.startswith('kit/'):
            path = os.path.join(kit_dir, *name[4:].split('/'))
        else:
            path = os.path.join(project.root, *name.split('/'))
        with open(path, 'rb') as f:
            return f.read()

    return compute_manifest(project, lock, platform, read_bytes, recomp_files)


def from_android_zip(zf, project, lock):
    """Compute an Android manifest from the packed buildtools.zip archive."""
    recomp_files = [n for n in zf.namelist() if n.startswith('kit/recomp/') and not n.endswith('/')]
    return compute_manifest(project, lock, 'android', zf.read, recomp_files)


def read_manifest(path):
    """Load a native-build.json / buildtools.json manifest, or {} if missing/invalid."""
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def stale_modules(manifest, build_record, out_dir, title=None):
    """Return the ordered list of module names that must be recompiled and compiled.

    A module is reused only when the recorded build is complete, matches the manifest's ABI,
    title (when provided), per-module input hash, and the output file still exists on disk
    with the recorded non-zero size.
    """
    modules = manifest.get('modules') or {}
    if not modules:
        return []
    if not isinstance(build_record, dict) or build_record.get('incomplete'):
        return list(modules)
    if build_record.get('abi') != manifest.get('abi'):
        return list(modules)
    if title and build_record.get('title') and build_record.get('title') != title:
        return list(modules)

    recorded = build_record.get('modules')
    if not isinstance(recorded, dict):
        return list(modules)
    recorded_hashes = build_record.get('module_hashes')
    if not isinstance(recorded_hashes, dict):
        recorded_hashes = {}

    stale = []
    for mod, expected in modules.items():
        fname = expected.get('filename', '')
        entry = recorded.get(fname)
        if isinstance(entry, dict):
            input_sha = entry.get('input_sha256')
            size = entry.get('size', 0)
        elif isinstance(entry, int):
            input_sha = recorded_hashes.get(fname)
            size = entry
        else:
            stale.append(mod)
            continue
        if input_sha != expected.get('sha256'):
            stale.append(mod)
            continue
        path = os.path.join(out_dir, fname)
        if not isinstance(size, int) or size <= 0 or not os.path.isfile(path) or os.path.getsize(path) != size:
            stale.append(mod)
    return stale


def is_up_to_date(manifest, build_record, out_dir, title=None):
    """True when the installed native modules match the release manifest completely."""
    if not manifest.get('native_build_sha256'):
        return False
    if not isinstance(build_record, dict) or build_record.get('incomplete'):
        return False
    if build_record.get('native_build_sha256') != manifest.get('native_build_sha256'):
        return False
    if build_record.get('abi') != manifest.get('abi'):
        return False
    return len(stale_modules(manifest, build_record, out_dir, title=title)) == 0
