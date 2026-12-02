"""The setup UI's language selection, shared by the desktop installer windows."""

import ctypes
import json
import locale
import os
import plistlib
import subprocess
import sys
from pathlib import Path


CATALOG = json.loads(Path(__file__).with_name('setup_strings.json').read_text(encoding='utf-8'))
LANGUAGES = CATALOG['languages']
STRINGS = CATALOG['strings']


def match_language(tag):
    parts = tag.split('.', 1)[0].split('@', 1)[0].replace('_', '-').lower().split('-')
    language = parts[0]
    if language == 'zh':
        if 'hant' in parts or ('hans' not in parts and any(region in parts for region in ('tw', 'hk', 'mo'))):
            return 'zh-Hant'
        return 'zh-Hans'
    if language == 'pt':
        return 'pt-BR'
    return language if language in LANGUAGES else None


def system_languages():
    if sys.platform == 'win32':
        # The Windows display language can differ from the user's format/region.
        preferred = ctypes.windll.kernel32.GetUserPreferredUILanguages
        count, size = ctypes.c_ulong(), ctypes.c_ulong()
        if preferred(0, ctypes.byref(count), None, ctypes.byref(size)) and size.value:
            buffer = ctypes.create_unicode_buffer(size.value)
            if preferred(0, ctypes.byref(count), buffer, ctypes.byref(size)):
                yield from buffer[:].rstrip('\0').split('\0')
    elif sys.platform == 'darwin':
        # Finder launches need not inherit a locale in the environment.
        try:
            exported = subprocess.run(['/usr/bin/defaults', 'export', 'NSGlobalDomain', '-'],
                                      capture_output=True, check=True, timeout=1).stdout
            yield from plistlib.loads(exported).get('AppleLanguages', [])
        except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
            pass
    if sys.platform != 'win32':
        yield from os.environ.get('LANGUAGE', '').split(':')
        for name in ('LC_ALL', 'LC_MESSAGES', 'LANG'):
            yield os.environ.get(name, '')
    try:
        yield locale.getlocale()[0] or ''
    except ValueError:
        pass


class SetupLanguage:
    def __init__(self, preference):
        self.preference = Path(preference)
        self.detected = next((lang for tag in system_languages() if (lang := match_language(tag))), 'en')
        try:
            selection = self.preference.read_text(encoding='utf-8').strip()
        except (OSError, UnicodeError):
            selection = 'auto'
        self.selection = selection if selection in LANGUAGES else 'auto'

    @property
    def effective_language(self):
        return self.detected if self.selection == 'auto' else self.selection

    def text(self, key, **fields):
        return STRINGS[self.effective_language].get(key, STRINGS['en'][key]).format(**fields)

    def select(self, selection):
        self.selection = selection
        try:
            self.preference.parent.mkdir(parents=True, exist_ok=True)
            self.preference.write_text(selection + '\n', encoding='utf-8')
        except OSError:
            # Read-only installations still allow switching for this session.
            pass
