#!/usr/bin/env python3
"""
Stands in for Scarlett's theme-check in tests. Commands, as the real one's:

  fake_checker.py [--release V] describe <file>      one JSON object; exit 0 passes, 1 errors
  fake_checker.py [--release V] <file>                plain check; exit 0 / 1
  fake_checker.py [--release V] pack <folder> --out <file>

What it imitates: entry names with backslashes are refused; manifest.json must be at the top; a manifest with
"fail": true has an error; "needsNewer": true needs a newer Scarlett; "minScarlett": "0.2.7" makes a release checker
older than that refuse it; a JSON file theme.json doesn't name gets the "Nothing in theme.json names this file" warning;
an id starting "scarlett." is refused. pack leaves out files a theme can't hold and hidden files, writes a deterministic
ZIP and refuses (exit 1) when the folder has errors.
"""
import hashlib
import io
import json
import os
import sys
import zipfile

ALLOWED = (".json", ".txt", ".md", ".png", ".jpg", ".jpeg", ".ttf", ".otf")


def version_key(text):
    parts = [int(p) for p in text.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def problem(file, path, message, severity="error"):
    return {"file": file, "path": path, "severity": severity, "message": message}


def check_files(files, names_with_backslash=()):
    """(manifest, theme, problems) for files {name: bytes}."""
    problems = [problem(name, "$", "This name leads outside the theme's folder. Names are relative, with forward "
                                   "slashes and no \"..\".") for name in names_with_backslash]
    if problems:
        return None, None, problems
    if "manifest.json" not in files:
        return None, None, [problem("manifest.json", "$", "The theme has no manifest.json at its top.")]
    try:
        manifest = json.loads(files["manifest.json"])
    except ValueError:
        return None, None, [problem("manifest.json", "$", "This isn't valid JSON.")]
    theme_name = manifest.get("theme", "theme.json")
    theme = {}
    if theme_name in files:
        try:
            theme = json.loads(files[theme_name])
        except ValueError:
            problems.append(problem(theme_name, "$", "This isn't valid JSON."))
    else:
        problems.append(problem("manifest.json", "$.theme", "The file this names isn't in the theme."))
    if manifest.get("fail"):
        problems.append(problem("manifest.json", "$.fail", "Fails on purpose."))
    if str(manifest.get("id", "")).startswith("scarlett."):
        problems.append(problem("manifest.json", "$.id", "IDs starting \"scarlett.\" belong to Scarlett's own themes."))
    named = {"manifest.json", theme_name}
    named.update((theme.get("layouts") or {}).values())
    named.update((theme.get("templates") or {}).values())
    for name in files:
        if name.endswith(".json") and name not in named:
            problems.append(problem(name, "$", "Nothing in theme.json names this file, so Scarlett never uses it. "
                                               "Name it there, or leave it out of the theme.", "warning"))
    return manifest, theme, problems


def read_zip(path):
    with open(path, "rb") as file:
        data = file.read()
    archive = zipfile.ZipFile(io.BytesIO(data))
    files, backslashed = {}, []
    for info in archive.infolist():
        if info.filename.endswith("/"):
            continue
        if "\\" in info.filename:
            backslashed.append(info.filename)
            continue
        files[info.filename] = archive.read(info)
    return data, files, backslashed


def describe(path, release):
    try:
        data, files, backslashed = read_zip(path)
    except (zipfile.BadZipFile, OSError):
        with open(path, "rb") as file:
            data = file.read()
        files, backslashed = None, []
    if files is None:
        manifest, theme, problems = None, None, [problem(".scarlett-theme", "$", "The theme file isn't a ZIP archive.")]
    else:
        manifest, theme, problems = check_files(files, backslashed)
    manifest = manifest or {}
    needs_newer = bool(manifest.get("needsNewer"))
    if needs_newer:
        problems.append(problem("manifest.json", "$.apiVersion", "This theme needs a newer Scarlett."))
    if release and manifest.get("minScarlett") and version_key(release) < version_key(manifest["minScarlett"]):
        problems.append(problem("theme.json", "$", "Scarlett " + release + " doesn't know this theme's values."))
    passes = not any(p["severity"] == "error" for p in problems)
    theme = theme or {}
    colors = theme.get("colors") or {}
    result = {
        "kind": "theme", "passes": passes, "needsNewerScarlett": needs_newer,
        "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
        "id": manifest.get("id"), "name": manifest.get("name"), "version": manifest.get("version"),
        "author": manifest.get("author"), "description": manifest.get("description"),
        "apiVersion": manifest.get("apiVersion"), "base": theme.get("base"),
        "files": sorted(files or []),
        "changes": {"screens": len(theme.get("layouts") or {}), "templates": len(theme.get("templates") or {}),
                    "values": sum(len(v) for k, v in theme.items() if isinstance(v, dict)
                                  and k not in ("layouts", "templates"))} if files else None,
        "colors": {"background": colors.get("background", "#101010"), "surface": colors.get("surface", "#202020"),
                   "accent": colors.get("accent", colors.get("focusRing", "#E0407B")),
                   "text": colors.get("text", "#F2F2F5")} if files else None,
        "problems": problems,
    }
    return result


def pack(folder, out):
    files = {}
    for current, folders, names in os.walk(folder):
        folders.sort()
        for name in sorted(names):
            full = os.path.join(current, name)
            relative = os.path.relpath(full, folder).replace(os.sep, "/")
            if any(part.startswith(".") for part in relative.split("/")):
                print(f"{relative}: left out: a hidden file")
            elif os.path.splitext(name)[1].lower() not in ALLOWED:
                print(f"{relative}: left out: a theme can't hold this kind of file")
            else:
                with open(full, "rb") as file:
                    files[relative] = file.read()
    _, _, problems = check_files(files)
    for p in problems:
        print(f"{p['file']}: {p['path']}: {p['severity']}: {p['message']}")
    if any(p["severity"] == "error" for p in problems):
        print("Not packed: fix the errors first.", file=sys.stderr)
        return 1
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[name])
    print(f"Packed {len(files)} files into {out}, which passes an import's checks.")
    return 0


def main(argv):
    release = None
    if argv[:1] == ["--release"]:
        release, argv = argv[1], argv[2:]
    if len(argv) == 2 and argv[0] == "describe":
        result = describe(argv[1], None)
        print(json.dumps(result))
        return 0 if result["passes"] else 1
    if len(argv) == 4 and argv[0] == "pack" and argv[2] == "--out":
        return pack(argv[1], argv[3])
    if len(argv) == 1:
        result = describe(argv[0], release)
        for p in result["problems"]:
            print(f"{p['file']}: {p['path']}: {p['severity']}: {p['message']}")
        return 0 if result["passes"] else 1
    print("usage", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
