"""
The whole check of one submission (prepare) and its local twin (add): Scarlett's checker, the lenient repack, the
catalogue's rules, the release checkers, ownership and screenshots, and the new state of the entry when all pass.
"""
import copy
import io
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field

from . import report
from .checkers import Checkers
from .common import (MAX_TAGS, MiB, OWNER_ONLY_PREFIXES, RESERVED_PREFIX, ROADS, InternalError, Submitter, clean,
                     is_url_like, load_tags, read_capped, read_json, sha256_bytes, valid_id, valid_version,
                     version_key, write_json)
from .issue import no_file, shot_count_problems
from .pictures import PictureRefused, convert
from .repo import (all_entries, blocked_reason, load_catalogue, load_entry, manifest_name, owner_keys,
                   source_problem)
from .zipread import ZipRefused, read_zip, write_files

UPLOAD_CAP = 8 * MiB

UNRELEASED = "This theme only works with a Scarlett that isn't released yet. Send it again after that release."


@dataclass
class Inputs:
    kind: object
    package: str = None             # path of the uploaded file, or None
    package_why: str = None         # why it is missing
    shots: list = field(default_factory=list)   # [(path or None, why when None)]
    tags: list = None               # None: keep the entry's
    source: str = None              # None: keep the entry's
    check_only: bool = False
    problems: list = field(default_factory=list)  # carried over from the issue
    sample: bool = None             # None: keep the entry's (False for a new one)
    shot_count_checked: bool = False  # the issue already said what is wrong with the count
    road: str = "issue"             # "issue" or "upload": how the report says what to do next


@dataclass
class Outcome:
    result: dict
    report: str
    tree: dict = field(default_factory=dict)    # path under tree/ -> bytes


def _empty_result(kind, check_only):
    return {"ok": False, "check_only": bool(check_only), "kind": kind.name, "id": None, "version": None,
            "name": None, "author": None, "new_entry": False, "repacked": False, "requires": None,
            "problems": [], "notes": []}


