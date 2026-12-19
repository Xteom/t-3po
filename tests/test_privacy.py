"""Verify the source-only publication guard against fictional secrets."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from tools.check_privacy import audit


class PublicationGuard(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def add(self, name, data):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        self.git("add", "-f", "--", name)

    def test_overwritten_worktree_does_not_hide_a_staged_secret(self):
        token = b"123456789" + b":" + b"synthetic_private_" * 2
        self.add("test.py", token)
        (self.root / "test.py").write_text("normal")
        self.assertIn("credential", audit(self.root))
        self.assertNotIn("synthetic_private", str(audit(self.root)))

    def test_worktree_paths_and_credentials(self):
        self.add("test.py", b"print('ok')")
        self.assertFalse(audit(self.root))
        (self.root / "test.py").write_text("/home/" + "fictional" + "/file")
        self.assertIn("local path", audit(self.root))
        self.add("import/personal.json", b"{}")
        self.add("private/chat.zip", b"not an archive")
        self.assertIn("private file", audit(self.root))

    def test_does_not_follow_symlinks_or_print_private_paths(self):
        self.add("regular.py", b"ordinary text")
        (self.root / "link.py").symlink_to("regular.py")
        self.git("add", "link.py")
        self.assertIn("non-regular file", audit(self.root))
        self.assertNotIn("link.py", str(audit(self.root)))

    def test_optional_context_requirements_allow_dependencies_only(self):
        self.add("requirements-context.txt", b"cryptography\nkeyring\n")
        self.assertFalse(audit(self.root))
        self.add("requirements-context.txt", b"sk-" + b"a"*25)
        self.assertIn("credential", audit(self.root))
