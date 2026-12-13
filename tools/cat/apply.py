"""
Puts prepare's checked tree into the repository. Runs where it can write, so it trusts nothing in the artifact: every
name, kind of file, size and the entry's own record are checked again here.
"""
import json
import os
import re
import shutil
import stat

from .common import (KINDS, KIND_BY_FOLDER, MiB, KiB, SEGMENT_RE, InternalError, read_json, sha256_bytes, valid_id,
                     valid_version)
from .repo import ENTRY_KEYS, owner_problems

MAX_FILES = 600
MAX_SRC_FILE = 512 * KiB
MAX_SHOT = 1 * MiB
SHOT_NAME = re.compile(r"^(?:[1-5]|thumb)\.webp$")
SRC_EXTENSIONS = (".json", ".txt", ".md")


class Refused(Exception):
    pass


def _walk(root):
    """Every file under root as (relative path with /, absolute path); refuses links and anything but files and folders."""
    found = []
    for current, folders, files in os.walk(root, followlinks=False):
        for name in folders + files:
            full = os.path.join(current, name)
            mode = os.lstat(full).st_mode
            if stat.S_ISLNK(mode):
                raise Refused(f"{os.path.relpath(full, root)} is a link")
            if name in files and not stat.S_ISREG(mode):
                raise Refused(f"{os.path.relpath(full, root)} isn't a regular file")
            if name in folders and not stat.S_ISDIR(mode):
                raise Refused(f"{os.path.relpath(full, root)} isn't a folder")
            if name in files:
                found.append((os.path.relpath(full, root).replace(os.sep, "/"), full))
            if len(found) > MAX_FILES:
                raise Refused(f"the tree holds more than {MAX_FILES} files")
    return found


def _read(path, cap):
    with open(path, "rb") as file:
        data = file.read(cap + 1)
    if len(data) > cap:
        raise Refused(f"{os.path.basename(path)} is too large")
    return data


def check_artifact(artifact):
    """Checks the artifact; gives (kind, id, version, {relative path under the entry: bytes}, entry)."""
    try:
        result = read_json(os.path.join(artifact, "result.json"), 1 * MiB)
    except (OSError, ValueError):
        raise Refused("result.json can't be read") from None
    if not isinstance(result, dict) or result.get("ok") is not True or result.get("check_only") is not False:
        raise Refused("result.json doesn't say the submission passed and is to be submitted")
    kind = KINDS.get(result.get("kind")) if isinstance(result.get("kind"), str) else None
    entry_id, version = result.get("id"), result.get("version")
    if kind is None:
        raise Refused("result.json names no known kind")
    if not valid_id(entry_id) or not valid_version(version):
        raise Refused("result.json's id or version isn't valid")

    tree = os.path.join(artifact, "tree")
    if os.path.islink(tree) or not os.path.isdir(tree):
        raise Refused("tree/ is missing")
    top = os.listdir(tree)
    if top != [kind.folder] or set(top) - set(KIND_BY_FOLDER):
        raise Refused(f"tree/ must hold only {kind.folder}/")
    kind_dir = os.path.join(tree, kind.folder)
    if os.path.islink(kind_dir) or os.listdir(kind_dir) != [entry_id]:
        raise Refused(f"tree/{kind.folder}/ must hold only {entry_id}/")
    entry_root = os.path.join(kind_dir, entry_id)
    if os.path.islink(entry_root) or not os.path.isdir(entry_root):
        raise Refused("the entry folder is missing")

    package_path = f"{version}/{kind.package_name(entry_id, version)}"
    files = {}
    for relative, full in _walk(entry_root):
        segments = relative.split("/")
        if not all(SEGMENT_RE.match(segment) and segment not in (".", "..") for segment in segments):
            raise Refused(f"{relative}: a name in the tree isn't allowed")
        if relative == "entry.json":
            data = _read(full, 1 * MiB)
        elif relative == package_path:
            data = _read(full, kind.max_package)
        elif segments[0] == "src" and len(segments) > 1:
            if os.path.splitext(segments[-1])[1] not in SRC_EXTENSIONS:
                raise Refused(f"{relative}: a kind of file src/ can't hold")
            data = _read(full, MAX_SRC_FILE)
        elif segments[0] == "shots" and len(segments) == 2 and SHOT_NAME.match(segments[1]):
            data = _read(full, MAX_SHOT)
            if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
                raise Refused(f"{relative} isn't a WebP picture")
        else:
            raise Refused(f"{relative}: a file the tree may not hold")
        files[relative] = data

    if "entry.json" not in files or package_path not in files:
        raise Refused("the tree needs entry.json and the new version's package")
    try:
        entry = json.loads(files["entry.json"].decode("utf-8"))
    except ValueError:
        raise Refused("entry.json isn't JSON") from None
    if not isinstance(entry, dict) or set(entry) != set(ENTRY_KEYS):
        raise Refused("entry.json doesn't have an entry's keys")
    if entry.get("kind") != kind.name or entry.get("id") != entry_id:
        raise Refused("entry.json names another kind or id")
    versions = entry.get("versions")
    if not isinstance(versions, list) or not versions or not isinstance(versions[-1], dict):
        raise Refused("entry.json has no versions")
    last = versions[-1]
    package = files[package_path]
    if last.get("version") != version or last.get("file") != package_path \
            or last.get("sha256") != sha256_bytes(package) or last.get("size") != len(package):
        raise Refused("entry.json's last version doesn't describe the package in the tree")
    shots = sorted(name for name in files if name.startswith("shots/"))
    numbered = [name for name in shots if name != "shots/thumb.webp"]
    if numbered != [f"shots/{n}.webp" for n in range(1, len(numbered) + 1)]:
        raise Refused("screenshots must be numbered from 1 without gaps")
    if numbered and "shots/thumb.webp" not in files:
        raise Refused("screenshots need thumb.webp")
    return kind, entry_id, version, files, entry


