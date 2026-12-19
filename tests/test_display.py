"""Translation display and per-conversation preferences use only fictional data."""

from pathlib import Path
import sqlite3
import tempfile
import unittest

from t3po.display import save_show_original, show_original, translated_text


class DisplayTests(unittest.TestCase):
    def test_two_versions_have_a_separate_divider_line(self):
        source = "  Доброго ранку!\nЯк справи?  "
        translated = " Good morning!\nHow are you? "
        self.assertEqual(translated_text(source, translated),
                         "Good morning!\nHow are you?\n➖➖➖➖➖\n" + source)
        self.assertEqual(translated_text(source, translated, show_original=False),
                         "Good morning!\nHow are you?")

    def test_never_hide_the_only_available_version(self):
        source = "  Дякую!  "
        for english in (None, "", "  ", source, source.strip()):
            for visible in (True, False):
                with self.subTest(english=english, visible=visible):
                    self.assertEqual(translated_text(source, english, show_original=visible), source)
        self.assertEqual(translated_text("", "Only text"), "Only text")

    def test_default_and_saved_choice_are_scoped_and_survive_reopening(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "test.sqlite3"
        scope = (9, 23, 45)
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE preferences(bot, owner, friend, text_since, photos, use_context)")
            db.execute("INSERT INTO preferences VALUES(9,23,45,100,1,0)")
            db.commit()
            self.assertTrue(show_original(db, scope))
            save_show_original(db, scope, False)
        finally:
            db.close()
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        self.assertFalse(show_original(db, scope))
        for other in ((10, 23, 45), (9, 24, 45), (9, 23, 46)):
            self.assertTrue(show_original(db, other))
        save_show_original(db, scope, True)
        self.assertTrue(show_original(db, scope))
        self.assertEqual(db.execute("SELECT * FROM preferences").fetchall(), [(9, 23, 45, 100, 1, 0)])
