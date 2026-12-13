import json
import os
import unittest

from helpers import ADA, OWNER, TempCase, make_zip, picture, run_cli, theme_files

from cat import prepare
from cat.common import KINDS, Submitter, load_tags
from cat.report import CHECK_ONLY_PASSED, END, UPLOAD_CHECK_ONLY_PASSED, UPLOAD_END
from cat.upload import UploadRefused, take_upload

SUBMISSION = "0123456789abcdef0123456789abcdef"
HASH = "a" * 64


class TakeUploadTest(TempCase):
    def fetched(self, shots=1, files=None, intake=None, shot_bytes=None, theme=None):
        """The fetch job's folder: intake.json, theme and shot-N. intake overrides keys of the good intake.json."""
        folder = self.path("fetched")
        theme = theme if theme is not None else make_zip(files or theme_files())
        self.write(os.path.join(folder, "theme"), theme)
        listed = []
        for number in range(1, shots + 1):
            data = shot_bytes[number - 1] if shot_bytes else picture()
            if number <= 5:
                self.write(os.path.join(folder, f"shot-{number}"), data)
            listed.append({"type": "image/png", "size": len(data)})
        value = {"id": SUBMISSION, "kind": "theme", "owner": {"discord": HASH}, "tags": ["dark"], "source": "",
                 "check_only": False, "theme": {"name": "midnight.scarlett-theme", "size": len(theme)},
                 "shots": listed}
        value.update(intake or {})
        self.write(os.path.join(folder, "intake.json"), json.dumps(value))
        return folder

    def take(self, folder, submission_id=SUBMISSION):
        return take_upload(folder, submission_id, self.path("in"), self.path("submission.json"), KINDS["theme"],
                           load_tags())

    def prepare_cli(self, owner=HASH):
        out = self.path("out")
        code, stdout, stderr = run_cli("prepare", "--kind", "theme", "--submission", self.path("submission.json"),
                                       "--incoming", self.path("in"), "--repo", self.repo, "--out", out,
                                       "--submitter-discord", owner, "--owner-id", str(OWNER), "--road", "upload")
        self.assertEqual(code, 0, stderr)
        with open(os.path.join(out, "result.json")) as file:
            result = json.load(file)
        with open(os.path.join(out, "report.md")) as file:
            return out, result, file.read()

    def submission(self):
        with open(self.path("submission.json")) as file:
            return json.load(file)

    def test_good_upload(self):
        folder = self.fetched(shots=2)
        github_output = self.path("gh-output")
        code, stdout, stderr = run_cli("take-upload", "--dir", folder, "--id", SUBMISSION, "--out", self.path("in"),
                                       "--submission", self.path("submission.json"), "--github-output", github_output)
        self.assertEqual(code, 0, stderr)
        # With an output file the owner hash is written there only: a workflow's log is public.
        self.assertEqual(stdout.strip(), "")
        with open(github_output) as file:
            self.assertEqual(file.read().split(), [f"owner={HASH}", "check_only=false"])
        self.assertEqual(sorted(os.listdir(self.path("in"))), ["fetch.json", "package.zip", "shot-1", "shot-2"])
        submission = self.submission()
        self.assertEqual(submission["problems"], [])
        self.assertEqual(submission["owner"], {"discord": HASH})
        self.assertEqual(submission["road"], "upload")
        self.assertIsNone(submission["source"])
        out, result, report = self.prepare_cli()
        self.assertTrue(result["ok"], result["problems"])
        with open(os.path.join(out, "tree", "themes", "ada.midnight", "entry.json")) as file:
            entry = json.load(file)
        self.assertEqual(entry["owners"], [{"discord": HASH}])
        self.assertEqual(entry["tags"], ["dark"])
        self.assertEqual(sorted(os.listdir(os.path.join(out, "tree", "themes", "ada.midnight", "shots"))),
                         ["1.webp", "2.webp", "thumb.webp"])

    def test_check_only_wording(self):
        self.take(self.fetched(shots=0, intake={"check_only": True}))
        _, result, report = self.prepare_cli()
        self.assertTrue(result["ok"], result["problems"])
        self.assertTrue(report.startswith(UPLOAD_CHECK_ONLY_PASSED))
        self.assertNotIn("Untick", report)
        self.assertFalse(os.path.exists(self.path("out", "tree")))

    def test_problems_wording(self):
        self.take(self.fetched(files=theme_files(fail=True)))
        _, result, report = self.prepare_cli()
        self.assertFalse(result["ok"])
        self.assertTrue(report.rstrip().endswith(UPLOAD_END))
        self.assertNotIn("issue", report)

    def test_too_many_shots(self):
        values = self.take(self.fetched(shots=6))
        self.assertEqual(values, {"owner": HASH, "check_only": False})
        self.assertEqual(self.submission()["problems"], ["Upload at most 5 screenshots; this has 6."])
        self.assertEqual(len(self.submission()["screenshot_urls"]), 5)
        self.assertFalse(os.path.exists(self.path("in", "shot-6")))
        _, result, _ = self.prepare_cli()
        self.assertFalse(result["ok"])
        self.assertIn("Upload at most 5 screenshots; this has 6.", result["problems"])

    def test_no_shots_unless_check_only(self):
        self.take(self.fetched(shots=0))
        self.assertEqual(self.submission()["problems"],
                         ["Upload at least 1 screenshot of Scarlett with your theme on."])

    def test_unknown_tag(self):
        self.take(self.fetched(intake={"tags": ["dark", "spooky"]}))
        self.assertTrue(any("tags only from the list" in p for p in self.submission()["problems"]))
        _, result, _ = self.prepare_cli()
        self.assertFalse(result["ok"])
        self.assertEqual(len([p for p in result["problems"] if "tags only from the list" in p]), 1)

    def test_too_many_tags(self):
        self.take(self.fetched(intake={"tags": ["dark", "light", "retro", "tv", "minimal"]}))
        self.assertIn("Choose at most 4 tags.", self.submission()["problems"])

    def test_bad_source_is_the_makers(self):
        self.take(self.fetched(intake={"source": "http://example.com"}))
        _, result, _ = self.prepare_cli()
        self.assertTrue(any("source link" in p for p in result["problems"]))

    def test_type_not_matching_bytes(self):
        jpeg = picture(fmt="JPEG")
        folder = self.fetched(shot_bytes=[jpeg])  # declared image/png
        self.take(folder)
        self.assertEqual(self.submission()["problems"],
                         ["Screenshot 1 isn't the PNG picture it was sent as. Upload it again as a PNG or JPEG."])

    def assert_refused(self, folder, submission_id=SUBMISSION):
        with self.assertRaises(UploadRefused):
            self.take(folder, submission_id)
        self.assertFalse(os.path.exists(self.path("submission.json")))
        self.assertFalse(os.path.exists(self.path("in")))

    def test_refuses_bad_json(self):
        cases = [
            {"id": "f" * 32},
            {"kind": "plugin"},
            {"owner": {"discord": "A" * 64}},
            {"owner": {"discord": "a" * 63}},
            {"owner": {"github": 1234}},
            {"owner": {"discord": HASH, "github": 1}},
            {"owner": HASH},
            {"check_only": "false"},
            {"tags": "dark"},
            {"tags": [1]},
            {"source": 5},
            {"theme": {"name": "midnight.exe", "size": 10}},
            {"theme": {"name": "../x.zip", "size": 10}},
            {"theme": "midnight.zip"},
            {"shots": {"1": {}}},
            {"shots": [{"type": "image/gif", "size": 10}]},
            {"shots": [{"type": "image/png", "size": "10"}]},
            {"shots": [{"type": "image/png", "size": True}]},
            {"shots": [{"type": "image/png", "size": 0}]},
        ]
        for change in cases:
            with self.subTest(change=change):
                self.assert_refused(self.fetched(intake=change))

    def test_refuses_not_json(self):
        folder = self.fetched()
        for text in ("not json", "[1, 2]", "[" * 5000):
            with self.subTest(text=text[:10]):
                self.write(os.path.join(folder, "intake.json"), text)
                self.assert_refused(folder)

    def test_refuses_large_json(self):
        folder = self.fetched(intake={"pad": "x" * (64 * 1024)})
        self.assert_refused(folder)

    def test_refuses_sizes_not_matching_bytes(self):
        theme = make_zip(theme_files())
        self.assert_refused(self.fetched(intake={"theme": {"name": "m.zip", "size": len(theme) + 1}}))
        folder = self.fetched()
        self.write(os.path.join(folder, "shot-1"), picture(1300, 800))
        self.assert_refused(folder)

    def test_refuses_oversized(self):
        self.assert_refused(self.fetched(intake={"theme": {"name": "m.zip", "size": 8 * 1024 * 1024 + 1}}))
        big = b"\x89PNG\r\n\x1a\n" + b"\0" * (4 * 1024 * 1024)
        self.assert_refused(self.fetched(shot_bytes=[big]))

    def test_refuses_missing_or_linked_files(self):
        folder = self.fetched(shots=2)
        os.remove(os.path.join(folder, "shot-2"))
        self.assert_refused(folder)
        folder = self.fetched()
        os.remove(os.path.join(folder, "theme"))
        os.symlink(os.path.join(folder, "shot-1"), os.path.join(folder, "theme"))
        self.assert_refused(folder)

    def test_refuses_bad_submission_id(self):
        folder = self.fetched()
        for value in ("", "0123", SUBMISSION.upper(), SUBMISSION + "\n", "../" + SUBMISSION[3:]):
            with self.subTest(value=value):
                self.assert_refused(folder, value)

    def test_cli_refusal_exits_1(self):
        folder = self.fetched(intake={"kind": "plugin"})
        code, stdout, stderr = run_cli("take-upload", "--dir", folder, "--id", SUBMISSION, "--out", self.path("in"),
                                       "--submission", self.path("submission.json"))
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("refused", stderr)


