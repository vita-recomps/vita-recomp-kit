"""Run with python -I tools/tests/test_setup_i18n.py."""

import string
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from setup_i18n import LANGUAGES, STRINGS, SetupLanguage, match_language


class SetupTranslations(unittest.TestCase):
    def test_locale_matching(self):
        for tag, language in {
            'zh-TW': 'zh-Hant', 'zh-HK': 'zh-Hant', 'zh-MO': 'zh-Hant',
            'zh_Hant_CN.UTF-8': 'zh-Hant', 'zh-Hans-TW': 'zh-Hans',
            'zh_SG.UTF-8': 'zh-Hans', 'zh': 'zh-Hans', 'pt_PT': 'pt-BR',
            'es-419': 'es', 'ko_KR.UTF-8': 'ko', 'fr-CA': 'fr',
            'en-AU': 'en', 'ru_RU.UTF-8': 'ru', 'C.UTF-8': None, 'ja-JP': None,
        }.items():
            with self.subTest(tag=tag):
                self.assertEqual(match_language(tag), language)

    def test_auto_fallback_and_persisted_override(self):
        with tempfile.TemporaryDirectory() as directory:
            pref = Path(directory) / 'setup-language'
            with patch('setup_i18n.system_languages', return_value=['ja-JP', 'zh-Hant-HK']):
                lang = SetupLanguage(pref)
                self.assertEqual(lang.selection, 'auto')
                self.assertEqual(lang.text('build'), STRINGS['zh-Hant']['build'])
                lang.select('ko')
                self.assertEqual(SetupLanguage(pref).text('build'), STRINGS['ko']['build'])
            with patch('setup_i18n.system_languages', return_value=['ja-JP']):
                SetupLanguage(pref).select('auto')
                self.assertEqual(SetupLanguage(pref).text('build'), STRINGS['en']['build'])
                pref.write_bytes(b'\xff')
                self.assertEqual(SetupLanguage(pref).text('build'), STRINGS['en']['build'])

    def test_catalog_keys_and_placeholders(self):
        self.assertEqual(STRINGS.keys(), LANGUAGES.keys())
        fmt = string.Formatter()
        for language, messages in STRINGS.items():
            self.assertEqual(messages.keys(), STRINGS['en'].keys())
            for key, message in messages.items():
                with self.subTest(language=language, key=key):
                    fields = [field for _, field, _, _ in fmt.parse(message) if field is not None]
                    expected = [field for _, field, _, _ in fmt.parse(STRINGS['en'][key]) if field is not None]
                    self.assertCountEqual(fields, expected)


if __name__ == '__main__':
    unittest.main()
