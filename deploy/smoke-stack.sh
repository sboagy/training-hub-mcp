#!/usr/bin/env bash
set -euo pipefail
# Run on the verified manager with the stack file and an already loaded image.
cd "$(dirname "$0")"
: "${MCP_RELEASE_IMAGE:?Set the test image}"
if [[ -n $(ss -H -lnt 'sport = :8000') ]]; then
	echo 'Run this rehearsal before starting production on port 8000.' >&2
	exit 1
fi
scratch=$(mktemp -d)
name=phase5_smoke_${scratch##*.}
export SECRET_VERSION=$name MCP_DOMAIN=phase5.example.invalid MCP_ATHLETE_TIMEZONE=UTC
keys=(google_client_id google_client_secret google_owner_sub mcp_proxy_signing_key mcp_storage_encryption_key provider_session_key)
cleanup() {
	docker stack rm --detach=false "$name" >/dev/null 2>&1 || true
	for key in "${keys[@]}"; do
		docker secret rm "training_hub_${key}_$name" >/dev/null 2>&1 || true
	done
	rm -rf -- "$scratch"
}
trap cleanup EXIT
docker stack config -c stack.yaml | sed "s|source: /var/lib/training-hub-mcp|source: $scratch/state|g" >"$scratch/stack.yaml"
grep -Fq "source: $scratch/state" "$scratch/stack.yaml"
grep -Fxq "    image: $MCP_RELEASE_IMAGE" "$scratch/stack.yaml"
install -d -o 65532 -g 65532 -m 0700 "$scratch/state"
for key in "${keys[@]}"; do
	case "$key" in
	mcp_storage_encryption_key) openssl rand -base64 32 | tr '/+' '_-' ;;
	provider_session_key) openssl rand -base64 32 ;;
	*) openssl rand -hex 32 ;;
	esac | tr -d '\n' | docker secret create "training_hub_${key}_$name" - >/dev/null
done
docker stack deploy --detach=true --resolve-image never -c "$scratch/stack.yaml" "$name"
for ((attempt = 0; attempt < 70; attempt++)); do
	container=$(docker ps -q --filter label=com.docker.swarm.service.name="${name}_hub" --filter health=healthy)
	[[ -z $container ]] || break
	sleep 2
done
if [[ -z $container ]]; then
	docker service ps --no-trunc --format '{{.CurrentState}} {{.Error}}' "${name}_hub"
	exit 1
fi
docker exec -i "$container" /app/.venv/bin/python - <<'PY'
import os
from pathlib import Path
from stat import S_IMODE

assert os.getuid() == 65532
secrets = list(Path("/run/secrets").iterdir())
assert len(secrets) == 6 and all(S_IMODE(p.stat().st_mode) == 0o400 for p in secrets)
fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
assert fields["NoNewPrivs"].strip() == "1" and int(fields["CapEff"], 16) == 0
PY
[[ $(ss -H -lnt 'sport = :8000' | awk '{print $4}') == 127.0.0.1:8000 ]]
endpoint=http://127.0.0.1:8000
curl -fsS -H "Host: $MCP_DOMAIN" "$endpoint/.well-known/oauth-authorization-server" |
	python3 -c 'import json, os, sys; assert json.load(sys.stdin)["issuer"].rstrip("/") == "https://" + os.environ["MCP_DOMAIN"]'
[[ $(curl -sS -H "Host: $MCP_DOMAIN" -X POST -o /dev/null -w '%{http_code}' "$endpoint/mcp") == 401 ]]
docker exec "$container" /app/.venv/bin/python -c 'from pathlib import Path; Path("/var/lib/training-hub-mcp/rehearsal").write_text("fixture")'
service=${name}_hub
docker service update --detach=false --env-add TRAINING_HUB_REHEARSAL=updated "$service" >/dev/null
docker service rollback --detach=false "$service" >/dev/null
restored=$(docker ps -q --filter label=com.docker.swarm.service.name="$service" --filter health=healthy)
[[ -n $restored && $container != "$restored" ]]
docker exec "$restored" /app/.venv/bin/python -c 'import os; from pathlib import Path; assert "TRAINING_HUB_REHEARSAL" not in os.environ; assert Path("/var/lib/training-hub-mcp/rehearsal").read_text()=="fixture"'
echo 'Hosted discovery, OAuth challenge, permissions, replacement, rollback and retained state passed.'