class PrepareArgumentsTest(TempCase):
    def test_one_kind_of_submitter(self):
        common = ["prepare", "--kind", "theme", "--submission", self.path("s.json"), "--incoming", self.path("in"),
                  "--repo", self.repo, "--out", self.path("out"), "--owner-id", str(OWNER)]
        for extra in ([], ["--submitter-id", str(ADA)],
                      ["--submitter-id", str(ADA), "--submitter-login", "ada", "--submitter-discord", HASH],
                      ["--submitter-discord", "A" * 64]):
            with self.subTest(extra=extra):
                code, _, _ = run_cli(*common, *extra)
                self.assertEqual(code, 2)


class UploadWordingTest(TempCase):
    def run_prepare(self, road, package=True, shots=(), check_only=False):
        package_path = self.write(self.path("in", "p.zip"), make_zip(theme_files())) if package else None
        inputs = prepare.Inputs(kind=KINDS["theme"], package=package_path,
                                package_why=None if package else "too large", shots=list(shots),
                                check_only=check_only, road=road)
        return prepare.run(inputs, self.repo, Submitter.discord(HASH), None, OWNER)

    def test_missing_file(self):
        upload = self.run_prepare("upload", package=False)
        issue = self.run_prepare("issue", package=False)
        self.assertIn("The theme file couldn't be downloaded (too large). Upload it again.", upload.result["problems"])
        self.assertIn("The theme file couldn't be downloaded (too large). Attach it again.", issue.result["problems"])
        self.assertTrue(upload.report.rstrip().endswith(UPLOAD_END))
        self.assertTrue(issue.report.rstrip().endswith(END))

    def test_not_a_zip(self):
        self.write(self.path("in", "bad.zip"), b"hello")
        for road, verb in (("upload", "upload"), ("issue", "attach")):
            inputs = prepare.Inputs(kind=KINDS["theme"], package=self.path("in", "bad.zip"), road=road)
            outcome = prepare.run(inputs, self.repo, Submitter.discord(HASH), None, OWNER)
            self.assertIn(f"Zip your theme's folder and {verb} the .zip.", outcome.result["problems"][0])

    def test_screenshot_count_and_check_only(self):
        upload = self.run_prepare("upload")
        self.assertIn("Upload at least 1 screenshot of Scarlett with your theme on.", upload.result["problems"])
        issue = self.run_prepare("issue")
        self.assertIn("Attach at least 1 screenshot of Scarlett with your theme on.", issue.result["problems"])
        self.assertTrue(self.run_prepare("upload", check_only=True).report.startswith(UPLOAD_CHECK_ONLY_PASSED))
        self.assertTrue(self.run_prepare("issue", check_only=True).report.startswith(CHECK_ONLY_PASSED))


if __name__ == "__main__":
    unittest.main()
