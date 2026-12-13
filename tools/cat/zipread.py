"""
Reads a package or an uploaded ZIP as hostile input, entry by entry, never with extractall.

Lenient (an upload that failed Scarlett's check as sent): backslashes become slashes, a leading ./ goes, one wrapping
folder is dropped, and __MACOSX, hidden files and kinds of file a package can't hold are left out (listed).
Strict (the package the catalogue keeps): every entry must already be a file the catalogue keeps, under its own name;
anything that would be left out or renamed is a problem.
Either way, anything dangerous (encryption, links, paths leaving the folder, too many or too large entries) refuses the
whole file.
"""
import io
import os
import stat
import zipfile
from dataclasses import dataclass, field

from .common import KiB, MiB, SEGMENT_RE, safe_join

MAX_ENTRIES = 512
MAX_ENTRY_BYTES = 512 * KiB
MAX_TOTAL_BYTES = 4 * MiB
MAX_NAME_LENGTH = 200


class ZipRefused(Exception):
    """The whole file is refused; the message is a sentence for the maker."""


@dataclass
class ZipContents:
    files: dict = field(default_factory=dict)       # name -> bytes, in the archive's order
    left_out: list = field(default_factory=list)    # (name, why)
    problems: list = field(default_factory=list)    # strict mode: sentences


def _is_link_or_special(info):
    host = info.create_system
    mode = (info.external_attr >> 16) & 0xFFFF
    if host in (3, 19):  # Unix, macOS
        kind = stat.S_IFMT(mode)
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            return True
    # The Windows reparse-point attribute.
    return bool(info.external_attr & 0x400)


def _normalise(raw, lenient):
    """The entry's name as a relative path, or raises ZipRefused."""
    if any(ord(char) > 127 for char in raw):
        raise ZipRefused("A file in the ZIP has a name with letters outside plain ASCII. Rename it using only "
                         "A to Z, digits, dots, dashes and underscores.")
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ZipRefused("A file in the ZIP has a control character in its name. Rename it.")
    name = raw
    if "\\" in name:
        if not lenient:
            raise ZipRefused(f"The file name {raw!r} uses backslashes. Pack the theme with forward slashes.")
        name = name.replace("\\", "/")
    if lenient:
        while name.startswith("./"):
            name = name[2:]
    if len(name) > MAX_NAME_LENGTH:
        raise ZipRefused(f"A file name in the ZIP is longer than {MAX_NAME_LENGTH} characters. Shorten it.")
    if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
        raise ZipRefused(f"The file name {raw!r} is an absolute path. Zip the theme's files with relative names.")
    return name


def read_zip(data, kind, lenient):
    """Reads every entry of a ZIP held in memory under the rules above. Raises ZipRefused."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError, EOFError):
        raise ZipRefused("The file isn't a ZIP archive, or it is damaged.") from None
    contents = ZipContents()
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ZipRefused(f"The ZIP holds {len(infos)} entries; at most {MAX_ENTRIES} are read.")
        seen = {}
        total = 0
        kept = []
        for info in infos:
            raw = info.filename
            if info.flag_bits & 0x1 or info.flag_bits & 0x40:
                raise ZipRefused("The ZIP has an encrypted file. Zip the theme without a password.")
            if _is_link_or_special(info):
                raise ZipRefused("The ZIP holds a link. Zip the theme's files themselves.")
            name = _normalise(raw, lenient)
            is_folder = name.endswith("/")
            path = name.rstrip("/")
            if not path:
                if is_folder:
                    continue
                raise ZipRefused("A file in the ZIP has an empty name.")
            segments = path.split("/")
            if any(segment in ("", "..") for segment in segments) or (not lenient and "." in segments):
                raise ZipRefused(f"The file name {clean_name(raw)!r} leads outside the theme's folder. "
                                 f"Use relative names without \"..\".")
            if "." in segments:
                segments = [s for s in segments if s != "."]
                path = "/".join(segments)
            if is_folder:
                continue
            reason = None
            if segments[0] == "__MACOSX":
                reason = "a macOS resource file"
            elif any(segment.startswith(".") for segment in segments):
                reason = "a hidden file"
            elif os.path.splitext(segments[-1])[1].lower() not in kind.allowed_extensions:
                reason = f"a {kind.name} here may hold only {', '.join(kind.allowed_extensions)} files"
            elif os.path.splitext(segments[-1])[1] not in kind.allowed_extensions:
                reason = "its extension must be lower case"
            if reason:
                contents.left_out.append((path, reason))
                continue
            if not lenient and not all(SEGMENT_RE.match(segment) for segment in segments):
                contents.problems.append(
                    f"The file name {path} has characters the catalogue doesn't take. Use only letters, digits, dots, "
                    f"dashes and underscores in file and folder names.")
            key = path.lower()
            if key in seen:
                raise ZipRefused(f"Two files in the ZIP are both named {path} once letter case is set aside. "
                                 f"Give each its own name.")
            seen[key] = path
            if info.file_size > MAX_ENTRY_BYTES:
                raise ZipRefused(f"{path} is larger than {MAX_ENTRY_BYTES // KiB} KiB, the most one file may be.")
            try:
                with archive.open(info) as source:
                    content = source.read(MAX_ENTRY_BYTES + 1)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, OSError, EOFError):
                raise ZipRefused(f"{path} couldn't be read from the ZIP: it is damaged or packed in an unusual way. "
                                 f"Zip the theme again as a plain ZIP.") from None
            if len(content) > MAX_ENTRY_BYTES:
                raise ZipRefused(f"{path} is larger than {MAX_ENTRY_BYTES // KiB} KiB, the most one file may be.")
            total += len(content)
            if total > MAX_TOTAL_BYTES:
                raise ZipRefused(f"The theme's files add up to more than {MAX_TOTAL_BYTES // MiB} MiB.")
            kept.append((path, content))

    # A folder that is also a file's name can't be unpacked.
    names = {path.lower() for path, _ in kept}
    for path, _ in kept:
        parts = path.lower().split("/")
        for depth in range(1, len(parts)):
            if "/".join(parts[:depth]) in names:
                raise ZipRefused(f"{path} sits in a folder that is also a file's name.")

    if lenient and "manifest.json" not in {path for path, _ in kept} and kept:
        firsts = {path.split("/", 1)[0] for path, _ in kept}
        if len(firsts) == 1 and all("/" in path for path, _ in kept):
            folder = firsts.pop()
            if f"{folder}/manifest.json" in {path for path, _ in kept}:
                kept = [(path[len(folder) + 1:], content) for path, content in kept]

    if not lenient:
        contents.problems.extend(f"The {kind.name} holds {path}, which the catalogue doesn't take: {why}. "
                                 f"Leave it out." for path, why in contents.left_out)
    contents.files = dict(kept)
    return contents


def clean_name(name):
    return "".join(char if 32 <= ord(char) < 127 else "?" for char in name)[:200]


def write_files(files, folder):
    """Writes the files under folder, each path joined safely."""
    for path, content in files.items():
        target = safe_join(folder, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "xb") as file:
            file.write(content)
