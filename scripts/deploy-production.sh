#!/usr/bin/env bash
set -euo pipefail
set +x
cd "$(dirname "$0")/.."
: "${MCP_DOMAIN:?Set the hostname}" "${DEPLOY_STATE:?Set private local operator directory}"
: "${MCP_RELEASE_IMAGE:?Set the published image with sha256 digest}"
: "${MCP_ATHLETE_TIMEZONE:?Set athlete time zone}" "${SECRET_VERSION:?Set Docker secret version}"
: "${PROVIDER_KEY_REF:?Set the 1Password reference for the provider wrapping key}"
[[ $MCP_RELEASE_IMAGE =~ ^[a-z0-9./:_-]+@sha256:[a-f0-9]{64}$ ]]
[[ $MCP_DOMAIN =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ && $MCP_DOMAIN == *.* ]]
[[ $SECRET_VERSION =~ ^[a-zA-Z0-9_-]+$ && $PROVIDER_KEY_REF == op://* ]]
export MCP_DOMAIN MCP_RELEASE_IMAGE MCP_ATHLETE_TIMEZONE SECRET_VERSION
scripts/provision-production.sh
id=$(cat "$DEPLOY_STATE/droplet-id")
ip=$(doctl compute droplet get "$id" --no-header --format PublicIPv4)
private_ip=$(doctl compute droplet get "$id" --no-header --format PrivateIPv4)
python3 - "$MCP_DOMAIN" "$ip" <<'DNS'
import socket
import sys

domain, expected = sys.argv[1:]
addresses = {entry[4][0] for entry in socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)}
if addresses != {expected}:
    sys.exit("Set the hostname's DNS to the selected Droplet before deploying HTTPS.")
DNS
[[ -s $DEPLOY_STATE/known_hosts ]] || {
	echo "Verify the Droplet's SSH host key in the DigitalOcean console and save the verified entry in $DEPLOY_STATE/known_hosts."; exit 1
}
remote=(ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=\"$DEPLOY_STATE/known_hosts\"" "root@$ip")
"${remote[@]}" cloud-init status --wait >/dev/null
"${remote[@]}" bash -s -- "$private_ip" <deploy/bootstrap.sh
# Make all mounts before deploying. Validate a new value locally before
# streaming it, so a failed vault read cannot create an empty Swarm secret.
push_secret() {
	local target=$1 ref=$2 remote_name="training_hub_${1}_${SECRET_VERSION}"
	if "${remote[@]}" docker secret inspect --format '{{.ID}}' "$remote_name" >/dev/null 2>&1; then return; fi
	local value
	value=$(op read --no-newline "$ref")
	[[ -n $value ]]
	if [[ $target == provider_session_key ]]; then
		printf '%s' "$value" | python3 -c 'import base64,sys; assert len(base64.b64decode(sys.stdin.buffer.read(), validate=True)) == 32'
	fi
	printf '%s' "$value" | "${remote[@]}" docker secret create "$remote_name" - >/dev/null
}
# Keep the template off stdin so SSH cannot consume the next secret reference.
while IFS='=' read -r name ref <&3; do
	[[ $ref == op://* ]] || continue
	lower=$(tr '[:upper:]' '[:lower:]' <<<"$name")
	push_secret "$lower" "$ref"
done 3<.env.template
push_secret provider_session_key "$PROVIDER_KEY_REF"
docker stack config -c deploy/stack.yaml | "${remote[@]}" docker stack deploy --detach=true --resolve-image always --compose-file - training_hub
"${remote[@]}" bash -s -- "$MCP_RELEASE_IMAGE" <<'VERIFY'
set -euo pipefail
for ((attempt = 0; attempt < 90; attempt++)); do
	state=$(docker service inspect --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' training_hub_hub)
	case "$state" in paused | rollback*) echo "Service update status: $state" >&2; exit 1 ;; esac
	container=$(docker ps --filter label=com.docker.swarm.service.name=training_hub_hub --filter health=healthy --quiet)
	if [[ -n $container && $state != updating ]] && [[ $(docker inspect --format '{{.Config.Image}}' "$container") == "$1" ]]; then
		exit 0
	fi
	sleep 3
done
echo 'The requested image failed to become healthy within the deployment window.' >&2
exit 1
VERIFY
# Stage and validate before making a persistent config active.
sed "s/{\$MCP_DOMAIN}/$MCP_DOMAIN/g" deploy/Caddyfile |
	"${remote[@]}" 'cat > /etc/training-hub-mcp/Caddyfile'
"${remote[@]}" bash -s <<'CADDY'
set -euo pipefail
caddy validate --adapter caddyfile --config /etc/training-hub-mcp/Caddyfile
install -m 0644 /etc/training-hub-mcp/Caddyfile /etc/caddy/Caddyfile
systemctl enable --now caddy
systemctl reload caddy
CADDY
curl --fail --silent --show-error --retry 12 --retry-all-errors --max-time 10 "https://$MCP_DOMAIN/.well-known/oauth-authorization-server" |
	jq -e --arg origin "https://$MCP_DOMAIN" '(.issuer|rtrimstr("/"))==$origin and .authorization_endpoint==($origin+"/authorize")' >/dev/null
[[ $(curl -sS -o /dev/null --max-time 10 -w '%{http_code}' -X POST "https://$MCP_DOMAIN/mcp") == 401 ]]
echo 'Production discovery and OAuth challenge passed.'
