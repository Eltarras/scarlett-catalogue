"""Runs Scarlett's own checker (theme-check), found through CATALOGUE_CHECKERS, and reads what it says as untrusted text."""
import json
import os
import re
import subprocess
from dataclasses import dataclass, field

from .common import InternalError, VERSION_RE, clean, is_int, version_key

TIMEOUT = 120
UNNAMED_WARNING = "Nothing in theme.json names this file"
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$", re.ASCII)
_PROBLEM_LINE = re.compile(r"^(.*?): (\$\S*): (error|warning): (.*)$")


def load_config():
    """The checkers from CATALOGUE_CHECKERS: {"describe": [argv…], "releases": {"0.2.6": [argv…]}}."""
    raw = os.environ.get("CATALOGUE_CHECKERS")
    if not raw:
        raise InternalError("CATALOGUE_CHECKERS isn't set")
    try:
        config = json.loads(raw)
    except ValueError as error:
        raise InternalError(f"CATALOGUE_CHECKERS isn't JSON: {error}") from None

    def argv(value, what):
        if not isinstance(value, list) or not value or not all(isinstance(part, str) and part for part in value):
            raise InternalError(f"CATALOGUE_CHECKERS: {what} must be a list of strings")
        return list(value)

    if not isinstance(config, dict):
        raise InternalError("CATALOGUE_CHECKERS must be an object")
    releases = config.get("releases") or {}
    if not isinstance(releases, dict):
        raise InternalError("CATALOGUE_CHECKERS: releases must be an object")
    checked = {}
    for version, value in releases.items():
        if not VERSION_RE.match(version):
            raise InternalError(f"CATALOGUE_CHECKERS: {version!r} isn't a version")
        checked[version] = argv(value, f"release {version}")
    return {"describe": argv(config.get("describe"), "describe"), "releases": checked}


def _run(argv):
    try:
        return subprocess.run(argv, capture_output=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise InternalError(f"the checker took longer than {TIMEOUT} s") from None
    except OSError as error:
        raise InternalError(f"the checker couldn't start: {error}") from None


def _text(data):
    return data.decode("utf-8", errors="replace")


@dataclass
class Problem:
    file: str
    path: str
    severity: str
    message: str

    def line(self, severity=None):
        """The problem as Scarlett words it, made safe for a comment: file: path: severity: message."""
        return (f"{clean(self.file, 120)}: {clean(self.path, 120)}: {severity or self.severity}: "
                f"{clean(self.message, 400)}")

    @property
    def unnamed(self):
        """The warning the catalogue holds as an error: a file nothing in theme.json names."""
        return self.severity == "warning" and self.message.startswith(UNNAMED_WARNING)


def _str(value, limit=1000):
    return value[:limit] if isinstance(value, str) else None


def _problems(value):
    problems = []
    if not isinstance(value, list):
        return problems
    for item in value[:500]:
        if not isinstance(item, dict):
            continue
        severity = item.get("severity")
        problems.append(Problem(_str(item.get("file"), 300) or "", _str(item.get("path"), 300) or "",
                                severity if severity in ("error", "warning") else "error",
                                _str(item.get("message")) or ""))
    return problems


@dataclass
class Description:
    """What `theme-check describe` said about a package, every field checked for its type."""
    passes: bool
    sha256: str = None
    size: int = None
    id: str = None
    name: str = None
    version: str = None
    author: str = None
    description: str = None
    api_version: int = None
    base: str = None
    files: list = field(default_factory=list)
    changes: dict = None
    colors: dict = None
    needs_newer: bool = False
    problems: list = field(default_factory=list)

    @property
    def errors(self):
        return [p for p in self.problems if p.severity == "error"]

    @property
    def warnings(self):
        return [p for p in self.problems if p.severity == "warning" and not p.unnamed]

    @property
    def unnamed(self):
        return [p for p in self.problems if p.unnamed]


def _description(data):
    if not isinstance(data, dict):
        raise InternalError("describe didn't print a JSON object")
    changes = data.get("changes")
    if isinstance(changes, dict) and all(is_int(changes.get(k)) and changes.get(k) >= 0
                                         for k in ("screens", "templates", "values")):
        changes = {k: changes[k] for k in ("screens", "templates", "values")}
    else:
        changes = None
    colors = data.get("colors")
    if isinstance(colors, dict):
        colors = {k: colors.get(k) if isinstance(colors.get(k), str) and _COLOR_RE.match(colors.get(k)) else None
                  for k in ("background", "surface", "accent", "text")}
        if all(value is None for value in colors.values()):
            colors = None
    else:
        colors = None
    files = data.get("files")
    files = [f for f in files[:1000] if isinstance(f, str)] if isinstance(files, list) else []
    api = data.get("apiVersion")
    sha = data.get("sha256")
    return Description(
        passes=data.get("passes") is True,
        sha256=sha.lower() if isinstance(sha, str) else None,
        size=data.get("size") if is_int(data.get("size")) else None,
        id=_str(data.get("id"), 200), name=_str(data.get("name"), 200), version=_str(data.get("version"), 100),
        author=_str(data.get("author"), 200), description=_str(data.get("description"), 1000),
        api_version=api if is_int(api) else None, base=_str(data.get("base"), 200),
        files=files, changes=changes, colors=colors, needs_newer=data.get("needsNewerScarlett") is True,
        problems=_problems(data.get("problems")))


class Checkers:
    """The configured checkers, for one kind of package."""

    def __init__(self, kind, config=None):
        self.kind = kind
        self.config = config or load_config()

    def describe(self, path):
        """Describes a package. Exit 0 or 1 give a Description; anything else is an InternalError."""
        result = _run(self.config["describe"] + ["describe", path])
        if result.returncode not in (0, 1):
            raise InternalError(f"describe couldn't check the file (exit {result.returncode}): "
                                f"{clean(_text(result.stderr), 300)}")
        try:
            data = json.loads(_text(result.stdout))
        except ValueError:
            raise InternalError("describe didn't print JSON") from None
        description = _description(data)
        # The exit code and the JSON must agree; when they don't, the stricter wins.
        description.passes = description.passes and result.returncode == 0 and not description.errors
        return description

    def releases(self):
        """The release versions, lowest first."""
        return sorted(self.config["releases"], key=version_key)

    def release_passes(self, version, path):
        result = _run(self.config["releases"][version] + list(self.kind.check_command) + [path])
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            return False
        raise InternalError(f"the Scarlett {version} checker couldn't run (exit {result.returncode})")

    def lowest_release(self, path):
        """The lowest release whose checker passes the package, or None."""
        for version in self.releases():
            if self.release_passes(version, path):
                return version
        return None

    def pack(self, folder, out):
        """Packs a folder: (exit code, lines it left out as (path, why), problems it printed)."""
        result = _run(self.config["describe"] + [self.kind.pack_command, folder, "--out", out])
        left_out, problems = [], []
        for line in _text(result.stdout).splitlines()[:2000]:
            match = _PROBLEM_LINE.match(line)
            if match:
                problems.append(Problem(match.group(1), match.group(2), match.group(3), match.group(4)))
            elif ": left out: " in line:
                path, why = line.split(": left out: ", 1)
                left_out.append((path, why))
        return result.returncode, left_out, problems
