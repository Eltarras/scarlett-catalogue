"""
take-upload: a theme uploaded on Scarlett's website, as the upload workflow's fetch job left it, turned into the same
inputs that parse-issue and fetch give prepare. intake.json came over the network and describes bytes a maker sent, so
everything in it is checked again here, against the bytes themselves.

The fetched folder holds intake.json (the upload service's GET /intake/<id>), theme (the theme file) and shot-1 to
shot-5 (the screenshots, in order). Nothing in it is run.
"""
import json
import os
import re
import stat

from .common import DISCORD_HASH_RE, MAX_TAGS, KiB, write_json
from .fetch import PACKAGE_CAP
from .issue import shot_count_problems
from .pictures import SHOT_MAX_SENT

INTAKE_JSON = "intake.json"
THEME_FILE = "theme"
INTAKE_JSON_CAP = 64 * KiB
SUBMISSION_RE = re.compile(r"^[0-9a-f]{32}$", re.ASCII)
THEME_NAME_RE = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,200}\.(?:zip|scarlett-theme)$", re.ASCII | re.IGNORECASE)
# The picture types the upload page sends, and how each one's bytes begin.
SHOT_TYPES = {"image/png": (b"\x89PNG\r\n\x1a\n", "PNG"), "image/jpeg": (b"\xff\xd8\xff", "JPEG")}
# More than this many screenshots in intake.json isn't a maker's mistake but a broken service.
MAX_SHOTS_LISTED = 20
MAX_TAGS_LISTED = 20
MAX_TAG_LENGTH = 50
MAX_SOURCE_TEXT = 1000


class UploadRefused(Exception):
    """intake.json or the files don't hold together: the upload service's fault, never the maker's."""


def shot_file(number):
    return f"shot-{number}"


def _bytes_of(folder, name, cap):
    """A regular file's bytes, refused when it is missing, a link, not a file or larger than cap."""
    path = os.path.join(folder, name)
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        raise UploadRefused(f"{name} is missing") from None
    if not stat.S_ISREG(mode):
        raise UploadRefused(f"{name} isn't a regular file")
    with open(path, "rb") as file:
        data = file.read(cap + 1)
    if len(data) > cap:
        raise UploadRefused(f"{name} is larger than {cap} bytes")
    return data


def _size(value, cap, what):
    if not (isinstance(value, int) and not isinstance(value, bool) and 0 < value <= cap):
        raise UploadRefused(f"{what}'s size isn't a number of bytes from 1 to {cap}")
    return value


def _read_intake(folder, submission_id):
    data = _bytes_of(folder, INTAKE_JSON, INTAKE_JSON_CAP)
    try:
        intake = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise UploadRefused("intake.json isn't JSON") from None
    if not isinstance(intake, dict):
        raise UploadRefused("intake.json isn't an object")
    if intake.get("id") != submission_id:
        raise UploadRefused("intake.json is for another submission")
    return intake


def _owner(intake):
    owner = intake.get("owner")
    if not isinstance(owner, dict) or set(owner) != {"discord"} \
            or not isinstance(owner["discord"], str) or not DISCORD_HASH_RE.match(owner["discord"]):
        raise UploadRefused("intake.json's owner isn't {\"discord\": <64 lower-case hex digits>}")
    return owner["discord"]


def _tags(intake, allowed):
    """The tags, and the sentences for tags the catalogue doesn't take."""
    tags = intake.get("tags", [])
    if not isinstance(tags, list) or len(tags) > MAX_TAGS_LISTED \
            or not all(isinstance(tag, str) and 0 < len(tag) <= MAX_TAG_LENGTH for tag in tags):
        raise UploadRefused("intake.json's tags aren't a short list of words")
    unique = []
    for tag in tags:
        if tag not in unique:
            unique.append(tag)
    problems = []
    if any(tag not in allowed for tag in unique):
        problems.append(f"Choose tags only from the list: {', '.join(allowed)}.")
    if len(unique) > MAX_TAGS:
        problems.append(f"Choose at most {MAX_TAGS} tags.")
    return unique, problems


def _source(intake):
    source = intake.get("source")
    if source is None or source == "":
        return None
    if not isinstance(source, str) or len(source) > MAX_SOURCE_TEXT:
        raise UploadRefused("intake.json's source isn't text")
    return source


