"""The Python side of a game's setup on an Android device (ss-delta D27), run by the APK with the tools
android-build-tools.py packs (python.org's Python, capstone, zig): the device builds the game's native
modules from the player's own dump, as install-game.py does on a desktop. The APK's own native code does
the rest (installing the firmware and the dump, dumping the modules: the front end's --install-firmware,
--install-content and --dump-elfs).

usage (the tools' Python; <game> is the game's folder, the app's Android/data/<package>/files):
  android-setup.py firmware <work>     download the firmware from Sony into <work>/firmware/
  android-setup.py check <game>        the installed game's eboot.bin must be a build the port supports
  android-setup.py build <game> <work> <toolchain> [--jobs N] [--stamp TEXT]
                                       recompile and compile the dumped modules (<game>/<id>/elfdumps/)
                                       into <game>/ssd_aot_*.so; <game>/android-build.json records
                                       --stamp (what built them); <work> is removed afterwards
  [--project DIR]                      the folder with game.json (default: the one holding this kit)

Lines starting with "@ " are for the app's screen: "@ step <text>", "@ error <text>", "@ done".
"""
import argparse
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
import build_fingerprint  # noqa: E402
import toolchain  # noqa: E402
from gameproject import Project  # noqa: E402

# a build's peak: one compiler process takes up to 1.8 GB (eboot's largest files), the work files 4.4 GB
GB = 1 << 30
JOB_MEMORY = 2 * GB
WORK_SPACE = 5 * GB


def say(kind, text=''):
    print(f'@ {kind} {text}'.rstrip(), flush=True)


def fail(text):
    say('error', text)
    sys.exit(1)


def mem_available():
    try:
        with open('/proc/meminfo') as f:
            for line in f:
                if line.startswith('MemAvailable:'):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def firmware(a):
    import importlib.util
    spec = importlib.util.spec_from_file_location('fetch_firmware', os.path.join(TOOLS, 'fetch-firmware.py'))
    fetch_firmware = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fetch_firmware)
    say('step', 'Downloading the firmware from Sony')
    for path in fetch_firmware.fetch(os.path.join(a.work, 'firmware')):
        print(path, flush=True)
    say('done')


