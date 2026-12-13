#!/usr/bin/env python3
"""Builds Scarlett's own checker (tools/theme-check in the Scarlett repository) at the commits tools/scarlett.json
names: one that knows the describe command, and one for each Scarlett release the catalogue checks against.

    python tools/build_checkers.py --out <folder>

Each checker is published into <folder>/<commit>/ and skipped when it is there already, so the folder can be cached.
Prints the value for the CATALOGUE_CHECKERS environment variable (JSON) on its last line.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
COMMIT = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
VERSION = re.compile(r"^\d+(\.\d+){1,3}$")


def run(argv, cwd=None):
    print("+ " + " ".join(argv), file=sys.stderr, flush=True)
    subprocess.run(argv, cwd=cwd, check=True, stdout=sys.stderr)


def build(repository, commit, out):
    """Publishes theme-check at a commit into out/<commit>/ and gives the command that runs it."""
    target = os.path.join(out, commit)
    program = os.path.join(target, "theme-check.dll")
    if not os.path.isfile(program):
        with tempfile.TemporaryDirectory() as source:
            run(["git", "init", "--quiet", source])
            run(["git", "-C", source, "fetch", "--quiet", "--depth", "1", f"https://github.com/{repository}.git", commit])
            run(["git", "-C", source, "checkout", "--quiet", "FETCH_HEAD"])
            run(["dotnet", "publish", os.path.join(source, "tools", "theme-check", "theme-check.csproj"),
                 "--configuration", "Release", "--output", target, "--nologo", "-v", "quiet"])
    if not os.path.isfile(program):
        raise SystemExit(f"theme-check wasn't built at {commit}")
    return ["dotnet", program]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    with open(os.path.join(HERE, "scarlett.json"), encoding="utf-8") as file:
        config = json.load(file)
    repository, describe, releases = config["repository"], config["describe"], config["releases"]
    if not REPOSITORY.match(repository) or not COMMIT.match(describe):
        raise SystemExit("tools/scarlett.json: a repository as owner/name and full commit hashes are needed")
    for version, commit in releases.items():
        if not VERSION.match(version) or not COMMIT.match(commit):
            raise SystemExit(f"tools/scarlett.json: release {version!r} needs a version and a full commit hash")
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    checkers = {
        "describe": build(repository, describe, out),
        "releases": {version: build(repository, commit, out) for version, commit in releases.items()},
    }
    print(json.dumps(checkers))


if __name__ == "__main__":
    main()
