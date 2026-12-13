"""Reading the catalogue repository: catalogue.json, entries and their shape."""
import json
import os

from .common import (BLOCK_REASONS, DISCORD_HASH_RE, KINDS, LOGIN_RE, MAX_SOURCE_LENGTH, MAX_TAGS, SHA256_RE, STATUSES, is_int,
                     read_json, valid_id, valid_version, version_key)

ENTRY_KEYS = ("kind", "id", "owners", "tags", "licence", "source", "status", "sample", "versions")
VERSION_KEYS = ("version", "file", "sha256", "size", "requires", "repacked")


def load_catalogue(repo):
    """catalogue.json, or an empty one when the file isn't there. Raises ValueError when it can't be read."""
    path = os.path.join(repo, "catalogue.json")
    if not os.path.exists(path):
        return {"featured": [], "blocked": []}
    return read_json(path)


def catalogue_problems(data):
    """Sentences for what is wrong with catalogue.json's shape."""
    problems = []
    if not isinstance(data, dict):
        return ["catalogue.json must be an object."]
    for key in data:
        if key not in ("featured", "blocked"):
            problems.append(f"catalogue.json has an unknown key {key!r}.")
    featured = data.get("featured", [])
    if not isinstance(featured, list) or not all(valid_id(item) for item in featured):
        problems.append("featured must be a list of IDs.")
    elif len(set(featured)) != len(featured):
        problems.append("featured names an ID twice.")
    blocked = data.get("blocked", [])
    if not isinstance(blocked, list):
        return problems + ["blocked must be a list."]
    for number, item in enumerate(blocked, start=1):
        where = f"blocked item {number}"
        if not isinstance(item, dict):
            problems.append(f"{where} must be an object.")
            continue
        for key in item:
            if key not in ("kind", "id", "sha256", "payload", "reason", "note", "since"):
                problems.append(f"{where} has an unknown key {key!r}.")
        if item.get("kind") not in KINDS:
            problems.append(f"{where} needs kind theme or plugin.")
        targets = [key for key in ("id", "sha256", "payload") if key in item]
        if len(targets) != 1:
            problems.append(f"{where} needs exactly one of id, sha256 or payload.")
        elif targets[0] == "id" and not valid_id(item["id"]):
            problems.append(f"{where} has an id that isn't a catalogue ID.")
        elif targets[0] != "id" and not (isinstance(item[targets[0]], str) and SHA256_RE.match(item[targets[0]])):
            problems.append(f"{where} needs a lower-case SHA-256 in {targets[0]}.")
        if targets == ["payload"] and item.get("kind") != "plugin":
            problems.append(f"{where}: payload blocks only plugins.")
        if item.get("reason") not in BLOCK_REASONS:
            problems.append(f"{where} needs reason malicious, broken or withdrawn.")
        if "note" in item and not (isinstance(item["note"], str) and len(item["note"]) <= 300):
            problems.append(f"{where} has a note that isn't text of at most 300 characters.")
        if "since" in item and not isinstance(item["since"], str):
            problems.append(f"{where} has a since that isn't a date.")
    return problems


def blocked_reason(catalogue, kind, entry_id=None, sha256=None):
    """The reason a package is blocked, or None."""
    for item in catalogue.get("blocked", []) if isinstance(catalogue, dict) else []:
        if not isinstance(item, dict) or item.get("kind") != kind.name:
            continue
        if (entry_id is not None and item.get("id") == entry_id) or (sha256 is not None and item.get("sha256") == sha256):
            return item.get("reason") if item.get("reason") in BLOCK_REASONS else "blocked"
    return None


def entry_dir(repo, kind, entry_id):
    return os.path.join(repo, kind.folder, entry_id)


def load_entry(repo, kind, entry_id):
    """An entry's entry.json, or None when there is no such entry. Raises ValueError when it can't be read."""
    path = os.path.join(entry_dir(repo, kind, entry_id), "entry.json")
    if not os.path.isfile(path):
        return None
    return read_json(path)


def entry_ids(repo, kind):
    """IDs of the folders under the kind's folder, sorted."""
    folder = os.path.join(repo, kind.folder)
    if not os.path.isdir(folder):
        return []
    return sorted(name for name in os.listdir(folder)
                  if not name.startswith(".") and os.path.isdir(os.path.join(folder, name)))


def all_entries(repo):
    """(kind, id, entry or None) for every entry folder of every kind that reads."""
    found = []
    for kind in KINDS.values():
        for entry_id in entry_ids(repo, kind):
            try:
                entry = load_entry(repo, kind, entry_id)
            except (ValueError, OSError):
                entry = None
            found.append((kind, entry_id, entry))
    return found


def manifest_name(repo, kind, entry_id):
    """The name in an entry's src/manifest.json, or None."""
    try:
        manifest = read_json(os.path.join(entry_dir(repo, kind, entry_id), "src", "manifest.json"), 512 * 1024)
    except (ValueError, OSError):
        return None
    name = manifest.get("name") if isinstance(manifest, dict) else None
    return name if isinstance(name, str) else None


def owner_key(owner):
    """("github", id) or ("discord", hash) for a well-formed owner record, else None. The kinds never match each other."""
    if not isinstance(owner, dict) or ("github" in owner) == ("discord" in owner):
        return None
    if "github" in owner:
        value = owner["github"]
        return ("github", value) if is_int(value) and value > 0 else None
    value = owner["discord"]
    return ("discord", value) if isinstance(value, str) and DISCORD_HASH_RE.match(value) else None


