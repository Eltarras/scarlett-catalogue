import hashlib
import io
import json
import os
import unittest
import zipfile

from helpers import ADA, BOB, OWNER, TempCase, make_zip, picture, run_cli, theme_files

from cat.common import KINDS
from cat.prepare import UNRELEASED
from cat.report import CHECK_ONLY_PASSED, END


class PrepareTest(TempCase):
    def theme_dir(self, entry_id="ada.midnight"):
        return os.path.join(self.repo, "themes", entry_id)

    def assert_src_equals_package(self, entry_id="ada.midnight"):
        entry = self.entry(entry_id)
        last = entry["versions"][-1]
        with open(os.path.join(self.theme_dir(entry_id), *last["file"].split("/")), "rb") as file:
            package = zipfile.ZipFile(io.BytesIO(file.read()))
        names = sorted(i.filename for i in package.infolist() if not i.filename.endswith("/"))
        src = sorted(os.path.relpath(os.path.join(d, f), os.path.join(self.theme_dir(entry_id), "src")).replace(os.sep, "/")
                     for d, _, fs in os.walk(os.path.join(self.theme_dir(entry_id), "src")) for f in fs)
        self.assertEqual(names, src)
        for name in names:
            with open(os.path.join(self.theme_dir(entry_id), "src", *name.split("/")), "rb") as file:
                self.assertEqual(file.read(), package.read(name))

    def test_new_theme(self):
        files = theme_files(layout=True)
        sent = make_zip(files)
        outcome = self.add(raw=sent, shots=2, tags=["dark", "blades"], source="https://github.com/ada/midnight")
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        self.assertTrue(outcome.result["new_entry"])
        self.assertFalse(outcome.result["repacked"])
        self.assertEqual(outcome.result["requires"], {"scarlett": "0.2.6", "api": 1})
        entry = self.entry()
        self.assertEqual(entry["owners"], [{"github": ADA, "login": "ada"}])
        self.assertEqual(entry["tags"], ["dark", "blades"])
        self.assertEqual(entry["licence"], "CC-BY-4.0")
        self.assertEqual(entry["status"], "listed")
        self.assertFalse(entry["sample"])
        self.assertEqual(entry["source"], "https://github.com/ada/midnight")
        self.assertEqual(entry["versions"], [{
            "version": "1.0.0", "file": "1.0.0/ada.midnight-1.0.0.scarlett-theme",
            "sha256": hashlib.sha256(sent).hexdigest(), "size": len(sent),
            "requires": {"scarlett": "0.2.6", "api": 1}, "repacked": False}])
        with open(os.path.join(self.theme_dir(), "1.0.0", "ada.midnight-1.0.0.scarlett-theme"), "rb") as file:
            self.assertEqual(file.read(), sent)
        self.assert_src_equals_package()
        self.assertEqual(sorted(os.listdir(os.path.join(self.theme_dir(), "shots"))),
                         ["1.webp", "2.webp", "thumb.webp"])
        self.assertIn("Works with Scarlett 0.2.6 and later.", outcome.report)
        self.assertIn("Changes 1 screen, 0 templates and 4 values.", outcome.report)

    def test_update(self):
        self.assertTrue(self.add(files=theme_files(layout=True), shots=3, tags=["dark"]).result["ok"])
        outcome = self.add(files=theme_files(version="1.1.0"), shots=1)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        self.assertFalse(outcome.result["new_entry"])
        entry = self.entry()
        self.assertEqual([v["version"] for v in entry["versions"]], ["1.0.0", "1.1.0"])
        self.assertEqual(entry["tags"], ["dark"])  # kept when none were given
        self.assertTrue(os.path.isfile(os.path.join(self.theme_dir(), "1.0.0", "ada.midnight-1.0.0.scarlett-theme")))
        self.assertFalse(os.path.exists(os.path.join(self.theme_dir(), "src", "layouts")))
        self.assertEqual(sorted(os.listdir(os.path.join(self.theme_dir(), "shots"))), ["1.webp", "thumb.webp"])
        self.assert_src_equals_package()

    def test_lower_or_same_version(self):
        self.add(files=theme_files(version="1.2.0"))
        outcome = self.add(files=theme_files(version="1.1.9"))
        self.assertFalse(outcome.result["ok"])
        self.assertTrue(any("isn't higher" in p for p in outcome.result["problems"]))
        outcome = self.add(files=theme_files(version="1.2.0", description="changed"))
        self.assertTrue(any("isn't higher" in p for p in outcome.result["problems"]))

    def test_same_file_already_listed(self):
        sent = make_zip(theme_files())
        self.add(raw=sent)
        outcome = self.add(raw=sent)
        self.assertTrue(any("already listed" in p for p in outcome.result["problems"]))

    def test_wrong_owner(self):
        self.add(files=theme_files())
        outcome = self.add(files=theme_files(version="2.0.0"), submitter=BOB)
        self.assertFalse(outcome.result["ok"])
        self.assertTrue(any("another maker" in p for p in outcome.result["problems"]))
        self.assertEqual(len(self.entry()["versions"]), 1)

    def test_blocked_id_and_hash(self):
        self.write_catalogue(blocked=[{"kind": "theme", "id": "ada.midnight", "reason": "malicious"}])
        outcome = self.add(files=theme_files())
        self.assertTrue(any("blocked" in p for p in outcome.result["problems"]))
        sent = make_zip(theme_files("ada.other"))
        self.write_catalogue(blocked=[{"kind": "theme", "sha256": hashlib.sha256(sent).hexdigest(),
                                       "reason": "broken"}])
        outcome = self.add(raw=sent)
        self.assertTrue(any("blocked" in p for p in outcome.result["problems"]))
        self.write_catalogue(blocked=[{"kind": "plugin", "id": "ada.other", "reason": "broken"}])
        self.assertTrue(self.add(raw=sent).result["ok"])

    def test_reserved_prefixes(self):
        outcome = self.add(files=theme_files("example.midnight"))
        self.assertTrue(any("kept for the guides" in p for p in outcome.result["problems"]))
        outcome = self.add(files=theme_files("scarlett-samples.dusk"))
        self.assertFalse(outcome.result["ok"])
        outcome = self.add(files=theme_files("example.midnight"), submitter=OWNER)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        outcome = self.add(files=theme_files("scarlett.mine"), submitter=OWNER)
        self.assertFalse(outcome.result["ok"])

    def test_invalid_id_and_version(self):
        outcome = self.add(files=theme_files("Midnight"))
        self.assertTrue(any("The id in manifest.json" in p for p in outcome.result["problems"]))
        outcome = self.add(files=theme_files(version="1.0.0-beta"))
        self.assertTrue(any("The version in manifest.json" in p for p in outcome.result["problems"]))

    def test_repacked(self):
        files = {f"midnight\\{name.replace('/', chr(92))}": content
                 for name, content in theme_files(layout=True).items()}
        files["__MACOSX/._x"] = "junk"
        outcome = self.add(files=files)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        self.assertTrue(outcome.result["repacked"])
        self.assertTrue(self.entry()["versions"][0]["repacked"])
        self.assertIn("Repacked by the catalogue", outcome.report)
        self.assertIn("Left out __MACOSX/._x", outcome.report)
        self.assert_src_equals_package()
        self.assertTrue(os.path.isfile(os.path.join(self.theme_dir(), "src", "layouts", "shell.json")))

    def test_failing_package(self):
        outcome = self.add(files=theme_files(fail=True))
        self.assertFalse(outcome.result["ok"])
        self.assertEqual(outcome.result["problems"], ["manifest.json: $.fail: error: Fails on purpose."])
        self.assertTrue(outcome.report.startswith("The checks found 1 problem.\n"))
        self.assertIn("- manifest.json: $.fail: error: Fails on purpose.", outcome.report)
        self.assertTrue(outcome.report.rstrip().endswith(END))
        self.assertFalse(os.path.exists(self.theme_dir()))

    def test_unnamed_file_is_an_error(self):
        files = theme_files()
        files["extra.json"] = "{}"
        outcome = self.add(files=files)
        self.assertFalse(outcome.result["ok"])
        self.assertTrue(any("Nothing in theme.json names this file" in p and ": error: " in p
                            for p in outcome.result["problems"]))

    def test_other_files_refused(self):
        files = theme_files()
        files["readme.md"] = "hello"
        files["art.png"] = picture(10, 10)
        outcome = self.add(files=files)
        self.assertFalse(outcome.result["ok"])
        self.assertTrue(any("art.png" in p for p in outcome.result["problems"]))

    def test_not_a_zip(self):
        outcome = self.add(raw=b"hello")
        self.assertFalse(outcome.result["ok"])
        self.assertIn("isn't a ZIP", outcome.result["problems"][0])

    def test_check_only(self):
        outcome = self.add(files=theme_files(), shots=0, check_only=True)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        self.assertTrue(outcome.report.startswith(CHECK_ONLY_PASSED))
        self.assertEqual(outcome.tree, {})
        self.assertFalse(os.path.exists(self.theme_dir()))

    def test_screenshots_needed_unless_check_only(self):
        outcome = self.add(files=theme_files(), shots=0)
        self.assertFalse(outcome.result["ok"])
        self.assertTrue(any("screenshot" in p for p in outcome.result["problems"]))

    def test_release_rules(self):
        outcome = self.add(files=theme_files(minScarlett="0.2.7"))
        self.assertEqual(outcome.result["requires"]["scarlett"], "0.2.7")
        outcome = self.add(files=theme_files("ada.future", minScarlett="9.9"))
        self.assertIn(UNRELEASED, outcome.result["problems"])

    def test_tags_and_source(self):
        outcome = self.add(files=theme_files(), tags=["dark", "spooky"])
        self.assertTrue(any("tags only from the list" in p for p in outcome.result["problems"]))
        outcome = self.add(files=theme_files(), tags=["dark", "light", "retro", "tv", "minimal"])
        self.assertTrue(any("at most 4 tags" in p for p in outcome.result["problems"]))
        outcome = self.add(files=theme_files(), source="http://example.com")
        self.assertTrue(any("source link" in p for p in outcome.result["problems"]))

    def test_reviewer_notes_and_sanitising(self):
        self.add(files=theme_files("ada.midnight"))
        files = theme_files("ada.dusk", name="MIDNIGHT", author="@octocat [x](https://evil.example) <b>",
                            description="See www.example.com")
        outcome = self.add(files=files, submitter=BOB)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        notes = " ".join(outcome.result["notes"])
        self.assertIn("ada.midnight already uses the first part", notes)
        self.assertIn("also the name of ada.midnight", notes)
        self.assertIn("looks like a web address", notes)
        for char in "@[]()<>`!|":
            self.assertNotIn(char, outcome.report)
        self.assertNotIn("://", outcome.report)

    def test_bad_screenshot(self):
        from cat import prepare as p
        package = self.write(self.path("in", "x.zip"), make_zip(theme_files()))
        fake = self.write(self.path("in", "fake.png"), b"just text")
        tiny = self.write(self.path("in", "tiny.png"), picture(100, 100))
        outcome = p.run(p.Inputs(kind=KINDS["theme"], package=package, shots=[(fake, None), (tiny, None)]),
                        self.repo, ADA, "ada", OWNER)
        self.assertEqual(len([x for x in outcome.result["problems"] if x.startswith("Screenshot")]), 2)


