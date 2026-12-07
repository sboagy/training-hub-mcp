#!/usr/bin/env bash
set -euo pipefail

# Pinned Linux x86_64 release assets for the ubuntu-24.04 runner.
bin_dir="${RUNNER_TEMP:?}/training-hub-ci/bin"
mkdir -p "$bin_dir"
install_release() {
	local tool=$1 release=$2 asset=$3 digest=$4 member=${5:-}
	local download="$RUNNER_TEMP/$asset"
	curl --fail --silent --show-error --location --retry 3 \
		"https://github.com/$release/$asset" --output "$download"
	printf '%s  %s\n' "$digest" "$download" | sha256sum -c -
	if [[ -n "$member" ]]; then
		tar -xOf "$download" "$member" >"$bin_dir/$tool"
		chmod 755 "$bin_dir/$tool"
	else
		install -m 755 "$download" "$bin_dir/$tool"
	fi
}

install_release uv astral-sh/uv/releases/download/0.13.13 uv-x86_64-unknown-linux-gnu.tar.gz \
	f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9 uv-x86_64-unknown-linux-gnu/uv
install_release shellcheck koalaman/shellcheck/releases/download/v0.12.0 shellcheck-v0.12.0.linux.x86_64.tar.xz \
	28827970d4166f58329182a0593f506ea54b40e34f18414ff43392baff9dc754 shellcheck-v0.12.0/shellcheck
install_release shfmt mvdan/sh/releases/download/v3.15.0 shfmt_v3.15.0_linux_amd64 \
	f2492d84c0608cccadabf7b1f94f0b669352f17c5d19ecac5f1418b6835f5e41
install_release actionlint rhysd/actionlint/releases/download/v1.7.12 actionlint_1.7.12_linux_amd64.tar.gz \
	8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8 actionlint
install_release gitleaks gitleaks/gitleaks/releases/download/v8.30.1 gitleaks_8.30.1_linux_x64.tar.gz \
	551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb gitleaks
printf '%s\n' "$bin_dir" >>"${GITHUB_PATH:?}"
