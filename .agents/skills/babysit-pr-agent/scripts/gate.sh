#!/bin/sh
# Exit 0 when babysit should run: a same-repo open PR is conflicted, or has a
# concluded check failure and no in-progress/queued CI on the current head.
# Exit 1 when none. When eligible fix targets exist, print their numbers
# (one per line). agent-orc treats only the exit code as the gate.
set -eu

json=$(
  gh pr list --state open --limit 50 \
    --json number,isCrossRepository,mergeable,mergeStateStatus,statusCheckRollup
)

nums=$(
  printf '%s\n' "$json" | jq -r '
    def active:
      (.status == "IN_PROGRESS" or .status == "QUEUED" or .status == "PENDING"
       or .state == "PENDING" or .state == "IN_PROGRESS");
    def failed:
      (.conclusion == "FAILURE"
       or .conclusion == "TIMED_OUT"
       or .conclusion == "STARTUP_FAILURE"
       or .state == "FAILURE"
       or .state == "ERROR");
    map(select(.isCrossRepository == false) | select(
      .mergeable == "CONFLICTING"
      or .mergeStateStatus == "DIRTY"
      or (
        any(.statusCheckRollup[]?; failed)
        and (any(.statusCheckRollup[]?; active) | not)
      )
    )) | .[].number
  '
)

if [ -n "$nums" ]; then
  printf '%s\n' "$nums"
  exit 0
fi

exit 1
