#!/usr/bin/env bash
set -euo pipefail
set +x

# The alias selects the operator and identities. The verified IP and host pin
# remain authoritative even if the Mac's SSH config changes.
configure_ssh() {
	local ip=$1
	[[ $ip =~ ^[0-9]+(\.[0-9]+){3}$ ]] || fail 'Expected a Droplet IPv4 address.'
	[[ ${DEPLOY_SSH_HOST:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] ||
		fail 'Set DEPLOY_SSH_HOST to an SSH config alias.'
	[[ $DEPLOY_STATE == /* && -s $DEPLOY_STATE/known_hosts ]] ||
		fail 'Verify the Droplet host key and save it in DEPLOY_STATE/known_hosts.'
	control_socket=none
	remote=(ssh -o ConnectTimeout=8 -o PreferredAuthentications=publickey -o VerifyHostKeyDNS=no
		-o "HostName=$ip" -o "HostKeyAlias=$ip" -o StrictHostKeyChecking=yes
		-o "UserKnownHostsFile=\"$DEPLOY_STATE/known_hosts\"" -o GlobalKnownHostsFile=/dev/null
		-o UpdateHostKeys=no -o ForwardAgent=no -o ClearAllForwardings=yes)
	# Keep the operator terminal available even inside a pipeline.
	exec 4<&0
}

# OpenSSH joins command arguments with spaces. Quote every argument for
# the remote login shell, including multiline scripts and embedded quotes.
remote_command() {
	local arg escape="'\\''"
	for arg in "$@"; do
		printf " '%s'" "${arg//\'/$escape}"
	done
}

run_admin() {
	"${remote[@]}" -S "$control_socket" -t "$DEPLOY_SSH_HOST" "sudo --$(remote_command "$@")" <&4
}

# For operations that also stream bytes, reuse one pinned SSH connection
# between the terminal and a second, binary-safe channel.
start_stream_session() {
	control_dir=$(mktemp -d "${TMPDIR:-/tmp}/th.XXXXXXXX")
	control_socket=$control_dir/ssh
	trap close_stream_session EXIT
	"${remote[@]}" -S "$control_socket" -o ControlMaster=yes -o ControlPersist=60s -T "$DEPLOY_SSH_HOST" true </dev/null
	remote+=(-o ControlMaster=no -o BatchMode=yes)
}

close_stream_session() {
	ssh -S "$control_socket" -O exit "$DEPLOY_SSH_HOST" 2>/dev/null || true
	rmdir "$control_dir" 2>/dev/null || true
}

cleanup_transfer() {
	"${remote[@]}" -S "$control_socket" -T "$DEPLOY_SSH_HOST" "unlink $1/data && rmdir $1" </dev/null >&2 || true
}

# Only the operator opens the private FIFO. sudo authenticates on the
# controlling terminal and the command inherits a redirected stdin or stdout.
# No archive, password or secret is written into a command or temporary file.
stream_admin() (
	local direction=$1 transfer redirect worker status=0
	shift
	# shellcheck disable=SC2016 # The Droplet creates and expands d.
	channel=$("${remote[@]}" -S "$control_socket" -T "$DEPLOY_SSH_HOST" \
		'umask 077; d=$(mktemp -d /tmp/training-hub.XXXXXXXX) && mkfifo "$d/data" && echo "$d"' </dev/null)
	[[ $channel =~ ^/tmp/training-hub\.[a-zA-Z0-9]{8}$ ]] || fail 'Could not prepare SSH transfer.'
	# Bash 3 drops function locals before the subshell's EXIT trap.
	trap 'cleanup_transfer "$channel"' EXIT
	case "$direction" in
	upload)
		transfer="cat >$channel/data"
		redirect="<$channel/data"
		exec 5<&0
		;;
	download)
		transfer="cat <$channel/data"
		redirect=">$channel/data"
		exec 5</dev/null
		;;
	*) fail 'Unknown SSH transfer direction.' ;;
	esac
	# Bound both FIFO opens if either channel fails before the peer connects.
	"${remote[@]}" -S "$control_socket" -T "$DEPLOY_SSH_HOST" "timeout 600 sh -c '$transfer'" <&5 &
	worker=$!
	"${remote[@]}" -S "$control_socket" -t "$DEPLOY_SSH_HOST" \
		"timeout --foreground 600 sh -c$(remote_command "sudo --$(remote_command "$@") $redirect")" <&4 >&2 || status=$?
	if ((status != 0)); then kill "$worker" 2>/dev/null || true; fi
	wait "$worker" || status=$?
	exit "$status"
)