class PrepareCliTest(TempCase):
    def test_prepare_command(self):
        incoming = self.path("in")
        self.write(os.path.join(incoming, "package.zip"), make_zip(theme_files()))
        self.write(os.path.join(incoming, "shot-1"), picture())
        submission = {"kind": "theme", "file_url": "https://github.com/user-attachments/files/1/m.zip",
                      "screenshot_urls": ["https://github.com/user-attachments/assets/x"], "tags": ["dark"],
                      "source": None, "check_only": False, "confirmed": True, "problems": []}
        self.write(self.path("s.json"), json.dumps(submission))
        out = self.path("out")
        code, stdout, stderr = run_cli("prepare", "--kind", "theme", "--submission", self.path("s.json"),
                                       "--incoming", incoming, "--repo", self.repo, "--out", out,
                                       "--submitter-id", str(ADA), "--submitter-login", "ada",
                                       "--owner-id", str(OWNER))
        self.assertEqual(code, 0, stderr)
        with open(os.path.join(out, "result.json")) as file:
            result = json.load(file)
        self.assertTrue(result["ok"], result)
        self.assertEqual(set(result), {"ok", "check_only", "kind", "id", "version", "name", "author", "new_entry",
                                       "repacked", "requires", "problems", "notes"})
        self.assertTrue(os.path.isfile(os.path.join(out, "report.md")))
        self.assertTrue(os.path.isfile(os.path.join(out, "tree", "themes", "ada.midnight", "entry.json")))
        self.assertTrue(os.path.isfile(os.path.join(out, "tree", "themes", "ada.midnight", "shots", "thumb.webp")))

    def test_prepare_missing_download(self):
        incoming = self.path("in")
        os.makedirs(incoming)
        self.write(os.path.join(incoming, "fetch.json"),
                   json.dumps({"package": {"ok": False, "size": None, "why": "too large"}, "screenshots": []}))
        submission = {"kind": "theme", "file_url": "https://github.com/user-attachments/files/1/m.zip",
                      "screenshot_urls": [], "tags": [], "source": None, "check_only": True, "confirmed": False,
                      "problems": []}
        self.write(self.path("s.json"), json.dumps(submission))
        out = self.path("out")
        code, _, stderr = run_cli("prepare", "--kind", "theme", "--submission", self.path("s.json"),
                                  "--incoming", incoming, "--repo", self.repo, "--out", out,
                                  "--submitter-id", str(ADA), "--submitter-login", "ada", "--owner-id", str(OWNER))
        self.assertEqual(code, 0, stderr)
        with open(os.path.join(out, "result.json")) as file:
            result = json.load(file)
        self.assertFalse(result["ok"])
        self.assertIn("too large", result["problems"][0])

    def test_internal_failure_exits_2(self):
        self.write(self.path("in", "package.zip"), make_zip(theme_files()))
        self.write(self.path("s.json"), json.dumps({"kind": "theme", "file_url": "https://x", "problems": []}))
        env = dict(os.environ)
        os.environ["CATALOGUE_CHECKERS"] = json.dumps({"describe": ["/nonexistent/checker"], "releases": {}})
        try:
            code, _, _ = run_cli("prepare", "--kind", "theme", "--submission", self.path("s.json"),
                                 "--incoming", self.path("in"), "--repo", self.repo, "--out", self.path("out"),
                                 "--submitter-id", str(ADA), "--submitter-login", "ada", "--owner-id", str(OWNER))
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.path("out", "result.json")))


if __name__ == "__main__":
    unittest.main()
