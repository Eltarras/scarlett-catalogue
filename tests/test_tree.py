import json
import os
import unittest

from helpers import TempCase, run_cli, theme_files

from cat.tree import check_tree


class CheckTreeTest(TempCase):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.add(files=theme_files(layout=True), shots=2).result["ok"])
        self.root = os.path.join(self.repo, "themes", "ada.midnight")

    def test_clean(self):
        self.assertEqual(check_tree(self.repo), [])
        code, stdout, _ = run_cli("check-tree", "--repo", self.repo, "--entry", "themes/ada.midnight")
        self.assertEqual((code, stdout), (0, ""))

    def test_src_differs(self):
        self.write(os.path.join(self.root, "src", "theme.json"), "{}")
        lines = check_tree(self.repo)
        self.assertEqual(lines, ["themes/ada.midnight/src/theme.json: differs from the file in the package."])
        code, stdout, _ = run_cli("check-tree", "--repo", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("src/theme.json", stdout)

    def test_src_extra_and_missing(self):
        self.write(os.path.join(self.root, "src", "extra.md"), "x")
        os.remove(os.path.join(self.root, "src", "layouts", "shell.json"))
        lines = check_tree(self.repo)
        self.assertEqual(len(lines), 2, lines)

    def test_sha_mismatch(self):
        path = os.path.join(self.root, "entry.json")
        with open(path) as file:
            entry = json.load(file)
        entry["versions"][0]["sha256"] = "0" * 64
        with open(path, "w") as file:
            json.dump(entry, file)
        lines = check_tree(self.repo)
        self.assertTrue(any("SHA-256" in line for line in lines), lines)

    def test_stray_file_and_bad_shot(self):
        self.write(os.path.join(self.root, "notes.txt"), "x")
        self.write(os.path.join(self.root, "shots", "2.webp"), b"not a picture")
        lines = check_tree(self.repo)
        self.assertIn("themes/ada.midnight/notes.txt: doesn't belong in an entry folder.", lines)
        self.assertIn("themes/ada.midnight/shots/2.webp: isn't a WebP picture.", lines)

    def test_missing_shots_for_listed(self):
        for name in os.listdir(os.path.join(self.root, "shots")):
            os.remove(os.path.join(self.root, "shots", name))
        lines = check_tree(self.repo)
        self.assertTrue(any("at least one screenshot" in line for line in lines), lines)

    def test_entry_shape(self):
        path = os.path.join(self.root, "entry.json")
        with open(path) as file:
            entry = json.load(file)
        entry["licence"] = "MIT"
        entry["tags"] = ["spooky"]
        with open(path, "w") as file:
            json.dump(entry, file)
        lines = check_tree(self.repo)
        self.assertEqual(len(lines), 2, lines)

    def test_catalogue_shape(self):
        self.write_catalogue(blocked=[{"kind": "theme", "reason": "nope"}])
        lines = check_tree(self.repo)
        self.assertTrue(all(line.startswith("catalogue.json: ") for line in lines))
        self.assertEqual(len(lines), 2, lines)

    def test_plugins_not_open(self):
        os.makedirs(os.path.join(self.repo, "plugins", "ada.timer"))
        self.assertEqual(check_tree(self.repo), ["plugins/ada.timer: plugins aren't accepted in the catalogue yet."])


if __name__ == "__main__":
    unittest.main()
