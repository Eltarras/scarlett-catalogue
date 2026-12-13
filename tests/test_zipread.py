import unittest

from helpers import make_zip, theme_files

from cat.common import KINDS
from cat.zipread import MAX_ENTRY_BYTES, ZipRefused, read_zip

THEME = KINDS["theme"]


class LenientReaderTest(unittest.TestCase):
    def read(self, files, **options):
        return read_zip(make_zip(files, **options), THEME, lenient=True)

    def test_backslash_names(self):
        files = {name.replace("/", "\\"): content for name, content in theme_files(layout=True).items()}
        contents = self.read(files)
        self.assertIn("layouts/shell.json", contents.files)

    def test_wrapped_in_one_folder(self):
        files = {f"midnight/{name}": content for name, content in theme_files(layout=True).items()}
        contents = self.read(files)
        self.assertEqual(sorted(contents.files), ["layouts/shell.json", "manifest.json", "theme.json"])

    def test_macosx_hidden_and_other_kinds_left_out(self):
        files = dict(theme_files())
        files["__MACOSX/._manifest.json"] = "x"
        files[".DS_Store"] = "x"
        files["preview.png"] = b"\x89PNG"
        contents = self.read(files)
        self.assertEqual(sorted(contents.files), ["manifest.json", "theme.json"])
        self.assertEqual(sorted(name for name, _ in contents.left_out),
                         [".DS_Store", "__MACOSX/._manifest.json", "preview.png"])

    def test_dot_dot_refused(self):
        files = dict(theme_files())
        files["../evil.json"] = "{}"
        with self.assertRaises(ZipRefused):
            self.read(files)
        with self.assertRaises(ZipRefused):
            self.read({"a\\..\\..\\evil.json": "{}"})

    def test_absolute_and_drive_refused(self):
        with self.assertRaises(ZipRefused):
            self.read({"/etc/x.json": "{}"})
        with self.assertRaises(ZipRefused):
            self.read({"C:\\x.json": "{}"})

    def test_oversized_entry_refused(self):
        files = dict(theme_files())
        files["big.txt"] = "x" * (MAX_ENTRY_BYTES + 1)
        with self.assertRaises(ZipRefused):
            self.read(files)

    def test_symlink_refused(self):
        files = dict(theme_files())
        files["link.json"] = "/etc/passwd"
        with self.assertRaises(ZipRefused):
            self.read(files, symlinks=("link.json",))

    def test_encrypted_refused(self):
        files = dict(theme_files())
        files["secret.json"] = "{}"
        with self.assertRaises(ZipRefused):
            self.read(files, encrypt=("secret.json",))

    def test_non_ascii_refused(self):
        files = dict(theme_files())
        files["caf\u00e9.json"] = "{}"
        with self.assertRaises(ZipRefused):
            self.read(files)

    def test_duplicate_by_case_refused(self):
        files = dict(theme_files())
        files["Theme.json"] = "{}"
        with self.assertRaises(ZipRefused):
            self.read(files)

    def test_not_a_zip(self):
        with self.assertRaises(ZipRefused):
            read_zip(b"not a zip", THEME, lenient=True)

    def test_too_many_entries(self):
        files = {f"f{n}.txt": "x" for n in range(513)}
        with self.assertRaises(ZipRefused):
            self.read(files)


class StrictReaderTest(unittest.TestCase):
    def test_strict_lists_what_lenient_leaves_out(self):
        files = dict(theme_files())
        files["preview.png"] = b"\x89PNG"
        files["my notes.txt"] = "x"
        contents = read_zip(make_zip(files), THEME, lenient=False)
        self.assertEqual(len(contents.problems), 2)

    def test_strict_refuses_backslashes(self):
        with self.assertRaises(ZipRefused):
            read_zip(make_zip({"layouts\\shell.json": "{}"}), THEME, lenient=False)


if __name__ == "__main__":
    unittest.main()
