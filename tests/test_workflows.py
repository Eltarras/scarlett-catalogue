"""Properties of .github/workflows/upload.yml that keep uploaded files private and the branch safe.

PyYAML isn't installed where the tests run, so the workflow is read with a small parser for the part of YAML the
workflows use: block mappings and sequences, plain and quoted scalars, literal blocks and the empty flow mapping.
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOAD = os.path.join(ROOT, ".github", "workflows", "upload.yml")
OPEN_PULL = os.path.join(ROOT, "tools", "open-pull.sh")
KEY = re.compile(r"""^("[^"]*"|'[^']*'|[^\s"'#][^:#]*?):(?:\s+(.*))?$""")


def scalar(text):
    text = text.strip()
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        return text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    if text == "{}":
        return {}
    if text == "[]":
        return []
    return re.sub(r"\s+#.*$", "", text)


def parse_yaml(text):
    """Parses the workflow subset into dicts, lists and strings. Raises ValueError on anything else."""
    lines = []
    for raw in text.splitlines():
        lines.append([len(raw) - len(raw.lstrip(" ")), raw.strip(), raw])

    def skip(i):
        while i < len(lines) and (not lines[i][1] or lines[i][1].startswith("#")):
            i += 1
        return i

    def block(i, indent):
        i = skip(i)
        if i < len(lines) and lines[i][0] == indent and (lines[i][1] == "-" or lines[i][1].startswith("- ")):
            return sequence(i, indent)
        return mapping(i, indent)

    def sequence(i, indent):
        items = []
        while True:
            i = skip(i)
            if i >= len(lines) or lines[i][0] != indent or not lines[i][1].startswith("- "):
                return items, i
            # "- key: value" is a mapping indented by two more, starting on this line.
            rest = lines[i][1][2:]
            lines[i] = [indent + 2, rest, " " * (indent + 2) + rest]
            if KEY.match(rest):
                value, i = mapping(i, indent + 2)
            else:
                value, i = scalar(rest), i + 1
            items.append(value)

    def mapping(i, indent):
        result = {}
        while True:
            i = skip(i)
            if i >= len(lines) or lines[i][0] < indent:
                return result, i
            if lines[i][0] > indent:
                raise ValueError(f"line {i + 1}: unexpected indent")
            match = KEY.match(lines[i][1])
            if not match:
                return result, i
            key, rest = scalar(match.group(1)), (match.group(2) or "").strip()
            if rest in ("|", "|-", "|+", ">", ">-"):
                i += 1
                body = []
                while i < len(lines) and (not lines[i][1] or lines[i][0] > indent):
                    body.append(lines[i][2])
                    i += 1
                while body and not body[-1].strip():
                    body.pop()
                depth = min(len(line) - len(line.lstrip(" ")) for line in body if line.strip()) if body else 0
                result[key] = "\n".join(line[depth:] for line in body) + "\n"
            elif rest and not rest.startswith("#"):
                result[key] = scalar(rest)
                i += 1
            else:
                nxt = skip(i + 1)
                if nxt < len(lines) and lines[nxt][0] > indent:
                    result[key], i = block(nxt, lines[nxt][0])
                elif nxt < len(lines) and lines[nxt][0] == indent and lines[nxt][1].startswith("- "):
                    result[key], i = sequence(nxt, indent)
                else:
                    result[key], i = None, i + 1

    value, i = block(0, 0)
    if skip(i) != len(lines):
        raise ValueError(f"line {skip(i) + 1} wasn't read")
    return value


def condition(text):
    """An `if:` with or without ${{ }}."""
    text = (text or "").strip()
    match = re.fullmatch(r"\$\{\{\s*(.*?)\s*\}\}", text)
    return match.group(1) if match else text


class ParserTest(unittest.TestCase):
    def test_reads_the_subset(self):
        text = ("# a comment\nname: Test\npermissions: {}\njobs:\n  one:\n    permissions:\n      contents: read\n"
                "    steps:\n      - name: \"First: step\"\n        if: steps.a.outputs.b == 'true'\n"
                "        env:\n          A: \"\"\n        run: |\n          echo one\n\n          echo two\n"
                "      - uses: actions/x@abc # v1\n        with:\n          path: out\n")
        value = parse_yaml(text)
        self.assertEqual(value["permissions"], {})
        steps = value["jobs"]["one"]["steps"]
        self.assertEqual(steps[0]["name"], "First: step")
        self.assertEqual(steps[0]["if"], "steps.a.outputs.b == 'true'")
        self.assertEqual(steps[0]["env"], {"A": ""})
        self.assertEqual(steps[0]["run"], "echo one\n\necho two\n")
        self.assertEqual(steps[1]["uses"], "actions/x@abc")
        self.assertEqual(steps[1]["with"], {"path": "out"})


class UploadWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(UPLOAD, encoding="utf-8") as file:
            cls.text = file.read()
        cls.workflow = parse_yaml(cls.text)
        cls.jobs = cls.workflow["jobs"]

    def all_steps(self):
        return [step for job in self.jobs.values() for step in job["steps"]]

    def test_it_reads_as_expected(self):
        self.assertEqual(set(self.jobs), {"check", "open"})
        runs = sum(1 for step in self.all_steps() if "run" in step)
        self.assertEqual(runs, len(re.findall(r"^\s+run: ", self.text, re.M)))

    def test_permissions(self):
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(self.jobs["check"]["permissions"], {"contents": "read", "id-token": "write"})

    def test_only_the_last_step_after_the_fetch_can_ask_for_a_token(self):
        steps = self.jobs["check"]["steps"]
        fetch = [n for n, step in enumerate(steps) if step.get("id") == "fetch"]
        self.assertEqual(len(fetch), 1)
        later = [step for step in steps[fetch[0] + 1:] if "run" in step]
        self.assertGreater(len(later), 2)
        for step in later[:-1]:
            env = step.get("env") or {}
            with self.subTest(step=step.get("name")):
                self.assertEqual(env.get("ACTIONS_ID_TOKEN_REQUEST_URL"), "")
                self.assertEqual(env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN"), "")
        # The one that may: it answers an upload that isn't to be listed, and is the job's last step.
        last = steps[-1]
        self.assertIs(last, later[-1])
        self.assertEqual(condition(last.get("if")), "steps.said.outputs.submit == 'false'")
        self.assertEqual(set(last["env"]), {"SUBMISSION", "SERVICE"})
        self.assertIn("/intake/$SUBMISSION/result", last["run"])

    def test_nothing_from_an_upload_is_a_value_in_env_or_a_job_output(self):
        # A run's log shows every value in a step's env, in both jobs: a report never goes that way, whether or not a
        # pull request is opened for it in the end.
        self.assertEqual(set(self.jobs["check"]["outputs"]), {"waiting", "submit"})
        for step in self.jobs["check"]["steps"]:
            for name, value in (step.get("env") or {}).items():
                with self.subTest(job="check", step=step.get("name"), name=name):
                    self.assertNotIn("steps.", str(value))
                    self.assertNotIn("needs.", str(value))
        allowed = {"needs.check.result", "needs.check.outputs.waiting", "needs.check.outputs.submit"}
        for step in self.jobs["open"]["steps"]:
            for name, value in (step.get("env") or {}).items():
                with self.subTest(job="open", step=step.get("name"), name=name):
                    for used in re.findall(r"needs\.[A-Za-z0-9_.]+", str(value)):
                        self.assertIn(used, allowed)
        what = [step for step in self.jobs["open"]["steps"] if step.get("id") == "what"][0]
        self.assertIn('[ "$SUBMIT" = "true" ]; then\n  mode=checked', what["run"])
        self.assertEqual(what["run"].count("mode=checked"), 1)

    def test_the_second_job_reads_the_result_from_the_artifact(self):
        steps = self.jobs["open"]["steps"]
        download = [n for n, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/download-artifact@")]
        result = [n for n, step in enumerate(steps) if step.get("id") == "result"]
        self.assertEqual((len(download), len(result)), (1, 1))
        self.assertLess(download[0], result[0])
        for n in (download[0], result[0]):
            self.assertEqual(condition(steps[n].get("if")), "steps.what.outputs.mode == 'checked'")
        self.assertNotIn("env", steps[result[0]])
        run = steps[result[0]]["run"]
        self.assertIn('--result "$out/result.json" --report "$out/report.md"', run)
        self.assertNotIn("base64", run)

    def test_the_check_job_hands_on_one_word(self):
        said = [step for step in self.jobs["check"]["steps"] if step.get("id") == "said"][0]["run"]
        writes = [line.strip() for line in said.splitlines() if "GITHUB_OUTPUT" in line]
        self.assertEqual(writes, ['echo "submit=true" >> "$GITHUB_OUTPUT"', 'echo "submit=false" >> "$GITHUB_OUTPUT"'])
        for step in self.jobs["check"]["steps"]:
            run = step.get("run", "")
            with self.subTest(step=step.get("name")):
                self.assertNotIn("set -x", run)
                self.assertNotIn("GITHUB_STEP_SUMMARY", run)
                self.assertNotRegex(run, r"\bcat\b")
        for step in self.jobs["open"]["steps"]:
            with self.subTest(step=step.get("name")):
                self.assertNotIn("set -x", step.get("run", ""))
                self.assertNotIn("GITHUB_STEP_SUMMARY", step.get("run", ""))

    def test_only_a_submission_to_list_becomes_an_artifact(self):
        uploads = [step for step in self.all_steps() if str(step.get("uses", "")).startswith("actions/upload-artifact")]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(condition(uploads[0].get("if")), "steps.said.outputs.submit == 'true'")
        self.assertEqual(self.text.count("actions/upload-artifact"), 1)

    def test_the_artifact_is_always_deleted(self):
        last = self.jobs["open"]["steps"][-1]
        self.assertEqual(condition(last.get("if")), "always()")
        run = last.get("run", "")
        self.assertIn("/actions/runs/$GITHUB_RUN_ID/artifacts", run)
        self.assertIn("-X DELETE", run)
        self.assertIn("/actions/artifacts/$id", run)
        self.assertTrue(run.rstrip().endswith("|| true"))

    def test_no_blind_force_push(self):
        blind = re.compile(r"--force(?!-with-lease)")
        for step in self.all_steps():
            with self.subTest(step=step.get("name")):
                self.assertIsNone(blind.search(step.get("run", "")))
        with open(OPEN_PULL, encoding="utf-8") as file:
            script = file.read()
        self.assertIsNone(blind.search(script))
        self.assertIn("--force-with-lease=", script)

    def test_the_pull_request_step_runs_the_script_with_the_base_commit(self):
        steps = [step for step in self.jobs["open"]["steps"] if step.get("name") == "Open the pull request"]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["run"].strip(), "./tools/open-pull.sh")
        self.assertEqual(steps[0]["env"]["BASE_COMMIT"], "${{ github.sha }}")
        self.assertIsNone(self.jobs["open"].get("concurrency"))


class IntakeWorkflowTest(unittest.TestCase):
    """The owner's test form shares the repository, so it keeps the same two promises."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(UPLOAD), "intake.yml"), encoding="utf-8") as file:
            cls.text = file.read()
        cls.jobs = parse_yaml(cls.text)["jobs"]

    def all_steps(self):
        return [step for job in self.jobs.values() for step in job["steps"]]

    def test_only_a_submission_to_list_becomes_an_artifact_and_it_is_deleted(self):
        uploads = [step for step in self.all_steps() if str(step.get("uses", "")).startswith("actions/upload-artifact")]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(condition(uploads[0].get("if")), "steps.said.outputs.submit == 'true'")
        self.assertEqual(str(uploads[0]["with"]["retention-days"]), "1")
        last = self.jobs["open"]["steps"][-1]
        self.assertEqual(condition(last.get("if")), "always()")
        self.assertIn("-X DELETE", last.get("run", ""))
        self.assertTrue(last.get("run", "").rstrip().endswith("|| true"))

    def test_no_blind_force_push_and_the_script_opens_the_pull_request(self):
        blind = re.compile(r"--force(?!-with-lease)")
        for step in self.all_steps():
            with self.subTest(step=step.get("name")):
                self.assertIsNone(blind.search(step.get("run", "")))
        steps = [step for step in self.jobs["open"]["steps"] if step.get("name") == "Open the pull request"]
        self.assertEqual(len(steps), 1)
        self.assertIn("./tools/open-pull.sh", steps[0]["run"])
        self.assertNotIn("git push", steps[0]["run"])
        self.assertEqual(steps[0]["env"]["BASE_COMMIT"], "${{ github.sha }}")


class DeclinedWorkflowTest(unittest.TestCase):
    """It runs on pull_request_target, so it must never run anything from the pull request."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(UPLOAD), "declined.yml"), encoding="utf-8") as file:
            cls.text = file.read()
        cls.workflow = parse_yaml(cls.text)
        cls.jobs = cls.workflow["jobs"]

    def test_trigger_and_permissions(self):
        self.assertEqual(self.workflow["on"], {"pull_request_target": {"types": "[closed]"}})
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(set(self.jobs), {"tell-upload-service"})
        job = self.jobs["tell-upload-service"]
        self.assertEqual(job["permissions"], {"id-token": "write"})
        self.assertIn("timeout-minutes", job)

    def test_only_closed_unmerged_upload_branches_of_this_repository(self):
        job = self.jobs["tell-upload-service"]
        parts = [part.strip() for part in condition(job["if"]).replace("\n", " ").split("&&")]
        self.assertEqual(parts, [
            "github.event.pull_request.merged == false",
            "github.event.pull_request.head.repo.full_name == github.repository",
            "startsWith(github.event.pull_request.head.ref, 'submit/theme/')",
            "vars.UPLOAD_SERVICE != ''",
        ])

    def test_nothing_is_checked_out_and_event_values_come_through_env(self):
        steps = self.jobs["tell-upload-service"]["steps"]
        self.assertEqual(len(steps), 1)
        self.assertNotIn("uses", steps[0])
        self.assertNotIn("actions/checkout", self.text)
        self.assertEqual(steps[0]["env"], {
            "HEAD_REF": "${{ github.event.pull_request.head.ref }}",
            "PULL": "${{ github.event.pull_request.number }}",
            "SERVICE": "${{ vars.UPLOAD_SERVICE }}",
        })
        run = steps[0]["run"]
        self.assertNotIn("${{", run)
        self.assertNotIn("set -x", run)
        self.assertNotIn("GITHUB_STEP_SUMMARY", run)
        self.assertIn("--argjson pull \"$PULL\"", run)
        self.assertIn("--proto =https --max-redirs 0 --max-time 60", run)
        self.assertIn('"$SERVICE/declined"', run)


if __name__ == "__main__":
    unittest.main()