def check(a, p):
    fs = os.path.join(a.game, 'fs')
    title = p.installed_title(fs)
    if not title:
        fail(f'{p.name} is not installed ({" or ".join(p.title_ids)}): the dump holds another game, or none')
    eboot = os.path.join(fs, 'ux0', 'app', title, 'eboot.bin')
    h = hashlib.sha256()
    with open(eboot, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    build = p.eboot_sha256.get(h.hexdigest())
    if p.eboot_sha256 and not build:
        fail(f'the installed game ({title}): ' + p.unsupported_eboot(h.hexdigest(), 'the setup log'))
    print(f'{title}: {build or "eboot.bin"}', flush=True)
    say('done')


def installed_module_dumps(game, p):
    """Choose an installed region with a complete dump, keeping project order."""
    first = (None, {})
    for title in p.installed_titles(os.path.join(game, 'fs')):
        folder = os.path.join(game, p.id, 'elfdumps', title)
        dumps = {module: glob.glob(os.path.join(folder, f'*_{module}.elf')) for module in p.modules}
        if all(dumps.values()):
            return title, dumps
        if first[0] is None:
            first = title, dumps
    return first


def write_build_record(path, data):
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    os.replace(path + '.tmp', path)


def build(a, p):
    title, dumps = installed_module_dumps(a.game, p)
    if not title:
        fail(f'{p.name} is not installed')
    record = os.path.join(a.game, 'android-build.json')
    existing = build_fingerprint.read_manifest(record)
    manifest = build_fingerprint.read_manifest(os.path.join(p.root, 'native-build.json'))
    if manifest.get('modules'):
        to_build = build_fingerprint.stale_modules(manifest, existing, a.game, title=title)
    else:
        to_build = list(p.modules)
    selected = {m: p.modules[m] for m in to_build if m in p.modules}
    if len(selected) < len(p.modules):
        reused = len(p.modules) - len(selected)
        print(f'Incremental build: rebuilding {len(selected)}/{len(p.modules)} modules '
              f'({", ".join(selected) or "none"}), reusing {reused}', flush=True)

    work = os.path.abspath(a.work)
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    if selected:
        free = shutil.disk_usage(work).free
        if free < WORK_SPACE:
            fail(f'the build needs about {WORK_SPACE // GB} GB of free space on the device ({free / GB:.1f} GB free)')
    elf_dir = os.path.join(work, 'elf')
    os.makedirs(elf_dir)
    for m in selected:
        found = dumps.get(m)
        if not found:
            fail(f'the game did not load {m} while it ran: dump the modules again')
        shutil.copy2(found[0], os.path.join(elf_dir, m + '.elf'))

    start = time.monotonic()
    gen = os.path.join(work, 'generated')
    for i, (m, target) in enumerate(selected.items()):
        module_start = time.monotonic()
        say('step', f'Recompiling {m} ({i + 1}/{len(selected)})')
        base = p.recompile_args(m)
        cmd = [sys.executable, os.path.join(KIT, 'recomp', 'recompile.py'), os.path.join(elf_dir, m + '.elf'),
               os.path.join(gen, target), '--progress'] + base
        tail = []
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as proc:
            for raw in proc.stdout:
                line = raw.rstrip('\r\n')
                if line.startswith('@ progress '):
                    print(line, flush=True)
                elif 'recompiled' in line or 'code hash' in line:
                    print(' ', line, flush=True)
                else:
                    tail.append(line)
                    if len(tail) > 40:
                        tail.pop(0)
            rc = proc.wait()
        if rc:
            for line in tail:
                print(line, flush=True)
            fail(f'recompiling {m} failed')
        print(f'Recompiled {m} in {time.monotonic() - module_start:.1f} s', flush=True)

    # one job per core, as far as memory allows (a phone with 8 GB gets fewer)
    compile_start = time.monotonic()
    out = os.path.join(work, 'build')
    if selected:
        cpus = os.cpu_count() or 4
        available = mem_available()
        jobs = a.jobs or max(1, min(cpus, available // JOB_MEMORY))
        memory = f'{available / GB:.2f} GiB available' if available else 'available memory unknown'
        print(f'Compiler resources: {cpus} logical CPUs, {memory}, {jobs} workers', flush=True)
        say('step', f'Compiling the native code ({jobs} at a time; this takes a while)')
        toolchain.build_modules(gen, list(selected.values()), out, a.toolchain, jobs, android=True)

    install_start = time.monotonic()
    say('step', 'Putting the modules in place')
    built_names = set()
    modules = {}
    for mod, target in p.modules.items():
        name = f'{toolchain.DLL_PREFIX}{target}.so'
        if mod in selected:
            size = os.path.getsize(os.path.join(out, name))
            if not size:
                fail(f'the built module {name} is empty')
            built_names.add(name)
        else:
            size = os.path.getsize(os.path.join(a.game, name))
        modules[name] = size

    # An interrupted replacement must never leave a record that says the modules can be reused.
    # Stage beside the final files because the private build folder may be on a different volume.
    if built_names:
        with tempfile.TemporaryDirectory(prefix='.native-modules-', dir=a.game) as staged:
            for name in built_names:
                shutil.copy2(os.path.join(out, name), staged)
            write_build_record(record, {'title': title, 'incomplete': True})
            for name in built_names:
                os.replace(os.path.join(staged, name), os.path.join(a.game, name))
    for old in glob.glob(os.path.join(a.game, toolchain.DLL_PREFIX + '*.so')):
        if os.path.basename(old) not in modules:
            os.remove(old)

    finish = time.monotonic()
    timings = {'generation': round(compile_start - start, 1), 'compilation': round(install_start - compile_start, 1),
               'install': round(finish - install_start, 1)}
    data = {'stamp': a.stamp, 'title': title, 'modules': modules, 'seconds': timings,
            'minutes': round((finish - start) / 60, 1)}
    if manifest.get('modules'):
        data['abi'] = manifest.get('abi')
        data['native_build_sha256'] = manifest.get('native_build_sha256')
        data['module_hashes'] = {info['filename']: info['sha256'] for info in manifest['modules'].values()}
    write_build_record(record, data)
    shutil.rmtree(work, ignore_errors=True)
    print('Build timings ' + ', '.join(f'{phase} {seconds:.1f} s' for phase, seconds in timings.items()), flush=True)
    print(f'built in {(finish - start) / 60:.1f} min', flush=True)
    say('done')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--project', default=os.path.dirname(KIT))
    sub = ap.add_subparsers(dest='command', required=True)
    f = sub.add_parser('firmware')
    f.add_argument('work')
    c = sub.add_parser('check')
    c.add_argument('game')
    b = sub.add_parser('build')
    b.add_argument('game')
    b.add_argument('work')
    b.add_argument('toolchain')
    b.add_argument('--jobs', type=int, default=0)
    b.add_argument('--stamp', default='')
    a = ap.parse_args()
    if a.command == 'firmware':
        return firmware(a)
    p = Project(a.project)
    return check(a, p) if a.command == 'check' else build(a, p)


if __name__ == '__main__':
    main()
