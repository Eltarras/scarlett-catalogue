#!/usr/bin/env python3
"""
The answer the upload workflow sends back to the upload service, built from what the checks left.

Reads result.json and report.md as data. Writes, and prints nothing from either file:
  <said>/report.clean.md   the report as it may be shown: at most 20,000 characters, naming nobody, closing no issue
  <answer>.base            the answer as far as the checks go
  <answer>                 the same, final, when the submission isn't going to be listed (check-only, or problems)

Prints two lines for the workflow: ok=true|false and submit=true|false. A submission that passed and is to be listed
(submit=true) gets its final answer from the step that opens the pull request.
"""
import argparse
import json
import os
import re
import sys

MAX_REPORT = 20000  # the upload service takes no more
MAX_RESULT_BYTES = 1024 * 1024
MAX_REPORT_BYTES = 80000
ENTRY_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*(\.[a-z0-9]+(-[a-z0-9]+)*)+", re.ASCII)
VERSION_RE = re.compile(r"[0-9]+(\.[0-9]+){1,3}", re.ASCII)
CLOSES_RE = re.compile(r"(?i)\b(close[sd]?|fix(e[sd])?|resolve[sd]?)(\s*:?\s*)#")


def read_bytes(path, cap):
    try:
        if os.path.islink(path):
            return b""
        with open(path, "rb") as file:
            return file.read(cap + 1)
    except OSError:
        return b""


def build(result_path, report_path):
    """Gives (ok, submit, report, base)."""
    raw = read_bytes(result_path, MAX_RESULT_BYTES)
    try:
        result = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_RESULT_BYTES else {}
    except (ValueError, RecursionError):
        result = {}
    if not isinstance(result, dict):
        result = {}
    ok = result.get("ok") is True
    check_only = result.get("check_only") is True
    submit = ok and not check_only

    report = read_bytes(report_path, MAX_REPORT_BYTES)[:MAX_REPORT_BYTES].decode("utf-8", errors="replace")
    report = report[:MAX_REPORT] or "The checks left no report."
    report = report.replace("@", "")
    report = CLOSES_RE.sub(r"\1\3number ", report)[:MAX_REPORT]

    entry, version, name = result.get("id"), result.get("version"), result.get("name")
    entry_ok = isinstance(entry, str) and len(entry) <= 64 and ENTRY_RE.fullmatch(entry)
    version_ok = isinstance(version, str) and len(version) <= 40 and VERSION_RE.fullmatch(version)
    base = {"ok": ok, "check_only": check_only, "entry": entry if entry_ok else None,
            "version": version if version_ok else None, "report": report, "pull": None, "failed": False}
    if isinstance(name, str) and name and len(name) <= 200:
        base["name"] = name
    return ok, submit, report, base


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--result", required=True, help="the checks' result.json")
    parser.add_argument("--report", required=True, help="the checks' report.md")
    parser.add_argument("--said", required=True, help="a folder for report.clean.md")
    parser.add_argument("--answer", required=True, help="where the answer is written")
    args = parser.parse_args(argv)

    ok, submit, report, base = build(args.result, args.report)
    os.makedirs(args.said, exist_ok=True)
    with open(os.path.join(args.said, "report.clean.md"), "w", encoding="utf-8", newline="\n") as file:
        file.write(report)
    with open(args.answer + ".base", "w", encoding="utf-8") as file:
        json.dump(base, file)
    if not submit:
        with open(args.answer, "w", encoding="utf-8") as file:
            json.dump(base, file)
    print("ok=" + ("true" if ok else "false"))
    print("submit=" + ("true" if submit else "false"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
