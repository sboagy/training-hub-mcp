#!/usr/bin/env bash
set -euo pipefail
set +x

if [[ $# -lt 1 || $# -gt 2 || $1 != op://*/* ]]; then
	echo 'Usage: scripts/garmin-login-docker.sh "op://VAULT/GARMIN-LOGIN-ITEM" [root@droplet]' >&2
	exit 2
fi
cd "$(dirname "$0")/.."
item=${1%/}
if [[ $# == 2 ]]; then
	droplet=$2
	if [[ ! $droplet =~ ^[[:alnum:]][[:alnum:]@._-]*$ ]]; then
		echo 'Expected an SSH host or user@host.' >&2
		exit 2
	fi
	compose=(docker --host "ssh://$droplet" compose -f compose.garmin-login.yaml)
	export GARMIN_LOGIN_IMAGE=training-hub-mcp:garmin-test-amd64
	expected=$(ssh "$droplet" cat /etc/training-hub-mcp/garmin-test-image)
	actual=$(docker --host "ssh://$droplet" image inspect --format '{{.Id}}' "$GARMIN_LOGIN_IMAGE")
	if [[ "GARMIN_TEST_IMAGE=$actual" != "$expected" ]]; then
		echo 'Load the tested image on the droplet before logging in.' >&2
		exit 1
	fi
	export LOGIN_UID=65532 LOGIN_GID=65532 GARMIN_TOKENSTORE=/var/lib/training-hub-mcp/garmin
else
	compose=(docker compose -f compose.garmin-login.yaml)
	LOGIN_UID=$(id -u)
	LOGIN_GID=$(id -g)
	export LOGIN_UID LOGIN_GID
	export GARMIN_TOKENSTORE="${GARMIN_TOKENSTORE:-$HOME/Library/Application Support/training-hub-mcp/garmin}"
	umask 077
	mkdir -p "$GARMIN_TOKENSTORE"
	"${compose[@]}" build login
fi

if [[ -x /usr/bin/afplay ]]; then
	/usr/bin/afplay /System/Library/Sounds/Glass.aiff || printf '\a' >/dev/tty
else
	printf '\a' >/dev/tty
fi
export GARMIN_LOGIN_USERNAME="$item/username"
export GARMIN_LOGIN_PASSWORD="$item/password"
# Preserve the operator's terminal for a Garmin MFA challenge through op run.
exec op run -- sh -c 'exec "$@" </dev/tty >/dev/tty 2>&1' sh "${compose[@]}" run --rm --pull never login
