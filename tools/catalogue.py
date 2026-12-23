#!/usr/bin/env python3
"""
The Scarlett catalogue's tools, one command each:

  parse-issue   an issue form's body into a submission
  fetch         a submission's attachments, from GitHub only
  take-upload   a theme uploaded on Scarlett's website, as the upload workflow fetched it, into fetch's inputs
  prepare       the whole check of a submission; the entry's new state when it passes
  apply         prepare's output into the repository, checked again
  check-tree    whether the repository holds together
  check-pr      a pull request made by hand
  build-site    the published index and files
  times         IGDB's times to beat, as the file Scarlett downloads
  add           prepare + apply on local files, for the owner and hand-made pull requests

The checkers come from CATALOGUE_CHECKERS (see tools/build_checkers.py).
"""
import argparse
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cat import common  # noqa: E402
from cat.common import (DISCORD_HASH_RE, KINDS, LOGIN_RE, ROADS, SUPPORTED_KINDS, InternalError,  # noqa: E402
                        Submitter, write_json)


def _positive_int(text):
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return value


def _login(text):
    if not LOGIN_RE.match(text):
        raise argparse.ArgumentTypeError("isn't a GitHub login")
    return text


def _discord_hash(text):
    if not DISCORD_HASH_RE.match(text):
        raise argparse.ArgumentTypeError("isn't a Discord owner hash (64 lower-case hex digits)")
    return text


def cmd_parse_issue(args):
    from cat.issue import parse
    try:
        with open(args.body, "rb") as file:
            data = file.read(1024 * 1024 + 1)
    except OSError as error:
        print(f"parse-issue: {error}", file=sys.stderr)
        return 2
    body = data[:1024 * 1024].decode("utf-8", errors="replace")
    write_json(args.out, parse(body, args.kind))
    return 0


def cmd_fetch(args):
    from cat.fetch import fetch
    try:
        submission = common.read_json(args.submission, 1024 * 1024)
    except (OSError, ValueError) as error:
        print(f"fetch: the submission can't be read: {error}", file=sys.stderr)
        return 1
    return 0 if fetch(submission, args.dir) else 1


def _submitter(args, parser_error):
    """The Submitter prepare's arguments name: a GitHub account with its login, or a Discord owner hash."""
    github = args.submitter_id is not None or args.submitter_login is not None
    if github == (args.submitter_discord is not None):
        parser_error("give either --submitter-id and --submitter-login, or --submitter-discord")
    if args.submitter_discord is not None:
        return Submitter.discord(args.submitter_discord)
    if args.submitter_id is None or args.submitter_login is None:
        parser_error("--submitter-id and --submitter-login go together")
    return Submitter.github(args.submitter_id, args.submitter_login)


def cmd_take_upload(args):
    from cat.common import load_tags
    from cat.upload import UploadRefused, take_upload
    try:
        values = take_upload(args.dir, args.id, args.out, args.submission, KINDS[args.kind], load_tags())
    except UploadRefused as error:
        print(f"take-upload: refused: {error}", file=sys.stderr)
        return 1
    lines = [f"owner={values['owner']}", f"check_only={'true' if values['check_only'] else 'false'}"]
    # The owner hash goes to the next step only. A workflow's log is public, so it isn't printed there.
    if not args.github_output:
        for line in lines:
            print(line)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(lines) + "\n")
    return 0


def cmd_prepare(args):
    from cat import prepare
    kind = KINDS[args.kind]
    submitter = _submitter(args, args.parser_error)
    # A result.json left from an earlier run must never stand for this one when this one fails.
    stale = os.path.join(args.out, "result.json")
    if os.path.lexists(stale):
        os.remove(stale)
    inputs = prepare.inputs_from_submission(kind, args.submission, args.incoming)
    inputs.road = args.road
    outcome = prepare.run(inputs, args.repo, submitter, None, args.owner_id)
    prepare.write_out(outcome, args.out)
    print("ok" if outcome.result["ok"] else f"{len(outcome.result['problems'])} problems")
    return 0


def _outputs(values, github_output):
    lines = [f"{key}={values[key]}" for key in ("branch", "id", "version", "kind", "new_entry")]
    for line in lines:
        print(line)
    if github_output:
        with open(github_output, "a", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(lines) + "\n")


def cmd_apply(args):
    from cat.apply import Refused, apply
    try:
        values = apply(args.artifact, args.repo)
    except Refused as error:
        print(f"apply: refused: {error}", file=sys.stderr)
        return 1
    _outputs(values, args.github_output)
    return 0


def _print_lines(lines):
    for line in lines:
        print(line)
    return 1 if lines else 0


def cmd_check_tree(args):
    from cat.tree import check_tree
    try:
        lines = check_tree(args.repo, args.entry)
    except ValueError as error:
        print(f"check-tree: {error}", file=sys.stderr)
        return 2
    return _print_lines(lines)


def cmd_check_pr(args):
    from cat.pr import check_pr
    return _print_lines(check_pr(args.repo, args.base, args.author_id, args.owner_id, intake=args.intake))


def cmd_build_site(args):
    from cat.site import SiteRefused, build_site
    try:
        index = build_site(args.repo, args.out, args.base_url, args.sequence, args.commit)
    except SiteRefused as refused:
        for line in refused.lines:
            print(line)
        print("build-site: check-tree found problems; nothing was built.", file=sys.stderr)
        return 1
    print(f"{len(index['entries'])} entries")
    return 0


