#!/bin/sh
# Exit 0 when an open GitHub issue has label todo and is not already
# referenced by an open same-repo PR (print numbers).
# Exit 1 when none — agent-orc skips the continuous tick.
set -eu

issues_json=$(gh issue list --label todo --state open --limit 50 --json number)
prs_json=$(gh pr list --state open --limit 50 --json isCrossRepository,title,body)

nums=$(
  jq -rn --argjson issues "$issues_json" --argjson prs "$prs_json" '
    def ref_nums:
      [ $prs[]
        | select(.isCrossRepository == false)
        | ((.title // "") + "\n" + (.body // ""))
        | scan("(?i)(?:refs|part of|links)\\s+#([0-9]+)")[0]
        | tonumber
      ] | unique;
    (ref_nums) as $busy
    | $issues[]
    | select((.number as $n | $busy | index($n)) | not)
    | .number
  '
)

if [ -n "$nums" ]; then
  printf '%s\n' "$nums"
  exit 0
fi

exit 1