def apply(artifact, repo):
    """Applies the artifact to the repository; gives the outputs. Raises Refused."""
    kind, entry_id, version, files, entry = check_artifact(artifact)
    target = os.path.join(repo, kind.folder, entry_id)
    kind_root = os.path.join(repo, kind.folder)
    if os.path.islink(kind_root) or os.path.islink(target):
        raise Refused("the entry's folder in the repository is a link")
    existing_path = os.path.join(target, "entry.json")
    new_entry = not os.path.exists(existing_path)
    if not new_entry:
        try:
            existing = read_json(existing_path)
        except (OSError, ValueError):
            raise Refused("the repository's entry.json can't be read") from None
        old_versions = existing.get("versions") if isinstance(existing, dict) else None
        if not isinstance(old_versions, list) or entry["versions"][:-1] != old_versions:
            raise Refused("entry.json changes versions listed before")
        if entry.get("owners") != existing.get("owners"):
            raise Refused("entry.json changes the owners")
    elif len(entry["versions"]) != 1:
        raise Refused("a new entry must have exactly one version")
    elif not isinstance(entry.get("owners"), list) or len(entry["owners"]) != 1 \
            or owner_problems(entry["owners"][0]):
        raise Refused("a new entry must have exactly one owner, a GitHub account or a Discord owner hash")
    elif os.path.exists(target) and os.listdir(target):
        raise Refused("the entry's folder exists without entry.json")

    package_path = f"{version}/{kind.package_name(entry_id, version)}"
    existing_package = os.path.join(target, version, kind.package_name(entry_id, version))
    if os.path.lexists(existing_package):
        with open(existing_package, "rb") as file:
            if file.read() != files[package_path]:
                raise Refused("a package for this version is already in the repository with other bytes")
    elif os.path.lexists(os.path.join(target, version)):
        raise Refused("the version's folder exists already")

    for folder in ("src", "shots"):
        path = os.path.join(target, folder)
        if os.path.islink(path):
            os.remove(path)
        elif os.path.exists(path):
            shutil.rmtree(path)
    for relative, data in sorted(files.items()):
        destination = os.path.join(target, *relative.split("/"))
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        if os.path.islink(destination):
            raise InternalError(f"{relative} is a link in the repository")
        with open(destination, "wb") as file:
            file.write(data)
    return {"branch": f"submit/{kind.name}/{entry_id}/{version}", "id": entry_id, "version": version,
            "kind": kind.name, "new_entry": "true" if new_entry else "false"}
