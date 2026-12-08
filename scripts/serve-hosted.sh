#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
if [[ ! -f .env.hosted ]]; then
	echo 'Create .env.hosted in the repository root as shown in the Google sign-in section of the README.' >&2
	exit 1
fi
# Local shell settings owned by the operator.
# shellcheck source=/dev/null
source ./.env.hosted
: "${MCP_PUBLIC_URL:?Set MCP_PUBLIC_URL in .env.hosted to the HTTPS tunnel origin.}"

callbacks='["https://chatgpt.com/connector_platform_oauth_redirect"'
if [[ -n ${GEMINI_REDIRECT_URI:-} ]]; then
	gemini_prefix='https://oauth-redirect.googleusercontent.com/r/'
	connector_id=${GEMINI_REDIRECT_URI#"$gemini_prefix"}
	if [[ $GEMINI_REDIRECT_URI != "$gemini_prefix"* || ! $connector_id =~ ^[a-zA-Z0-9_-]+$ ]]; then
		echo 'Set GEMINI_REDIRECT_URI to the full URL copied from the Gemini dialog.' >&2
		exit 1
	fi
	for host in oauth-redirect oauth-redirect-test oauth-redirect-sandbox; do
		for route in r a; do
			callbacks+=",\"https://${host}.googleusercontent.com/${route}/${connector_id}\""
		done
	done
fi
export MCP_CLIENT_REDIRECT_URIS="${callbacks}]"
export MCP_PUBLIC_URL
export MCP_AUTH_MODE=hosted
export GARMIN_SOURCE="${GARMIN_SOURCE:-synthetic}"
case "$GARMIN_SOURCE" in
live)
	export GARMIN_TOKENSTORE="${GARMIN_TOKENSTORE:-$HOME/Library/Application Support/training-hub-mcp/garmin}"
	if [[ ! -r "$GARMIN_TOKENSTORE/garmin_tokens.json" ]]; then
		echo 'Live Garmin requires a saved session. Run the Garmin login launcher first.' >&2
		exit 1
	fi
	;;
synthetic) ;;
*)
	echo 'GARMIN_SOURCE must be live or synthetic.' >&2
	exit 2
	;;
esac
export MCP_OAUTH_STATE="${MCP_OAUTH_STATE:-$HOME/Library/Application Support/training-hub-mcp/phase2/oauth}"
export CRONOMETER_LIVE_DIR CRONOMETER_KEY_FILE CRONOMETER_SESSION_KEY
export CRONOMETER_EXPORT_DIR
export MCP_ATHLETE_TIMEZONE
export MCP_CALENDAR_WRITES="${MCP_CALENDAR_WRITES:-false}"
export MCP_CALENDAR_STATE="${MCP_CALENDAR_STATE:-$HOME/Library/Application Support/training-hub-mcp/phase2/calendar.sqlite}"
umask 077
mkdir -p "$MCP_OAUTH_STATE"
if [[ -x /usr/bin/afplay && -r /System/Library/Sounds/Glass.aiff ]]; then
	/usr/bin/afplay /System/Library/Sounds/Glass.aiff || true
fi
exec op run --env-file=.env.template -- \
	env -u OP_SERVICE_ACCOUNT_TOKEN uv run --locked training-hub-mcp serve
