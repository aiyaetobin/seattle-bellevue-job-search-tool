#!/usr/bin/env bash
# Workday checker: fetch only the Workday sources, alert on new jobs, and push the results
# (state/workday.json) to GitHub so the main jobwatch run lists them and avoids duplicate alerts.
# Started every 15 minutes by the systemd timer that server/setup.sh installs.
set -uo pipefail
cd "$(dirname "$0")/.."

git pull -q --rebase --autostash || echo "warning: git pull failed; using the local copy" >&2

python3 jobwatch.py --only-types workday --no-rotate --state state/workday.json \
    --extra-state state/seen.json --state-only

git add state/workday.json
if ! git diff --cached --quiet; then
  git commit -q -m "workday checker: update state"
  for i in 1 2 3; do
    if git pull -q --rebase && git push -q; then exit 0; fi
    sleep $((i * 10))
  done
  echo "warning: could not push state/workday.json to GitHub" >&2
  exit 1
fi
