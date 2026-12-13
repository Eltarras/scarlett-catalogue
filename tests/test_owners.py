"""Owners of two kinds: GitHub accounts and Discord owner hashes, never standing for each other."""
import json
import os
import unittest

from helpers import ADA, BOB, OWNER, TempCase, git, make_zip, picture, run_cli, theme_files

from cat import prepare
from cat.apply import Refused, apply
from cat.common import KINDS, Submitter, load_tags
from cat.pr import check_pr
from cat.repo import entry_problems, owner_keys
from cat.tree import check_tree

DORA = Submitter.discord("d" * 64)
EVE = Submitter.discord("e" * 64)
# A Discord hash made only of digits still never stands for a GitHub account.
DIGITS = Submitter.discord("1" * 64)


def entry_with(owners):
    return {"kind": "theme", "id": "ada.midnight", "owners": owners, "tags": [], "licence": "CC-BY-4.0",
            "source": None, "status": "listed", "sample": False,
            "versions": [{"version": "1.0.0", "file": "1.0.0/ada.midnight-1.0.0.scarlett-theme", "sha256": "a" * 64,
                          "size": 10, "requires": {"scarlett": "0.2.6", "api": 1}, "repacked": False}]}


class DiscordOwnershipTest(TempCase):
    def test_first_submission_records_the_hash(self):
        outcome = self.add(files=theme_files("dora.midnight"), submitter=DORA)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        self.assertEqual(self.entry("dora.midnight")["owners"], [{"discord": DORA.value}])

    def test_same_hash_may_update(self):
        self.assertTrue(self.add(files=theme_files("dora.midnight"), submitter=DORA).result["ok"])
        outcome = self.add(files=theme_files("dora.midnight", version="1.1.0"), submitter=DORA)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        self.assertEqual([v["version"] for v in self.entry("dora.midnight")["versions"]], ["1.0.0", "1.1.0"])
        self.assertEqual(self.entry("dora.midnight")["owners"], [{"discord": DORA.value}])

    def test_other_hash_or_github_refused(self):
        self.assertTrue(self.add(files=theme_files("dora.midnight"), submitter=DORA).result["ok"])
        for other in (EVE, ADA, OWNER):
            with self.subTest(other=other):
                outcome = self.add(files=theme_files("dora.midnight", version="2.0.0"), submitter=other)
                self.assertFalse(outcome.result["ok"])
                sentence = next(p for p in outcome.result["problems"] if "another maker" in p)
                self.assertIn("with the Discord account that sent it first", sentence)
        self.assertEqual(len(self.entry("dora.midnight")["versions"]), 1)

    def test_github_owned_refuses_discord(self):
        self.assertTrue(self.add(files=theme_files()).result["ok"])
        for other in (DORA, Submitter.discord(f"{ADA:064d}")):
            with self.subTest(other=other):
                outcome = self.add(files=theme_files(version="2.0.0"), submitter=other)
                self.assertFalse(outcome.result["ok"])
                self.assertTrue(any("another maker" in p and "GitHub account" in p
                                    for p in outcome.result["problems"]))

    def test_keys_never_match_across_kinds(self):
        entry = entry_with([{"github": 1111111111111111111111111111111111111111111111111111111111111111}])
        self.assertNotIn(DIGITS.key, owner_keys(entry))
        self.assertEqual(owner_keys(entry_with([{"discord": DIGITS.value}])), {("discord", DIGITS.value)})
        self.assertEqual(owner_keys(entry_with([{"github": ADA, "discord": DORA.value}])), set())
        self.assertEqual(owner_keys(entry_with([{"discord": "D" * 64}])), set())

    def test_namespace_note(self):
        self.assertTrue(self.add(files=theme_files("dora.midnight"), submitter=DORA).result["ok"])
        mine = self.add(files=theme_files("dora.dusk"), submitter=DORA)
        self.assertFalse(any("first part of the id" in note for note in mine.result["notes"]))
        for other in (EVE, ADA):
            with self.subTest(other=other):
                outcome = self.add(files=theme_files("dora.noon"), submitter=other, check_only=True)
                self.assertTrue(any("dora.midnight already uses the first part" in n for n in outcome.result["notes"]))
        self.assertTrue(self.add(files=theme_files("ada.midnight")).result["ok"])
        outcome = self.add(files=theme_files("ada.dusk"), submitter=DORA, check_only=True)
        self.assertTrue(any("ada.midnight already uses the first part" in n for n in outcome.result["notes"]))

    def test_owner_only_prefixes_refused(self):
        for entry_id in ("example.midnight", "scarlett-samples.dusk", "scarlett.mine"):
            with self.subTest(entry_id=entry_id):
                outcome = self.add(files=theme_files(entry_id), submitter=DORA)
                self.assertFalse(outcome.result["ok"])

    def test_owner_only_prefix_refused_for_discord_owned_by_owner_id(self):
        # Even a hash whose digits spell the owner's GitHub ID is not the owner.
        outcome = self.add(files=theme_files("example.midnight"), submitter=Submitter.discord(f"{OWNER:064d}"))
        self.assertTrue(any("kept for the guides" in p for p in outcome.result["problems"]))


