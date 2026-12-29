#!/usr/bin/env bash
set -euo pipefail

issue_repo="zccrs/anifin-meta"
source_repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
source_name="${source_repo#*/}"
result="${CI_RESULT:-unknown}"
log_file="${CI_LOG_FILE:-}"
run_url="${GITHUB_SERVER_URL:-https://github.com}/${source_repo}/actions/runs/${GITHUB_RUN_ID:-unknown}"

error_found=false
summary=""
if [[ -n "$log_file" && -f "$log_file" ]]; then
  if grep -q '::error::' "$log_file"; then
    error_found=true
  fi
  summary="$(grep -E '::error::|Traceback|Error:' "$log_file" | tail -n 30 | head -c 8000 || true)"
fi

if [[ "$result" == "success" && "$error_found" != true ]]; then
  echo "CI succeeded; leaving any open ci-failure issue for Alma's poller."
  exit 0
fi

if [[ -z "${GH_TOKEN:-}" ]]; then
  echo "::warning::META_SYNC_TOKEN is unset; CI failure could not be reported to ${issue_repo}."
  exit 0
fi

if [[ -z "$summary" ]]; then
  summary="Metadata CI job result: ${result}. No ::error:: line was captured; inspect the run for setup/action failures."
fi

marker="<!-- anifin-ci-source:${source_repo} -->"
title="CI failure: ${source_name}"
body="$(cat <<EOF_BODY
${marker}
## Metadata CI failure

- Repository: \`${source_repo}\`
- Result: \`${result}\`
- Run: ${run_url}

### Error summary

\`\`\`text
${summary}
\`\`\`
EOF_BODY
)"

if ! gh api "repos/${issue_repo}/labels/ci-failure" >/dev/null 2>&1; then
  gh api "repos/${issue_repo}/labels" --method POST \
    -f name=ci-failure -f color=f85149 \
    -f description='Metadata CI failures awaiting repair' >/dev/null
fi

existing="$(gh api --method GET \
  "repos/${issue_repo}/issues?state=open&labels=ci-failure&per_page=100" \
  | jq -r --arg marker "$marker" \
    '[.[] | select(.pull_request == null) | select((.body // "") | contains($marker)) | .number][0] // empty')"

if [[ -n "$existing" ]]; then
  gh api "repos/${issue_repo}/issues/${existing}/comments" --method POST -f body="$body" >/dev/null
  echo "Updated ${issue_repo}#${existing} with this CI run."
else
  payload="$(jq -n --arg title "$title" --arg body "$body" \
    '{title: $title, body: $body, labels: ["ci-failure"]}')"
  issue_url="$(printf '%s' "$payload" | gh api "repos/${issue_repo}/issues" \
    --method POST --input - --jq .html_url)"
  echo "Created ${issue_url}."
fi
