"""Shared test fixtures: the fake checker, ZIPs built in memory, pictures made with Pillow, a catalogue to work in."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

from PIL import Image  # noqa: E402

FAKE = os.path.join(HERE, "fake_checker.py")
CHECKERS = {
    "describe": [sys.executable, FAKE],
    "releases": {
        "0.2.7": [sys.executable, FAKE, "--release", "0.2.7"],
        "0.2.6": [sys.executable, FAKE, "--release", "0.2.6"],
    },
}
os.environ["CATALOGUE_CHECKERS"] = json.dumps(CHECKERS)

OWNER = 1000
ADA = 1234567
BOB = 7654321


def manifest(entry_id="ada.midnight", version="1.0.0", name="Midnight", **extra):
    value = {"schemaVersion": 1, "kind": "theme", "apiVersion": 1, "id": entry_id, "name": name,
             "version": version, "theme": "theme.json", "author": "Ada", "description": "Deep blue."}
    value.update(extra)
    return value


def theme_files(entry_id="ada.midnight", version="1.0.0", layout=False, **extra):
    """A small theme, modelled on the guide's example.minimal (and example.bottom-header with layout=True)."""
    theme = {"apiVersion": 1, "colors": {"focusRing": "#FFB000", "background": "#0B0B10"},
             "radii": {"radiusMedium": 14, "radiusLarge": 16}}
    files = {"manifest.json": json.dumps(manifest(entry_id, version, **extra), indent=2)}
    if layout:
        theme["base"] = "scarlett.default"
        theme["layouts"] = {"shell": "layouts/shell.json"}
        files["layouts/shell.json"] = json.dumps({"surface": "shell", "variants": {}})
    files["theme.json"] = json.dumps(theme, indent=2)
    return files


def make_zip(files, symlinks=(), encrypt=()):
    """A ZIP of {name: text or bytes}; names in symlinks are written as Unix links."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = (0o120777 if name in symlinks else 0o100644) << 16
            archive.writestr(info, content.encode() if isinstance(content, str) else content)
    data = bytearray(out.getvalue())
    if encrypt:
        # zipfile clears the flags it writes, so the encryption bit is set afterwards in both headers.
        with zipfile.ZipFile(io.BytesIO(bytes(data))) as archive:
            for info in archive.infolist():
                if info.filename in encrypt:
                    data[info.header_offset + 6] |= 0x1
        at = data.find(b"PK\x01\x02")
        while at >= 0:
            length = int.from_bytes(data[at + 28:at + 30], "little")
            if data[at + 46:at + 46 + length].decode() in encrypt:
                data[at + 8] |= 0x1
            at = data.find(b"PK\x01\x02", at + 46)
    return bytes(data)


def picture(width=1280, height=800, fmt="PNG", color=(30, 60, 200), alpha=False):
    image = Image.new("RGBA" if alpha else "RGB", (width, height), color + ((128,) if alpha else ()))
    for x in range(0, width, 37):
        for y in range(0, height, 41):
            image.putpixel((x, y), (255, 255, 255, 255) if alpha else (255, 255, 255))
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


class TempCase(unittest.TestCase):
    """A test with a temporary folder and a fresh catalogue repository in it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cat-test-")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "themes"))
        os.makedirs(os.path.join(self.repo, "plugins"))
        open(os.path.join(self.repo, "themes", ".gitkeep"), "w").close()
        self.write_catalogue()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(data.encode() if isinstance(data, str) else data)
        return path

    def write_catalogue(self, featured=(), blocked=()):
        with open(os.path.join(self.repo, "catalogue.json"), "w") as file:
            json.dump({"featured": list(featured), "blocked": list(blocked)}, file)

    def entry(self, entry_id="ada.midnight", kind="themes"):
        with open(os.path.join(self.repo, kind, entry_id, "entry.json")) as file:
            return json.load(file)

    def add(self, files=None, submitter=ADA, shots=1, tags=None, source=None, check_only=False, raw=None,
            sample=None):
        """Runs prepare on local inputs and applies the result: the add command's road. Gives the Outcome."""
        from cat import prepare
        from cat.apply import apply
        from cat.common import KINDS
        self.counter = getattr(self, "counter", 0) + 1
        package = self.write(self.path("in", f"upload-{self.counter}.zip"),
                             raw if raw is not None else make_zip(files or theme_files()))
        shot_paths = [(self.write(self.path("in", f"shot{self.counter}-{n}.png"), picture()), None) for n in range(shots)]
        inputs = prepare.Inputs(kind=KINDS["theme"], package=package, shots=shot_paths, tags=tags, source=source,
                                check_only=check_only, sample=sample)
        outcome = prepare.run(inputs, self.repo, submitter, "ada" if submitter == ADA else "bob", OWNER)
        if outcome.result["ok"] and not check_only:
            out = self.path(f"out-{self.counter}")
            prepare.write_out(outcome, out)
            apply(out, self.repo)
        return outcome


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    result = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {result.stderr}")
    return result.stdout


def run_cli(*args):
    """Runs tools/catalogue.py in a child process; gives (exit code, stdout, stderr)."""
    result = subprocess.run([sys.executable, os.path.join(TOOLS, "catalogue.py"), *args], capture_output=True,
                            text=True, env=dict(os.environ))
    return result.returncode, result.stdout, result.stderr
