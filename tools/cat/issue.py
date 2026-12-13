"""Reads a GitHub issue form's rendered body into a submission."""
import re

from .common import KINDS

NO_RESPONSE = "_No response_"
FILE_URL_RE = re.compile(r"^https://github\.com/user-attachments/files/[0-9]+/[A-Za-z0-9._-]+\.zip$", re.ASCII)
SHOT_URL_RE = re.compile(
    r"^https://github\.com/user-attachments/assets/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.ASCII)
_URL_RE = re.compile(r"(?i)\b(?:https?|ftp|file|data|javascript)://[^\s<>\"'()\[\]]+|\bwww\.[^\s<>\"'()\[\]]+")
_BOX_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s")

FOREIGN_LINK = "Attach the file by dragging it into the box; links to other sites aren't accepted."


def no_file(kind, road="issue"):
    if road == "upload":
        return f"Upload your {kind.name}'s file again; none arrived."
    return f"Attach your {kind.name} as a .zip in the {kind.file_label} box."


def shot_count_problems(kind, count, check_only, road="issue"):
    """The sentences for a wrong number of screenshots, shared by parse-issue, take-upload and prepare."""
    verb = "Upload" if road == "upload" else "Attach"
    if count > kind.max_shots:
        return [f"{verb} at most {kind.max_shots} screenshots; this has {count}."]
    if count < kind.min_shots and not check_only:
        return [f"{verb} at least {kind.min_shots} screenshot of Scarlett with your {kind.name} on."
                if kind.min_shots == 1 else
                f"{verb} at least {kind.min_shots} screenshots of Scarlett with your {kind.name} on."]
    return []


NOT_CONFIRMED = "Tick every box under Confirm to submit, or tick 'Only check it' to have it checked only."


def sections(body):
    """{label: text} for each '### Label' heading; text with surrounding blank lines removed."""
    found = {}
    label = None
    lines = []
    for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith("### "):
            if label is not None and label not in found:
                found[label] = "\n".join(lines).strip()
            label = line[4:].strip()
            lines = []
        elif label is not None:
            lines.append(line)
    if label is not None and label not in found:
        found[label] = "\n".join(lines).strip()
    return {key: ("" if value == NO_RESPONSE else value) for key, value in found.items()}


def _urls(text):
    urls = []
    for match in _URL_RE.finditer(text):
        url = match.group(0).rstrip(".,;:")
        urls.append(url)
    return urls


def _boxes(text):
    return [match.group(1) != " " for match in map(_BOX_RE.match, text.split("\n")) if match]


def parse(body, kind_name="theme"):
    kind = KINDS[kind_name]
    fields = sections(body)
    problems = []

    file_text = fields.get(kind.file_label, "")
    file_url = None
    foreign = False
    for url in _urls(file_text):
        if FILE_URL_RE.match(url):
            if file_url is None:
                file_url = url
        else:
            foreign = True

    shot_urls = []
    for url in _urls(fields.get("Screenshots", "")):
        if SHOT_URL_RE.match(url):
            if url not in shot_urls:
                shot_urls.append(url)
        else:
            foreign = True

    tags = []
    for tag in fields.get("Tags", "").replace("\n", ",").split(","):
        tag = tag.strip()
        if tag and tag != NO_RESPONSE and tag not in tags:
            tags.append(tag[:50])
    tags = tags[:20]

    source = fields.get("Source link", "").strip()
    source = source[:1000] if source else None

    check_only = any(_boxes(fields.get("Only check", "")))
    confirm_boxes = _boxes(fields.get("Confirm", ""))
    confirmed = bool(confirm_boxes) and all(confirm_boxes)

    if foreign:
        problems.append(FOREIGN_LINK)
    if file_url is None:
        problems.append(no_file(kind))
    problems.extend(shot_count_problems(kind, len(shot_urls), check_only))
    if not confirmed and not check_only:
        problems.append(NOT_CONFIRMED)

    return {
        "kind": kind.name,
        "file_url": file_url,
        "screenshot_urls": shot_urls[:kind.max_shots],
        "tags": tags,
        "source": source,
        "check_only": check_only,
        "confirmed": confirmed,
        "problems": problems,
    }
