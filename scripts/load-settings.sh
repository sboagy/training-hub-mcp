#!/usr/bin/env bash
set -euo pipefail
set +x

fail() {
	echo "$1" >&2
	exit 1
}

# Read the versioned template as data, never as a shell script.
load_settings() {
	local line key value mode=$1 template="${3:-.env.$1.template}"
	[[ -f $template ]] || fail "Missing $template."
	while IFS= read -r line || [[ -n $line ]]; do
		line=${line%$'\r'}
		case "$line" in
		'' | '#'*) continue ;;
		esac
		[[ $line == *=* ]] || fail "Expected KEY=value in $template."
		key=${line%%=*}
		case "$mode/$key" in
		production/MCP_DOMAIN) if [[ ${2:-} == --backup ]]; then continue; fi ;;
		production/DEPLOY_SSH_HOST | production/DEPLOY_STATE | production/DROPLET_IP) ;;
		production/MCP_ATHLETE_TIMEZONE | production/MCP_CALENDAR_WRITES | production/SECRET_VERSION | production/PROVIDER_KEY_REF | production/DO_SSH_KEY_ID | production/OPERATOR_IPV4 | production/DO_PROJECT | production/DO_TOKEN_REF | production/DROPLET_NAME)
			if [[ ${2:-} != --provision ]]; then continue; fi
			;;
		hosted/MCP_PUBLIC_URL | hosted/GARMIN_SOURCE | hosted/GARMIN_TOKENSTORE | hosted/MCP_OAUTH_STATE | hosted/MCP_CALENDAR_STATE | hosted/MCP_ATHLETE_TIMEZONE | hosted/MCP_CALENDAR_WRITES | hosted/CRONOMETER_LIVE_DIR | hosted/CRONOMETER_KEY_FILE | hosted/CRONOMETER_EXPORT_DIR) ;;
		*) fail "Unknown setting in $template." ;;
		esac
		[[ -z ${!key:-} ]] || continue
		value=${line#*=}
		[[ -n $value ]] || continue
		# Secret references stay unresolved until the provisioning step needs them.
		if [[ $value == op://* && $key != *_REF ]]; then
			[[ $value == op://Training-Hub-MCP/* ]] || fail "Unexpected vault for $key."
			value=$(op read --no-newline "$value" </dev/null)
			[[ -n $value && $value != *$'\n'* ]] || fail "Expected a single value for $key."
		fi
		export "$key=$value"
	done <"$template"
}
