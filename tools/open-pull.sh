#!/usr/bin/env bash
# Puts one submission's checked files on its branch, opens or updates the pull request for it, sets the commit status
# and writes the answer. The "Open the pull request" steps of .github/workflows/upload.yml and intake.yml run it in a
# checkout of main where `catalogue.py apply` has just written the files. Values from the submission reach a command
# line only as quoted variables.
#
# Environment:
#   BRANCH, KIND, ID, VERSION   what apply gave out, already checked by it
#   TAKEN                       the answer's text when another account's submission holds the branch
#   BASE_COMMIT                 the commit of main the checks ran against (the run's GITHUB_SHA)
#   FOOTER                      the last lines of the pull request's text: where the submission came from
#   GH_REPO                     owner/name, for gh and the screenshot links; GH_TOKEN is gh's own
#   RUNNER_TEMP                 holds said/report.clean.md and answer.json.base; answer.json and pr.md are written there
#   GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID   the run the commit status links to
#
# Ends with exit code 0 and answer.json written, or with another exit code and no answer.json, so that the
# workflow tells the maker the run failed.
set -euo pipefail

case "$KIND" in theme) title="Theme: $ID $VERSION" ;; plugin) title="Plugin: $ID $VERSION" ;; *) exit 1 ;; esac
[[ "$BASE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "BASE_COMMIT isn't a full commit hash."; exit 1; }
folder="${KIND}s/$ID"
report="$RUNNER_TEMP/said/report.clean.md"
answer="$RUNNER_TEMP/answer.json"
ref="refs/heads/$BRANCH"
IN_FLIGHT_SECONDS=900

# The commit the branch has on origin now, or nothing when there is no such branch.
remote_tip() {
  git ls-remote origin "$ref" | awk -v ref="$ref" '$2 == ref { print $1 }'
}

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
ours="$(jq -c '[.owners[]? | {github, discord}]' "$folder/entry.json")"
commit=""
attempt=0

# No concurrency group keeps two runs for the same branch apart: GitHub cancels the waiting run of a group when a
# third one arrives, which would leave an upload unanswered. The push is a compare-and-swap instead. Each attempt
# reads the branch, decides by the rule below, and pushes with a lease on exactly what it read: an empty lease when
# the branch didn't exist, so the push fails if anyone made it in between. When the branch moved, it starts again,
# three attempts in all.
while :; do
  attempt=$((attempt + 1))
  lease=""
  tip="$(remote_tip)"   # a failure to read the branch ends the run
  if [ -n "$tip" ]; then
    if ! git fetch --quiet --no-tags origin "$ref"; then
      # Deleted between the two reads: counts as a branch that moved.
      [ "$attempt" -lt 3 ] || { echo "The branch kept changing while this run read it."; exit 1; }
      continue
    fi
    lease="$(git rev-parse FETCH_HEAD)"
    # Another maker's submission for this ID and version may still be waiting: never write over it. Theirs holds
    # the branch while its pull request is open, and also while the branch is younger than IN_FLIGHT_SECONDS: a run
    # pushes first and opens its pull request a moment later, and in that moment the branch has none yet. An older
    # branch with no open pull request is left over from a closed one and may be replaced. The branch's age is its
    # commit's own time, which the run that pushed it set.
    theirs="$(git show "$lease:$folder/entry.json" 2>/dev/null | jq -c '[.owners[]? | {github, discord}]' 2>/dev/null || true)"
    if [ -n "$theirs" ] && [ "$theirs" != "$ours" ]; then
      held=no
      if [ "$(gh pr list --head "$BRANCH" --state open --json number --jq length)" != "0" ]; then
        held=yes
      else
        made="$(git show -s --format=%ct "$lease")"
        [[ "$made" =~ ^[0-9]+$ ]] && [ $(( $(date +%s) - made )) -lt "$IN_FLIGHT_SECONDS" ] && held=yes
      fi
      if [ "$held" = yes ]; then
        jq --arg entry "$ID" --arg version "$VERSION" --arg report "$TAKEN" \
          '. + {ok: false, check_only: false, entry: $entry, version: $version, pull: null, failed: false, report: $report}' \
          "$answer.base" > "$answer"
        exit 0
      fi
    fi
  fi

  if [ -z "$commit" ]; then
    git checkout --quiet -B "$BRANCH"
    git add --all -- "$folder"
    if git diff --cached --quiet; then
      jq --arg entry "$ID" --arg version "$VERSION" \
        '. + {ok: false, check_only: false, entry: $entry, version: $version, pull: null, failed: false,
              report: "This is the same as what the catalogue already has, so there is nothing to add."}' \
        "$answer.base" > "$answer"
      exit 0
    fi
    git commit --quiet -m "$title"
    commit="$(git rev-parse HEAD)"
  fi

  if git push --quiet --force-with-lease="$ref:$lease" origin "$commit:$ref"; then
    break
  fi
  tip="$(remote_tip)"
  if [ "$tip" = "$lease" ]; then
    echo "The push failed and the branch is as it was, so this isn't a race."
    exit 1
  fi
  [ "$attempt" -lt 3 ] || { echo "The branch kept changing while this run pushed."; exit 1; }
  echo "The branch changed while this run pushed. Reading it again."
done

body="$RUNNER_TEMP/pr.md"
{
  cat "$report"
  printf '\n\n'
  for shot in "$folder"/shots/[1-5].webp; do
    [ -f "$shot" ] && printf '<img src="https://raw.githubusercontent.com/%s/%s/%s" width="420">\n' "$GH_REPO" "$commit" "$shot"
  done
  printf '\n%s\n' "$FOOTER"
} > "$body"

if [ "$(gh pr list --head "$BRANCH" --state open --json number --jq length)" = "0" ]; then
  gh pr create --base main --head "$BRANCH" --title "$title" --body-file "$body"
else
  gh pr edit "$BRANCH" --title "$title" --body-file "$body"
fi
url="$(gh pr view "$BRANCH" --json url --jq .url)"
# The Check workflow's run for a pull request opened with this token waits for approval, so the pull request says
# here that the checks passed, and against which commit of main. A failure here doesn't undo the pull request.
gh api --silent "repos/$GH_REPO/statuses/$commit" -f state=success -f context="Catalogue checks" \
  -f description="Passed in the intake run, against main at ${BASE_COMMIT:0:9}" \
  -f target_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID" \
  || echo "::warning::The commit status couldn't be set."
jq --arg entry "$ID" --arg version "$VERSION" --arg pull "$url" \
  '. + {ok: true, check_only: false, entry: $entry, version: $version, pull: $pull, failed: false}' \
  "$answer.base" > "$answer"
