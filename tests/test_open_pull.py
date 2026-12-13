"""tools/open-pull.sh: the upload's branch and pull request, with real git against a local origin and a fake gh."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "tools", "open-pull.sh")
HAVE_TOOLS = all(shutil.which(name) for name in ("git", "jq", "bash"))

ENTRY_ID = "ada.midnight"
VERSION = "1.0.0"
BRANCH = f"submit/theme/{ENTRY_ID}/{VERSION}"
FOLDER = f"themes/{ENTRY_ID}"
REPO = "Eltarras/scarlett-catalogue"
TAKEN = "Another submission with this ID and version is already waiting for review, from another account."
SAME = "This is the same as what the catalogue already has, so there is nothing to add."
ADA = [{"github": 1234567}]
DORA = [{"discord": "d" * 64}]

# The fake gh: open pull requests live in a JSON file, every call is logged as a JSON line.
FAKE_GH = r'''
import json, os, sys
args = sys.argv[1:]
state_path, log_path = os.environ["FAKE_GH_STATE"], os.environ["FAKE_GH_LOG"]
with open(log_path, "a") as log:
    log.write(json.dumps(args) + "\n")
with open(state_path) as file:
    state = json.load(file)

def option(name):
    return args[args.index(name) + 1] if name in args else None

def opened(head):
    return [pull for pull in state["pulls"] if pull["head"] == head and pull["open"]]

def body():
    with open(option("--body-file")) as file:
        return file.read()

if args[:2] == ["pr", "list"]:
    print(len(opened(option("--head"))))
elif args[:2] == ["pr", "create"]:
    number = len(state["pulls"]) + 1
    url = "https://github.com/%s/pull/%d" % (os.environ["GH_REPO"], number)
    state["pulls"].append({"number": number, "head": option("--head"), "open": True, "url": url,
                           "title": option("--title"), "body": body()})
    print(url)
elif args[:2] == ["pr", "edit"]:
    pull = opened(args[2])[0]
    pull["title"], pull["body"] = option("--title"), body()
elif args[:2] == ["pr", "view"]:
    print(opened(args[2])[0]["url"])
elif args[:1] == ["api"]:
    fields = dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "-f")
    state["statuses"].append({"path": [arg for arg in args[1:] if arg.startswith("repos/")][0], **fields})
else:
    sys.stderr.write("fake gh doesn't know this call\n")
    sys.exit(2)
with open(state_path, "w") as file:
    json.dump(state, file)
'''

# Pushes the rival clone's commit to origin once and opens the rival's pull request. As post-checkout it lands after
# this run has read the branch and before its push starts; as pre-push it lands while the push is under way, after
# git has read the remote's refs.
RIVAL_HOOK = '''#!/bin/sh
[ -e "$RIVAL_MARK" ] && exit 0
touch "$RIVAL_MARK"
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE
git -C "$RIVAL_CLONE" push --quiet --no-verify origin "HEAD:refs/heads/$RIVAL_BRANCH" >&2 || exit 1
python_state="$FAKE_GH_STATE"
"$RIVAL_PYTHON" - "$python_state" <<'PY'
import json, sys
with open(sys.argv[1]) as file:
    state = json.load(file)
state["pulls"].append({"number": 99, "head": "%s", "open": True, "url": "https://example.invalid/pull/99",
                       "title": "rival", "body": "rival"})
with open(sys.argv[1], "w") as file:
    json.dump(state, file)
PY
''' % BRANCH


@unittest.skipUnless(HAVE_TOOLS, "git, jq and bash are needed")
class OpenPullTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cat-open-")
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.origin = self.path("origin.git")
        self.git(self.tmp, "init", "--quiet", "--bare", "--initial-branch=main", self.origin)
        seed = self.path("seed")
        self.git(self.tmp, "clone", "--quiet", self.origin, seed)
        self.write(os.path.join(seed, "themes", ".gitkeep"), "")
        self.write(os.path.join(seed, "catalogue.json"), "{}")
        self.git(seed, "checkout", "--quiet", "-b", "main")
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "--quiet", "-m", "base")
        self.git(seed, "push", "--quiet", "origin", "main")
        self.main = self.git(seed, "rev-parse", "HEAD").strip()

        bin_dir = self.path("bin")
        self.write(os.path.join(bin_dir, "gh"), f"#!{sys.executable}\n{FAKE_GH}")
        os.chmod(os.path.join(bin_dir, "gh"), 0o755)
        self.state_path = self.path("gh-state.json")
        self.log_path = self.path("gh-log.jsonl")
        self.write(self.state_path, json.dumps({"pulls": [], "statuses": []}))
        self.write(self.log_path, "")
        self.env.update(PATH=bin_dir + os.pathsep + os.environ.get("PATH", ""), FAKE_GH_STATE=self.state_path,
                        FAKE_GH_LOG=self.log_path, GH_REPO=REPO, GITHUB_SERVER_URL="https://github.com",
                        GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="42", BRANCH=BRANCH, KIND="theme", ID=ENTRY_ID,
                        VERSION=VERSION, TAKEN=TAKEN, BASE_COMMIT=self.main,
                        FOOTER="Sent through the website.")
        self.runs = 0

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(text)

    def git(self, cwd, *args):
        result = subprocess.run(["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)}: {result.stderr}")
        return result.stdout

    def put_entry(self, clone, owners, content="one", shots=1):
        """The files apply leaves in the checkout: entry.json with these owners, a package and screenshots."""
        self.write(os.path.join(clone, FOLDER, "entry.json"), json.dumps({"id": ENTRY_ID, "owners": owners}))
        self.write(os.path.join(clone, FOLDER, VERSION, "package"), content)
        for number in range(1, shots + 1):
            self.write(os.path.join(clone, FOLDER, "shots", f"{number}.webp"), f"shot {number} {content}")

    def checkout(self, owners=ADA, content="one", shots=1):
        """A fresh checkout of main with an upload applied to it, as the open job has."""
        self.runs += 1
        clone = self.path(f"work-{self.runs}")
        self.git(self.tmp, "clone", "--quiet", "--branch", "main", self.origin, clone)
        self.put_entry(clone, owners, content, shots)
        return clone

    def rival_branch(self, owners, content="rival", age=0):
        """Commits a branch for this ID and version in another checkout, `age` seconds ago; gives its commit."""
        clone = self.path("rival")
        self.git(self.tmp, "clone", "--quiet", "--branch", "main", self.origin, clone)
        self.put_entry(clone, owners, content)
        self.git(clone, "add", "-A")
        when = f"{int(time.time()) - age} +0000"
        result = subprocess.run(["git", "commit", "--quiet", "-m", "rival"], cwd=clone, capture_output=True, text=True,
                                env=dict(self.env, GIT_COMMITTER_DATE=when, GIT_AUTHOR_DATE=when))
        self.assertEqual(result.returncode, 0, result.stderr)
        return clone, self.git(clone, "rev-parse", "HEAD").strip()

    def open_pull(self, head=BRANCH):
        state = self.state()
        state["pulls"].append({"number": 50, "head": head, "open": True, "url": "https://example.invalid/pull/50",
                               "title": "earlier", "body": "earlier"})
        self.write(self.state_path, json.dumps(state))

    def run_script(self, clone, report="The checks passed."):
        runner = self.path(f"runner-{self.runs}")
        self.write(os.path.join(runner, "said", "report.clean.md"), report)
        base = {"ok": True, "check_only": False, "entry": ENTRY_ID, "version": VERSION, "report": report,
                "pull": None, "failed": False, "name": "Midnight"}
        self.write(os.path.join(runner, "answer.json.base"), json.dumps(base))
        result = subprocess.run([SCRIPT], cwd=clone, env=dict(self.env, RUNNER_TEMP=runner), capture_output=True,
                                text=True)
        answer_path = os.path.join(runner, "answer.json")
        answer = None
        if os.path.exists(answer_path):
            with open(answer_path) as file:
                answer = json.load(file)
        return result, answer, runner

    def tip(self):
        out = self.git(self.origin, "for-each-ref", "--format=%(objectname)", f"refs/heads/{BRANCH}")
        return out.strip() or None

    def branch_file(self, name):
        return self.git(self.origin, "show", f"refs/heads/{BRANCH}:{FOLDER}/{name}")

    def state(self):
        with open(self.state_path) as file:
            return json.load(file)

    def calls(self, *prefix):
        with open(self.log_path) as file:
            logged = [json.loads(line) for line in file if line.strip()]
        return [call for call in logged if call[:len(prefix)] == list(prefix)]

    def test_script_is_executable(self):
        self.assertTrue(os.stat(SCRIPT).st_mode & stat.S_IXUSR)

    def test_new_id_opens_a_pull_request(self):
        result, answer, runner = self.run_script(self.checkout())
        self.assertEqual(result.returncode, 0, result.stderr)
        pulls = self.state()["pulls"]
        self.assertEqual(len(pulls), 1)
        self.assertEqual(answer["ok"], True)
        self.assertEqual(answer["pull"], pulls[0]["url"])
        self.assertEqual((answer["entry"], answer["version"], answer["failed"]), (ENTRY_ID, VERSION, False))
        self.assertEqual(answer["name"], "Midnight")
        tip = self.tip()
        self.assertEqual(self.git(self.origin, "rev-parse", f"{tip}^").strip(), self.main)
        self.assertEqual(pulls[0]["title"], f"Theme: {ENTRY_ID} {VERSION}")
        body = pulls[0]["body"]
        self.assertTrue(body.startswith("The checks passed."))
        self.assertIn(f"https://raw.githubusercontent.com/{REPO}/{tip}/{FOLDER}/shots/1.webp", body)
        self.assertTrue(body.endswith("Sent through the website.\n"))
        status = self.state()["statuses"]
        self.assertEqual(len(status), 1)
        self.assertEqual(status[0]["path"], f"repos/{REPO}/statuses/{tip}")
        self.assertEqual(status[0]["context"], "Catalogue checks")
        self.assertEqual(status[0]["description"], f"Passed in the intake run, against main at {self.main[:9]}")
        self.assertLessEqual(len(status[0]["description"]), 140)
        self.assertEqual(status[0]["target_url"], f"https://github.com/{REPO}/actions/runs/42")

    def test_same_maker_again_updates_the_same_pull_request(self):
        result, answer, _ = self.run_script(self.checkout(content="one"))
        self.assertEqual(result.returncode, 0, result.stderr)
        first = self.tip()
        result, again, _ = self.run_script(self.checkout(content="two"), report="Second report.")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls("pr", "create")), 1)
        self.assertEqual(len(self.calls("pr", "edit")), 1)
        self.assertEqual(again["ok"], True)
        self.assertEqual(again["pull"], answer["pull"])
        self.assertNotEqual(self.tip(), first)
        self.assertEqual(self.branch_file(f"{VERSION}/package"), "two")
        self.assertTrue(self.state()["pulls"][0]["body"].startswith("Second report."))

    def test_another_owner_with_an_open_pull_request_gets_taken(self):
        rival, commit = self.rival_branch(DORA)
        self.git(rival, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
        self.open_pull()
        result, answer, _ = self.run_script(self.checkout(ADA))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(answer["ok"], False)
        self.assertEqual(answer["report"], TAKEN)
        self.assertIsNone(answer["pull"])
        self.assertEqual(self.tip(), commit)
        self.assertEqual(self.calls("pr", "create"), [])
        self.assertEqual(self.calls("pr", "edit"), [])
        self.assertEqual(self.state()["statuses"], [])

    def test_another_owners_fresh_branch_without_a_pull_request_yet_gets_taken(self):
        # The other run has pushed and is about to open its pull request.
        rival, commit = self.rival_branch(DORA, age=60)
        self.git(rival, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
        result, answer, _ = self.run_script(self.checkout(ADA, content="mine"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(answer["ok"], False)
        self.assertEqual(answer["pull"], None)
        self.assertEqual(self.tip(), commit)
        self.assertEqual(self.calls("pr", "create"), [])
        self.assertEqual(self.calls("pr", "edit"), [])

    def test_the_same_makers_fresh_branch_without_a_pull_request_is_updated(self):
        rival, commit = self.rival_branch(ADA, age=60)
        self.git(rival, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
        result, answer, _ = self.run_script(self.checkout(ADA, content="mine"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(answer["ok"], True)
        self.assertEqual(self.branch_file(f"{VERSION}/package"), "mine")

    def test_left_over_branch_without_a_pull_request_is_replaced(self):
        rival, commit = self.rival_branch(DORA, age=3600)
        self.git(rival, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
        result, answer, _ = self.run_script(self.checkout(ADA, content="mine"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(answer["ok"], True)
        self.assertNotEqual(self.tip(), commit)
        self.assertEqual(self.branch_file(f"{VERSION}/package"), "mine")
        self.assertEqual(len(self.calls("pr", "create")), 1)

    def test_identical_content_has_nothing_to_add(self):
        seed = self.path("seed")
        self.put_entry(seed, ADA)
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "--quiet", "-m", "listed")
        self.git(seed, "push", "--quiet", "origin", "main")
        self.env["BASE_COMMIT"] = self.git(seed, "rev-parse", "HEAD").strip()
        result, answer, _ = self.run_script(self.checkout(ADA))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(answer["ok"], False)
        self.assertEqual(answer["report"], SAME)
        self.assertIsNone(self.tip())
        self.assertEqual(self.calls("pr", "create"), [])

    def race(self, rival_owners, hook_name):
        """A rival push lands between this run's read of the branch and its own push."""
        rival, commit = self.rival_branch(rival_owners)
        clone = self.checkout(ADA, content="mine")
        hook = os.path.join(clone, ".git", "hooks", hook_name)
        self.write(hook, RIVAL_HOOK)
        os.chmod(hook, 0o755)
        self.env.update(RIVAL_CLONE=rival, RIVAL_BRANCH=BRANCH, RIVAL_MARK=self.path("rival-pushed"),
                        RIVAL_PYTHON=sys.executable)
        result, answer, _ = self.run_script(clone)
        self.assertTrue(os.path.exists(self.path("rival-pushed")), "the rival never pushed")
        return result, answer, commit

    def check_race_with_another_owner(self, hook_name):
        result, answer, rival = self.race(DORA, hook_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(answer["ok"], False)
        self.assertEqual(answer["report"], TAKEN)
        self.assertEqual(self.tip(), rival)
        self.assertEqual(self.branch_file(f"{VERSION}/package"), "rival")
        self.assertEqual(self.calls("pr", "create"), [])
        self.assertEqual(self.calls("pr", "edit"), [])
        self.assertEqual(self.state()["statuses"], [])

    def check_race_with_the_same_owner(self, hook_name):
        result, answer, rival = self.race(ADA, hook_name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("changed while this run pushed", result.stdout)
        self.assertEqual(answer["ok"], True)
        self.assertNotEqual(self.tip(), rival)
        self.assertEqual(self.git(self.origin, "rev-parse", f"{self.tip()}^").strip(), self.main)
        self.assertEqual(self.branch_file(f"{VERSION}/package"), "mine")
        self.assertEqual(self.calls("pr", "create"), [])
        self.assertEqual(len(self.calls("pr", "edit")), 1)
        self.assertEqual(answer["pull"], "https://example.invalid/pull/99")

    def test_race_before_the_push_with_another_owner_ends_taken(self):
        self.check_race_with_another_owner("post-checkout")

    def test_race_during_the_push_with_another_owner_ends_taken(self):
        self.check_race_with_another_owner("pre-push")

    def test_race_before_the_push_with_the_same_owner_updates_on_the_second_attempt(self):
        self.check_race_with_the_same_owner("post-checkout")

    def test_race_during_the_push_with_the_same_owner_updates_on_the_second_attempt(self):
        self.check_race_with_the_same_owner("pre-push")

    def test_push_failing_for_another_reason_leaves_no_answer(self):
        clone = self.checkout(ADA)
        self.git(clone, "remote", "set-url", "--push", "origin", self.path("nowhere.git"))
        result, answer, _ = self.run_script(clone)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(answer)
        self.assertIsNone(self.tip())

    def test_a_branch_that_keeps_moving_gives_up_after_three_attempts(self):
        rival, _ = self.rival_branch(ADA)
        clone = self.checkout(ADA, content="mine")
        hook = os.path.join(clone, ".git", "hooks", "pre-push")
        # Every push of this run meets a new rival commit.
        self.write(hook, "#!/bin/sh\nunset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE\n"
                         "git -C \"$RIVAL_CLONE\" commit --quiet --allow-empty -m again >&2\n"
                         "git -C \"$RIVAL_CLONE\" push --quiet --no-verify "
                         f"origin \"HEAD:refs/heads/{BRANCH}\" >&2\n"
                         "echo x >> \"$RIVAL_COUNT\"\n")
        os.chmod(hook, 0o755)
        self.env.update(RIVAL_CLONE=rival, RIVAL_COUNT=self.path("rival-count"))
        result, answer, _ = self.run_script(clone)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(answer)
        with open(self.path("rival-count")) as file:
            self.assertEqual(len(file.read().split()), 3)
        self.assertEqual(self.tip(), self.git(rival, "rev-parse", "HEAD").strip())
        self.assertEqual(self.calls("pr", "create"), [])


if __name__ == "__main__":
    unittest.main()
