#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
revision=$(git rev-parse HEAD)
[[ -z $(git status --porcelain) && $(git ls-remote origin refs/heads/main | cut -f1) == "$revision" ]] || {
	echo 'Publish from the clean, approved commit on origin/main.' >&2
	exit 1
}
run_url=$(gh workflow run release.yml --ref main -f "revision=$revision")
echo "$run_url"
[[ $run_url =~ /actions/runs/([0-9]+) ]] || {
	echo 'Workflow dispatched. Check the Publish application image run in Actions.' >&2
	exit 1
}
run_id=${BASH_REMATCH[1]}
gh run watch "$run_id" --interval 15 --compact --exit-status
gh run view "$run_id" --log | awk '/MCP_RELEASE_IMAGE=ghcr[.]io/ {sub(/^.*MCP_RELEASE_IMAGE=/, "MCP_RELEASE_IMAGE="); print}'
