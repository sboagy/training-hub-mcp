#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
revision=$(git rev-parse HEAD)
changes=$(git status --porcelain)
[[ -z $changes && $(git ls-remote origin refs/heads/main | cut -f1) == "$revision" ]] || {
	echo 'Publish from the clean, approved commit on origin/main.' >&2
	exit 1
}
run_url=$(gh workflow run release.yml --repo sboagy/training-hub-mcp --ref main -f "revision=$revision")
echo "$run_url"
[[ $run_url =~ /actions/runs/([0-9]+) ]] || {
	echo 'Workflow dispatched. Check the Publish application image run in Actions.' >&2
	exit 1
}
run_id=${BASH_REMATCH[1]}

# A newly dispatched run can briefly return 404. Keep progress on stdout
# via fd 3 and capture only the watch diagnostic. Never repeat the dispatch.
watch_release() {
	local delay diagnostic status
	for delay in 2 4 8 16 0; do
		if diagnostic=$(gh run watch "$run_id" --repo sboagy/training-hub-mcp \
			--interval 15 --compact --exit-status 2>&1 >&3); then
			if [[ -n $diagnostic ]]; then echo "$diagnostic" >&2; fi
			return 0
		else
			status=$?
		fi
		if [[ $diagnostic != *'failed to get run: HTTP 404:'* || $delay == 0 ]]; then
			echo "$diagnostic" >&2
			echo "Check $run_url before publishing again." >&2
			return "$status"
		fi
		echo "Run $run_id is not visible yet. Retrying in ${delay}s." >&2
		sleep "$delay"
	done
}
watch_release 3>&1
image=$(bash scripts/release-image.sh "$run_id")
echo "MCP_RELEASE_IMAGE=$image"
