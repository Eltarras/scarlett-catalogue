"""tools/upload_answer.py: the answer for the upload service, built from what the checks left."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "tools", "upload_answer.py")
spec = importlib.util.spec_from_file_location("upload_answer", SCRIPT)
upload_answer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upload_answer)


class UploadAnswerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cat-answer-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def run_it(self, result, report):
        folder = tempfile.mkdtemp(dir=self.tmp)
        paths = {name: os.path.join(folder, name) for name in ("result.json", "report.md", "said", "answer.json")}
        if result is not None:
            with open(paths["result.json"], "w", encoding="utf-8") as file:
                file.write(result if isinstance(result, str) else json.dumps(result))
        if report is not None:
            with open(paths["report.md"], "w", encoding="utf-8") as file:
                file.write(report)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = upload_answer.main(["--result", paths["result.json"], "--report", paths["report.md"],
                                       "--said", paths["said"], "--answer", paths["answer.json"]])
        self.assertEqual(code, 0)
        def read(path):
            if not os.path.exists(path):
                return None
            with open(path, encoding="utf-8") as file:
                return json.load(file)
        with open(os.path.join(paths["said"], "report.clean.md"), encoding="utf-8") as file:
            clean = file.read()
        return printed.getvalue().split(), read(paths["answer.json"] + ".base"), read(paths["answer.json"]), clean

    def test_a_submission_to_list_gets_no_final_answer_yet(self):
        printed, base, answer, clean = self.run_it(
            {"ok": True, "check_only": False, "id": "maker.midnight", "version": "1.0.0", "name": "Midnight"}, "Passed.")
        self.assertEqual(printed, ["ok=true", "submit=true"])
        self.assertIsNone(answer)
        self.assertEqual(base, {"ok": True, "check_only": False, "entry": "maker.midnight", "version": "1.0.0",
                                "report": "Passed.", "pull": None, "failed": False, "name": "Midnight"})
        self.assertEqual(clean, "Passed.")

    def test_a_check_only_run_and_one_with_problems_are_answered_at_once(self):
        printed, base, answer, _ = self.run_it(
            {"ok": True, "check_only": True, "id": "maker.midnight", "version": "1.0.0"}, "Passed.")
        self.assertEqual(printed, ["ok=true", "submit=false"])
        self.assertEqual(answer, base)
        self.assertEqual(answer["check_only"], True)
        printed, base, answer, _ = self.run_it(
            {"ok": False, "check_only": False, "id": "maker.midnight", "version": "1.0.0", "problems": ["x"] * 5000},
            "2 problems.")
        self.assertEqual(printed, ["ok=false", "submit=false"])
        self.assertEqual(answer, base)
        self.assertEqual(answer["report"], "2 problems.")
        self.assertNotIn("problems", answer)

    def test_nothing_from_the_files_is_printed(self):
        printed, _, _, _ = self.run_it({"ok": False, "id": "maker.secret-name", "version": "9.9"}, "A private report.")
        self.assertEqual(printed, ["ok=false", "submit=false"])

    def test_the_report_names_nobody_closes_nothing_and_is_short(self):
        _, base, _, clean = self.run_it({"ok": False}, "@everyone fixes #3, Closes: #4\n" + "x" * 30000)
        self.assertTrue(clean.startswith("everyone fixes number 3, Closes: number 4\n"))
        self.assertEqual(len(clean), 20000)
        self.assertEqual(base["report"], clean)

    def test_values_that_are_not_an_id_or_a_version_are_dropped(self):
        _, base, _, _ = self.run_it({"ok": True, "check_only": True, "id": "Not An ID; rm -rf", "version": "v1",
                                     "name": "n" * 201}, "ok")
        self.assertIsNone(base["entry"])
        self.assertIsNone(base["version"])
        self.assertNotIn("name", base)

    def test_unreadable_input_is_not_ok(self):
        for result, report in ((None, None), ("{not json", ""), ("[1, 2]", "r"), ("null", "r")):
            with self.subTest(result=result):
                printed, base, answer, clean = self.run_it(result, report)
                self.assertEqual(printed, ["ok=false", "submit=false"])
                self.assertEqual(answer["ok"], False)
                self.assertEqual(answer["failed"], False)
                if not report:
                    self.assertEqual(clean, "The checks left no report.")


if __name__ == "__main__":
    unittest.main()
