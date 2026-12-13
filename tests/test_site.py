import json
import os
import unittest

from helpers import BOB, OWNER, TempCase, git, run_cli, theme_files

from cat.site import SiteRefused, build_site

BASE = "https://eltarras.github.io/scarlett-catalogue"


class BuildSiteTest(TempCase):
    def setUp(self):
        super().setUp()
        git(self.repo, "init", "--quiet", "--initial-branch=main")
        self.assertTrue(self.add(files=theme_files(layout=True), shots=2, tags=["dark"],
                                 source="https://github.com/ada/midnight").result["ok"])
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "one")
        self.assertTrue(self.add(files=theme_files(version="1.1.0")).result["ok"])
        self.assertTrue(self.add(files=theme_files("bob.gone"), submitter=BOB).result["ok"])
        self.assertTrue(self.add(files=theme_files("example.sample"), submitter=OWNER, sample=True).result["ok"])
        path = os.path.join(self.repo, "themes", "bob.gone", "entry.json")
        with open(path) as file:
            entry = json.load(file)
        entry["status"] = "withdrawn"
        with open(path, "w") as file:
            json.dump(entry, file)
        self.write_catalogue(featured=["ada.midnight", "bob.gone"],
                             blocked=[{"kind": "theme", "id": "evil.theme", "reason": "malicious", "note": "Bad."}])
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "two")
        self.commit = git(self.repo, "rev-parse", "HEAD").strip()

    def build(self, name="site"):
        out = self.path(name)
        code, stdout, stderr = run_cli("build-site", "--repo", self.repo, "--out", out, "--base-url", BASE + "/",
                                       "--sequence", "7", "--commit", self.commit)
        self.assertEqual(code, 0, stdout + stderr)
        with open(os.path.join(out, "v1", "index.json")) as file:
            return out, json.load(file)

    def test_index_shape(self):
        out, index = self.build()
        self.assertEqual(list(index), ["schema", "sequence", "generated", "commit", "featured", "entries", "blocked"])
        self.assertEqual(index["schema"], 1)
        self.assertEqual(index["sequence"], 7)
        self.assertRegex(index["generated"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(index["commit"], self.commit)
        self.assertEqual(index["featured"], ["ada.midnight"])
        self.assertEqual(index["blocked"], [{"kind": "theme", "id": "evil.theme", "reason": "malicious", "note": "Bad."}])
        self.assertEqual([e["id"] for e in index["entries"]], ["ada.midnight", "example.sample"])
        ada = index["entries"][0]
        self.assertEqual(ada["name"], "Midnight")
        self.assertEqual(ada["version"], "1.1.0")
        self.assertEqual(ada["file"]["url"], f"{BASE}/themes/ada.midnight/1.1.0/ada.midnight-1.1.0.scarlett-theme")
        self.assertEqual(len(ada["earlier"]), 1)
        self.assertEqual(ada["earlier"][0]["version"], "1.0.0")
        self.assertEqual(ada["requires"], {"scarlett": "0.2.6", "api": 1})
        self.assertEqual(ada["thumb"]["width"], 640)
        self.assertEqual(ada["thumb"]["url"], f"{BASE}/themes/ada.midnight/shots/thumb.webp")
        self.assertEqual([s["url"].rsplit("/", 1)[1] for s in ada["screenshots"]], ["1.webp"])
        self.assertEqual(ada["tags"], ["dark"])
        self.assertEqual(ada["licence"], "CC-BY-4.0")
        self.assertEqual(ada["source"], "https://github.com/ada/midnight")
        self.assertEqual(ada["review"], "checked")
        self.assertNotIn("sample", ada)
        self.assertRegex(ada["added"], r"Z$")
        self.assertTrue(index["entries"][1]["sample"])
        self.assertNotIn("source", index["entries"][1])
        self.assertNotIn("owners", ada)

    def test_files_copied(self):
        out, _ = self.build()
        for path in ("themes/ada.midnight/1.1.0/ada.midnight-1.1.0.scarlett-theme",
                     "themes/ada.midnight/1.0.0/ada.midnight-1.0.0.scarlett-theme",
                     "themes/ada.midnight/shots/1.webp", "themes/ada.midnight/shots/thumb.webp",
                     ".nojekyll", "index.html"):
            self.assertTrue(os.path.isfile(os.path.join(out, path)), path)
        self.assertFalse(os.path.exists(os.path.join(out, "themes", "bob.gone")))
        self.assertFalse(os.path.exists(os.path.join(out, "themes", "ada.midnight", "src")))

    def test_deterministic(self):
        _, first = self.build("a")
        _, second = self.build("b")
        first.pop("generated")
        second.pop("generated")
        self.assertEqual(first, second)

    def test_refuses_on_tree_problem(self):
        self.write(os.path.join(self.repo, "themes", "ada.midnight", "src", "theme.json"), "{}")
        with self.assertRaises(SiteRefused):
            build_site(self.repo, self.path("x"), BASE, 1)


if __name__ == "__main__":
    unittest.main()