def _theme(folder, intake):
    theme = intake.get("theme")
    if not isinstance(theme, dict) or not isinstance(theme.get("name"), str) \
            or not THEME_NAME_RE.match(theme["name"]):
        raise UploadRefused("intake.json's theme isn't {\"name\": <a .zip or .scarlett-theme name>, \"size\": n}")
    size = _size(theme.get("size"), PACKAGE_CAP, "the theme")
    data = _bytes_of(folder, THEME_FILE, PACKAGE_CAP)
    if len(data) != size:
        raise UploadRefused(f"the theme file is {len(data)} bytes; intake.json says {size}")
    return data


def _shots(folder, intake, kind, check_only):
    """[bytes] for the screenshots the catalogue reads (at most kind.max_shots), and the sentences for the maker."""
    shots = intake.get("shots")
    if not isinstance(shots, list) or len(shots) > MAX_SHOTS_LISTED:
        raise UploadRefused("intake.json's shots aren't a list")
    problems = list(shot_count_problems(kind, len(shots), check_only, road="upload"))
    found = []
    for number, shot in enumerate(shots[:kind.max_shots], start=1):
        if not isinstance(shot, dict) or shot.get("type") not in SHOT_TYPES:
            raise UploadRefused(f"screenshot {number} isn't {{\"type\": \"image/png\" or \"image/jpeg\", \"size\": n}}")
        size = _size(shot.get("size"), SHOT_MAX_SENT, f"screenshot {number}")
        data = _bytes_of(folder, shot_file(number), SHOT_MAX_SENT)
        if len(data) != size:
            raise UploadRefused(f"screenshot {number} is {len(data)} bytes; intake.json says {size}")
        magic, label = SHOT_TYPES[shot["type"]]
        if not data.startswith(magic):
            problems.append(f"Screenshot {number} isn't the {label} picture it was sent as. Upload it again as a "
                            f"PNG or JPEG.")
        found.append(data)
    return found, problems


def take_upload(folder, submission_id, out, submission_path, kind, allowed_tags):
    """
    Writes into out what fetch would have (package.zip, shot-N, fetch.json) and parse-issue's submission JSON to
    submission_path. Gives {"owner": <Discord hash>, "check_only": bool}. Raises UploadRefused.
    """
    if not isinstance(submission_id, str) or not SUBMISSION_RE.match(submission_id):
        raise UploadRefused("the submission ID isn't 32 lower-case hex digits")
    if os.path.islink(folder) or not os.path.isdir(folder):
        raise UploadRefused("the fetched folder is missing")
    intake = _read_intake(folder, submission_id)
    if intake.get("kind") != kind.name:
        raise UploadRefused(f"intake.json isn't for a {kind.name}")
    owner = _owner(intake)
    check_only = intake.get("check_only")
    if not isinstance(check_only, bool):
        raise UploadRefused("intake.json's check_only isn't true or false")
    tags, problems = _tags(intake, allowed_tags)
    source = _source(intake)
    package = _theme(folder, intake)
    shots, shot_problems = _shots(folder, intake, kind, check_only)
    problems.extend(shot_problems)

    if os.path.lexists(out) and (os.path.islink(out) or not os.path.isdir(out) or os.listdir(out)):
        raise UploadRefused("--out must be a new or empty folder")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "package.zip"), "xb") as file:
        file.write(package)
    record = {"package": {"ok": True, "size": len(package), "why": None}, "screenshots": []}
    for number, data in enumerate(shots, start=1):
        with open(os.path.join(out, shot_file(number)), "xb") as file:
            file.write(data)
        record["screenshots"].append({"ok": True, "size": len(data), "why": None, "n": number})
    write_json(os.path.join(out, "fetch.json"), record)

    # parse-issue's shape. The two addresses only name the pieces on the upload service; nothing fetches them.
    write_json(submission_path, {
        "kind": kind.name,
        "file_url": f"upload/{submission_id}/theme",
        "screenshot_urls": [f"upload/{submission_id}/shots/{n}" for n in range(1, len(shots) + 1)],
        "tags": tags,
        "source": source,
        "check_only": check_only,
        # The upload service takes a submission only with every confirmation ticked, unless it is a check.
        "confirmed": not check_only,
        "problems": problems,
        "road": "upload",
        "owner": {"discord": owner},
    })
    return {"owner": owner, "check_only": check_only}
