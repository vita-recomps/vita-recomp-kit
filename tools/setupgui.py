"""The setup's windows (Tk). Window asks for the dump's parts and the playable folder, then runs setup.py with them in a hidden console and shows its progress.
AndroidWindow (setup.py --android) asks how the Android device is connected and runs setup.py
--android --console the same way. setup.py stays the one place that does the work, so the windows and
the command line do the same thing.
"""
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

import dumpinfo
from gameproject import MACOS, WINDOWS
from setup_i18n import LANGUAGES, SetupLanguage

# a console of its own that no one sees, which every program the setup starts shares (Windows)
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

STAGES = [
    # (pattern in setup.py's output, what the window says)
    (r'^1/3 ', 'download_tools'),
    (r'^installing ', 'install_game'),
    (r'^running the game for (\d+)', 'find_code'),
    (r'^recompiling ', 'translate_code'),
    (r'^compiling', 'compile_code'),
    (r'^3/3 done', 'done'),
]
ANDROID_STAGES = [
    (r'^android 1/3 ', 'build_android'),
    (r'^android 2/3 ', 'download_adb'),
    (r'^android 3/3 ', 'copy_device'),
    (r'^installing ', 'install_game'),
    (r'^copying .* to the device', 'copy_device'),
    (r'^copying \d+ modules', 'copy_modules'),
    (r'^android done', 'done'),
]
UPDATE_STAGES = [
    (r'^updating ', 'update_preparing'),
    (r'^(?:using cached |running the game for )', 'update_reading_code'),
    (r'^recompiling ', 'translate_code'),
    (r'^compiling', 'compile_code'),
    (r'^update done', 'update_done'),
]


find_licence = dumpinfo.find_licence  # a pkg's licence next to it


def is_game_built(game, out):
    """True when the game has both an installed eboot.bin and a completed build (build.json or
    recompiled modules), so a failed/aborted install isn't mistaken for a built game."""
    ids = [game['title_id']] + game.get('other_title_ids', [])
    has_eboot = any(os.path.exists(os.path.join(out, 'fs', 'ux0', 'app', i, 'eboot.bin')) for i in ids)
    if not has_eboot:
        return False
    if os.path.exists(os.path.join(out, game['id'], 'build.json')):
        return True
    try:
        return any(f.startswith('ssd_aot_') for f in os.listdir(out))
    except OSError:
        return False


class Part:
    """One part of the dump: a path and, for a pkg (or a dump without one inside), its licence. The
    licence row shows only when it is needed; the whole part can stand aside as included in another
    part's dump (the update in the game's zip)."""

    def __init__(self, window, parent, row, label, required, **fields):
        self.text = window.text
        self.path = tk.StringVar()
        self.licence = tk.StringVar()
        self.required = required
        self.included = False
        self.needs_licence = None  # the window's verdict for a zip or folder (dumpinfo); None: only a pkg
        self.label = window.widget(ttk.Label, parent, label, fields=fields)
        self.label.grid(row=row, column=0, sticky='w', padx=(0, 8), pady=2)
        self.entry = ttk.Entry(parent, textvariable=self.path, width=60)
        self.entry.grid(row=row, column=1, sticky='ew', pady=2)
        self.note = ttk.Label(parent, foreground='gray')
        self.note.grid(row=row, column=1, sticky='w', pady=2)
        self.note.grid_remove()
        self.buttons = [window.widget(ttk.Button, parent, 'file', command=self.pick_file),
                        window.widget(ttk.Button, parent, 'folder', command=self.pick_folder)]
        self.buttons[0].grid(row=row, column=2, padx=2)
        self.buttons[1].grid(row=row, column=3, padx=2)
        self.licence_row = [window.widget(ttk.Label, parent, 'licence'),
                            ttk.Entry(parent, textvariable=self.licence, width=60),
                            window.widget(ttk.Button, parent, 'browse', command=self.pick_licence)]
        self.licence_row[0].grid(row=row + 1, column=0, sticky='w', padx=(0, 8))
        self.licence_row[1].grid(row=row + 1, column=1, sticky='ew', pady=(0, 6))
        self.licence_row[2].grid(row=row + 1, column=2, padx=2, pady=(0, 6))
        self.path.trace_add('write', lambda *_: self.show_licence())
        self.show_licence()

    def show_licence(self):
        """The licence row: for a pkg, or a zip or folder found without its licence inside."""
        path = self.path.get().strip().strip('"').lower()
        show = not self.included and (path.endswith('.pkg') or bool(self.needs_licence))
        self.licence_shown = show
        for w in self.licence_row:
            w.grid() if show else w.grid_remove()

    def set_included(self, text):
        """text: this part is in another part's dump (a note replaces the path); '' asks for it again."""
        self.included = bool(text)
        self.note['text'] = text
        for w in [self.entry] + self.buttons:
            w.grid_remove() if self.included else w.grid()
        self.note.grid() if self.included else self.note.grid_remove()
        self.show_licence()

    def pick_file(self):
        f = filedialog.askopenfilename(filetypes=[(self.text('game_dump'), '*.pkg *.zip *.vpk'),
                                                   (self.text('all_files'), '*.*')])
        if f:
            self.path.set(os.path.normpath(f))
            if f.lower().endswith('.pkg') and not self.licence.get():
                self.licence.set(find_licence(f))

    def pick_folder(self):
        d = filedialog.askdirectory()
        if d:
            self.path.set(os.path.normpath(d))
            self.licence.set('')

    def pick_licence(self):
        f = filedialog.askopenfilename(filetypes=[(self.text('licence'), 'work.bin *.rif'),
                                                   (self.text('all_files'), '*.*')])
        if f:
            self.licence.set(os.path.normpath(f))

    def args(self):
        path = self.path.get().strip().strip('"')
        if not path or self.included:
            return []
        out = ['--install', path]
        lic = self.licence.get().strip().strip('"')
        if lic and self.licence_shown:
            out += ['--license', lic] if os.path.exists(lic) else ['--zrif', lic]
        return out


