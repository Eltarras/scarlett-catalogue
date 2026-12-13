"""check-tree: whether what is in the repository holds together, one line per problem as `path: sentence`."""
import os
import re
import stat

from .checkers import Checkers
from .common import (KIND_BY_FOLDER, SHOT_MAX_STORED, SHOT_STORED_WIDTH, SUPPORTED_KINDS, THUMB_WIDTH, load_tags,
                     read_json, sha256_bytes, valid_id)
from .pictures import webp_info
from .repo import catalogue_problems, entry_problems, load_catalogue
from .zipread import ZipRefused, read_zip

SHOT_RE = re.compile(r"^([1-9][0-9]*)\.webp$")


def _files(root):
    """Relative paths (with /) of every file under root, and the paths of links or odd files found."""
    files, odd = [], []
    for current, folders, names in os.walk(root, followlinks=False):
        for name in folders + names:
            full = os.path.join(current, name)
            mode = os.lstat(full).st_mode
            relative = os.path.relpath(full, root).replace(os.sep, "/")
            if stat.S_ISLNK(mode) or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                odd.append(relative)
            elif name in names:
                files.append(relative)
    return sorted(files), odd


class TreeChecker:
    def __init__(self, repo, checkers=None):
        self.repo = repo
        self.checkers = checkers
        self.tags = load_tags()
        self.lines = []

    def add(self, path, sentence):
        self.lines.append(f"{path}: {sentence}")

    def checker(self, kind):
        if self.checkers is None:
            self.checkers = {}
        if kind.name not in self.checkers:
            self.checkers[kind.name] = Checkers(kind)
        return self.checkers[kind.name]

    def check_catalogue(self):
        try:
            data = load_catalogue(self.repo)
        except (OSError, ValueError):
            self.add("catalogue.json", "can't be read as JSON.")
            return
        for sentence in catalogue_problems(data):
            self.add("catalogue.json", sentence)

    def check_all(self):
        self.check_catalogue()
        for folder, kind in KIND_BY_FOLDER.items():
            root = os.path.join(self.repo, folder)
            if not os.path.isdir(root):
                continue
            for name in sorted(os.listdir(root)):
                if name.startswith("."):
                    continue
                path = f"{folder}/{name}"
                if kind.name not in SUPPORTED_KINDS:
                    self.add(path, f"{kind.folder} aren't accepted in the catalogue yet.")
                elif not os.path.isdir(os.path.join(root, name)) or os.path.islink(os.path.join(root, name)):
                    self.add(path, "only entry folders belong here.")
                else:
                    self.check_entry(kind, name)
        return self.lines

    def check_entry(self, kind, entry_id):
        base = f"{kind.folder}/{entry_id}"
        root = os.path.join(self.repo, kind.folder, entry_id)
        if not valid_id(entry_id):
            self.add(base, "the folder's name isn't a catalogue ID.")
            return None
        if os.path.islink(root) or not os.path.isdir(root):
            self.add(base, "the entry's folder is missing.")
            return None
        try:
            entry = read_json(os.path.join(root, "entry.json"), 1024 * 1024)
        except (OSError, ValueError):
            self.add(f"{base}/entry.json", "is missing or isn't JSON.")
            return None
        shape = entry_problems(entry, kind, entry_id, self.tags)
        for sentence in shape:
            self.add(f"{base}/entry.json", sentence)
        if shape:
            return entry

        files, odd = _files(root)
        for relative in odd:
            self.add(f"{base}/{relative}", "is a link or not a regular file.")
        allowed = {"entry.json"}
        for record in entry["versions"]:
            allowed.add(record["file"])
            path = os.path.join(root, *record["file"].split("/"))
            if not os.path.isfile(path) or os.path.islink(path):
                self.add(f"{base}/{record['file']}", "is missing.")
                continue
            with open(path, "rb") as file:
                data = file.read(kind.max_package + 1)
            if len(data) != record["size"]:
                self.add(f"{base}/{record['file']}", "isn't the size entry.json states.")
            if sha256_bytes(data) != record["sha256"]:
                self.add(f"{base}/{record['file']}", "doesn't have the SHA-256 entry.json states.")

        last = entry["versions"][-1]
        src_files = [f[4:] for f in files if f.startswith("src/")]
        shot_files = [f[6:] for f in files if f.startswith("shots/")]
        for relative in files:
            if relative not in allowed and not relative.startswith(("src/", "shots/")):
                self.add(f"{base}/{relative}", "doesn't belong in an entry folder.")
        self.check_last(kind, entry_id, base, root, last, src_files)
        self.check_shots(base, root, shot_files, required=entry["status"] == "listed" and kind.min_shots > 0,
                         max_shots=kind.max_shots)
        return entry

    def check_last(self, kind, entry_id, base, root, last, src_files):
        path = os.path.join(root, *last["file"].split("/"))
        where = f"{base}/{last['file']}"
        if not os.path.isfile(path) or os.path.islink(path):
            return
        with open(path, "rb") as file:
            data = file.read(kind.max_package + 1)
        if len(data) > kind.max_package:
            self.add(where, "is larger than the catalogue takes.")
            return
        try:
            contents = read_zip(data, kind, lenient=False)
        except ZipRefused as error:
            self.add(where, str(error))
            return
        for sentence in contents.problems:
            self.add(where, sentence)
        description = self.checker(kind).describe(path)
        if not description.passes:
            for problem in description.errors:
                self.add(where, f"Scarlett's checker: {problem.line()}")
            if not description.errors:
                self.add(where, "doesn't pass Scarlett's checker.")
        for problem in description.unnamed:
            self.add(where, f"Scarlett's checker: {problem.line('error')}")
        if description.id != entry_id:
            self.add(where, "its manifest's id isn't the entry's.")
        if description.version != last["version"]:
            self.add(where, "its manifest's version isn't the entry's last version.")
        if description.sha256 is not None and description.sha256 != last["sha256"]:
            self.add(where, "the checker read another SHA-256 than entry.json states.")

        expected = contents.files
        for name in sorted(set(expected) | set(src_files)):
            if name not in src_files:
                self.add(f"{base}/src/{name}", "is in the package but missing from src/.")
            elif name not in expected:
                self.add(f"{base}/src/{name}", "isn't in the package.")
            else:
                with open(os.path.join(root, "src", *name.split("/")), "rb") as file:
                    if file.read(len(expected[name]) + 1) != expected[name]:
                        self.add(f"{base}/src/{name}", "differs from the file in the package.")

    def check_shots(self, base, root, shot_files, required, max_shots):
        numbered = []
        for name in shot_files:
            match = SHOT_RE.match(name)
            if name == "thumb.webp":
                continue
            if not match:
                self.add(f"{base}/shots/{name}", "isn't a screenshot's name (1.webp to 5.webp, thumb.webp).")
                continue
            numbered.append(int(match.group(1)))
        numbered.sort()
        if numbered != list(range(1, len(numbered) + 1)):
            self.add(f"{base}/shots", "screenshots must be numbered from 1.webp without gaps.")
        if len(numbered) > max_shots:
            self.add(f"{base}/shots", f"holds more than {max_shots} screenshots.")
        if required and not numbered:
            self.add(f"{base}/shots", "a listed entry needs at least one screenshot.")
        if numbered and "thumb.webp" not in shot_files:
            self.add(f"{base}/shots/thumb.webp", "is missing.")
        for name in shot_files:
            if name != "thumb.webp" and not SHOT_RE.match(name):
                continue
            with open(os.path.join(root, "shots", name), "rb") as file:
                data = file.read(SHOT_MAX_STORED + 1)
            if len(data) > SHOT_MAX_STORED:
                self.add(f"{base}/shots/{name}", "is larger than 1 MiB.")
                continue
            try:
                width, _ = webp_info(data)
            except ValueError:
                self.add(f"{base}/shots/{name}", "isn't a WebP picture.")
                continue
            if width > (THUMB_WIDTH if name == "thumb.webp" else SHOT_STORED_WIDTH):
                self.add(f"{base}/shots/{name}", "is wider than the catalogue stores.")


def parse_entry_arg(value):
    """(kind, id) from "themes/<id>", or ValueError."""
    parts = value.strip("/").split("/")
    if len(parts) != 2 or parts[0] not in KIND_BY_FOLDER or not valid_id(parts[1]):
        raise ValueError("--entry must be <kind folder>/<id>, such as themes/ada.midnight")
    return KIND_BY_FOLDER[parts[0]], parts[1]


def check_tree(repo, entry=None, checkers=None):
    checker = TreeChecker(repo, checkers)
    if entry is None:
        return checker.check_all()
    kind, entry_id = parse_entry_arg(entry)
    checker.check_catalogue()
    if kind.name not in SUPPORTED_KINDS:
        checker.add(entry, f"{kind.folder} aren't accepted in the catalogue yet.")
    else:
        checker.check_entry(kind, entry_id)
    return checker.lines
