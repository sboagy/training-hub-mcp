#!/usr/bin/env bash
set -euo pipefail
# Fresh Ubuntu production VM. The operator verifies SSH before invoking this.
if ! command -v docker >/dev/null && [[ ! -e /etc/docker/daemon.json ]]; then
	install -d -m 0755 /etc/docker
	echo '{"no-new-privileges":true}' >/etc/docker/daemon.json
fi
new_caddy=false
if ! command -v caddy >/dev/null; then new_caddy=true; fi
if ! command -v docker >/dev/null || ! command -v caddy >/dev/null; then
	apt-get update -qq
	DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io caddy
fi
if [[ $new_caddy == true ]]; then systemctl disable --now caddy; fi
systemctl enable --now docker
install -d -o 65532 -g 65532 -m 0700 /var/lib/training-hub-mcp
install -d -m 0700 /etc/training-hub-mcp
state=$(docker info --format '{{.Swarm.LocalNodeState}}')
if [[ $state == inactive ]]; then
	# Docker prints the manager join/unlock keys on init. The owner retrieves
	# the unlock key separately in an interactive SSH session.
	docker swarm init --autolock --advertise-addr "${1:?Expected the private Droplet address}" >/dev/null
fi
[[ $(docker info --format '{{.Swarm.Cluster.Spec.EncryptionConfig.AutoLockManagers}}') == true ]]
[[ $(docker node ls --quiet | wc -l) -eq 1 ]]