class Window:
    def __init__(self, game, setup_py, out, exe, offline_paths=(), jobs=None):
        """out: the game's folder, where it is built; exe: the game's executable (which started this
        window and waits for it); offline_paths: setup.py's --offline, the folder row's first value;
        jobs: setup.py's --jobs, passed on to the setup the window runs (ss-delta #84)."""
        self.game = game
        self.exe = exe
        self.setup_py = setup_py
        self.out = out
        self.root = tk.Tk()
        self.init_language('setup')
        self.root.minsize(760, 0)
        self.lines = queue.Queue()
        self.proc = None
        self.built = False
        self.result = 1  # setup.py's exit code: 1 cancelled, 0 Play, 2 built but closed
        self.shortcut = tk.BooleanVar(value=True)
        self.steam = tk.BooleanVar(value=True)  # Linux: setup.py --steam
        self.stage = tk.StringVar(value='')
        self.extra_args = []  # more setup.py arguments (tests: --cache)
        self.jobs = jobs
        self.stages = STAGES

        f = ttk.Frame(self.root, padding=12)
        f.grid(sticky='nsew')
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)
        ttk.Label(f, text=game['name'], font=('Segoe UI', 14, 'bold')).grid(sticky='w')
        self.language_row(f)
        self.widget(ttk.Label, f, 'desktop_intro',
                    fields={'ids': ', '.join([game['title_id']] + game.get('other_title_ids', []))},
                    wraplength=720, justify='left').grid(sticky='w', pady=(4, 10))

        dump = self.widget(ttk.LabelFrame, f, 'dump_formats', padding=8)
        dump.grid(sticky='ew')
        dump.columnconfigure(1, weight=1)
        self.parts = [Part(self, dump, 0, 'game', True), Part(self, dump, 2, 'update', False)]
        self.addons = []
        self.addon_frame = dump
        self.addon_row = 4
        self.add_button = self.widget(ttk.Button, dump, 'pick_addon', command=self.add_addon)
        self.add_button.grid(row=100, column=1, sticky='w', pady=(4, 0))
        self.dump_note = ttk.Label(dump, foreground='gray', text=self.text('dump_hint'), wraplength=560, justify='left')
        self.dump_note.grid(row=101, column=1, sticky='w')
        self.check_pending = None
        self.parts[0].path.trace_add('write', self.watch_dump)

        # files the downloads are taken from (setup.py --offline): a folder --download-only made, the PUPs
        files = self.widget(ttk.LabelFrame, f, 'offline_title', padding=8)
        files.grid(sticky='ew', pady=(10, 0))
        files.columnconfigure(0, weight=1)
        self.offline = tk.StringVar(value=offline_paths[0] if offline_paths else '')
        self.offline_more = list(offline_paths[1:])
        ttk.Entry(files, textvariable=self.offline).grid(row=0, column=0, sticky='ew')
        self.widget(ttk.Button, files, 'folder', command=self.pick_offline).grid(row=0, column=1, padx=(6, 0))
        self.widget(ttk.Label, files, 'offline_help', foreground='gray', wraplength=700, justify='left').grid(
            row=1, column=0, columnspan=2, sticky='w')

        self.widget(ttk.Label, f, 'game_folder', fields={'path': out},
                    foreground='gray', wraplength=720, justify='left').grid(sticky='w', pady=(10, 0))

        shortcut = 'shortcut_windows' if WINDOWS else 'shortcut_macos' if MACOS else 'shortcut_linux'
        self.widget(ttk.Checkbutton, f, shortcut, variable=self.shortcut).grid(sticky='w', pady=(4, 0))
        if not WINDOWS and not MACOS:
            self.widget(ttk.Checkbutton, f, 'shortcut_steam', variable=self.steam).grid(sticky='w')

        buttons = ttk.Frame(f)
        buttons.grid(sticky='ew', pady=(12, 0))
        self.install = self.widget(ttk.Button, buttons, 'build', command=self.start)
        self.install.grid(row=0, column=0)
        self.rebuild_btn = None
        col = 1
        if is_game_built(game, out):
            self.rebuild_btn = self.widget(ttk.Button, buttons, 'rebuild_code', command=self.start_rebuild_installed)
            self.rebuild_btn.grid(row=0, column=col, padx=(6, 0))
            col += 1
        self.play = self.widget(ttk.Button, buttons, 'play', command=self.launch, state='disabled')
        self.play.grid(row=0, column=col, padx=6)
        self.open = self.widget(ttk.Button, buttons, 'open_folder', command=self.open_folder, state='disabled')
        self.open.grid(row=0, column=col + 1)

        ttk.Label(f, textvariable=self.stage, font=('Segoe UI', 10, 'bold'), wraplength=720, justify='left').grid(sticky='w', pady=(12, 2))
        self.add_log(f)
        self.root.protocol('WM_DELETE_WINDOW', self.close)

    def jobs_args(self):
        """--jobs for the setup.py this window runs, when it was given one: the window would
        otherwise let the setup choose its own number of parallel compiles (ss-delta #84)."""
        return ['--jobs', str(self.jobs)] if self.jobs else []

    def init_language(self, title):
        self.language = SetupLanguage(os.path.join(self.out, self.game['id'], 'setup-language'))
        self.text = self.language.text
        self.title_key = title
        self.localized = []
        self.stage_message = None
        self.update_title()

    def update_title(self):
        self.root.title(f'{self.game["name"]}: {self.text(self.title_key)}')

    def widget(self, kind, parent, key, *, fields=None, **options):
        fields = fields or {}
        widget = kind(parent, text=self.text(key, **fields), **options)
        self.localized.append((widget, key, fields))
        return widget

    def language_row(self, parent):
        row = ttk.Frame(parent)
        row.grid(sticky='w', pady=(4, 0))
        self.widget(ttk.Label, row, 'language').pack(side='left', padx=(0, 8))
        self.language_picker = ttk.Combobox(row, state='readonly', width=22)
        self.language_picker.pack(side='left')
        self.update_language_picker()
        self.language_picker.bind('<<ComboboxSelected>>', self.change_language)

    def update_language_picker(self):
        self.language_picker['values'] = [self.text('system_language'), *LANGUAGES.values()]
        self.language_picker.current(['auto', *LANGUAGES].index(self.language.selection))

    def change_language(self, _):
        self.language.select(['auto', *LANGUAGES][self.language_picker.current()])
        self.update_title()
        self.update_language_picker()
        for widget, key, fields in self.localized:
            widget['text'] = self.text(key, **fields)
        if self.stage_message:
            key, fields = self.stage_message
            self.set_stage(key, **fields)
        if hasattr(self, 'parts'):
            self.watch_dump()

    def set_stage(self, key, **fields):
        self.stage_message = key, fields
        self.stage.set(self.text(key, **fields))

    def add_log(self, f):
        """The progress bar and the setup's output, at the bottom of frame f."""
        self.bar = ttk.Progressbar(f, mode='determinate', maximum=len(self.stages) - 1)
        self.bar.grid(sticky='ew')
        log = ttk.Frame(f)
        log.grid(sticky='nsew', pady=(6, 0))
        f.rowconfigure(log.grid_info()['row'], weight=1)
        log.columnconfigure(0, weight=1)
        log.rowconfigure(0, weight=1)
        self.log = tk.Text(log, height=12, wrap='word', font=('Consolas', 9), state='disabled')
        self.log.grid(row=0, column=0, sticky='nsew')
        sb = ttk.Scrollbar(log, command=self.log.yview)
        sb.grid(row=0, column=1, sticky='ns')
        self.log['yscrollcommand'] = sb.set

    def watch_dump(self, *_):
        """The game's path changed (picked or typed): look into the dump once typing pauses."""
        if self.check_pending:
            self.root.after_cancel(self.check_pending)
        self.check_pending = self.root.after(400, self.check_dump)

    def check_dump(self):
        """What the game's dump already holds (dumpinfo): its licence and the update aren't asked for
        again. A pkg is encrypted: it keeps both rows."""
        self.check_pending = None
        game, update = self.parts
        path = game.path.get().strip().strip('"')
        found = None
        if path and not path.lower().endswith('.pkg') and os.path.exists(path):
            found = dumpinfo.inspect(path)
        ids = [self.game['title_id']] + self.game.get('other_title_ids', [])
        info = dumpinfo.summary(found, ids) if found is not None else None
        game.needs_licence = bool(info and info['game'] and not info['game']['licence'])
        game.show_licence()
        need = dumpinfo.supported_version(self.game, info)
        have = info['version'] if info else None
        update.set_included(self.text('included_update', version=dumpinfo.label(have))
                            if info and info['game'] and have and need and have >= need else '')
        if not info:
            self.dump_note['text'] = self.text('dump_hint')
        elif not info['game'] and not info['update']:
            self.dump_note['text'] = self.text('no_titles', ids=', '.join(ids))
        elif not info['game']:
            tid = info['update']['title_id']
            self.dump_note['text'] = self.text('only_update', version=dumpinfo.label(dumpinfo.version(
                info['update']['version'])), id=tid)
        else:
            held = []
            if info['game']:
                licence = ('has_licence' if info['game']['licence'] else
                           'account_licence' if info['game'].get('account_licence') else 'missing_licence')
                held.append(self.text('found_game', version=dumpinfo.label(dumpinfo.version(info['game']['version'])),
                                      licence=self.text(licence)))
            if info['update']:
                held.append(self.text('found_update', version=dumpinfo.label(dumpinfo.version(info['update']['version']))))
            if info['add-ons']:
                held.append(self.text('found_addons', count=info['add-ons']))
            if info['mods']:
                held.append(self.text('found_mod'))
            text = self.text('found_dump', parts=', '.join(held))
            if need and (not have or have < need):
                text += ' ' + self.text('need_version', version=dumpinfo.label(need))
            if game.needs_licence and info['game'].get('account_licence'):
                tid = info['game']['title_id']
                path = f'ux0:nonpdrm/license/app/{tid}/6488b73b912a753a492e2714e9b38bc7.rif'
                text += ' ' + self.text('need_nonpdrm', path=path)
            elif game.needs_licence:
                text += ' ' + self.text('need_licence')
            self.dump_note['text'] = text

    def pick_offline(self):
        d = filedialog.askdirectory()
        if d:
            self.offline.set(os.path.normpath(d))

    def add_addon(self):
        part = Part(self, self.addon_frame, self.addon_row, 'addon_number', False, count=len(self.addons) + 1)
        self.addons.append(part)
        self.addon_row += 2
        part.pick_file()

    def write(self, text):
        self.log['state'] = 'normal'
        # progress lines ("  12 / 447 MB ...", "  25/82") replace the previous one
        if re.match(r'^\s+[\d,]+ ?/ ?[\d,]+', text) and getattr(self, 'last_progress', False):
            self.log.delete('end-2l', 'end-1l')
        self.last_progress = bool(re.match(r'^\s+[\d,]+ ?/ ?[\d,]+', text))
        self.log.insert('end', text + '\n')
        self.log.see('end')
        self.log['state'] = 'disabled'

    def start(self):
        parts = [p for p in self.parts + self.addons]
        ids = [self.game['title_id']] + self.game.get('other_title_ids', [])
        built = is_game_built(self.game, self.out)
        # the game built already: add-ons and mods alone are installed (setup.py builds nothing again)
        addons_only = built and not any(p.path.get().strip() for p in self.parts) and \
            any(p.path.get().strip() for p in self.addons)
        if not parts[0].path.get().strip() and not addons_only:
            messagebox.showerror(self.text('setup'), self.text('choose_game_built' if built else 'choose_game'))
            return
        for p in parts:
            path = p.path.get().strip().strip('"')
            if path and not os.path.exists(path):
                messagebox.showerror(self.text('setup'), self.text('missing_path', path=path))
                return
        part_paths = [p.path.get().strip().strip('"') for p in parts if p.path.get().strip()]
        # only the update, not the game: the install would fail after the downloads (an update alone
        # is fine over a built game)
        missing = None if built else dumpinfo.missing_game(part_paths, ids)
        if missing:
            messagebox.showerror(self.text('setup'), self.text('cannot_install', detail=missing))
            return
        missing_upd = dumpinfo.missing_update(part_paths, self.game)
        if missing_upd:
            messagebox.showerror('Setup', f'The game can\'t be installed from this: {missing_upd}')
            return
        missing_upd = dumpinfo.missing_update(part_paths, self.game)
        if missing_upd:
            messagebox.showerror('Setup', f'The game can\'t be installed from this: {missing_upd}')
            return
        if built and not addons_only and \
                not messagebox.askyesno(self.text('setup'), self.text('confirm_rebuild')):
            return
        args = [a for p in parts for a in p.args()]
        folder = self.offline.get().strip().strip('"')
        if folder and not os.path.exists(folder):
            messagebox.showerror(self.text('setup'), self.text('missing_path', path=folder))
            return
        args += [a for d in ([folder] if folder else []) + self.offline_more for a in ('--offline', d)]
        # Windows: python.exe beside the pythonw.exe that runs the window, for a console the setup's
        # programs share; Linux and macOS: the same interpreter
        python = os.path.join(os.path.dirname(sys.executable), 'python.exe') if WINDOWS else sys.executable
        cmd = [python, '-I', '-u', self.setup_py, *args, '--exe', self.exe, *self.jobs_args(), *self.extra_args]
        if self.shortcut.get():
            cmd.append('--shortcut')
        if not WINDOWS and not MACOS and self.steam.get():
            cmd.append('--steam')
        self.install['state'] = 'disabled'
        if self.rebuild_btn:
            self.rebuild_btn['state'] = 'disabled'
        self.stages = STAGES
        self.bar['maximum'] = len(self.stages) - 1
        self.bar['value'] = 0
        self.set_stage(STAGES[0][1])
        # Windows: a hidden console; Linux and macOS: a process group of its own, so Close can stop all of it
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     env=dict(os.environ, VITA_RECOMP_CONFIRM_ADDONS='1',
                                              VITA_RECOMP_SETUP_LANGUAGE=self.language.effective_language),
                                     encoding='utf-8', errors='replace',
                                     creationflags=NO_WINDOW, start_new_session=not WINDOWS)
        threading.Thread(target=self.read, daemon=True).start()
        self.root.after(100, self.poll)

    def start_rebuild_installed(self):
        """Rebuild native code directly from the installed game in fs/ without re-selecting a dump."""
        if not messagebox.askyesno(self.text('setup'), self.text('confirm_rebuild_installed')):
            return
        python = os.path.join(os.path.dirname(sys.executable), 'python.exe') if WINDOWS else sys.executable
        cmd = [python, '-I', '-u', self.setup_py, '--update', '--console', '--rebuild', '--exe', self.exe,
               *self.jobs_args(), *self.extra_args]
        self.install['state'] = 'disabled'
        if self.rebuild_btn:
            self.rebuild_btn['state'] = 'disabled'
        self.stages = UPDATE_STAGES
        self.bar['maximum'] = len(self.stages) - 1
        self.bar['value'] = 0
        self.set_stage(UPDATE_STAGES[0][1])
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     env=dict(os.environ, VITA_RECOMP_SETUP_LANGUAGE=self.language.effective_language),
                                     encoding='utf-8', errors='replace',
                                     creationflags=NO_WINDOW, start_new_session=not WINDOWS)
        threading.Thread(target=self.read, daemon=True).start()
        self.root.after(100, self.poll)

    def read(self):
        for line in self.proc.stdout:
            self.lines.put(line.rstrip('\n'))
        self.lines.put(None)

    def poll(self):
        try:
            while True:
                line = self.lines.get_nowait()
                if line is None:
                    self.finished(self.proc.wait())
                    return
                self.write(line)
                for i, (pattern, key) in enumerate(self.stages):
                    if re.match(pattern, line) and i >= self.bar['value']:
                        self.bar['value'] = i
                        self.set_stage(key)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def finished(self, code):
        self.proc = None
        self.install['state'] = 'normal'
        if self.rebuild_btn:
            self.rebuild_btn['state'] = 'normal'
        if code == 0:
            self.built = True
            self.bar['value'] = self.bar['maximum']
            self.set_stage('desktop_done')
            self.play['state'] = 'normal'
            self.open['state'] = 'normal'
            self.play.focus_set()
        else:
            self.set_stage('setup_failed')

    def launch(self):
        """Play: the game, which started this window and waits for it, carries on."""
        self.result = 0
        self.root.destroy()

    def open_folder(self):
        if WINDOWS:
            os.startfile(self.out)
        elif MACOS:
            subprocess.Popen(['open', self.out])
        else:
            subprocess.Popen(['xdg-open', self.out])

    def close(self):
        if self.proc and not messagebox.askyesno(self.text('setup'), self.text('confirm_stop')):
            return
        self.result = 2 if self.built else 1
        if self.proc and WINDOWS:
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(self.proc.pid)], capture_output=True,
                           creationflags=NO_WINDOW)
        elif self.proc:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        self.root.destroy()

    def run(self):
        """The window until it closes; setup.py's exit code (0 Play, 2 built and closed, 1 not built)."""
        self.root.mainloop()
        return self.result


