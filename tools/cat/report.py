"""
report.md: what the maker and the reviewer read on the issue, or on the upload page's status view. Every value from
the submission goes through clean().
"""
from .common import clean, problem_count

END = "Edit this issue and attach the fixed file; the checks run again."
CHECK_ONLY_PASSED = "Everything passed. Untick 'Only check it' and tick the boxes under Confirm to submit it."

# The same sentences for a theme uploaded on Scarlett's website, where there is no issue to edit.
UPLOAD_END = "Upload the fixed file again; the checks run again."
# A check keeps no files, and the page's button under this sentence opens the form to pick them again: so it says the
# theme was not sent, and what sending takes, without calling that a second send.
UPLOAD_CHECK_ONLY_PASSED = ("Everything passed. This was only a check, so nothing was sent for review. To send it, "
                            "pick the files again without 'Only check it' and tick the three boxes under Confirm.")


def end_sentence(road):
    return UPLOAD_END if road == "upload" else END


def check_only_sentence(road):
    return UPLOAD_CHECK_ONLY_PASSED if road == "upload" else CHECK_ONLY_PASSED


def _plural(count, word):
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def render(result, details, road="issue"):
    """
    result: the result.json dictionary (its free text already cleaned).
    details: {"changes", "left_out" [(path, why)], "warnings" [lines]} from prepare.
    road: "issue" or "upload", for the sentences that say what to do next.
    """
    lines = []
    if not result["ok"]:
        problems = result["problems"]
        lines.append(f"The checks found {problem_count(len(problems))}.")
        lines.append("")
        lines.extend(f"- {clean(problem, 600)}" for problem in problems)
        lines.append("")
        lines.append(end_sentence(road))
        return "\n".join(lines) + "\n"

    if result["check_only"]:
        lines.append(check_only_sentence(road))
    else:
        lines.append(f"The checks passed. A person looks at the {result['kind']} before it is listed.")
    lines.append("")
    lines.append(f"- Name: {clean(result['name'], 100) or 'none given'}")
    lines.append(f"- Version: {clean(result['version'], 40)}")
    lines.append(f"- Author: {clean(result['author'], 100) or 'none given'}")
    lines.append(f"- ID: {clean(result['id'], 80)}")
    if result.get("requires"):
        lines.append(f"- Works with Scarlett {clean(result['requires']['scarlett'], 40)} and later.")
    changes = details.get("changes")
    if changes:
        lines.append(f"- Changes {_plural(changes['screens'], 'screen')}, {_plural(changes['templates'], 'template')} "
                     f"and {_plural(changes['values'], 'value')}.")
    if result["repacked"]:
        lines.append("- Repacked by the catalogue: the file as sent didn't pass Scarlett's check, the same files "
                     "packed again do. Its SHA-256 differs from your own copy's.")
        for path, why in details.get("left_out", []):
            lines.append(f"  - Left out {clean(path, 200)}: {clean(why, 200)}")
    else:
        lines.append("- Kept exactly as sent.")
    if result["notes"]:
        lines.append("")
        lines.append("For the reviewer:")
        lines.append("")
        lines.extend(f"- {clean(note, 400)}" for note in result["notes"])
    if details.get("warnings"):
        lines.append("")
        lines.append("Warnings from Scarlett's checker:")
        lines.append("")
        lines.extend(f"- {clean(line, 600)}" for line in details["warnings"])
    return "\n".join(lines) + "\n"
