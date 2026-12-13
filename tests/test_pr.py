import json
import os
import unittest

from helpers import ADA, BOB, OWNER, TempCase, git, run_cli, theme_files

from cat.pr import check_pr


class PrCase(TempCase):
    """A repository on main with ada.midnight, and a branch pr to change."""

    def setUp(self):
        super().setUp()
        self.assertTrue(self.add(files=theme_files(), shots=1).result["ok"])
        git(self.repo, "init", "--quiet", "--initial-branch=main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "base")
        git(self.repo, "checkout", "--quiet", "-b", "pr")

    def commit(self):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--quiet", "-m", "change")

    def edit_entry(self, change, entry_id="ada.midnight"):
        path = os.path.join(self.repo, "themes", entry_id, "entry.json")
        with open(path) as file:
            entry = json.load(file)
        change(entry)
        with open(path, "w") as file:
            json.dump(entry, file, indent=2)


class CheckPrTest(PrCase):
    def test_owner_update_is_clean(self):
        self.assertTrue(self.add(files=theme_files(version="1.1.0")).result["ok"])
        self.commit()
        self.assertEqual(check_pr(self.repo, "main", ADA, OWNER), [])
        code, stdout, _ = run_cli("check-pr", "--repo", self.repo, "--base", "main", "--author-id", str(ADA),
                                  "--owner-id", str(OWNER))
        self.assertEqual((code, stdout), (0, ""))

    def test_new_entry_by_its_author(self):
        self.assertTrue(self.add(files=theme_files("bob.dusk"), submitter=BOB).result["ok"])
        self.commit()
        self.assertEqual(check_pr(self.repo, "main", BOB, OWNER), [])

    def test_author_not_owner(self):
        self.edit_entry(lambda entry: entry.update(tags=["dark"]))
        self.commit()
        lines = check_pr(self.repo, "main", BOB, OWNER)
        self.assertIn("themes/ada.midnight: this entry belongs to another maker.", lines)
        code, _, _ = run_cli("check-pr", "--repo", self.repo, "--base", "main", "--author-id", str(BOB),
                             "--owner-id", str(OWNER))
        self.assertEqual(code, 1)

    def test_touching_two_entries(self):
        self.assertTrue(self.add(files=theme_files("ada.dusk")).result["ok"])
        self.edit_entry(lambda entry: entry.update(tags=["dark"]))
        self.commit()
        lines = check_pr(self.repo, "main", ADA, OWNER)
        self.assertTrue(any("changes more than one entry" in line for line in lines), lines)
        self.assertEqual(check_pr(self.repo, "main", OWNER, OWNER), [])

    def test_outside_an_entry(self):
        self.write(os.path.join(self.repo, "tools", "x.py"), "print(1)")
        self.commit()
        lines = check_pr(self.repo, "main", ADA, OWNER)
        self.assertEqual(lines, ["tools/x.py: a pull request may change only one entry's folder."])

    def test_owners_changed(self):
        self.edit_entry(lambda entry: entry["owners"].append({"github": BOB}))
        self.commit()
        lines = check_pr(self.repo, "main", ADA, OWNER)
        self.assertTrue(any("owners can't be changed" in line for line in lines), lines)

    def test_new_entry_owned_by_someone_else(self):
        self.assertTrue(self.add(files=theme_files("bob.dusk"), submitter=BOB).result["ok"])
        self.commit()
        lines = check_pr(self.repo, "main", ADA, OWNER)
        self.assertTrue(any("exactly the pull request's author" in line for line in lines), lines)

    def test_earlier_version_changed(self):
        self.edit_entry(lambda entry: entry["versions"][0].update(repacked=True))
        self.commit()
        lines = check_pr(self.repo, "main", ADA, OWNER)
        self.assertTrue(any("versions listed before can't change" in line for line in lines), lines)

    def test_requires_wrong(self):
        self.assertTrue(self.add(files=theme_files(version="1.1.0", minScarlett="0.2.7")).result["ok"])
        self.edit_entry(lambda entry: entry["versions"][-1]["requires"].update(scarlett="0.2.6"))
        self.commit()
        lines = check_pr(self.repo, "main", ADA, OWNER)
        self.assertTrue(any("requires must be" in line for line in lines), lines)

    def test_example_prefix_only_for_owner(self):
        self.assertTrue(self.add(files=theme_files("example.dusk"), submitter=OWNER).result["ok"])
        self.edit_entry(lambda entry: entry.update(owners=[{"github": ADA}]), "example.dusk")
        self.commit()
        lines = check_pr(self.repo, "main", ADA, OWNER)
        self.assertTrue(any("kept for the guides" in line for line in lines), lines)


BOT = 41898282


class IntakeFlagTest(PrCase):
    """check-pr --intake: a pull request the intake opened, authored by the Actions bot."""

    def test_update_of_someone_elses_entry_passes(self):
        self.assertTrue(self.add(files=theme_files(version="1.1.0")).result["ok"])
        self.commit()
        self.assertIn("themes/ada.midnight: this entry belongs to another maker.", check_pr(self.repo, "main", BOT, OWNER))
        self.assertEqual(check_pr(self.repo, "main", BOT, OWNER, intake=True), [])
        code, stdout, _ = run_cli("check-pr", "--repo", self.repo, "--base", "main", "--author-id", str(BOT),
                                  "--owner-id", str(OWNER), "--intake")
        self.assertEqual((code, stdout), (0, ""))

    def test_new_discord_entry_passes(self):
        from cat.common import Submitter
        self.assertTrue(self.add(files=theme_files("dora.dusk"), submitter=Submitter.discord("d" * 64)).result["ok"])
        self.commit()
        self.assertTrue(any("exactly the pull request's author" in line
                            for line in check_pr(self.repo, "main", BOT, OWNER)))
        self.assertEqual(check_pr(self.repo, "main", BOT, OWNER, intake=True), [])

    def test_owner_only_prefix_left_to_the_intake(self):
        self.assertTrue(self.add(files=theme_files("example.dusk"), submitter=OWNER).result["ok"])
        self.commit()
        self.assertTrue(any("kept for the guides" in line for line in check_pr(self.repo, "main", BOT, OWNER)))
        self.assertEqual(check_pr(self.repo, "main", BOT, OWNER, intake=True), [])

    def test_still_checks_the_rest(self):
        self.edit_entry(lambda entry: entry["owners"].append({"github": BOB}))
        self.edit_entry(lambda entry: entry["versions"][0].update(repacked=True))
        self.write(os.path.join(self.repo, "tools", "x.py"), "print(1)")
        self.commit()
        lines = check_pr(self.repo, "main", BOT, OWNER, intake=True)
        self.assertTrue(any("owners can't be changed" in line for line in lines), lines)
        self.assertTrue(any("versions listed before can't change" in line for line in lines), lines)
        self.assertIn("tools/x.py: a pull request may change only one entry's folder.", lines)

    def test_reserved_prefix_and_two_owners_still_refused(self):
        self.assertTrue(self.add(files=theme_files("scarlett.mine"), submitter=OWNER).result["ok"] is False)
        self.assertTrue(self.add(files=theme_files("bob.dusk"), submitter=BOB).result["ok"])
        self.edit_entry(lambda entry: entry["owners"].append({"github": ADA}), "bob.dusk")
        self.commit()
        lines = check_pr(self.repo, "main", BOT, OWNER, intake=True)
        self.assertIn("themes/bob.dusk/entry.json: a new entry must have exactly one owner.", lines)


if __name__ == "__main__":
    unittest.main()