class AndroidWindow(Window):
    """setup.py --android: the game, built on this computer, onto an Android device (the release's APK,
    the game's files, its modules built for Android). Asks how the device is connected and for Google's
    licence (adb), then runs setup.py --android --console with that."""

    def __init__(self, game, setup_py, out, exe):
        import android as droid
        self.game, self.exe, self.setup_py, self.out = game, exe, setup_py, out
        self.root = tk.Tk()
        self.init_language('android_device')
        self.root.minsize(760, 0)
        self.lines = queue.Queue()
        self.proc = None
        self.built = False
        self.result = 1  # 0: copied to the device
        self.stages = ANDROID_STAGES
        self.stage = tk.StringVar(value='')
        self.extra_args = []
        self.installed_adb = droid.find_adb(required=False)
        self.accepted = tk.BooleanVar(value=bool(self.installed_adb))
        self.way = tk.StringVar(value='wifi')
        self.pair = tk.StringVar()
        self.code = tk.StringVar()
        self.connect = tk.StringVar()
        modules = os.path.join(out, 'android')
        self.have_modules = os.path.isdir(modules) and any(n.endswith('.so') for n in os.listdir(modules))
        self.rebuild = tk.BooleanVar(value=not self.have_modules)
        with open(droid.LOCK, encoding='utf-8') as fh:
            licence_url = json.load(fh)['license_url']

        f = ttk.Frame(self.root, padding=12)
        f.grid(sticky='nsew')
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)
        self.widget(ttk.Label, f, 'transfer_title', fields={'game': game['name']},
                    font=('Segoe UI', 14, 'bold')).grid(sticky='w')
        self.language_row(f)
        self.widget(ttk.Label, f, 'transfer_intro', wraplength=720, justify='left').grid(sticky='w', pady=(4, 10))

        dev = self.widget(ttk.LabelFrame, f, 'developer_options', padding=8)
        dev.grid(sticky='ew')
        dev.columnconfigure(1, weight=1)
        self.widget(ttk.Radiobutton, dev, 'wifi', variable=self.way, value='wifi',
                    command=self.show_way).grid(row=0, column=0, columnspan=3, sticky='w')
        self.wifi = ttk.Frame(dev)
        self.wifi.grid(row=1, column=0, columnspan=3, sticky='ew', padx=(22, 0))
        self.wifi.columnconfigure(4, weight=1)  # the fields stay beside their labels
        self.widget(ttk.Label, self.wifi, 'wifi_pair', foreground='gray', wraplength=660, justify='left').grid(
            row=0, column=0, columnspan=4, sticky='w')
        self.widget(ttk.Label, self.wifi, 'address').grid(row=1, column=0, sticky='w', pady=(4, 0))
        ttk.Entry(self.wifi, textvariable=self.pair, width=24).grid(row=1, column=1, sticky='w', pady=(4, 0))
        self.widget(ttk.Label, self.wifi, 'pairing_code').grid(row=1, column=2, sticky='w', padx=(12, 4), pady=(4, 0))
        ttk.Entry(self.wifi, textvariable=self.code, width=10).grid(row=1, column=3, sticky='w', pady=(4, 0))
        self.widget(ttk.Label, self.wifi, 'wifi_connect', foreground='gray', wraplength=660,
                    justify='left').grid(row=2, column=0, columnspan=4, sticky='w', pady=(4, 0))
        ttk.Entry(self.wifi, textvariable=self.connect, width=24).grid(row=3, column=1, sticky='w')
        self.widget(ttk.Radiobutton, dev, 'usb', variable=self.way, value='usb',
                    command=self.show_way).grid(row=2, column=0, columnspan=3, sticky='w', pady=(6, 0))

        lic = ttk.Frame(f)
        lic.grid(sticky='w', pady=(10, 0))
        if self.installed_adb:
            self.widget(ttk.Label, lic, 'installed_adb', fields={'path': self.installed_adb},
                        foreground='gray', wraplength=720, justify='left').grid(row=0, column=0, sticky='w')
        else:
            self.widget(ttk.Checkbutton, lic, 'accept_adb', variable=self.accepted).grid(row=0, column=0)
            link = self.widget(ttk.Label, lic, 'read_licence', foreground='blue', cursor='hand2')
            link.grid(row=0, column=1, padx=4)
            link.bind('<Button-1>', lambda e: webbrowser.open(licence_url))
        if self.have_modules:
            self.widget(ttk.Checkbutton, f, 'rebuild_android', variable=self.rebuild).grid(sticky='w', pady=(4, 0))

        buttons = ttk.Frame(f)
        buttons.grid(sticky='ew', pady=(12, 0))
        self.install = self.widget(ttk.Button, buttons, 'copy_device', command=self.start)
        self.install.grid(row=0, column=0)
        self.widget(ttk.Button, buttons, 'close', command=self.close).grid(row=0, column=1, padx=6)
        self.play = self.open = None

        ttk.Label(f, textvariable=self.stage, font=('Segoe UI', 10, 'bold'), wraplength=720,
                  justify='left').grid(sticky='w', pady=(12, 2))
        self.add_log(f)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        if not is_game_built(game, out):
            self.install['state'] = 'disabled'
            self.set_stage('build_on_pc_first')

    def show_way(self):
        if self.way.get() == 'wifi':
            self.wifi.grid()
        else:
            self.wifi.grid_remove()

    def start(self):
        if not self.installed_adb and not self.accepted.get():
            messagebox.showerror(self.text('android_device'), self.text('adb_licence_required'))
            return
        args = ['--android', '--console', '--exe', self.exe, *self.extra_args]
        if not self.installed_adb:
            args.append('--accept-android-sdk-license')
        if not self.rebuild.get():
            args.append('--push-only')
        pair, code, connect = (v.get().strip() for v in (self.pair, self.code, self.connect))
        if self.way.get() == 'wifi':
            if pair and not code:
                messagebox.showerror(self.text('android_device'), self.text('pairing_code_required'))
                return
            if pair:
                args += ['--pair', pair, '--code', code]
            if connect:
                args += ['--connect', connect]
        python = os.path.join(os.path.dirname(sys.executable), 'python.exe') if WINDOWS else sys.executable
        cmd = [python, '-I', '-u', self.setup_py, *args]
        self.install['state'] = 'disabled'
        self.bar['value'] = 0
        self.set_stage(self.stages[0][1] if self.rebuild.get() else self.stages[1][1])
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     encoding='utf-8', errors='replace',
                                     creationflags=NO_WINDOW, start_new_session=not WINDOWS)
        threading.Thread(target=self.read, daemon=True).start()
        self.root.after(100, self.poll)

    def finished(self, code):
        self.proc = None
        self.install['state'] = 'normal'
        if self.rebuild_btn:
            self.rebuild_btn['state'] = 'normal'
        if code == 0:
            self.result = 0
            self.built = True
            self.have_modules = True
            self.rebuild.set(False)
            self.bar['value'] = self.bar['maximum']
            self.set_stage('transfer_done', game=self.game['name'])
        else:
            self.set_stage('transfer_failed')

    def close(self):
        if self.proc and not messagebox.askyesno(self.text('android_device'), self.text('confirm_stop')):
            return
        if self.proc and WINDOWS:
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(self.proc.pid)], capture_output=True,
                           creationflags=NO_WINDOW)
        elif self.proc:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        self.root.destroy()


