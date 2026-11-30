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
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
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


def build(a, p):
    title, dumps = installed_module_dumps(a.game, p)
    if not title:
        fail(f'{p.name} is not installed')
    work = os.path.abspath(a.work)
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    free = shutil.disk_usage(work).free
    if free < WORK_SPACE:
        fail(f'the build needs about {WORK_SPACE // GB} GB of free space on the device ({free / GB:.1f} GB free)')
    elf_dir = os.path.join(work, 'elf')
    os.makedirs(elf_dir)
    for m, found in dumps.items():
        if not found:
            fail(f'the game did not load {m} while it ran: dump the modules again')
        shutil.copy2(found[0], os.path.join(elf_dir, m + '.elf'))

    start = time.time()
    gen = os.path.join(work, 'generated')
    for i, (m, target) in enumerate(p.modules.items()):
        say('step', f'Recompiling {m} ({i + 1}/{len(p.modules)})')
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

    # one job per core, as far as memory allows (a phone with 8 GB gets fewer)
    jobs = a.jobs or max(1, min(os.cpu_count() or 4, mem_available() // JOB_MEMORY))
    say('step', f'Compiling the native code ({jobs} at a time; this takes a while)')
    out = os.path.join(work, 'build')
    toolchain.build_modules(gen, list(p.modules.values()), out, a.toolchain, jobs, android=True)

    say('step', 'Putting the modules in place')
    for old in glob.glob(os.path.join(a.game, toolchain.DLL_PREFIX + '*.so')):
        os.remove(old)
    for so in sorted(glob.glob(os.path.join(out, toolchain.DLL_PREFIX + '*.so'))):
        shutil.copy2(so, a.game)
    record = os.path.join(a.game, 'android-build.json')
    with open(record, 'w', encoding='utf-8') as f:
        json.dump({'stamp': a.stamp, 'title': title, 'minutes': round((time.time() - start) / 60, 1)}, f, indent=1)
    shutil.rmtree(work, ignore_errors=True)
    print(f'built in {(time.time() - start) / 60:.1f} min', flush=True)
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
