#!/usr/bin/env bash
set -euo pipefail

# Run only after approving spend. Keep the printed run name for cleanup.
if [[ $# -ne 5 ]]; then
	echo 'Usage: provision-garmin-test.sh REGION SIZE SSH_KEY_ID OPERATOR_IPV4 IMAGE_ARCHIVE' >&2
	exit 2
fi
region=$1 size=$2 key=$3
address=$(python3 -c 'import ipaddress,sys; print(ipaddress.IPv4Address(sys.argv[1]))' "$4")
archive_hash=$(shasum -a 256 <"$5")
archive_hash=${archive_hash%% *}
run="garmin-test-$(uuidgen | tr '[:upper:]' '[:lower:]')"
echo "Experiment name and tag: $run"
bootstrap=$(mktemp)
trap 'rm -f -- "$bootstrap"' EXIT
cat >"$bootstrap" <<'BOOT'
#!/usr/bin/env bash
set -euo pipefail
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io
systemctl enable --now docker
install -d -m 0700 -o 65532 -g 65532 /var/lib/training-hub-mcp /var/lib/training-hub-mcp/garmin
install -d -m 0755 /etc/training-hub-mcp
cat >/usr/local/sbin/install-garmin-test-image <<'INSTALL'
#!/usr/bin/env bash
set -euo pipefail
umask 077
archive=$(mktemp)
trap 'rm -f -- "$archive"' EXIT
cat >"$archive"
echo "ARCHIVE_SHA256  $archive" | sha256sum -c - >/dev/null
docker load --input "$archive"
image=training-hub-mcp:garmin-test-amd64
[[ $(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image") == linux/amd64 ]]
state=/etc/training-hub-mcp/garmin-test-image
image_id=$(docker image inspect --format '{{.Id}}' "$image")
echo "GARMIN_TEST_IMAGE=$image_id" >"$state.new"
mv "$state.new" "$state"
INSTALL
chmod 0755 /usr/local/sbin/install-garmin-test-image
cat >/etc/systemd/system/training-hub-garmin-check.service <<'UNIT'
[Unit]
Description=Check the saved Garmin session from a fresh container
Requires=docker.service
After=docker.service
ConditionPathExists=/var/lib/training-hub-mcp/garmin/garmin_tokens.json
[Service]
Type=oneshot
UMask=0077
EnvironmentFile=/etc/training-hub-mcp/garmin-test-image
ExecStart=/usr/bin/docker run --rm --pull=never --user 65532:65532 --cap-drop=ALL --security-opt=no-new-privileges --mount type=bind,src=/var/lib/training-hub-mcp/garmin,dst=/var/lib/training-hub-mcp/garmin ${GARMIN_TEST_IMAGE} garmin-check
UNIT
cat >/etc/systemd/system/training-hub-garmin-check.timer <<'UNIT'
[Unit]
Description=Daily cloud-IP session check
[Timer]
OnCalendar=daily
Persistent=true
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now training-hub-garmin-check.timer
BOOT
sed -i.bak "s/ARCHIVE_SHA256/$archive_hash/" "$bootstrap"
rm -f -- "$bootstrap.bak"
doctl compute tag create "$run"
doctl compute firewall create --name "$run" --tag-names "$run" \
	--inbound-rules "protocol:tcp,ports:22,address:$address/32" \
	--outbound-rules 'protocol:tcp,ports:all,address:0.0.0.0/0 protocol:udp,ports:53,address:0.0.0.0/0 protocol:udp,ports:123,address:0.0.0.0/0' \
	--format ID --no-header
doctl compute droplet create "$run" --tag-name "$run" --image ubuntu-24-04-x64 \
	--region "$region" --size "$size" --ssh-keys "$key" --user-data-file "$bootstrap" \
	--wait --format ID,PublicIPv4
