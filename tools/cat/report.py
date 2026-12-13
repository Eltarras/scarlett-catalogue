"""report.md: what the maker and the reviewer read on the issue. Every value from the submission goes through clean()."""
from .common import clean, problem_count

END = "Edit this issue and attach the fixed file; the checks run again."
CHECK_ONLY_PASSED = "Everything passed. Untick 'Only check it' and tick the boxes under Confirm to submit it."


def _plural(count, word):
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def render(result, details):
    """
    result: the result.json dictionary (its free text already cleaned).
    details: {"changes", "left_out" [(path, why)], "warnings" [lines]} from prepare.
    """
    lines = []
    if not result["ok"]:
        problems = result["problems"]
        lines.append(f"The checks found {problem_count(len(problems))}.")
        lines.append("")
        lines.extend(f"- {clean(problem, 600)}" for problem in problems)
        lines.append("")
        lines.append(END)
        return "\n".join(lines) + "\n"

    if result["check_only"]:
        lines.append(CHECK_ONLY_PASSED)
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
