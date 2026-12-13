"""What every command shares: the kinds of package, the ID and version rules, JSON files and safe text."""
import hashlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass

KiB = 1024
MiB = 1024 * 1024

TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass(frozen=True)
class Kind:
    """One kind of package the catalogue lists, and what it is held to."""
    name: str                # "theme"
    folder: str              # "themes"
    extension: str           # ".scarlett-theme"
    licence: str
    max_package: int         # the largest package file
    min_shots: int
    max_shots: int
    file_label: str          # the issue form's label for the file field
    check_command: tuple     # the checker's arguments before the file: () for a theme
    pack_command: str
    allowed_extensions: tuple

    def package_name(self, entry_id, version):
        return f"{entry_id}-{version}{self.extension}"


KINDS = {
    "theme": Kind("theme", "themes", ".scarlett-theme", "CC-BY-4.0", 2 * MiB, 1, 5, "Theme file",
                  (), "pack", (".json", ".txt", ".md")),
    # Plugins are not open yet; their shape is here so every tool keeps the kind a parameter.
    "plugin": Kind("plugin", "plugins", ".scarlett-plugin", "MIT", 1 * MiB, 0, 5, "Plugin file",
                   ("plugin",), "pack-plugin", (".json", ".txt", ".md", ".js")),
}

# The kinds the commands accept today.
SUPPORTED_KINDS = ("theme",)

KIND_BY_FOLDER = {kind.folder: kind for kind in KINDS.values()}

ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*(\.[a-z0-9]+(-[a-z0-9]+)*)+$", re.ASCII)
MAX_ID_LENGTH = 64
VERSION_RE = re.compile(r"^[0-9]+(\.[0-9]+){1,3}$", re.ASCII)
MAX_VERSION_LENGTH = 40
SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$", re.ASCII)
# A file name inside a package and in the catalogue tree: each segment of these characters, none starting with a dot.
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$", re.ASCII)

# A Discord owner as the catalogue stores it: the upload service's keyed hash of the account, never the account's ID.
DISCORD_HASH_RE = re.compile(r"^[0-9a-f]{64}$", re.ASCII)

# The two roads a submission comes by: the issue form, and the upload page on Scarlett's website.
ROADS = ("issue", "upload")

RESERVED_PREFIX = "scarlett."
OWNER_ONLY_PREFIXES = ("example.", "scarlett-samples.")

BLOCK_REASONS = ("malicious", "broken", "withdrawn")
STATUSES = ("listed", "withdrawn")
MAX_TAGS = 4
MAX_SOURCE_LENGTH = 200

# Pictures as stored in the catalogue.
SHOT_MAX_STORED = 1 * MiB
SHOT_STORED_WIDTH = 1920
THUMB_WIDTH = 640


class InternalError(Exception):
    """Something went wrong that isn't the submission's fault: a checker that couldn't run, a broken input file."""


@dataclass(frozen=True)
class Submitter:
    """
    Who sent a submission: a GitHub account (its numeric ID, and its login when known) or a Discord owner hash.
    Its key is (kind, value), so a GitHub account and a Discord hash never stand for each other.
    """
    kind: str                # "github" or "discord"
    value: object            # the GitHub ID (int) or the Discord hash (str)
    login: str = None        # GitHub only

    @staticmethod
    def github(account_id, login=None):
        return Submitter("github", account_id, login)

    @staticmethod
    def discord(owner_hash):
        return Submitter("discord", owner_hash)

    @property
    def key(self):
        return (self.kind, self.value)

    def valid(self):
        if self.kind == "github":
            return is_int(self.value) and self.value > 0
        return self.kind == "discord" and isinstance(self.value, str) and DISCORD_HASH_RE.match(self.value) is not None

    def is_repository_owner(self, owner_id):
        """Only a GitHub account can be the repository's owner."""
        return self.kind == "github" and is_int(owner_id) and self.value == owner_id

    def record(self):
        """The owner record for a new entry's entry.json."""
        if self.kind == "discord":
            return {"discord": self.value}
        owner = {"github": self.value}
        if self.login and LOGIN_RE.match(self.login):
            owner["login"] = self.login
        return owner


def valid_id(value):
    return isinstance(value, str) and len(value) <= MAX_ID_LENGTH and ID_RE.match(value) is not None


def valid_version(value):
    return isinstance(value, str) and len(value) <= MAX_VERSION_LENGTH and VERSION_RE.match(value) is not None


def version_key(version):
    """A dotted version as a tuple of four numbers, missing parts as 0, for comparing."""
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def load_tags():
    with open(os.path.join(TOOLS_DIR, "tags.txt"), encoding="utf-8") as file:
        return [line.strip() for line in file if line.strip() and not line.startswith("#")]


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path, max_bytes=4 * MiB):
    """Reads a JSON file no larger than max_bytes; raises ValueError when it is too large or isn't JSON."""
    with open(path, "rb") as file:
        data = file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("too large")
    return json.loads(data.decode("utf-8"))


def write_json(path, value):
    """Writes JSON the same way every time: two-space indent, ASCII, a final newline."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        json.dump(value, file, indent=2, ensure_ascii=True)
        file.write("\n")


def read_capped(path, cap):
    """The file's bytes, or None when it holds more than cap bytes."""
    with open(path, "rb") as file:
        data = file.read(cap + 1)
    return None if len(data) > cap else data


_REMOVED = set("`@<>[]()!|")


def clean(text, limit=200):
    """
    Submission-derived text made safe to show in a GitHub comment: no control characters, none of the characters that
    could start markdown links, pictures, HTML, code or tables or mention someone, no heading at the start, URLs broken
    so GitHub doesn't turn them into links, one line, at most `limit` characters.
    """
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    out = []
    for char in text:
        category = unicodedata.category(char)
        if category[0] == "C" or category in ("Zl", "Zp"):
            out.append(" ")
        elif char in _REMOVED:
            continue
        else:
            out.append(char)
    result = " ".join("".join(out).split())
    result = result.lstrip("#").lstrip()
    result = re.sub(r"(?i)://", ":⁄⁄", result)
    result = re.sub(r"(?i)\bwww\.", "www .", result)
    if len(result) > limit:
        result = result[: limit - 1].rstrip() + "…"
    return result


def safe_join(root, relative):
    """root/relative, refused (ValueError) when relative isn't a plain relative path that stays inside root."""
    if not relative or relative.startswith("/") or "\\" in relative or "\x00" in relative:
        raise ValueError(f"unsafe path {relative!r}")
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe path {relative!r}")
    root_real = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root_real, *parts))
    if os.path.commonpath([root_real, target]) != root_real or target == root_real:
        raise ValueError(f"path {relative!r} leaves its folder")
    return target


def is_url_like(text):
    return isinstance(text, str) and re.search(
        r"(?i)(https?:|www\.|\b[a-z0-9-]+\.(com|net|org|io|gg|dev|app|xyz|ru|cn|me|co|tv|link|site|ly|to|us|uk|de)\b)",
        text) is not None


def problem_count(count):
    return f"{count} problem" if count == 1 else f"{count} problems"
