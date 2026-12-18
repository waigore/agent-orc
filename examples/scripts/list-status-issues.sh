#!/bin/sh
# List open issues with the given status label, ordered for parallel claims:
# priority (critical, high, then normal/unlabeled), then type
# (defect, task, epic), then earlier Wave N milestone (no Wave N last),
# then issue number. Discovering agents still judge; see workflow-dispatch.md.
# Prints JSON [{"number":N, "sub_issues":[{"number":M,"state":"OPEN"}, ...]}, ...]
# for agent-orc issues.command; agent-orc skips parents with open sub-issues.
# Usage: list-status-issues.sh status:pending-review
set -eu

STATUS_LABEL=${1:?usage: list-status-issues.sh status:LABEL}

if ! command -v jq >/dev/null 2>&1; then
  echo "error: jq is required" >&2
  exit 1
fi

# GitHub caps sub-issues per parent at 100, so first: 100 sees every child.
gh api graphql \
  -H "GraphQL-Features: sub_issues" \
  -F owner='{owner}' -F name='{repo}' -f label="$STATUS_LABEL" \
  -f query='
    query($owner: String!, $name: String!, $label: String!) {
      repository(owner: $owner, name: $name) {
        issues(states: OPEN, labels: [$label], first: 100) {
          nodes {
            number
            labels(first: 50) { nodes { name } }
            milestone { title }
            subIssues(first: 100) { nodes { number state } }
          }
        }
      }
    }' \
  | jq '
      def tier:
        ([.labels.nodes[].name]
         | if any(. == "priority:critical") then 0
           elif any(. == "priority:high") then 1
           else 2 end);
      def kind:
        ([.labels.nodes[].name]
         | if any(. == "type:defect") then 0
           elif any(. == "type:task") then 1
           elif any(. == "type:epic") then 2
           else 3 end);
      def wave:
        (.milestone.title // "") as $t
        | if ($t | test("^Wave [0-9]+")) then
            ($t | capture("^Wave (?<n>[0-9]+)") | .n | tonumber)
          else 1000000 end;
      .data.repository.issues.nodes
      | sort_by(tier, kind, wave, .number)
      | map({number, sub_issues: [.subIssues.nodes[] | {number, state}]})
    '
