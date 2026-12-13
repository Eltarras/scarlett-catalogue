"""build-site: the published catalogue, /v1/index.json and the files it names."""
import datetime
import os
import shutil
import subprocess

from .checkers import Checkers
from .common import KINDS, SUPPORTED_KINDS, InternalError, read_json, sha256_bytes, write_json
from .pictures import webp_info
from .repo import entry_ids, load_catalogue
from .tree import check_tree

GALLERY = "https://eltarras.github.io/scarlett/themes/"
INDEX_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Scarlett catalogue</title></head>
<body><p>This is the data behind Scarlett's theme gallery; see the gallery at <a href="{GALLERY}">{GALLERY}</a>.</p></body>
</html>
"""


class SiteRefused(Exception):
    def __init__(self, lines):
        super().__init__("check-tree found problems")
        self.lines = lines


def _utc(text):
    """An ISO 8601 time from git as UTC with seconds and Z."""
    moment = datetime.datetime.fromisoformat(text.strip())
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def added_time(repo, relative):
    """The committer time of the commit that added a file, or now when git has no answer."""
    try:
        result = subprocess.run(["git", "log", "--diff-filter=A", "--format=%cI", "-1", "--", relative], cwd=repo,
                                capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        text = result.stdout.decode("utf-8", "replace").strip()
        if result.returncode == 0 and text:
            return _utc(text.splitlines()[0])
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return _now()


def head_commit(repo):
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, timeout=60,
                                stdin=subprocess.DEVNULL)
        text = result.stdout.decode("ascii", "replace").strip()
        return text if result.returncode == 0 and text else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _picture(path, url):
    with open(path, "rb") as file:
        data = file.read()
    width, height = webp_info(data)
    return {"url": url, "width": width, "height": height, "sha256": sha256_bytes(data)}


def _copy(source, destination):
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    shutil.copyfile(source, destination)


def build_entry(repo, out, kind, entry_id, entry, base_url, checker):
    root = os.path.join(repo, kind.folder, entry_id)
    web = f"{base_url}/{kind.folder}/{entry_id}"
    last = entry["versions"][-1]
    package = os.path.join(root, *last["file"].split("/"))
    described = checker.describe(package)
    if not described.passes:
        raise InternalError(f"{kind.folder}/{entry_id}: the last version no longer passes describe")

    for record in entry["versions"]:
        _copy(os.path.join(root, *record["file"].split("/")),
              os.path.join(out, kind.folder, entry_id, *record["file"].split("/")))

    shots_dir = os.path.join(root, "shots")
    names = sorted((n for n in os.listdir(shots_dir) if n != "thumb.webp"), key=lambda n: int(n.split(".")[0])) \
        if os.path.isdir(shots_dir) else []
    screenshots = []
    for name in names:
        _copy(os.path.join(shots_dir, name), os.path.join(out, kind.folder, entry_id, "shots", name))
        screenshots.append(_picture(os.path.join(shots_dir, name), f"{web}/shots/{name}"))
    thumb = None
    if os.path.isfile(os.path.join(shots_dir, "thumb.webp")):
        _copy(os.path.join(shots_dir, "thumb.webp"), os.path.join(out, kind.folder, entry_id, "shots", "thumb.webp"))
        thumb = _picture(os.path.join(shots_dir, "thumb.webp"), f"{web}/shots/thumb.webp")

    first_file = f"{kind.folder}/{entry_id}/{entry['versions'][0]['file']}"
    last_file = f"{kind.folder}/{entry_id}/{last['file']}"
    item = {
        "kind": kind.name,
        "id": entry_id,
        "name": described.name,
        "author": described.author,
        "description": described.description,
        "version": last["version"],
        "added": added_time(repo, first_file),
        "published": added_time(repo, last_file),
        "file": {"url": f"{web}/{last['file']}", "size": last["size"], "sha256": last["sha256"]},
        "earlier": [{"version": r["version"], "sha256": r["sha256"]} for r in reversed(entry["versions"][:-1])],
        "requires": last["requires"],
        "base": described.base,
        "changes": described.changes,
        "colors": described.colors,
    }
    if thumb is not None:
        item["thumb"] = thumb
    item["screenshots"] = screenshots
    item["tags"] = list(entry["tags"])
    item["licence"] = entry["licence"]
    if entry.get("source") is not None:
        item["source"] = entry["source"]
    item["review"] = "checked" if kind.name == "theme" else "code-read"
    if entry.get("sample") is True:
        item["sample"] = True
    return item


def build_site(repo, out, base_url, sequence, commit=None, checkers=None):
    if not base_url.startswith("https://"):
        raise InternalError("--base-url must start with https://")
    base_url = base_url.rstrip("/")
    lines = check_tree(repo, checkers=checkers)
    if lines:
        raise SiteRefused(lines)
    catalogue = load_catalogue(repo)
    if os.path.lexists(out):
        if os.path.isdir(out) and not os.path.islink(out) and os.listdir(out):
            raise InternalError("--out must be a new or empty folder")
    os.makedirs(out, exist_ok=True)

    entries = []
    for name in SUPPORTED_KINDS:
        kind = KINDS[name]
        checker = (checkers or {}).get(kind.name) or Checkers(kind)
        for entry_id in entry_ids(repo, kind):
            entry = read_json(os.path.join(repo, kind.folder, entry_id, "entry.json"))
            if entry.get("status") != "listed":
                continue
            entries.append(build_entry(repo, out, kind, entry_id, entry, base_url, checker))
    entries.sort(key=lambda item: (item["id"], item["kind"]))
    listed = {item["id"] for item in entries}
    index = {
        "schema": 1,
        "sequence": sequence,
        "generated": _now(),
        "commit": commit if commit is not None else head_commit(repo),
        "featured": [entry_id for entry_id in catalogue.get("featured", []) if entry_id in listed],
        "entries": entries,
        "blocked": list(catalogue.get("blocked", [])),
    }
    write_json(os.path.join(out, "v1", "index.json"), index)
    with open(os.path.join(out, ".nojekyll"), "w", encoding="utf-8"):
        pass
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8", newline="\n") as file:
        file.write(INDEX_HTML)
    return index