class UpdateWindow(Window):
    """Focused automatic update window shown when a newer release changes native build inputs.
    Starts rebuilding stale modules immediately from the already-installed game and launches the
    game automatically on completion (unless the user unchecks the option)."""

    def __init__(self, game, setup_py, out, exe, stale_modules, rebuild=False, jobs=None):
        self.game, self.exe, self.setup_py, self.out = game, exe, setup_py, out
        self.stale_modules = list(stale_modules)
        self.rebuild = rebuild
        self.jobs = jobs
        self.open_full = False
        self.root = tk.Tk()
        self.init_language('update_title')
        self.root.minsize(720, 0)
        self.lines = queue.Queue()
        self.proc = None
        self.built = False
        self.result = 1
        self.stages = UPDATE_STAGES
        self.stage = tk.StringVar(value='')
        self.extra_args = []
        self.auto_launch = tk.BooleanVar(value=True)

        f = ttk.Frame(self.root, padding=12)
        f.grid(sticky='nsew')
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)
        ttk.Label(f, text=game['name'], font=('Segoe UI', 14, 'bold')).grid(sticky='w')
        self.language_row(f)
        total = len(game.get('modules') or {}) or len(self.stale_modules)
        self.widget(ttk.Label, f, 'update_intro',
                    fields={'count': len(self.stale_modules), 'total': total,
                            'modules': ', '.join(self.stale_modules)},
                    wraplength=680, justify='left').grid(sticky='w', pady=(6, 8))

        self.widget(ttk.Checkbutton, f, 'update_auto_launch', variable=self.auto_launch).grid(sticky='w', pady=(0, 8))

        buttons = ttk.Frame(f)
        buttons.grid(sticky='ew', pady=(4, 0))
        self.retry = self.widget(ttk.Button, buttons, 'try_again', command=self.start, state='disabled')
        self.retry.grid(row=0, column=0)
        self.play = self.widget(ttk.Button, buttons, 'play', command=self.launch, state='disabled')
        self.play.grid(row=0, column=1, padx=6)
        self.full_setup = self.widget(ttk.Button, buttons, 'full_setup', command=self.switch_to_full_setup,
                                      state='disabled')
        self.full_setup.grid(row=0, column=2, padx=(0, 6))
        self.cancel_btn = self.widget(ttk.Button, buttons, 'cancel', command=self.close)
        self.cancel_btn.grid(row=0, column=3)
        self.open = None

        ttk.Label(f, textvariable=self.stage, font=('Segoe UI', 10, 'bold'), wraplength=680,
                  justify='left').grid(sticky='w', pady=(12, 2))
        self.add_log(f)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.after(150, self.start)

    def start(self):
        python = os.path.join(os.path.dirname(sys.executable), 'python.exe') if WINDOWS else sys.executable
        cmd = [python, '-I', '-u', self.setup_py, '--update', '--console', '--exe', self.exe,
               *self.jobs_args(), *self.extra_args]
        if self.rebuild:
            cmd.append('--rebuild')
        self.retry['state'] = 'disabled'
        self.full_setup['state'] = 'disabled'
        self.play['state'] = 'disabled'
        self.bar['value'] = 0
        self.set_stage(self.stages[0][1])
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     env=dict(os.environ, VITA_RECOMP_SETUP_LANGUAGE=self.language.effective_language),
                                     encoding='utf-8', errors='replace',
                                     creationflags=NO_WINDOW, start_new_session=not WINDOWS)
        threading.Thread(target=self.read, daemon=True).start()
        self.root.after(100, self.poll)

    def finished(self, code):
        self.proc = None
        if code == 0:
            self.built = True
            self.bar['value'] = self.bar['maximum']
            self.set_stage('update_done')
            if self.auto_launch.get():
                self.launch()
                return
            self.play['state'] = 'normal'
            self.play.focus_set()
        else:
            self.set_stage('update_failed')
            self.retry['state'] = 'normal'
            self.full_setup['state'] = 'normal'

    def switch_to_full_setup(self):
        if self.proc:
            return
        self.open_full = True
        self.root.destroy()

    def close(self):
        if self.proc and not messagebox.askyesno(self.text('update_title'), self.text('confirm_stop')):
            return
        self.result = 2 if self.built else 1
        if self.proc and WINDOWS:
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(self.proc.pid)], capture_output=True,
                           creationflags=NO_WINDOW)
        elif self.proc:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()
        if self.open_full:
            return Window(self.game, self.setup_py, self.out, self.exe, jobs=self.jobs).run()
        return self.result
