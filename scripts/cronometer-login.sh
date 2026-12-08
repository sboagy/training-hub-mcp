#!/usr/bin/env bash
set -euo pipefail
set +x
if [[ $# != 1 || $1 != op://*/* ]]; then
	echo 'Usage: scripts/cronometer-login.sh "op://VAULT/LOGIN-ITEM"' >&2
	exit 2
fi
cd "$(dirname "$0")/.."
: "${CRONOMETER_LIVE_DIR:?Set the private session and cache directory.}"
if [[ -z ${CRONOMETER_KEY_FILE:-} && -z ${CRONOMETER_SESSION_KEY:-} ]]; then
	if [[ $(uname -s) != Darwin ]]; then
		echo 'Set CRONOMETER_KEY_FILE or an operator-supplied CRONOMETER_SESSION_KEY.' >&2
		exit 2
	fi
	# Use the same explicit storage-key reference as the Mac hosted launcher.
	storage_ref=$(sed -n 's/^MCP_STORAGE_ENCRYPTION_KEY=//p' .env.template)
	MCP_STORAGE_ENCRYPTION_KEY=$(op read --no-newline "$storage_ref")
	export MCP_STORAGE_ENCRYPTION_KEY
fi
umask 077
if [[ -x /usr/bin/afplay ]]; then
	/usr/bin/afplay /System/Library/Sounds/Glass.aiff
fi
# Keep resolved login values off command lines, disk, and the service environment.
python3 - "$1" <<'PY' | env -u OP_SERVICE_ACCOUNT_TOKEN uv run --locked training-hub-mcp cronometer-login
import json
import subprocess
import sys

item = sys.argv[1].rstrip("/")
fields = [
    subprocess.check_output(["op", "read", "--no-newline", f"{item}/{name}"]).decode()
    for name in ("username", "password")
]
json.dump(fields, sys.stdout)
PY
