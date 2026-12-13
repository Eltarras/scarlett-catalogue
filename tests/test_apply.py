import json
import os
import shutil
import unittest

from helpers import ADA, OWNER, TempCase, make_zip, picture, run_cli, theme_files

from cat import prepare
from cat.apply import Refused, apply
from cat.common import KINDS


class ApplyTest(TempCase):
    def artifact(self, files=None):
        package = self.write(self.path("in", "p.zip"), make_zip(files or theme_files(layout=True)))
        shot = self.write(self.path("in", "s.png"), picture())
        outcome = prepare.run(prepare.Inputs(kind=KINDS["theme"], package=package, shots=[(shot, None)]),
                              self.repo, ADA, "ada", OWNER)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        out = self.path("artifact")
        prepare.write_out(outcome, out)
        return out

    def entry_tree(self, out):
        return os.path.join(out, "tree", "themes", "ada.midnight")

    def test_accepts_good_artifact(self):
        out = self.artifact()
        github_output = self.path("gh-output")
        code, stdout, stderr = run_cli("apply", "--artifact", out, "--repo", self.repo, "--github-output", github_output)
        self.assertEqual(code, 0, stderr)
        expected = ["branch=submit/theme/ada.midnight/1.0.0", "id=ada.midnight", "version=1.0.0", "kind=theme",
                    "new_entry=true"]
        self.assertEqual(stdout.split(), expected)
        with open(github_output) as file:
            self.assertEqual(file.read().split(), expected)
        self.assertNotIn("Midnight", stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.repo, "themes", "ada.midnight", "src", "layouts",
                                                    "shell.json")))

    def test_refuses_dot_dot(self):
        out = self.artifact()
        self.write(os.path.join(out, "tree", "themes", "ada.midnight", "src", "..", "..", "evil.json"), "{}")
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_dot_dot_in_result(self):
        out = self.artifact()
        with open(os.path.join(out, "result.json")) as file:
            result = json.load(file)
        result["id"] = "../ada.midnight"
        with open(os.path.join(out, "result.json"), "w") as file:
            json.dump(result, file)
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_symlink(self):
        out = self.artifact()
        os.symlink("/etc/passwd", os.path.join(self.entry_tree(out), "src", "link.json"))
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_symlinked_folder(self):
        out = self.artifact()
        os.symlink(self.tmp, os.path.join(self.entry_tree(out), "src", "more"))
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_unexpected_file_type(self):
        out = self.artifact()
        self.write(os.path.join(self.entry_tree(out), "src", "run.sh"), "echo hi")
        with self.assertRaises(Refused):
            apply(out, self.repo)
        os.remove(os.path.join(self.entry_tree(out), "src", "run.sh"))
        self.write(os.path.join(self.entry_tree(out), "shots", "1.webp"), b"\x89PNG not webp")
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_id_mismatch(self):
        out = self.artifact()
        entry_path = os.path.join(self.entry_tree(out), "entry.json")
        with open(entry_path) as file:
            entry = json.load(file)
        entry["id"] = "bob.midnight"
        with open(entry_path, "w") as file:
            json.dump(entry, file)
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_second_entry(self):
        out = self.artifact()
        shutil.copytree(self.entry_tree(out), os.path.join(out, "tree", "themes", "bob.midnight"))
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_check_only_or_failed(self):
        out = self.artifact()
        with open(os.path.join(out, "result.json")) as file:
            result = json.load(file)
        result["ok"] = False
        with open(os.path.join(out, "result.json"), "w") as file:
            json.dump(result, file)
        code, _, stderr = run_cli("apply", "--artifact", out, "--repo", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("refused", stderr)

    def test_refuses_overwriting_package_with_other_bytes(self):
        out = self.artifact()
        target = os.path.join(self.repo, "themes", "ada.midnight", "1.0.0", "ada.midnight-1.0.0.scarlett-theme")
        self.write(target, b"other bytes")
        with self.assertRaises(Refused):
            apply(out, self.repo)

    def test_refuses_rewriting_earlier_versions_or_owners(self):
        self.add(files=theme_files())
        out = self.artifact(theme_files(version="1.1.0"))
        entry_path = os.path.join(self.entry_tree(out), "entry.json")
        with open(entry_path) as file:
            entry = json.load(file)
        entry["owners"] = [{"github": 1}]
        with open(entry_path, "w") as file:
            json.dump(entry, file)
        with self.assertRaises(Refused):
            apply(out, self.repo)


if __name__ == "__main__":
    unittest.main()
