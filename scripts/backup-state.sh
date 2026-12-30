#!/usr/bin/env bash
set -euo pipefail
umask 077
action=${1:?Use backup or restore}
archive=${2:?Supply the local encrypted archive path}
: "${BACKUP_CERT:?Set a local RSA backup recipient certificate}"
# Keep archive and certificate paths relative to the caller.
repo=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=scripts/load-settings.sh
source "$repo/scripts/load-settings.sh"
# shellcheck source=scripts/production-ssh.sh
source "$repo/scripts/production-ssh.sh"
load_settings production --backup "$repo/.env.production.template"
DEPLOY_STATE="${DEPLOY_STATE:-$HOME/Library/Application Support/training-hub-mcp/production-deploy}"
configure_ssh "${DROPLET_IP:?Set DROPLET_IP for the existing Droplet}"
case "$action" in
backup)
	source_dir=${3:-/var/lib/training-hub-mcp}
	[[ $source_dir == /var/lib/training-hub-mcp || $source_dir =~ ^/var/lib/training-hub-restore\.[A-Za-z0-9]+$ ]] || fail 'Invalid backup directory.'
	start_stream_session
	# Archive only while the service is scaled down during operator maintenance.
	scratch=$(mktemp -d "$(dirname "$archive")/.training-hub-backup.XXXXXXXX")
	trap 'close_stream_session; rm -rf -- "$scratch"' EXIT
	backup=$(cat <<'ARCHIVE'
set -euo pipefail
services=$(docker service ls --format '{{.Name}} {{.Replicas}}')
if grep -q '^training_hub_hub ' <<<"$services" && ! grep -qx 'training_hub_hub 0/0' <<<"$services"; then
	echo 'Scale the production service to zero before backup.' >&2
	exit 1
fi
tar -czf - -C "$1" .
ARCHIVE
	)
	stream_admin download bash -c "$backup" -- "$source_dir" |
		openssl cms -encrypt -binary -stream -aes-256-gcm -outform DER -recip "$BACKUP_CERT" -out "$scratch/archive"
	ln "$scratch/archive" "$archive"
	;;
restore)
	: "${BACKUP_PRIVATE_KEY:?Set the local backup recipient key path}"
	# Root creates a fresh mode-0700 directory. Only its name is returned.
	start_stream_session
	stage=$(stream_admin download mktemp -d /var/lib/training-hub-restore.XXXXXXXX)
	[[ $stage =~ ^/var/lib/training-hub-restore\.[A-Za-z0-9]+$ ]] || fail 'Invalid restore directory.'
	# Ubuntu's tarfile data filter rejects paths outside the staging directory.
	# The backup contains ordinary files and directories only.
	extract='import sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
    for member in archive:
        if not (member.isdir() or member.isreg()):
            raise ValueError("Unexpected backup entry")
        archive.extract(member, filter="data")'
	if ! openssl cms -decrypt -binary -inform DER -in "$archive" -recip "$BACKUP_CERT" -inkey "$BACKUP_PRIVATE_KEY" |
		stream_admin upload bash -c 'cd "$1" && chown 65532:65532 . && umask 077 && setpriv --reuid=65532 --regid=65532 --clear-groups --no-new-privs python3 -c "$2"' -- "$stage" "$extract"; then
		run_admin rm -rf -- "$stage"
		exit 1
	fi
	echo "Restored to $stage"
	;;
*)
	echo 'Use backup or restore.' >&2; exit 2
	;;
esac
