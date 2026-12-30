#!/usr/bin/env bash
set -euo pipefail
set +x
cd "$(dirname "$0")/.."

# shellcheck source=scripts/load-settings.sh
source scripts/load-settings.sh
# shellcheck source=scripts/production-ssh.sh
source scripts/production-ssh.sh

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
	if grep -Fxq "$remote_name" <<<"$3"; then return; fi
	local value
	value=$(op read --no-newline "$ref")
	[[ -n $value ]] || fail 'Empty secret. Check the 1Password reference.'
	if [[ $target == provider_session_key ]]; then
		printf '%s' "$value" | python3 -c 'import base64,sys; assert len(base64.b64decode(sys.stdin.buffer.read(), validate=True)) == 32'
	fi
	printf '%s' "$value" | stream_admin upload docker secret create "$remote_name" -
}

install_stack() {
	local bootstrap installed_secrets
	bootstrap=$(cat deploy/bootstrap.sh)
	run_admin bash -c "cloud-init status --wait || exit 1
$bootstrap" -- "$private_ip"
	installed_secrets=$(stream_admin download docker secret ls --format '{{.Name}}')
	# Keep the template off stdin so SSH cannot consume the next secret reference.
	while IFS='=' read -r name ref <&3; do
		[[ $ref == op://* ]] || continue
		lower=$(tr '[:upper:]' '[:lower:]' <<<"$name")
		push_secret "$lower" "$ref" "$installed_secrets"
	done 3<.env.template
	push_secret provider_session_key "$PROVIDER_KEY_REF" "$installed_secrets"
	docker stack config -c deploy/stack.yaml | stream_admin upload docker stack deploy --detach=true --resolve-image always --compose-file - training_hub
}

[[ $# -le 1 ]] || fail 'Usage: scripts/deploy-production.sh [--check-ssh|--provision]'
case "${1-}" in
'') mode=update ;;
--provision) mode=provision ;;
--check-ssh) mode=check ;;
*) fail 'Usage: scripts/deploy-production.sh [--check-ssh|--provision]' ;;
esac
load_settings production "$@"
if [[ $mode == check ]]; then
	MCP_RELEASE_IMAGE=
else
	load_release
fi
export DEPLOY_STATE="${DEPLOY_STATE:-$HOME/Library/Application Support/training-hub-mcp/production-deploy}"
[[ $DEPLOY_STATE == /* ]] || fail 'DEPLOY_STATE must be an absolute path.'
[[ ${MCP_DOMAIN:-} =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ && $MCP_DOMAIN == *.* ]] ||
	fail 'Set MCP_DOMAIN in .env.production.template.'
if [[ $mode == provision ]]; then
	provision
else
	ip=${DROPLET_IP:?Set DROPLET_IP in .env.production.template for the existing service}
fi
configure_ssh "$ip"
python3 - "$MCP_DOMAIN" "$ip" <<'DNS'
import socket
import sys

domain, expected = sys.argv[1:]
addresses = {entry[4][0] for entry in socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)}
if addresses != {expected}:
    sys.exit("Set the hostname's DNS to the selected Droplet before deploying HTTPS.")
DNS
rollout=$(cat deploy/rollout.sh)
[[ -n $rollout ]] || fail 'Missing rollout script.'
if [[ $mode == provision ]]; then
	start_stream_session
	install_stack
fi
# Send only static script text and validated public arguments on the command
# line. Leave stdin attached to the terminal for the Droplet's sudo prompt.
run_admin bash -c "$rollout" -- "$mode" "$MCP_DOMAIN" "$MCP_RELEASE_IMAGE"
if [[ $mode == check ]]; then exit 0; fi
if [[ $mode == provision ]]; then
	# Stage and validate before making a persistent config active.
	sed "s/{\$MCP_DOMAIN}/$MCP_DOMAIN/g" deploy/Caddyfile |
		stream_admin upload bash -c 'set -euo pipefail
cat > /etc/training-hub-mcp/Caddyfile
caddy validate --adapter caddyfile --config /etc/training-hub-mcp/Caddyfile
install -m 0644 /etc/training-hub-mcp/Caddyfile /etc/caddy/Caddyfile
systemctl enable --now caddy
systemctl reload caddy'
fi
curl --fail --silent --show-error --retry 12 --retry-all-errors --max-time 10 "https://$MCP_DOMAIN/.well-known/oauth-authorization-server" |
	jq -e --arg origin "https://$MCP_DOMAIN" '(.issuer|rtrimstr("/"))==$origin and .authorization_endpoint==($origin+"/authorize")' >/dev/null
challenge=$(curl -sS -o /dev/null --max-time 10 -w '%{http_code}' -X POST "https://$MCP_DOMAIN/mcp")
[[ $challenge == 401 ]] || fail 'Expected HTTP 401 for an unauthenticated MCP request.'
echo 'Production discovery and OAuth challenge passed.'
