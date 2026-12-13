"""check-pr: a pull request made by hand, held to the same rules as the issue form's road."""
import json
import os
import subprocess

from .common import (KIND_BY_FOLDER, OWNER_ONLY_PREFIXES, RESERVED_PREFIX, SUPPORTED_KINDS, InternalError,
                     sha256_file, valid_id, valid_version, version_key)
from .repo import blocked_reason, load_catalogue, owner_key, owner_keys
from .tree import TreeChecker


def _git(repo, *args):
    try:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InternalError(f"git couldn't run: {error}") from None


def changed_paths(repo, base):
    if base.startswith("-"):
        raise InternalError("the base ref can't start with a dash")
    result = _git(repo, "diff", "--name-only", "-z", "--no-renames", f"{base}...HEAD", "--")
    if result.returncode != 0:
        raise InternalError(f"git diff failed: {result.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return sorted(set(path for path in result.stdout.decode("utf-8", "replace").split("\0") if path))


def base_entry(repo, base, kind, entry_id):
    result = _git(repo, "show", f"{base}:{kind.folder}/{entry_id}/entry.json")
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout.decode("utf-8"))
    except ValueError:
        raise InternalError(f"the base's {kind.folder}/{entry_id}/entry.json isn't JSON") from None


def check_pr(repo, base, author_id, owner_id, checkers=None, intake=False):
    """
    intake: the pull request was opened by the intake (the issue form's or the upload's workflow), which checked its
    real submitter; the rules that compare the pull request's author with the entry's owners, and the owner-only
    prefixes, are left out. Everything else is checked as for any pull request.
    """
    is_owner = author_id == owner_id
    tree = TreeChecker(repo, checkers)
    lines = tree.lines
    paths = changed_paths(repo, base)
    if not paths:
        tree.add("(pull request)", "changes nothing.")
        return lines

    entries = {}
    for path in paths:
        parts = path.split("/")
        if len(parts) >= 3 and parts[0] in KIND_BY_FOLDER and not parts[1].startswith("."):
            entries.setdefault((parts[0], parts[1]), []).append("/".join(parts[2:]))
        elif not is_owner:
            tree.add(path, "a pull request may change only one entry's folder.")
    if not is_owner and len(entries) > 1:
        tree.add("(pull request)", "changes more than one entry: "
                 + ", ".join(f"{folder}/{entry_id}" for folder, entry_id in sorted(entries))
                 + ". Send one pull request per entry.")
    if "catalogue.json" in paths:
        tree.check_catalogue()

    catalogue = {}
    try:
        catalogue = load_catalogue(repo)
    except (OSError, ValueError):
        pass
    for (folder, entry_id), inside in sorted(entries.items()):
        kind = KIND_BY_FOLDER[folder]
        where = f"{folder}/{entry_id}"
        if kind.name not in SUPPORTED_KINDS:
            tree.add(where, f"{kind.folder} aren't accepted in the catalogue yet.")
            continue
        if not valid_id(entry_id):
            tree.add(where, "the folder's name isn't a catalogue ID.")
            continue
        old = base_entry(repo, base, kind, entry_id)
        if not os.path.isdir(os.path.join(repo, folder, entry_id)):
            if not is_owner:
                tree.add(where, "only the catalogue's owner removes an entry. Ask for it to be withdrawn instead.")
            continue
        before = len(lines)
        entry = tree.check_entry(kind, entry_id)
        if entry is None or any(line.startswith(f"{where}/entry.json: ") for line in lines[before:]):
            continue

        if entry_id.startswith(RESERVED_PREFIX):
            tree.add(where, "IDs starting scarlett. belong to Scarlett's own themes.")
        elif entry_id.startswith(OWNER_ONLY_PREFIXES) and not is_owner and not intake:
            tree.add(where, f"IDs starting {entry_id.split('.', 1)[0]}. are kept for the guides and samples.")
        reason = blocked_reason(catalogue, kind, entry_id=entry_id)
        if reason:
            tree.add(where, f"this id is blocked ({reason}).")

        versions = entry["versions"]
        old_versions = old.get("versions") if isinstance(old, dict) else None
        if old is not None and not isinstance(old_versions, list):
            raise InternalError(f"the base's {where}/entry.json has no versions")
        if old is None:
            new_versions = versions
            if intake:
                if len(entry["owners"]) != 1:
                    tree.add(f"{where}/entry.json", "a new entry must have exactly one owner.")
            elif not is_owner and [owner_key(o) for o in entry["owners"]] != [("github", author_id)]:
                tree.add(f"{where}/entry.json", "a new entry's owners must be exactly the pull request's author.")
        else:
            if not is_owner:
                if entry["owners"] != old.get("owners"):
                    tree.add(f"{where}/entry.json", "owners can't be changed by a pull request; ask the catalogue's "
                             "owner.")
                if not intake and ("github", author_id) not in owner_keys(old):
                    tree.add(where, "this entry belongs to another maker.")
            if versions[:len(old_versions)] != old_versions:
                tree.add(f"{where}/entry.json", "the records of versions listed before can't change.")
                continue
            old_files = {record.get("file") for record in old_versions if isinstance(record, dict)}
            for relative in inside:
                if relative in old_files:
                    tree.add(f"{where}/{relative}", "a listed version's package can't change.")
            new_versions = versions[len(old_versions):]
            last_old = old_versions[-1].get("version") if old_versions and isinstance(old_versions[-1], dict) else None
            if new_versions and valid_version(last_old) \
                    and version_key(new_versions[0]["version"]) <= version_key(last_old):
                tree.add(f"{where}/entry.json", f"version {new_versions[0]['version']} isn't higher than the listed "
                         f"version {last_old}.")
        if len(new_versions) > 1 and not is_owner:
            tree.add(f"{where}/entry.json", "add one version per pull request.")

        known = {record["sha256"] for record in versions[:len(versions) - len(new_versions)]}
        checker = tree.checker(kind)
        for record in new_versions:
            path = os.path.join(repo, folder, entry_id, *record["file"].split("/"))
            if not os.path.isfile(path):
                continue
            if record["sha256"] in known:
                tree.add(f"{where}/{record['file']}", "this exact file is already listed.")
            known.add(record["sha256"])
            reason = blocked_reason(catalogue, kind, sha256=sha256_file(path))
            if reason:
                tree.add(f"{where}/{record['file']}", f"this file is blocked ({reason}).")
            description = checker.describe(path)
            scarlett = checker.lowest_release(path)
            if scarlett is None:
                tree.add(f"{where}/{record['file']}", "no released Scarlett's checker passes it.")
            expected = {"scarlett": scarlett, "api": description.api_version}
            if scarlett is not None and record["requires"] != expected:
                tree.add(f"{where}/entry.json", f"version {record['version']}: requires must be "
                         f"{json.dumps(expected, sort_keys=True)}.")
    return lines
