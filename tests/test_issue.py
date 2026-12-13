import json
import unittest

from helpers import TempCase, run_cli

from cat.issue import FOREIGN_LINK, NOT_CONFIRMED, parse

FILE = "https://github.com/user-attachments/files/18234567/midnight.zip"


def shot(n):
    return f"https://github.com/user-attachments/assets/0f1e2d3c-4b5a-6978-8a9b-{n:012x}"


def body(file=f"[midnight.zip]({FILE})", shots=None, tags="dark, blades", source="https://github.com/ada/midnight",
         only=False, confirm=(True, True, True)):
    if shots is None:
        shots = [f'<img width="1280" alt="Home" src="{shot(1)}" />', f"![Library]({shot(2)})"]
    box = lambda ticked: "X" if ticked else " "  # noqa: E731
    return "\r\n".join([
        "### Theme file", "", file or "_No response_", "",
        "### Screenshots", "", "\n".join(shots) or "_No response_", "",
        "### Tags", "", tags or "_No response_", "",
        "### Source link", "", source or "_No response_", "",
        "### Only check", "", f"- [{box(only)}] Only check it, don't submit yet", "",
        "### Confirm", "",
        *[f"- [{box(t)}] Line {n}" for n, t in enumerate(confirm)], "",
    ])


class ParseIssueTest(unittest.TestCase):
    def test_all_fields(self):
        result = parse(body())
        self.assertEqual(result["file_url"], FILE)
        self.assertEqual(result["screenshot_urls"], [shot(1), shot(2)])
        self.assertEqual(result["tags"], ["dark", "blades"])
        self.assertEqual(result["source"], "https://github.com/ada/midnight")
        self.assertFalse(result["check_only"])
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["problems"], [])
        self.assertEqual(result["kind"], "theme")

    def test_lower_case_x_ticks(self):
        result = parse(body().replace("[X]", "[x]"))
        self.assertTrue(result["confirmed"])

    def test_no_response(self):
        result = parse(body(file=None, shots=[], tags=None, source=None))
        self.assertIsNone(result["file_url"])
        self.assertEqual(result["screenshot_urls"], [])
        self.assertEqual(result["tags"], [])
        self.assertIsNone(result["source"])
        self.assertEqual(len(result["problems"]), 2)  # no file, no screenshot
        self.assertTrue(any("Theme file" in p for p in result["problems"]))

    def test_foreign_url(self):
        result = parse(body(file=f"[midnight.zip]({FILE}) and https://example.com/evil.zip"))
        self.assertEqual(result["file_url"], FILE)
        self.assertIn(FOREIGN_LINK, result["problems"])
        result = parse(body(shots=[f"![x]({shot(1)})", "![y](https://i.imgur.com/abc.png)"]))
        self.assertIn(FOREIGN_LINK, result["problems"])
        self.assertEqual(result["screenshot_urls"], [shot(1)])

    def test_file_url_must_match_exactly(self):
        result = parse(body(file="https://github.com/user-attachments/files/1/x.zip.exe"))
        self.assertIsNone(result["file_url"])
        self.assertIn(FOREIGN_LINK, result["problems"])

    def test_six_screenshots(self):
        result = parse(body(shots=[f"![s]({shot(n)})" for n in range(1, 7)]))
        self.assertEqual(len(result["screenshot_urls"]), 5)
        self.assertTrue(any("at most 5" in p for p in result["problems"]))

    def test_boxes_unticked(self):
        result = parse(body(confirm=(True, False, True)))
        self.assertFalse(result["confirmed"])
        self.assertIn(NOT_CONFIRMED, result["problems"])

    def test_check_only(self):
        result = parse(body(shots=[], only=True, confirm=(False, False, False)))
        self.assertTrue(result["check_only"])
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["problems"], [])


class ParseIssueCliTest(TempCase):
    def test_cli_writes_json(self):
        path = self.write(self.path("body.md"), body())
        code, _, _ = run_cli("parse-issue", "--body", path, "--out", self.path("s.json"))
        self.assertEqual(code, 0)
        with open(self.path("s.json")) as file:
            self.assertEqual(json.load(file)["file_url"], FILE)


if __name__ == "__main__":
    unittest.main()
