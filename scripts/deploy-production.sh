#!/usr/bin/env bash
set -euo pipefail
set +x
cd "$(dirname "$0")/.."

# shellcheck source=scripts/load-settings.sh
source scripts/load-settings.sh

load_release() {
	local image
	image=$(bash scripts/release-image.sh)
	[[ -z ${MCP_RELEASE_IMAGE:-} || $MCP_RELEASE_IMAGE == "$image" ]] ||
		fail 'MCP_RELEASE_IMAGE conflicts with the published release for HEAD.'
	export MCP_RELEASE_IMAGE="$image"
}

provision() {
	local id DIGITALOCEAN_ACCESS_TOKEN=${DIGITALOCEAN_ACCESS_TOKEN:-}
	: "${DO_SSH_KEY_ID:?Set the registered key ID}" "${OPERATOR_IPV4:?Set current SSH client IPv4}"
	: "${MCP_ATHLETE_TIMEZONE:?Set athlete time zone}" "${SECRET_VERSION:?Set Docker secret version}"
	[[ ${MCP_CALENDAR_WRITES:-} == true || ${MCP_CALENDAR_WRITES:-} == false ]] ||
		fail 'Explicitly set MCP_CALENDAR_WRITES to true or false for provisioning.'
	[[ $SECRET_VERSION =~ ^[a-zA-Z0-9_-]+$ && ${PROVIDER_KEY_REF:-} == op://* ]] ||
		fail 'Check SECRET_VERSION and PROVIDER_KEY_REF.'
	export MCP_DOMAIN MCP_ATHLETE_TIMEZONE MCP_CALENDAR_WRITES SECRET_VERSION
	if [[ -n ${DO_TOKEN_REF:-} && -z ${DIGITALOCEAN_ACCESS_TOKEN:-} ]]; then
		[[ $DO_TOKEN_REF == op://* ]] || fail 'DO_TOKEN_REF must be a 1Password reference.'
		DIGITALOCEAN_ACCESS_TOKEN=$(op read --no-newline "$DO_TOKEN_REF")
		: "${DIGITALOCEAN_ACCESS_TOKEN:?Empty DigitalOcean token}"
	fi
	if [[ -n $DIGITALOCEAN_ACCESS_TOKEN ]]; then export DIGITALOCEAN_ACCESS_TOKEN; fi
	scripts/provision-production.sh
	id=$(cat "$DEPLOY_STATE/droplet-id")
	ip=$(doctl compute droplet get "$id" --no-header --format PublicIPv4)
	private_ip=$(doctl compute droplet get "$id" --no-header --format PrivateIPv4)
	[[ -z ${DROPLET_IP:-} || $DROPLET_IP == "$ip" ]] || fail 'DROPLET_IP differs from the verified Droplet.'
	echo "Set DROPLET_IP=$ip for routine updates."
}

# Make all mounts before deploying. Validate a new value locally before
# streaming it, so a failed vault read cannot create an empty Swarm secret.
push_secret() {
	local target=$1 ref=$2 remote_name="training_hub_${1}_${SECRET_VERSION}"
	if "${remote[@]}" docker secret inspect --format '{{.ID}}' "$remote_name" >/dev/null 2>&1; then return; fi
	local value
	value=$(op read --no-newline "$ref")
	[[ -n $value ]] || fail 'Empty secret. Check the 1Password reference.'
	if [[ $target == provider_session_key ]]; then
		printf '%s' "$value" | python3 -c 'import base64,sys; assert len(base64.b64decode(sys.stdin.buffer.read(), validate=True)) == 32'
	fi
	printf '%s' "$value" | "${remote[@]}" docker secret create "$remote_name" - >/dev/null
}

install_stack() {
	"${remote[@]}" cloud-init status --wait >/dev/null
	"${remote[@]}" bash -s -- "$private_ip" <deploy/bootstrap.sh
	# Keep the template off stdin so SSH cannot consume the next secret reference.
	while IFS='=' read -r name ref <&3; do
		[[ $ref == op://* ]] || continue
		lower=$(tr '[:upper:]' '[:lower:]' <<<"$name")
		push_secret "$lower" "$ref"
	done 3<.env.template
	push_secret provider_session_key "$PROVIDER_KEY_REF"
	docker stack config -c deploy/stack.yaml | "${remote[@]}" docker stack deploy --detach=true --resolve-image always --compose-file - training_hub
}

[[ $# == 0 || ($# == 1 && $1 == --provision) ]] || fail 'Usage: scripts/deploy-production.sh [--provision]'
load_settings production "$@"
load_release
export DEPLOY_STATE="${DEPLOY_STATE:-$HOME/Library/Application Support/training-hub-mcp/production-deploy}"
[[ $DEPLOY_STATE == /* ]] || fail 'DEPLOY_STATE must be an absolute path.'
[[ ${MCP_DOMAIN:-} =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ && $MCP_DOMAIN == *.* ]] ||
	fail 'Set MCP_DOMAIN in .env.production.template.'
if [[ $# == 1 ]]; then
	provision
else
	ip=${DROPLET_IP:?Set DROPLET_IP in .env.production.template for the existing service}
fi
[[ $ip =~ ^[0-9]+(\.[0-9]+){3}$ ]] || fail 'Expected a Droplet IPv4 address.'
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

if [[ $# == 1 ]]; then
	install_stack
else
	# Never fall back to provisioning on SSH, service or image errors.
	"${remote[@]}" bash -s -- "$MCP_RELEASE_IMAGE" "$MCP_DOMAIN" <<'UPDATE'
set -euo pipefail
service=training_hub_hub
docker service inspect --format '{{range .Spec.TaskTemplate.ContainerSpec.Env}}{{println .}}{{end}}' "$service" |
	grep -Fx "MCP_PUBLIC_URL=https://$2" >/dev/null || {
	echo 'Expected production service and domain were not found.' >&2
	exit 1
}
current=$(docker service inspect --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}' "$service")
if [[ $current != "$1" ]]; then
	docker service update --detach=true --image "$1" "$service"
fi
UPDATE
fi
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
if [[ $# == 1 ]]; then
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
fi
curl --fail --silent --show-error --retry 12 --retry-all-errors --max-time 10 "https://$MCP_DOMAIN/.well-known/oauth-authorization-server" |
	jq -e --arg origin "https://$MCP_DOMAIN" '(.issuer|rtrimstr("/"))==$origin and .authorization_endpoint==($origin+"/authorize")' >/dev/null
challenge=$(curl -sS -o /dev/null --max-time 10 -w '%{http_code}' -X POST "https://$MCP_DOMAIN/mcp")
[[ $challenge == 401 ]] || fail 'Expected HTTP 401 for an unauthenticated MCP request.'
echo 'Production discovery and OAuth challenge passed.'
