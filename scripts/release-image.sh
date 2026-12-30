#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
repo=sboagy/training-hub-mcp

# Publish already watched its own run. A fresh checkout needs the latest
# run for exactly HEAD on main, even if another commit has since shipped.
if [[ $# == 1 ]]; then
	run_id=$1
else
	revision=$(git rev-parse HEAD)
	[[ $revision =~ ^[a-f0-9]{40}$ ]] || exit 1
	run_id=$(gh run list --repo "$repo" --branch main --workflow release.yml \
		--commit "$revision" --limit 1 --json databaseId,conclusion,headSha |
		jq -er --arg sha "$revision" '.[0] | select(.headSha == $sha and .conclusion == "success") | .databaseId') || {
			echo 'Could not confirm a successful release for HEAD. Check GitHub Actions.' >&2
			exit 1
		}
fi
[[ $run_id =~ ^[0-9]+$ ]] || exit 1
image=$(gh run view "$run_id" --repo "$repo" --log | awk '
    /MCP_RELEASE_IMAGE=ghcr[.]io/ {
        sub(/^.*MCP_RELEASE_IMAGE=/, "")
        sub(/\r$/, "")
        print
    }' | sort -u)
[[ $image =~ ^ghcr\.io/sboagy/training-hub-mcp@sha256:[a-f0-9]{64}$ ]] || {
	echo 'Expected exactly one Training Hub image digest in the release log.' >&2
	exit 1
}
echo "$image"
