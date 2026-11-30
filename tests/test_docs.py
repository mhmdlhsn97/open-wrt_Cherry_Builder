"""Guards against personal paths/usernames leaking into documentation."""

import re
import unittest
from pathlib import Path

import app

BASE = Path(app.BASE_DIR)
DOC_FILES = [
    BASE / "README.md",
    BASE / "install_service.sh",
    BASE / "third_party" / "kconfiglib" / "README.md",
    BASE / "webui" / "static" / "vendor" / "README.md",
]

PERSONAL_PATTERNS = [
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"[A-Za-z]:\\\\Users\\\\", re.IGNORECASE),
    re.compile(r"\bmhmdlhsn97\b", re.IGNORECASE),
    re.compile(r"\bmhmd\b", re.IGNORECASE),
    re.compile(r"@outlook\.com", re.IGNORECASE),
]


class DocumentationPathTests(unittest.TestCase):
    def _text(self, path):
        self.assertTrue(path.is_file(), f"missing {path}")
        return path.read_text(errors="replace")

    def test_docs_do_not_contain_personal_paths(self):
        for path in DOC_FILES:
            text = self._text(path)
            for pattern in PERSONAL_PATTERNS:
                match = pattern.search(text)
                self.assertIsNone(
                    match,
                    f"{path.name} contains a personal path/user: {match.group(0) if match else ''}",
                )

    def test_readme_uses_generic_examples(self):
        readme = self._text(BASE / "README.md")
        self.assertIn("/path/to/open-wrt_Cherry_Builder", readme)
        self.assertIn("python app.py menuconfig repos_final/openwrt_<hash>", readme)
        self.assertNotIn("/home/", readme)

    def test_install_service_is_parameterised(self):
        script = self._text(BASE / "install_service.sh")
        self.assertIn("${APP_DIR}", script)
        self.assertIn("${SERVICE_USER}", script)
        self.assertNotIn("/home/", script)


if __name__ == "__main__":
    unittest.main()
