"""Synthetic Telegram exports exercise metadata and bounded media access."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from t3po.archive import Archive
from tools.inspect_export import INPUT_ERROR, inspect_export, load_chat


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "export"
        self.folder.mkdir()
        self.path = self.folder / "result.json"
        self.zip = self.root / "example.ZIP"
        self.chat = {"type": "personal_chat", "name": "Private name", "messages": [
            {"type": "message", "photo": "photos/a.jpg"},
            {"type": "message", "file": "missing.ogg", "media_type": "voice_message"},
            {"type": "message", "photo": "secret", "self_destruct_period_seconds": 4},
        ]}
        self.json = json.dumps(self.chat).encode("utf-8-sig")
        self.path.write_bytes(self.json)

    def pack(self, *entries):
        with zipfile.ZipFile(self.zip, "w", zipfile.ZIP_DEFLATED) as target:
            for name, data in entries:
                target.writestr(name, data)

    def assert_invalid(self, path):
        with self.assertRaises(ValueError) as error:
            with Archive(path):
                self.fail("accepted invalid export")
        self.assertEqual(str(error.exception), INPUT_ERROR)

    def test_direct_and_nested_sources_share_bounded_access(self):
        (self.folder / "photos").mkdir()
        (self.folder / "photos" / "a.jpg").write_bytes(b"photo")
        (self.root / "missing.ogg").write_bytes(b"outside")
        self.pack(("nested/chat/", b""), ("nested/chat/result.json", self.json),
                  ("nested/chat/photos/a.jpg", b"photo"), ("missing.ogg", b"outside"),
                  ("nested/chat/files/attachment.json", b"{}"))
        for path in (self.path, self.zip):
            with self.subTest(path=path), Archive(path) as source:
                self.assertEqual(source.chat, self.chat)
                self.assertEqual(source.size("photos/a.jpg"), 5)
                self.assertEqual(source.read("photos/a.jpg", limit=5), b"photo")
                self.assertIsNone(source.read("photos/a.jpg", limit=4))
                self.assertIsNone(source.read("photos/a.jpg", limit=-1))
                self.assertIsNone(source.size("missing.ogg"))
                self.assertIsNone(source.read("missing.ogg", limit=10))
                self.assertIsNone(source.read("result.json", limit=4096))
        self.assertFalse((self.root / "nested").exists())
        with self.assertRaises(ValueError):
            load_chat(self.zip)  # The JSON compatibility helper never opens a ZIP.

    def test_manifest_aliases_and_surrogate_paths_are_never_read(self):
        (self.folder / "é.jpg").write_bytes(b"private")
        with Archive(self.path) as source:
            with patch("t3po.archive._local_file", side_effect=AssertionError):
                for name in ("RESULT.JSON", "\udcc3\udca9.jpg"):
                    self.assertIsNone(source.size(name))
                    self.assertIsNone(source.read(name, limit=4096))

    def test_checker_and_size_never_open_zip_media(self):
        self.pack(("result.json", self.json), ("photos/a.jpg", b"photo"))
        opened = []
        original = zipfile.ZipFile.open

        def record(zipped, member, *args, **kwargs):
            opened.append(member.filename if isinstance(member, zipfile.ZipInfo) else member)
            return original(zipped, member, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "open", record):
            counts = inspect_export(self.zip)
            with Archive(self.zip) as source:
                self.assertEqual(source.size("photos/a.jpg"), 5)
                self.assertIsNone(source.read("photos/a.jpg", limit=4))
        self.assertEqual(opened, ["result.json", "result.json"])
        self.assertEqual(counts["unavailable_media"], 1)
        self.assertEqual(counts["self_destructing"], 1)

    def test_standalone_checker_runs_without_site_packages_and_prints_only_totals(self):
        self.pack(("nested/result.json", self.json), ("nested/photos/a.jpg", b"photo"))
        tool = Path(__file__).resolve().parents[1] / "tools" / "inspect_export.py"
        run = subprocess.run([sys.executable, "-I", "-B", "-S", str(tool), str(self.zip)],
                             capture_output=True, text=True, cwd=self.root)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, "")
        self.assertEqual(json.loads(run.stdout)["unavailable_media"], 1)
        self.assertNotIn("Private", run.stdout)

    def test_unsafe_refs_and_nonregular_media_are_unavailable(self):
        (self.root / "outside").write_bytes(b"outside")
        (self.folder / "link").symlink_to(self.root / "outside")
        (self.folder / "parent").symlink_to(self.root, target_is_directory=True)
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.folder / "pipe")
        link = zipfile.ZipInfo("link")
        link.external_attr = stat.S_IFLNK << 16
        parent = zipfile.ZipInfo("parent")
        parent.external_attr = stat.S_IFLNK << 16
        pipe = zipfile.ZipInfo("pipe")
        pipe.external_attr = stat.S_IFIFO << 16
        with self.assertWarns(UserWarning):
            self.pack(("result.json", self.json), (link, b"other"), (parent, b"other"),
                      ("parent/outside", b"data"), (pipe, b"fifo"), ("dup", b"1"), ("dup", b"2"),
                      ("../outside", b"unsafe"), ("media/../outside", b"unsafe"),
                      (r"C:\outside", b"unsafe"), ("https://example.org/a", b"unsafe"))
        for path in (self.path, self.zip):
            with Archive(path) as source:
                for ref in (None, [], "", "/", "../outside", str(self.root / "outside"),
                            "media/../outside", r"C:\outside", "https://example.org/a",
                            "x\0suffix", "link", "parent/outside", "pipe", "dup"):
                    with self.subTest(path=path, ref=ref):
                        self.assertIsNone(source.size(ref))
                        self.assertIsNone(source.read(ref, limit=256))

    def test_links_to_other_files_are_unavailable_even_if_marked_as_regular(self):
        (self.root / "outside").write_bytes(b"private")
        (self.folder / "link").hardlink_to(self.root / "outside")
        link = zipfile.ZipInfo("link")
        link.external_attr = (stat.S_IFREG << 16) | stat.FILE_ATTRIBUTE_REPARSE_POINT
        self.pack(("result.json", self.json), (link, b"outside"))
        for path in (self.path, self.zip):
            with self.subTest(path=path), Archive(path) as source:
                self.assertIsNone(source.size("link"))
                self.assertIsNone(source.read("link", limit=4096))

    def test_conflicting_json_fields_cannot_disable_disappearing_media_protection(self):
        self.path.write_bytes(b'{"type":"personal_chat","messages":['
                              b'{"type":"message","self_destruct_period_seconds":5,'
                              b'"self_destruct_period_seconds":0}]}')
        self.assert_invalid(self.path)

    def test_unsafe_ambiguous_or_missing_zip_chat_fails_privately(self):
        linked = zipfile.ZipInfo("chat/result.json")
        linked.external_attr = stat.S_IFLNK << 16
        for names in ((), ("unrelated.json",), ("../result.json",), ("/result.json",),
                      ("C:/result.json",), (linked,), ("result.json", "second/result.json")):
            with self.subTest(names=names):
                self.pack(*[(name, self.json) for name in names])
                self.assert_invalid(self.zip)
        with self.assertWarns(UserWarning):
            self.pack(("result.json", self.json), ("result.json", self.json))
        self.assert_invalid(self.zip)

    def test_no_private_errors_for_malformed_missing_or_nonregular_inputs(self):
        self.assert_invalid(self.zip)
        self.assert_invalid(self.folder)
        self.zip.write_bytes(b"private invalid ZIP")
        self.assert_invalid(self.zip)
        linked = self.root / "link.json"
        linked.symlink_to(self.path)
        self.assert_invalid(linked)
        for data in (b"private invalid JSON", b'{"type":"personal_chat","messages":[1]}',
                     b'{"type":"personal_chat","messages":[],"other":NaN}', b"[" * 2000):
            self.path.write_bytes(data)
            self.pack(("result.json", data))
            self.assert_invalid(self.path)
            self.assert_invalid(self.zip)

    def test_manifest_limit_applies_to_uncompressed_json_size(self):
        self.pack(("result.json", self.json))
        with patch("t3po.archive.MAX_CHAT_BYTES", len(self.json) - 1):
            self.assert_invalid(self.path)
            self.assert_invalid(self.zip)

    def test_damaged_zip_member_is_unavailable_at_read_time(self):
        with zipfile.ZipFile(self.zip, "w") as target:
            target.writestr("result.json", self.json)
            target.writestr("photos/a.jpg", b"photo-bytes")
        self.zip.write_bytes(self.zip.read_bytes().replace(b"photo-bytes", b"other-bytes"))
        with Archive(self.zip) as source:
            self.assertEqual(source.size("photos/a.jpg"), 11)
            self.assertIsNone(source.read("photos/a.jpg", limit=20))