def owner_keys(entry):
    """The keys of an entry's owners (see owner_key); malformed records give none."""
    owners = entry.get("owners") if isinstance(entry, dict) else None
    keys = {owner_key(owner) for owner in owners} if isinstance(owners, list) else set()
    keys.discard(None)
    return keys


def owner_problems(owner):
    """Sentences for what is wrong with one owner record."""
    if not isinstance(owner, dict) or not owner:
        return ["each owner must be an object."]
    problems = []
    if set(owner) - {"github", "login", "discord"}:
        problems.append("an owner has an unknown key.")
    if "github" in owner and not (is_int(owner["github"]) and owner["github"] > 0):
        problems.append("an owner's github must be a numeric account ID.")
    if "login" in owner and not (isinstance(owner["login"], str) and LOGIN_RE.match(owner["login"])):
        problems.append("an owner's login isn't a GitHub login.")
    if "login" in owner and "github" not in owner:
        problems.append("an owner's login goes only with github.")
    if "discord" in owner and not (isinstance(owner["discord"], str) and DISCORD_HASH_RE.match(owner["discord"])):
        problems.append("an owner's discord must be 64 lower-case hex digits.")
    if "github" not in owner and "discord" not in owner:
        problems.append("an owner needs github or discord.")
    if "github" in owner and "discord" in owner:
        problems.append("an owner has github or discord, not both.")
    return problems


def entry_problems(entry, kind, entry_id, tags_allowed):
    """Sentences for what is wrong with an entry.json's shape and rules (files aren't looked at)."""
    if not isinstance(entry, dict):
        return ["entry.json must be an object."]
    problems = []
    for key in entry:
        if key not in ENTRY_KEYS:
            problems.append(f"unknown key {key!r}.")
    for key in ENTRY_KEYS:
        if key not in entry:
            problems.append(f"missing key {key!r}.")
    if entry.get("kind") != kind.name:
        problems.append(f"kind must be {kind.name!r}, as the folder says.")
    if entry.get("id") != entry_id or not valid_id(entry_id):
        problems.append("id must be the folder's name and a catalogue ID.")
    owners = entry.get("owners")
    if not isinstance(owners, list) or not owners:
        problems.append("owners must list at least one owner.")
    else:
        for owner in owners:
            problems.extend(owner_problems(owner))
    tags = entry.get("tags")
    if not isinstance(tags, list) or len(tags) > MAX_TAGS or len(set(map(str, tags))) != len(tags) \
            or not all(tag in tags_allowed for tag in tags):
        problems.append(f"tags must be at most {MAX_TAGS} different tags from tools/tags.txt.")
    if entry.get("licence") != kind.licence:
        problems.append(f"licence must be {kind.licence}.")
    source = entry.get("source")
    if source is not None and source_problem(source):
        problems.append("source must be null or an https:// link of at most 200 characters.")
    if entry.get("status") not in STATUSES:
        problems.append("status must be listed or withdrawn.")
    if not isinstance(entry.get("sample"), bool):
        problems.append("sample must be true or false.")
    versions = entry.get("versions")
    if not isinstance(versions, list) or not versions:
        problems.append("versions must list at least one version.")
        return problems
    previous = None
    for record in versions:
        problems.extend(version_record_problems(record, kind, entry_id))
        if isinstance(record, dict) and valid_version(record.get("version")):
            key = version_key(record["version"])
            if previous is not None and key <= previous:
                problems.append(f"versions must go up strictly, oldest first ({record['version']}).")
            previous = key
    return problems


def version_record_problems(record, kind, entry_id):
    if not isinstance(record, dict):
        return ["each version must be an object."]
    problems = []
    if set(record) != set(VERSION_KEYS):
        problems.append(f"a version must have exactly the keys {', '.join(VERSION_KEYS)}.")
    version = record.get("version")
    if not valid_version(version):
        return problems + [f"{version!r} isn't a catalogue version."]
    if record.get("file") != f"{version}/{kind.package_name(entry_id, version)}":
        problems.append(f"version {version}: file must be {version}/{kind.package_name(entry_id, version)}.")
    if not (isinstance(record.get("sha256"), str) and SHA256_RE.match(record["sha256"])):
        problems.append(f"version {version}: sha256 must be 64 lower-case hex digits.")
    if not (is_int(record.get("size")) and 0 < record["size"] <= kind.max_package):
        problems.append(f"version {version}: size must be the file's size in bytes.")
    requires = record.get("requires")
    if not (isinstance(requires, dict) and set(requires) == {"scarlett", "api"}
            and valid_version(requires.get("scarlett"))
            and (requires.get("api") is None or (is_int(requires.get("api")) and requires["api"] >= 0))):
        problems.append(f"version {version}: requires must be {{\"scarlett\": <version>, \"api\": <number>}}.")
    if not isinstance(record.get("repacked"), bool):
        problems.append(f"version {version}: repacked must be true or false.")
    return problems


def source_problem(source):
    """A sentence when a source link isn't acceptable, else None."""
    if not isinstance(source, str) or not source.startswith("https://") or len(source) > MAX_SOURCE_LENGTH \
            or len(source) <= len("https://") \
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 or not char.isprintable() for char in source):
        return (f"The source link must be one https:// address of at most {MAX_SOURCE_LENGTH} characters, "
                f"with no spaces.")
    return None


def dumps(value):
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"
