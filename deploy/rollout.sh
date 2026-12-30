#!/usr/bin/env bash
set -euo pipefail
# The check path is read-only and never needs a published release.
mode=$1
domain=$2
image=$3
service=training_hub_hub
docker service inspect --format '{{range .Spec.TaskTemplate.ContainerSpec.Env}}{{println .}}{{end}}' "$service" |
	grep -Fx "MCP_PUBLIC_URL=https://$domain" >/dev/null || {
		echo 'Expected production service and domain were not found.' >&2
		exit 1
	}
if [[ $mode == check ]]; then
	echo 'SSH, sudo and Docker access verified for the production service.'
	exit 0
fi
if [[ $mode == update ]]; then
	current=$(docker service inspect --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}' "$service")
	if [[ $current != "$image" ]]; then
		docker service update --detach=true --image "$image" "$service"
	fi
fi
for ((attempt = 0; attempt < 90; attempt++)); do
	state=$(docker service inspect --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' "$service")
	case "$state" in paused | rollback*)
		echo "Service update status: $state" >&2; exit 1
		;;
	esac
	container=$(docker ps --filter "label=com.docker.swarm.service.name=$service" --filter health=healthy --quiet)
	if [[ -n $container && $state != updating ]] && [[ $(docker inspect --format '{{.Config.Image}}' "$container") == "$image" ]]; then
		exit 0
	fi
	sleep 3
done
echo 'The requested image failed to become healthy within the deployment window.' >&2
exit 1
