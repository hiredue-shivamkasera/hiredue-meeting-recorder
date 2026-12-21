#!/usr/bin/env bash
# Weekly check (.github/workflows/attendee-upstream.yml): has Attendee upstream changed its Google Meet code since the commit in ATTENDEE_COMMIT? Opens or updates one GitHub issue listing those commits, and closes it when nothing is pending.
# Local run: scripts/attendee-upstream.sh --dry-run prints the issue body and the action it would take, and writes nothing. Needs gh (signed in, or GH_TOKEN) and jq.
# Meet code means: anything under bots/google_meet_bot_adapter/ and bots/web_bot_adapter/ (the shared browser bot Meet runs on), plus any changed file whose path names Meet: google_meet, googlemeet, or "meet" outside the word "meeting" (bots/meeting_url_utils.py and the many *meeting* files are about every platform).
set -euo pipefail

UPSTREAM=${UPSTREAM:-attendee-labs/attendee}
UPSTREAM_BRANCH=${UPSTREAM_BRANCH:-main}
TITLE="Attendee upstream has Google Meet changes since our pin"
LABEL=attendee-upstream
MEET_DIRS=(bots/google_meet_bot_adapter bots/web_bot_adapter)

# Reads changed file paths (one per line) and prints those that count as Meet code.
meet_files() {
  grep -Ei '^bots/google_meet_bot_adapter/|^bots/web_bot_adapter/|google_?meet|meet' | while IFS= read -r f; do
    lower=$(printf '%s' "$f" | tr '[:upper:]' '[:lower:]')
    case "$lower" in
      bots/google_meet_bot_adapter/*|bots/web_bot_adapter/*|*google_meet*|*googlemeet*) printf '%s\n' "$f" ;;
      *) [[ "${lower//meeting/}" == *meet* ]] && printf '%s\n' "$f" ;;
    esac
  done || true
}

# Reads one JSON object per line ({sha, date, message, url, files: [...]}) for the pending commits, oldest first, and prints the issue body. Arguments: pin, upstream branch, commits ahead in all.
render_body() {
  local pin=$1 branch=$2 ahead=$3
  local commits
  commits=$(jq -s 'sort_by(.date)')
  local n
  n=$(jq 'length' <<<"$commits")
  printf 'Our pin is `%s` (the `ATTENDEE_COMMIT` file). Upstream `%s` is %s commit(s) ahead; **%s** of them touch Google Meet code:\n\n' "${pin:0:12}" "$branch" "$ahead" "$n"
  jq -r '.[] | "- [`\(.sha[0:7])`](\(.url)) \(.date[0:10]) \(.message | split("\n")[0] | gsub("\\|"; "/"))" + (if (.files | length) > 0 then "\n  " + (.files | map("`" + . + "`") | join(", ")) else "" end)' <<<"$commits"
  cat <<'EOF'

Google Meet changes its page without notice, and a pinned Attendee that does not know the new page joins calls but never records (October to November 2026: 30 days of lost recordings). Read the commits above and bump when one of them fixes or prepares for a Meet change:

1. Pick the upstream commit to move to and put its full SHA in `ATTENDEE_COMMIT`.
2. Check our patches still apply: in a clone of attendee at that commit, `git apply --check --recount ../hiredue-meeting-recorder/patches/*.patch`. Fix or drop any that fail (`scripts/deploy.sh` stops on a patch that does not apply).
3. Deploy on the VM outside meeting hours (`scripts/deploy.sh`).
4. On Health, press **Run check now** in the Daily Meet check row and wait for it to pass.

This issue is updated every Monday by `.github/workflows/attendee-upstream.yml` and closed by it once nothing is pending.
EOF
}

main() {
  local dry=0
  [[ "${1:-}" == "--dry-run" ]] && dry=1
  local root pin repo
  root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
  pin=$(tr -d '[:space:]' <"$root/ATTENDEE_COMMIT")
  repo=${GITHUB_REPOSITORY:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}

  tmp=$(mktemp -d)  # global on purpose: the EXIT trap runs after main returns
  trap 'rm -rf "$tmp"' EXIT
  gh api --paginate "repos/$UPSTREAM/compare/$pin...$UPSTREAM_BRANCH?per_page=100" --jq '.commits[].sha' >"$tmp/ahead"
  gh api --paginate "repos/$UPSTREAM/compare/$pin...$UPSTREAM_BRANCH?per_page=100" --jq '.files[]?.filename' | sort -u >"$tmp/files"
  local ahead
  ahead=$(sort -u "$tmp/ahead" | wc -l | tr -d ' ')

  # Commits touching each Meet path, kept when they are ahead of the pin. The two directories are asked for directly, because the compare answer lists at most 300 changed files.
  { printf '%s\n' "${MEET_DIRS[@]}"; meet_files <"$tmp/files"; } | sort -u >"$tmp/paths"
  : >"$tmp/hits"
  while IFS= read -r path; do
    [[ -z "$path" ]] && continue
    gh api "repos/$UPSTREAM/commits?sha=$UPSTREAM_BRANCH&path=$path&per_page=100" --jq '.[].sha' | grep -Fxf "$tmp/ahead" | sed "s|$| $path|" >>"$tmp/hits" || true
  done <"$tmp/paths"

  : >"$tmp/commits"
  for sha in $(cut -d' ' -f1 "$tmp/hits" | sort -u); do
    gh api "repos/$UPSTREAM/commits/$sha" --jq "{sha, date: .commit.committer.date, message: .commit.message, url: .html_url, files: ([.files[]?.filename] | map(select(test(\"google_meet|googlemeet|^bots/web_bot_adapter/\"; \"i\") or (gsub(\"meeting\"; \"\"; \"i\") | test(\"meet\"; \"i\")))))}" >>"$tmp/commits"
  done

  local count existing
  count=$(grep -c . "$tmp/commits" || true)
  existing=$(gh issue list --repo "$repo" --state open --label "$LABEL" --json number,title --jq ".[] | select(.title == \"$TITLE\") | .number" 2>/dev/null | head -n1 || true)

  if [[ "$count" -eq 0 ]]; then
    echo "Nothing touching Google Meet code since ${pin:0:12} ($ahead commit(s) ahead)."
    if [[ -n "$existing" ]]; then
      if ((dry)); then echo "[dry run] would close issue #$existing"; else gh issue close "$existing" --repo "$repo" --comment "Nothing upstream touches Google Meet code since our pin \`${pin:0:12}\` any more. Closing."; fi
    fi
    return 0
  fi

  render_body "$pin" "$UPSTREAM_BRANCH" "$ahead" <"$tmp/commits" >"$tmp/body.md"
  if ((dry)); then
    cat "$tmp/body.md"
    echo "[dry run] would ${existing:+update issue #$existing}${existing:-open a new issue} in $repo"
    return 0
  fi
  gh label create "$LABEL" --repo "$repo" --color FBCA04 --description "Attendee upstream changes to review before bumping ATTENDEE_COMMIT" 2>/dev/null || true
  if [[ -n "$existing" ]]; then
    gh issue edit "$existing" --repo "$repo" --body-file "$tmp/body.md"
    echo "Updated issue #$existing: $count commit(s)."
  else
    gh issue create --repo "$repo" --title "$TITLE" --label "$LABEL" --body-file "$tmp/body.md"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