class _Run:
    def __init__(self, inputs, repo, submitter, owner_id, checkers):
        self.inp = inputs
        self.kind = inputs.kind
        self.repo = repo
        self.submitter = submitter
        self.owner_id = owner_id
        self.road = inputs.road if inputs.road in ROADS else "issue"
        self.checkers = checkers
        self.result = _empty_result(self.kind, inputs.check_only)
        self.problems = []
        self.notes = []
        self.details = {"changes": None, "left_out": [], "warnings": []}
        for problem in inputs.problems:
            self.problem(clean(problem, 400))

    def problem(self, sentence):
        if sentence not in self.problems:
            self.problems.append(sentence)

    def finish(self, tree=None):
        self.result["problems"] = self.problems
        self.result["notes"] = self.notes
        self.result["ok"] = not self.problems
        if not self.result["ok"]:
            tree = {}
        return Outcome(self.result, report.render(self.result, self.details, self.road), tree or {})

    def again(self):
        return "Upload it again." if self.road == "upload" else "Attach it again."

    # The checker's two roads.

    @staticmethod
    def acceptable(description):
        return description.passes and not description.unnamed

    @staticmethod
    def failure_lines(description):
        return [p.line() for p in description.errors] + [p.line("error") for p in description.unnamed]

    def check_package(self, data, tmp):
        """(path of the package to keep, its Description, repacked) or None after adding problems."""
        sent = os.path.join(tmp, "x" + self.kind.extension)
        with open(sent, "wb") as file:
            file.write(data)
        first = self.checkers.describe(sent)
        if first.sha256 is not None and first.sha256 != sha256_bytes(data):
            raise InternalError("describe gave another SHA-256 than the file's")
        if self.acceptable(first):
            return sent, first, False

        # The lenient road: the uploaded ZIP's files, read by our own reader, packed by Scarlett's checker.
        attempt_lines = None
        reader_refusal = None
        try:
            contents = read_zip(data, self.kind, lenient=True)
        except ZipRefused as error:
            contents = None
            reader_refusal = str(error)
        if contents is not None and contents.files:
            folder = os.path.join(tmp, "folder")
            os.makedirs(folder)
            try:
                write_files(contents.files, folder)
            except ValueError:
                contents = None
        if contents is not None and contents.files:
            packed = os.path.join(tmp, "packed" + self.kind.extension)
            code, left_out, pack_problems = self.checkers.pack(folder, packed)
            if code == 0 and os.path.isfile(packed):
                second = self.checkers.describe(packed)
                if self.acceptable(second):
                    self.details["left_out"] = (
                        [(path, why) for path, why in contents.left_out]
                        + [(_relative(path, folder), why) for path, why in left_out])
                    return packed, second, True
                attempt_lines = self.failure_lines(second)
            elif code == 1 and pack_problems:
                attempt_lines = [p.line() for p in pack_problems if p.severity == "error"] + \
                                [p.line("error") for p in pack_problems if p.unnamed]
        lines = attempt_lines or self.failure_lines(first)
        for line in lines:
            self.problem(line)
        if not lines:
            self.problem(clean(reader_refusal, 400) if reader_refusal else
                         f"The {self.kind.name} doesn't pass Scarlett's check, and the checker gave no reason.")
        return None

    # The catalogue's own rules.

    def check_identity(self, description):
        entry_id, version = description.id, description.version
        if not valid_id(entry_id):
            self.problem("The id in manifest.json must be at most 64 characters: lower-case letters, digits and "
                         "dashes, in two or more parts joined by dots, such as yourname.midnight.")
            entry_id = None
        elif entry_id.startswith(RESERVED_PREFIX):
            self.problem("IDs starting scarlett. belong to Scarlett's own themes. Choose an id of your own in "
                         "manifest.json, such as yourname.midnight.")
            entry_id = None
        elif entry_id.startswith(OWNER_ONLY_PREFIXES) and not self.submitter.is_repository_owner(self.owner_id):
            self.problem(f"IDs starting {entry_id.split('.', 1)[0]}. are kept for the guides' examples and "
                         f"Scarlett's samples. Choose an id of your own in manifest.json, such as yourname.midnight.")
            entry_id = None
        if not valid_version(version):
            self.problem("The version in manifest.json must be two to four numbers joined by dots, such as 1.0.0.")
            version = None
        self.result["id"] = entry_id
        self.result["version"] = version
        return entry_id, version

    def check_entry(self, entry_id, version, final_sha, sent_sha):
        """The existing entry (or None), after the ownership, version and block rules."""
        kind = self.kind
        catalogue = load_catalogue(self.repo)
        for sha in {final_sha, sent_sha}:
            reason = blocked_reason(catalogue, kind, sha256=sha)
            if reason:
                self.problem(f"This file is blocked from the catalogue ({reason}).")
        if entry_id is None:
            return None
        reason = blocked_reason(catalogue, kind, entry_id=entry_id)
        if reason:
            self.problem(f"The id {entry_id} is blocked from the catalogue ({reason}).")
        try:
            entry = load_entry(self.repo, kind, entry_id)
        except (ValueError, OSError):
            raise InternalError(f"{kind.folder}/{entry_id}/entry.json can't be read") from None
        if entry is None:
            self.result["new_entry"] = True
            return None
        if not isinstance(entry, dict) or not isinstance(entry.get("versions"), list) or not entry["versions"]:
            raise InternalError(f"{kind.folder}/{entry_id}/entry.json has no versions")
        owners = owner_keys(entry)
        if self.submitter.key not in owners:
            self.problem(f"The id {entry_id} belongs to another maker's {kind.name}. Choose another id in "
                         f"manifest.json; to send a new version of your own, {self.same_account(owners)}.")
        if entry.get("status") == "withdrawn":
            self.notes.append(f"The entry {entry_id} was withdrawn; this would list it again only if its status is "
                              f"set back to listed.")
        for record in entry["versions"]:
            if isinstance(record, dict) and record.get("sha256") == final_sha:
                self.problem(f"This exact file is already listed as version {clean(record.get('version'), 40)}.")
                return entry
        last = entry["versions"][-1].get("version") if isinstance(entry["versions"][-1], dict) else None
        if version is not None and valid_version(last) and version_key(version) <= version_key(last):
            self.problem(f"Version {version} isn't higher than the listed version {last}. Raise the version in "
                         f"manifest.json.")
        return entry

    def same_account(self, owners):
        """How to send a new version of an entry that is the maker's own, by the kind of account that owns it."""
        kinds = {kind for kind, _ in owners}
        if kinds == {"discord"}:
            return "upload it on Scarlett's website with the Discord account that sent it first"
        if self.road == "upload":
            return "send it with the Submit a theme form from the GitHub account that sent it first"
        return "use the GitHub account that sent it first"

    def check_tags_and_source(self, entry):
        allowed = load_tags()
        tags = self.inp.tags
        if tags:
            unknown = [tag for tag in tags if tag not in allowed]
            if unknown:
                self.problem(f"Choose tags only from the list: {', '.join(allowed)}.")
            if len(tags) > MAX_TAGS:
                self.problem(f"Choose at most {MAX_TAGS} tags.")
        else:
            tags = list(entry.get("tags", [])) if entry else []
        source = self.inp.source
        if source is not None:
            sentence = source_problem(source)
            if sentence:
                self.problem(sentence)
        else:
            source = entry.get("source") if entry else None
        return tags, source

    def reviewer_notes(self, description, entry_id):
        if entry_id is None:
            return
        first = entry_id.split(".", 1)[0]
        name = (description.name or "").strip().lower()
        for kind, other_id, other in all_entries(self.repo):
            if other_id == entry_id and kind is self.kind:
                continue
            if other_id.split(".", 1)[0] == first and self.submitter.key not in owner_keys(other):
                self.notes.append(f"Another maker's entry {other_id} already uses the first part of the id, {first}.")
            if name and kind is self.kind:
                other_name = manifest_name(self.repo, kind, other_id)
                if other_name and other_name.strip().lower() == name:
                    self.notes.append(f"The name {clean(description.name, 80)} is also the name of {other_id}.")
        for label, text in (("name", description.name), ("author", description.author),
                            ("description", description.description)):
            if is_url_like(text):
                self.notes.append(f"The {label} has something that looks like a web address: {clean(text, 200)}")

    def check_shots(self):
        """[(shot bytes, thumb bytes or None)], adding problems."""
        if not self.inp.shot_count_checked:
            for sentence in shot_count_problems(self.kind, len(self.inp.shots), self.inp.check_only, self.road):
                self.problem(sentence)
        converted = []
        for number, (path, why) in enumerate(self.inp.shots[:self.kind.max_shots], start=1):
            if path is None:
                self.problem(f"Screenshot {number} couldn't be downloaded ({clean(why, 80) or 'no reason given'}). "
                             f"{self.again()}")
                continue
            try:
                data = read_capped(path, UPLOAD_CAP)
                if data is None:
                    raise PictureRefused("is larger than 4 MB. Send a smaller picture.")
                converted.append(convert(data, thumb=not converted))
            except PictureRefused as error:
                self.problem(f"Screenshot {number} {error}")
        return converted

    def run(self):
        kind = self.kind
        if self.inp.package is None:
            self.problem(no_file(kind, self.road) if not self.inp.package_why else
                         f"The {kind.name} file couldn't be downloaded ({clean(self.inp.package_why, 80)}). "
                         f"{self.again()}")
            return self.finish()
        data = read_capped(self.inp.package, UPLOAD_CAP)
        if data is None:
            self.problem(f"The file is larger than {UPLOAD_CAP // MiB} MiB. A {kind.name} is a few KiB of JSON; "
                         f"zip only the {kind.name}'s own folder.")
            return self.finish()
        try:
            is_zip = zipfile.is_zipfile(io.BytesIO(data))
        except Exception:
            is_zip = False
        if not is_zip:
            self.problem(f"The file isn't a ZIP archive, or it is damaged. Zip your {kind.name}'s folder and "
                         f"{'upload' if self.road == 'upload' else 'attach'} the .zip.")
            return self.finish()

        with tempfile.TemporaryDirectory(prefix="catalogue-") as tmp:
            checked = self.check_package(data, tmp)
            if checked is None:
                # What doesn't depend on the package is said in the same round.
                self.check_tags_and_source(None)
                self.check_shots()
                return self.finish()
            final_path, description, repacked = checked
            with open(final_path, "rb") as file:
                final = file.read()
            final_sha = sha256_bytes(final)
            self.result["repacked"] = repacked
            self.result["name"] = clean(description.name, 100) or None
            self.result["author"] = clean(description.author, 100) or None
            self.details["changes"] = description.changes
            self.details["warnings"] = [p.line() for p in description.warnings]

            if len(final) > kind.max_package:
                self.problem(f"The {kind.name} file is {len(final):,} bytes; the catalogue takes at most "
                             f"{kind.max_package // MiB} MiB.")
            files = {}
            try:
                contents = read_zip(final, kind, lenient=False)
                files = contents.files
                for sentence in contents.problems:
                    self.problem(clean(sentence, 400))
            except ZipRefused as error:
                self.problem(clean(str(error), 400))
            entry_id, version = self.check_identity(description)
            entry = self.check_entry(entry_id, version, final_sha, sha256_bytes(data))
            scarlett = self.checkers.lowest_release(final_path)
            if scarlett is None:
                self.problem(UNRELEASED)
            else:
                self.result["requires"] = {"scarlett": scarlett, "api": description.api_version}
            tags, source = self.check_tags_and_source(entry)
            self.reviewer_notes(description, entry_id)
            shots = self.check_shots()

        if self.problems or self.inp.check_only:
            return self.finish()
        return self.finish(self.tree(entry_id, version, entry, final, final_sha, files, shots, tags, source))

    def tree(self, entry_id, version, entry, final, final_sha, files, shots, tags, source):
        kind = self.kind
        if entry is None:
            if not self.submitter.valid():
                raise InternalError("no valid submitter")
            entry = {"kind": kind.name, "id": entry_id, "owners": [self.submitter.record()], "tags": [], "licence": kind.licence,
                     "source": None, "status": "listed", "sample": False, "versions": []}
        else:
            entry = copy.deepcopy(entry)
        entry["tags"] = list(tags)
        entry["source"] = source
        if self.inp.sample is not None:
            entry["sample"] = bool(self.inp.sample)
        package = f"{version}/{kind.package_name(entry_id, version)}"
        entry["versions"].append({"version": version, "file": package, "sha256": final_sha, "size": len(final),
                                  "requires": self.result["requires"], "repacked": self.result["repacked"]})
        base = f"{kind.folder}/{entry_id}"
        tree = {f"{base}/entry.json": _json_bytes(entry), f"{base}/{package}": final}
        for path, content in files.items():
            tree[f"{base}/src/{path}"] = content
        for number, (shot, thumb) in enumerate(shots, start=1):
            tree[f"{base}/shots/{number}.webp"] = shot
            if thumb is not None:
                tree[f"{base}/shots/thumb.webp"] = thumb
        return tree


