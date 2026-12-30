#!/usr/bin/env bash
set -euo pipefail
set +x
: "${DO_PROJECT:=default}"
: "${DO_SSH_KEY_ID:?Select a registered deployment key}" "${OPERATOR_IPV4:?Set the SSH client IPv4}"
: "${DEPLOY_STATE:?Set a private operator state directory}"
umask 077
mkdir -p "$DEPLOY_STATE"
droplet_name=${DROPLET_NAME:-training-hub-prod}
tag=training-hub-prod
fw_name=training-hub-prod
ipv4=$(python3 -c 'import ipaddress, sys; print(ipaddress.IPv4Address(sys.argv[1]))' "$OPERATOR_IPV4")
doctl compute ssh-key get "$DO_SSH_KEY_ID" --format ID --no-header >/dev/null
# List rather than treating a failed lookup (including a 403) as absence.
tags=$(doctl compute tag list --output json)
if ! jq -e --arg tag "$tag" 'any(.[]; .name==$tag)' <<<"$tags" >/dev/null; then
	doctl compute tag create "$tag" >/dev/null
fi
firewalls=$(doctl compute firewall list --output json)
firewall=$(jq -c --arg name "$fw_name" '[.[]|select(.name==$name)] | if length>1 then error("ambiguous firewall") else .[0] end' <<<"$firewalls")
if [[ $firewall == null ]]; then
	doctl compute firewall create --name "$fw_name" --tag-names "$tag" \
		--inbound-rules "protocol:tcp,ports:22,address:$ipv4/32 protocol:tcp,ports:80,address:0.0.0.0/0 protocol:tcp,ports:443,address:0.0.0.0/0" \
		--outbound-rules 'protocol:tcp,ports:all,address:0.0.0.0/0 protocol:udp,ports:53,address:0.0.0.0/0 protocol:udp,ports:123,address:0.0.0.0/0' >/dev/null
else
	jq -e --arg tag "$tag" --arg ip "$ipv4/32" '
		.tags==[$tag] and (.inbound_rules|length)==3 and
		all(.inbound_rules[]; .protocol=="tcp" and
			(if .ports=="22" then .sources.addresses==[$ip]
			 else ((.ports=="80" or .ports=="443") and .sources.addresses==["0.0.0.0/0"]) end))' <<<"$firewall" >/dev/null ||
		{
			echo 'Existing firewall differs from the required operator SSH and public HTTPS rules.' >&2; exit 1
		}
fi
droplets=$(doctl compute droplet list --output json)
ids=$(jq -r --arg tag "$tag" --arg name "$droplet_name" '[.[] | select(.name==$name or (.tags|index($tag))) ] |
	if length>1 then error("ambiguous production droplets")
	elif length==1 and (.[0].name!=$name or (.[0].tags|index($tag))==null) then error("deployment identity mismatch")
	else .[0].id // empty end' <<<"$droplets")
if [[ -z $ids ]]; then
	if [[ -e $DEPLOY_STATE/droplet-id || -e $DEPLOY_STATE/creation-requested ]]; then
		echo 'Prior creation recorded. Check the control panel before requesting another Droplet.' >&2
		exit 1
	fi
	project_args=()
	if [[ $DO_PROJECT != default ]]; then project_args=(--project-id "$DO_PROJECT"); fi
	# Exclusive creation marker also prevents a second operator process on this Mac.
	(
		set -o noclobber
		echo "$droplet_name" >"$DEPLOY_STATE/creation-requested"
	)
	ids=$(doctl compute droplet create "$droplet_name" --tag-name "$tag" --region sfo3 \
		--size s-1vcpu-1gb --image ubuntu-24-04-x64 --ssh-keys "$DO_SSH_KEY_ID" \
		--enable-backups --backup-policy-plan weekly --backup-policy-weekday SUN \
		${project_args[@]+"${project_args[@]}"} --wait --no-header --format ID)
elif [[ ! -r $DEPLOY_STATE/droplet-id && ! -r $DEPLOY_STATE/creation-requested ]]; then
	echo 'Existing Droplet requires operator verification. Save its verified ID in DEPLOY_STATE/droplet-id to adopt it.' >&2
	exit 1
fi
[[ $ids =~ ^[0-9]+$ ]] || {
	echo 'Invalid Droplet ID.' >&2; exit 1
}
if [[ -f $DEPLOY_STATE/droplet-id && $(cat "$DEPLOY_STATE/droplet-id") != "$ids" ]]; then
	echo 'Droplet ID differs from saved deployment state.' >&2
	exit 1
fi
if [[ $DO_PROJECT != default ]]; then
	doctl projects resources list "$DO_PROJECT" --format URN --no-header | grep -Fx "do:droplet:$ids" >/dev/null
fi
echo "$ids" >"$DEPLOY_STATE/droplet-id"
doctl compute droplet get "$ids" --format ID,PublicIPv4,PrivateIPv4,Status