class DiscordApplyTest(TempCase):
    def artifact(self, files, submitter):
        package = self.write(self.path("in", "p.zip"), make_zip(files))
        shot = self.write(self.path("in", "s.png"), picture())
        outcome = prepare.run(prepare.Inputs(kind=KINDS["theme"], package=package, shots=[(shot, None)]),
                              self.repo, submitter, None, OWNER)
        self.assertTrue(outcome.result["ok"], outcome.result["problems"])
        out = self.path("artifact")
        prepare.write_out(outcome, out)
        return out

    def edit_artifact_entry(self, out, entry_id, change):
        path = os.path.join(out, "tree", "themes", entry_id, "entry.json")
        with open(path) as file:
            entry = json.load(file)
        change(entry)
        with open(path, "w") as file:
            json.dump(entry, file)

    def test_owners_cannot_change(self):
        self.assertTrue(self.add(files=theme_files("dora.midnight"), submitter=DORA).result["ok"])
        out = self.artifact(theme_files("dora.midnight", version="1.1.0"), DORA)
        for owners in ([{"discord": EVE.value}], [{"github": ADA}], [{"discord": DORA.value}, {"github": ADA}]):
            with self.subTest(owners=owners):
                self.edit_artifact_entry(out, "dora.midnight", lambda entry: entry.update(owners=owners))
                with self.assertRaises(Refused):
                    apply(out, self.repo)

    def test_new_entry_needs_one_good_owner(self):
        out = self.artifact(theme_files("dora.midnight"), DORA)
        for owners in ([{"discord": "D" * 64}], [{"discord": DORA.value, "github": ADA}], [],
                       [{"discord": DORA.value}, {"discord": EVE.value}]):
            with self.subTest(owners=owners):
                self.edit_artifact_entry(out, "dora.midnight", lambda entry: entry.update(owners=owners))
                with self.assertRaises(Refused):
                    apply(out, self.repo)
        self.edit_artifact_entry(out, "dora.midnight", lambda entry: entry.update(owners=[{"discord": DORA.value}]))
        self.assertEqual(apply(out, self.repo)["id"], "dora.midnight")


class EntryValidationTest(unittest.TestCase):
    def problems(self, owners):
        return entry_problems(entry_with(owners), KINDS["theme"], "ada.midnight", load_tags())

    def test_good_owners(self):
        self.assertEqual(self.problems([{"discord": "0" * 64}]), [])
        self.assertEqual(self.problems([{"github": ADA, "login": "ada"}]), [])

    def test_bad_discord(self):
        for value in ("A" * 64, "a" * 63, "a" * 65, "g" * 64, 5, None, "a" * 63 + "\n"):
            with self.subTest(value=value):
                self.assertIn("an owner's discord must be 64 lower-case hex digits.",
                              self.problems([{"discord": value}]))

    def test_both_kinds_or_login_with_discord(self):
        self.assertIn("an owner has github or discord, not both.",
                      self.problems([{"github": ADA, "discord": "0" * 64}]))
        self.assertIn("an owner's login goes only with github.",
                      self.problems([{"discord": "0" * 64, "login": "ada"}]))
        self.assertIn("an owner needs github or discord.", self.problems([{"login": "ada"}]))


class DiscordTreeAndPrTest(TempCase):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.add(files=theme_files("dora.midnight"), submitter=DORA, tags=["dark"]).result["ok"])
        git(self.repo, "init", "--quiet", "--initial-branch=main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "base")

    def test_check_tree_accepts(self):
        self.assertEqual(check_tree(self.repo), [])

    def test_check_tree_refuses_bad_hash(self):
        path = os.path.join(self.repo, "themes", "dora.midnight", "entry.json")
        with open(path) as file:
            entry = json.load(file)
        entry["owners"] = [{"discord": "D" * 64}]
        with open(path, "w") as file:
            json.dump(entry, file)
        self.assertIn("themes/dora.midnight/entry.json: an owner's discord must be 64 lower-case hex digits.",
                      check_tree(self.repo))

    def test_hand_pull_request_by_github_account_refused(self):
        git(self.repo, "checkout", "--quiet", "-b", "pr")
        self.assertTrue(self.add(files=theme_files("dora.midnight", version="1.1.0"), submitter=DORA).result["ok"])
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "change")
        self.assertIn("themes/dora.midnight: this entry belongs to another maker.", check_pr(self.repo, "main", BOB, OWNER))
        self.assertEqual(check_pr(self.repo, "main", OWNER, OWNER), [])

    def test_hand_pull_request_cannot_make_a_discord_entry(self):
        git(self.repo, "checkout", "--quiet", "-b", "pr")
        self.assertTrue(self.add(files=theme_files("eve.dusk"), submitter=EVE).result["ok"])
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "change")
        lines = check_pr(self.repo, "main", BOB, OWNER)
        self.assertTrue(any("exactly the pull request's author" in line for line in lines), lines)

    def test_index_has_no_owner_data(self):
        self.assertTrue(self.add(files=theme_files("ada.midnight")).result["ok"])
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "two")
        out = self.path("site")
        code, stdout, stderr = run_cli("build-site", "--repo", self.repo, "--out", out, "--base-url",
                                       "https://eltarras.github.io/scarlett-catalogue", "--sequence", "1")
        self.assertEqual(code, 0, stdout + stderr)
        with open(os.path.join(out, "v1", "index.json")) as file:
            text = file.read()
        index = json.loads(text)
        self.assertEqual([e["id"] for e in index["entries"]], ["ada.midnight", "dora.midnight"])
        for entry in index["entries"]:
            self.assertNotIn("owners", entry)
            self.assertNotIn("owner", entry)
        for needle in (DORA.value, "discord", "owners", '"login"'):
            self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main()