def _relative(path, folder):
    """A path pack printed, relative to the folder it packed when it is inside it."""
    for prefix in (folder, os.path.realpath(folder)):
        if path.startswith(prefix + os.sep) or path.startswith(prefix + "/"):
            return path[len(prefix) + 1:].replace(os.sep, "/")
    return path


def _json_bytes(value):
    import json
    return (json.dumps(value, indent=2, ensure_ascii=True) + "\n").encode("utf-8")


def run(inputs, repo, submitter, submitter_login, owner_id, checkers=None):
    """
    submitter: a Submitter, or a GitHub account ID with its login in submitter_login (the issue form's road and add).
    owner_id: the repository owner's GitHub ID.
    """
    if not isinstance(submitter, Submitter):
        submitter = Submitter.github(submitter, submitter_login)
    return _Run(inputs, repo, submitter, owner_id, checkers or Checkers(inputs.kind)).run()


def write_out(outcome, out):
    """Writes result.json, report.md and, when there is one, tree/."""
    os.makedirs(out, exist_ok=True)
    for name in ("result.json", "report.md"):
        if os.path.lexists(os.path.join(out, name)):
            os.remove(os.path.join(out, name))
    tree_root = os.path.join(out, "tree")
    if os.path.lexists(tree_root):
        shutil.rmtree(tree_root)
    if outcome.tree:
        from .common import safe_join
        os.makedirs(tree_root)
        for path, content in sorted(outcome.tree.items()):
            target = safe_join(tree_root, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "xb") as file:
                file.write(content)
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8", newline="\n") as file:
        file.write(outcome.report)
    write_json(os.path.join(out, "result.json"), outcome.result)