def cmd_add(args):
    from cat import prepare
    from cat.apply import Refused, apply
    kind = KINDS[args.kind]
    inputs = prepare.Inputs(kind=kind, package=args.file, shots=[(path, None) for path in args.shot],
                            tags=args.tag or None, source=args.source, sample=True if args.sample else None)
    outcome = prepare.run(inputs, args.repo, args.github_id, args.login, args.owner_id)
    if not outcome.result["ok"]:
        sys.stderr.write(outcome.report)
        return 1
    with tempfile.TemporaryDirectory(prefix="catalogue-add-") as out:
        prepare.write_out(outcome, out)
        try:
            values = apply(out, args.repo)
        except Refused as error:
            print(f"add: refused: {error}", file=sys.stderr)
            return 1
    sys.stdout.write(outcome.report)
    _outputs(values, None)
    return 0


def cmd_times(args):
    from cat.times import Igdb, write
    published = None
    if args.published and os.path.isfile(args.published):
        with open(args.published, "rb") as file:
            published = file.read()
    # From the environment only: an argument would be in the process list and the log.
    igdb = Igdb(os.environ.get("IGDB_CLIENT_ID"), os.environ.get("IGDB_CLIENT_SECRET"))
    write(igdb, args.out, published, args.least)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="catalogue.py", description="The Scarlett catalogue's tools.")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("parse-issue", help="an issue form's body into a submission")
    p.add_argument("--body", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--kind", choices=SUPPORTED_KINDS, default="theme")
    p.set_defaults(run=cmd_parse_issue)

    p = commands.add_parser("fetch", help="download a submission's attachments")
    p.add_argument("--submission", required=True)
    p.add_argument("--dir", required=True)
    p.set_defaults(run=cmd_fetch)

    p = commands.add_parser("prepare", help="check a submission")
    p.add_argument("--kind", choices=SUPPORTED_KINDS, required=True)
    p.add_argument("--submission", required=True)
    p.add_argument("--incoming", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--submitter-id", type=_positive_int, help="the GitHub account that sent it")
    p.add_argument("--submitter-login", type=_login, help="that account's login")
    p.add_argument("--submitter-discord", type=_discord_hash, help="or the Discord owner hash that uploaded it")
    p.add_argument("--owner-id", type=_positive_int, required=True)
    p.add_argument("--road", choices=ROADS, default="issue", help="how it was sent, for the report's wording")
    p.set_defaults(run=cmd_prepare, parser_error=p.error)

    p = commands.add_parser("take-upload", help="a fetched website upload into prepare's inputs")
    p.add_argument("--dir", required=True, help="the upload workflow's fetched folder")
    p.add_argument("--id", required=True, help="the submission ID (32 lower-case hex digits)")
    p.add_argument("--out", required=True, help="a new folder for prepare's --incoming")
    p.add_argument("--submission", required=True, help="where to write the submission JSON for prepare")
    p.add_argument("--kind", choices=SUPPORTED_KINDS, default="theme")
    p.add_argument("--github-output")
    p.set_defaults(run=cmd_take_upload)

    p = commands.add_parser("apply", help="put prepare's output into the repository")
    p.add_argument("--artifact", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--github-output")
    p.set_defaults(run=cmd_apply)

    p = commands.add_parser("check-tree", help="check the repository")
    p.add_argument("--repo", required=True)
    p.add_argument("--entry")
    p.set_defaults(run=cmd_check_tree)

    p = commands.add_parser("check-pr", help="check a hand-made pull request")
    p.add_argument("--repo", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--author-id", type=_positive_int, required=True)
    p.add_argument("--owner-id", type=_positive_int, required=True)
    p.add_argument("--intake", action="store_true",
                   help="opened by the intake, which checked the submitter: leave out the author's ownership rules")
    p.set_defaults(run=cmd_check_pr)

    p = commands.add_parser("build-site", help="build the published site")
    p.add_argument("--repo", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--sequence", type=int, required=True)
    p.add_argument("--commit")
    p.set_defaults(run=cmd_build_site)

    p = commands.add_parser("times", help="make the times to beat file from IGDB")
    p.add_argument("--out", required=True, help="where to write it; not written when nothing changed")
    p.add_argument("--published", help="the file published now, to compare with")
    p.add_argument("--least", type=_positive_int, default=1000, help="refuse a file with fewer games")
    p.set_defaults(run=cmd_times)

    p = commands.add_parser("add", help="check local files and add them to the repository")
    p.add_argument("--kind", choices=SUPPORTED_KINDS, required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--github-id", type=_positive_int, required=True)
    p.add_argument("--login", type=_login, required=True)
    p.add_argument("--owner-id", type=_positive_int, required=True)
    p.add_argument("--shot", action="append", default=[])
    p.add_argument("--tag", action="append", default=[])
    p.add_argument("--source")
    p.add_argument("--sample", action="store_true")
    p.set_defaults(run=cmd_add)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except InternalError as error:
        print(f"{args.command}: internal failure: {error}", file=sys.stderr)
        return 2
    except Exception as error:  # an unexpected failure is an internal one, never a verdict on the submission
        print(f"{args.command}: internal failure: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
