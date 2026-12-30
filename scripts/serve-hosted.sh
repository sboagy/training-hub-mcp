#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
# shellcheck source=scripts/load-settings.sh
source scripts/load-settings.sh
load_settings hosted
: "${MCP_PUBLIC_URL:?Export the HTTPS tunnel origin or configure .env.hosted.template.}"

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
