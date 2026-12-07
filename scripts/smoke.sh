#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
scratch=$(mktemp -d)
export MCP_SMOKE_PUBLIC_KEY="$scratch/issuer.pem"
export MCP_SMOKE_PORT="${MCP_SMOKE_PORT:-8000}"
project="training-hub-smoke-$$"
compose=(docker compose --project-name "$project")
start=(up --build -d)
if [[ -n ${MCP_SMOKE_IMAGE:-} ]]; then
	cat >"$scratch/image.yaml" <<'YAML'
services:
  hub:
    image: ${MCP_SMOKE_IMAGE:?}
YAML
	compose+=(-f compose.yaml -f "$scratch/image.yaml")
	start=(up --no-build --pull never -d)
fi
cleanup() {
	"${compose[@]}" down --volumes --remove-orphans --rmi local
	rm -rf -- "$scratch"
}
trap cleanup EXIT
uv run --locked python tests/smoke/client.py issue "$scratch"
"${compose[@]}" "${start[@]}"
origin="http://127.0.0.1:$MCP_SMOKE_PORT"
probe() {
	for ((i = 0; i < 60; i++)); do
		if [[ $(curl -s -X POST --max-time 2 -o /dev/null -w '%{http_code}' "$origin/mcp") == 401 ]]; then
			uv run --locked python tests/smoke/client.py probe "$origin" "$scratch/token"
			return
		fi
		sleep 1
	done
	echo 'MCP endpoint did not become ready within the deadline.' >&2
	return 1
}
probe
"${compose[@]}" restart hub
probe
"${compose[@]}" logs --no-color hub >"$scratch/service.log"
if grep -Fq 'synthetic-secret-marker' "$scratch/service.log"; then
	echo 'Service logs contained a private input.' >&2
	exit 1
fi
