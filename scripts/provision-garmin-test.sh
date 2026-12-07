#!/usr/bin/env bash
set -euo pipefail

# Run only after approving spend. Keep the printed run name for cleanup.
if [[ $# -ne 4 ]]; then
	echo 'Usage: provision-garmin-test.sh REGION SIZE SSH_KEY_ID OPERATOR_IPV4' >&2
	exit 2
fi
region=$1 size=$2 key=$3
address=$(python3 -c 'import ipaddress,sys; print(ipaddress.IPv4Address(sys.argv[1]))' "$4")
cd "$(dirname "$0")/.."
rev=$(git rev-parse HEAD)
git cat-file -e "$rev:src/training_hub_mcp/server.py"
run="garmin-test-$(uuidgen | tr '[:upper:]' '[:lower:]')"
echo "Experiment name and tag: $run"
bootstrap=$(mktemp)
trap 'rm -f -- "$bootstrap"' EXIT
cat >"$bootstrap" <<'BOOT'
#!/usr/bin/env bash
set -euo pipefail
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y git python3-venv
useradd --system --create-home --home-dir /var/lib/training-hub-mcp --shell /bin/bash traininghub
chmod 0700 /var/lib/training-hub-mcp
sudo -Hu traininghub bash -s -- REVISION <<'INSTALL'
set -euo pipefail
cd /var/lib/training-hub-mcp
umask 077
git clone --quiet https://github.com/sboagy/training-hub-mcp.git checkout
cd checkout
git checkout --quiet --detach "$1"
python3 -m venv ../bootstrap
../bootstrap/bin/pip install 'uv==0.13.13'
../bootstrap/bin/uv sync --locked --no-dev --managed-python
INSTALL
cat >/etc/systemd/system/training-hub-garmin-check.service <<'UNIT'
[Unit]
Description=Check the saved Garmin session from a fresh process
ConditionPathExists=/var/lib/training-hub-mcp/garmin/garmin_tokens.json
[Service]
Type=oneshot
User=traininghub
UMask=0077
ExecStart=/var/lib/training-hub-mcp/checkout/.venv/bin/training-hub-mcp garmin-check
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
sed -i.bak "s/REVISION/$rev/" "$bootstrap"
rm -f -- "$bootstrap.bak"
doctl compute tag create "$run"
doctl compute firewall create --name "$run" --tag-names "$run" \
	--inbound-rules "protocol:tcp,ports:22,address:$address/32" \
	--outbound-rules 'protocol:tcp,ports:all,address:0.0.0.0/0 protocol:udp,ports:53,address:0.0.0.0/0 protocol:udp,ports:123,address:0.0.0.0/0' \
	--format ID --no-header
doctl compute droplet create "$run" --tag-name "$run" --image ubuntu-24-04-x64 \
	--region "$region" --size "$size" --ssh-keys "$key" --user-data-file "$bootstrap" \
	--wait --format ID,PublicIPv4