def inputs_from_submission(kind, submission_path, incoming):
    """Inputs for prepare from parse-issue's JSON and fetch's folder; the JSON is checked, not trusted."""
    submission = read_json(submission_path, 1 * MiB)
    if not isinstance(submission, dict):
        raise InternalError("the submission isn't an object")
    if submission.get("kind", kind.name) != kind.name:
        raise InternalError("the submission is for another kind")
    fetched = {}
    try:
        fetched = read_json(os.path.join(incoming, "fetch.json"), 1 * MiB)
    except (OSError, ValueError):
        pass
    fetched = fetched if isinstance(fetched, dict) else {}

    def why(item):
        return item.get("why") if isinstance(item, dict) and isinstance(item.get("why"), str) else None

    package = os.path.join(incoming, "package.zip")
    inp = Inputs(kind=kind, check_only=submission.get("check_only") is True, shot_count_checked=True)
    problems = submission.get("problems")
    inp.problems = [p for p in problems if isinstance(p, str)][:50] if isinstance(problems, list) else []
    if isinstance(submission.get("file_url"), str):
        if os.path.isfile(package) and not os.path.islink(package):
            inp.package = package
        else:
            inp.package_why = why(fetched.get("package")) or "not downloaded"
    # When the issue named no file, prepare says so through the carried problems.
    urls = submission.get("screenshot_urls")
    urls = urls if isinstance(urls, list) else []
    fetched_shots = fetched.get("screenshots") if isinstance(fetched.get("screenshots"), list) else []
    for number, _ in enumerate(urls[:kind.max_shots], start=1):
        path = os.path.join(incoming, f"shot-{number}")
        if os.path.isfile(path) and not os.path.islink(path):
            inp.shots.append((path, None))
        else:
            record = fetched_shots[number - 1] if number <= len(fetched_shots) else None
            inp.shots.append((None, why(record) or "not downloaded"))
    tags = submission.get("tags")
    inp.tags = [t for t in tags if isinstance(t, str)][:20] if isinstance(tags, list) else []
    source = submission.get("source")
    inp.source = source if isinstance(source, str) and source else None
    return inp
