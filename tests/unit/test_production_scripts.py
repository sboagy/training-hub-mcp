"""Exercise release scripts with a synthetic checkout and offline command doubles."""

import shutil
import subprocess
from pathlib import Path

import pytest

REVISION = "a" * 40
IMAGE = "ghcr.io/sboagy/training-hub-mcp@sha256:" + "b" * 64
DOMAIN = "hub.example.invalid"
IP = "192.0.2.42"
PUBLISH = "publish-release.sh"
DEPLOY = "deploy-production.sh"
BACKUP = "backup-state.sh"

# Only the explicitly linked local utilities and these doubles are on PATH.
COMMANDS = r"""#!/bin/bash
set -eu
case "${0##*/}" in
ssh|sudo) ;; # Command text includes whole scripts, not executed calls.
*) echo "${0##*/} $*" >> "$HOME/calls" ;;
esac
case "${0##*/}" in
git)
    case "$1" in
    rev-parse) echo "$REVISION" ;;
    status) test -z "${DIRTY:-}" || echo ' M source' ;;
    ls-remote) printf '%s\trefs/heads/main\n' "$REVISION" ;;
    *) exit 50 ;;
    esac ;;
gh)
    case "$1 $2" in
    'workflow run') echo https://example.invalid/actions/runs/42 ;;
    'run watch')
        if [[ $(grep -c '^gh run watch ' "$HOME/calls") -le ${WATCH_404S:-0} ]]; then
            echo 'failed to get run: HTTP 404: Not Found (https://example.invalid)' >&2
            exit 1
        fi
        exit "${WATCH_EXIT:-0}" ;;
    'run list')
        printf '[{"databaseId":42,"conclusion":"%s","headSha":"%s"}]\n' \
            "${CONCLUSION:-success}" "${RUN_SHA:-$REVISION}" ;;
    'run view') echo "index build MCP_RELEASE_IMAGE=$IMAGE" ;;
    *) exit 51 ;;
    esac ;;
sleep) exit 0 ;;
python3)
    [[ "$2" == "$DOMAIN" && "$3" == "$IP" ]]
    exit "${DNS_EXIT:-0}" ;;
ssh)
    if [[ "$*" == *" -O exit "* ]]; then echo close >> "$HOME/calls"; exit 0; fi
    [[ "$*" == *StrictHostKeyChecking=yes* && "$*" == *"HostKeyAlias=$IP"* &&
       "$*" == *"HostName=$IP"* && "$*" == *"GlobalKnownHostsFile=/dev/null"* &&
       "$*" == *"UserKnownHostsFile="* && "$*" != *"root@"* ]] || exit 57
    host=${EXPECTED_HOST:-test-alias}
    while [[ $1 != -t && $1 != -T ]]; do
        if [[ $1 == UserKnownHostsFile=* ]]; then echo "$1" >> "$HOME/calls"; fi
        shift
    done
    [[ $2 == "$host" && $# == 3 ]] || exit 58
    echo "ssh $1 $2" >> "$HOME/calls"
    command=$3
    if [[ $1 == -t ]]; then
        [[ $command != *"sudo -S"* && $command != *"sudo -n"* ]] || exit 59
        [[ $command == "sudo -- "* || $command == "timeout --foreground "* ]] || exit 50
    else
        [[ $command != *sudo* ]] || exit 50
    fi
    # Confine the simulated remote FIFO to the fixture. Run actual quoting
    # and redirections through a second shell, as sshd would.
    if [[ $command == "umask 077;"* ]]; then
        mkfifo "$HOME/data"
        echo /tmp/training-hub.abcdefgh
        exit 0
    fi
    command=${command//\/tmp\/training-hub.abcdefgh/\"$HOME\"}
    if [[ $command == unlink* ]]; then unlink "$HOME/data"; exit 0; fi
    exec bash -c "$command" ;;
timeout)
    if [[ $1 == --foreground ]]; then shift; fi
    shift
    exec "$@" ;;
sudo)
    [[ $1 == -- ]] || exit 61
    shift
    echo "sudo $1" >> "$HOME/calls"
    echo "Mock sudo prompt" >&2
    if [[ -n ${DENY_SUDO:-} ]]; then exit 1; fi
    case "$*" in
    *"cloud-init status"*) exit 0 ;;
    *"cat > /etc/training-hub-mcp/Caddyfile"*) cat >/dev/null ;;
    *"chown 65532"*) cat > "$HOME/restored" ;;
    "mktemp -d /var/lib/training-hub-restore."*)
        echo /var/lib/training-hub-restore.abcdefgh ;;
    "rm -rf -- /var/lib/training-hub-restore.abcdefgh") echo cleanup >> "$HOME/calls" ;;
    "docker "*|"bash -c "*training_hub_hub*) exec "$@" ;;
    *) exit 62 ;;
    esac ;;
tar)
    printf '\000\001binary\r\n\377\000'
    exit "${TAR_EXIT:-0}" ;;
openssl)
    case "$2" in
    -encrypt) cat > "${!#}" ;;
    -decrypt) cat "$7"; exit "${DECRYPT_EXIT:-0}" ;;
    *) exit 63 ;;
    esac ;;
docker)
    case "$*" in
    'service ls '*) echo "training_hub_hub ${REPLICAS:-0/0}" ;;
    'secret ls '*)
        echo training_hub_google_owner_sub_v1
        echo training_hub_provider_session_key_v1 ;;
    'stack deploy '*) grep -qx stack ;;
    'service inspect '*ContainerSpec.Env*)
        echo "MCP_PUBLIC_URL=https://${LIVE_DOMAIN:-$DOMAIN}" ;;
    'service inspect '*ContainerSpec.Image*) echo "${CURRENT:-old}" ;;
    'service inspect '*UpdateStatus*) echo "${STATE:-completed}" ;;
    "service update --detach=true --image $IMAGE training_hub_hub") exit 0 ;;
    'ps --filter '*) echo mock-container ;;
    'inspect '*) echo "$IMAGE" ;;
    'stack config -c deploy/stack.yaml')
        echo "writes=$MCP_CALENDAR_WRITES" >> "$HOME/calls"
        echo stack ;;
    *) exit 53 ;;
    esac ;;
doctl)
    case "$*" in
    *PublicIPv4) echo "$IP" ;;
    *PrivateIPv4) echo 10.0.0.5 ;;
    *) exit 54 ;;
    esac ;;
curl)
    case "$*" in
    *oauth-authorization-server)
        url="https://$DOMAIN"
        printf '{"issuer":"%s","authorization_endpoint":"%s/authorize"}' "$url" "$url"
        ;;
    *'/mcp') echo "${CHALLENGE:-401}" ;;
    *) exit 55 ;;
    esac ;;
*) exit 56 ;;
esac
"""


def executable(path: Path, script: str) -> None:
    path.write_text(script)
    path.chmod(0o700)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in (
        PUBLISH,
        DEPLOY,
        BACKUP,
        "release-image.sh",
        "load-settings.sh",
        "production-ssh.sh",
    ):
        shutil.copy(Path(__file__).parents[2] / "scripts" / name, scripts)
    executable(
        scripts / "provision-production.sh",
        '#!/bin/bash\necho provision >> "$HOME/calls"\n'
        'echo 42 > "$DEPLOY_STATE/droplet-id"\n',
    )
    (tmp_path / "deploy").mkdir()
    shutil.copy(Path(__file__).parents[2] / "deploy/rollout.sh", tmp_path / "deploy")
    tools = tmp_path / "bin"
    tools.mkdir()
    for cmd in (
        "bash",
        "cat",
        "cut",
        "awk",
        "sort",
        "dirname",
        "grep",
        "sed",
        "tr",
        "jq",
        "sh",
        "rmdir",
        "mkfifo",
        "mktemp",
        "unlink",
        "ln",
        "rm",
    ):
        binary = shutil.which(cmd)
        assert binary
        (tools / cmd).symlink_to(binary)
    for cmd in (
        "git",
        "gh",
        "sleep",
        "ssh",
        "docker",
        "curl",
        "python3",
        "doctl",
        "sudo",
        "timeout",
        "tar",
        "openssl",
    ):
        executable(tools / cmd, COMMANDS)
    state = tmp_path / "private state"
    state.mkdir()
    (state / "known_hosts").write_text("fixture")
    (tmp_path / ".env.production.template").write_text(
        f"MCP_DOMAIN={DOMAIN}\nDROPLET_IP={IP}\nDEPLOY_STATE={state}\nDEPLOY_SSH_HOST=test-alias\n"
    )
    return tmp_path


def run_script(
    root: Path, name: str, *args: str, success: bool = True, **env: str
) -> str:
    # The isolated PATH has no provider clients or network-capable commands.
    result = subprocess.run(  # noqa: S603
        [str(root / "scripts" / name), *args],
        cwd=root,
        env={
            "HOME": str(root),
            "TMPDIR": str(root),
            "BACKUP_CERT": "fake-certificate",
            "BACKUP_PRIVATE_KEY": "fake-identity",
            "PATH": str(root / "bin"),
            "REVISION": REVISION,
            "IMAGE": IMAGE,
            "DOMAIN": DOMAIN,
            "IP": IP,
            **env,
        },
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert (result.returncode == 0) == success, result.stderr
    return (root / "calls").read_text() if (root / "calls").exists() else ""


@pytest.mark.parametrize(
    ("missing", "watch_exit", "attempts", "success"),
    [(2, 0, 3, True), (10, 0, 5, False), (0, 1, 1, False), (1, 1, 2, False)],
)
def test_publish_retries_only_run_lookup_404(
    checkout: Path, missing: int, watch_exit: int, attempts: int, success: bool
) -> None:
    calls = run_script(
        checkout,
        PUBLISH,
        success=success,
        WATCH_404S=str(missing),
        WATCH_EXIT=str(watch_exit),
    )
    assert calls.count("gh workflow run ") == 1
    assert calls.count("gh run watch 42 ") == attempts
    assert calls.count("sleep ") == attempts - 1
    assert ("gh run view 42 " in calls) == success


def test_publish_then_update_only_image(checkout: Path) -> None:
    run_script(checkout, PUBLISH)
    assert not (checkout / ".production-release").exists()
    calls = run_script(checkout, DEPLOY)
    assert (
        calls.count(
            f"docker service update --detach=true --image {IMAGE} training_hub_hub"
        )
        == 1
    )
    assert "private state/known_hosts" in calls
    assert calls.count("ssh -t test-alias") == 1
    assert calls.count("sudo bash") == 1
    assert "ssh -T" not in calls
    assert "doctl" not in calls
    assert "provision" not in calls
    assert "secret" not in calls
    assert "stack deploy" not in calls
    assert "oauth-authorization-server" in calls
    assert "POST https://hub.example.invalid/mcp" in calls


@pytest.mark.parametrize(
    "env",
    [
        {"DIRTY": "yes"},
        {"WATCH_EXIT": "1"},
        {"IMAGE": "latest"},
        {"IMAGE": IMAGE + "\nMCP_RELEASE_IMAGE=" + IMAGE.replace("b" * 64, "c" * 64)},
    ],
)
def test_failed_publish_has_no_receipt(checkout: Path, env: dict[str, str]) -> None:
    run_script(checkout, PUBLISH, success=False, **env)
    assert not (checkout / ".production-release").exists()


@pytest.mark.parametrize(
    "env",
    [
        {"RUN_SHA": "0" * 40},
        {"CONCLUSION": "failure"},
        {"CONCLUSION": "pending"},
        {"DNS_EXIT": "1"},
        {"LIVE_DOMAIN": "wrong.example.invalid"},
        {"MCP_RELEASE_IMAGE": IMAGE.replace("b" * 64, "c" * 64)},
    ],
)
def test_stop_before_update(checkout: Path, env: dict[str, str]) -> None:
    calls = run_script(checkout, DEPLOY, success=False, **env)
    assert "docker service update" not in calls
    assert "provision" not in calls


def test_redeploy_validates_even_if_unchanged(checkout: Path) -> None:
    calls = run_script(
        checkout,
        DEPLOY,
        MCP_RELEASE_IMAGE=IMAGE,
        CURRENT=IMAGE,
        CHALLENGE="200",
        success=False,
    )
    assert "docker service update" not in calls
    assert "POST https://hub.example.invalid/mcp" in calls


def test_stop_on_rollback(checkout: Path) -> None:
    calls = run_script(
        checkout,
        DEPLOY,
        MCP_RELEASE_IMAGE=IMAGE,
        STATE="rollback_completed",
        success=False,
    )
    assert "docker service update" in calls
    assert "curl " not in calls


def test_missing_pin_stops_before_ssh(checkout: Path) -> None:
    calls = run_script(
        checkout,
        DEPLOY,
        MCP_RELEASE_IMAGE=IMAGE,
        DEPLOY_STATE=str(checkout / "missing"),
        success=False,
    )
    assert "ssh " not in calls


def test_fresh_checkout_deploys_published_head(checkout: Path) -> None:
    with (checkout / ".env.production.template").open("a") as config:
        config.write("SECRET_VERSION=op://Training-Hub-MCP/Example/version\n")
    calls = run_script(checkout, DEPLOY)
    assert f"--branch main --workflow release.yml --commit {REVISION}" in calls
    assert "gh run view 42" in calls
    assert "workflow run" not in calls
    assert "docker service update" in calls


def test_config_does_not_execute_shell_commands(checkout: Path) -> None:
    template = checkout / ".env.production.template"
    template.write_text(
        template.read_text().replace(DOMAIN, "$(echo unexpected > executed)")
    )
    calls = run_script(checkout, DEPLOY, success=False)
    assert "ssh " not in calls
    assert not (checkout / "executed").exists()


def test_export_precedes_template_lookup(checkout: Path) -> None:
    template = checkout / ".env.production.template"
    template.write_text(
        template.read_text().replace(DOMAIN, "op://Training-Hub-MCP/Example/domain")
    )
    calls = run_script(checkout, DEPLOY, MCP_DOMAIN=DOMAIN)
    assert "docker service update" in calls


def test_provision_requires_explicit_settings(checkout: Path) -> None:
    calls = run_script(
        checkout, DEPLOY, "--provision", MCP_RELEASE_IMAGE=IMAGE, success=False
    )
    assert "provision" not in calls
    deploy = checkout / "deploy"
    (deploy / "bootstrap.sh").touch()
    (deploy / "Caddyfile").touch()
    (checkout / ".env.template").write_text("GOOGLE_OWNER_SUB=op://fake/item/field\n")
    with (checkout / ".env.production.template").open("a") as config:
        config.write(
            "MCP_CALENDAR_WRITES=true\nMCP_ATHLETE_TIMEZONE=UTC\nSECRET_VERSION=v1\n"
            "PROVIDER_KEY_REF=op://fake/session/key\nDO_SSH_KEY_ID=10\n"
            "OPERATOR_IPV4=192.0.2.1\n"
        )
    calls = run_script(checkout, DEPLOY, "--provision", MCP_RELEASE_IMAGE=IMAGE)
    assert "provision" in calls
    assert "writes=true" in calls
    assert "docker stack deploy" in calls
    assert "docker service update" not in calls


@pytest.mark.parametrize("mode", ["hosted", "production"])
def test_repository_template_loads_without_local_files(
    checkout: Path, mode: str
) -> None:
    template = f".env.{mode}.template"
    shutil.copy(Path(__file__).parents[2] / template, checkout)
    executable(
        checkout / "scripts/parse.sh",
        """#!/bin/bash
source scripts/load-settings.sh
load_settings "$1"
if [[ $1 == hosted ]]; then
    [[ $MCP_PUBLIC_URL == https://example.invalid && $GARMIN_SOURCE == synthetic ]]
    [[ $MCP_CALENDAR_WRITES == false && -z ${CRONOMETER_EXPORT_DIR+x} ]]
else
    [[ -n $MCP_DOMAIN && -n $DROPLET_IP && -n $DEPLOY_SSH_HOST ]]
    [[ -z ${PROVIDER_KEY_REF+x} ]]
    [[ -z ${MCP_CALENDAR_WRITES+x} ]]
fi
""",
    )
    run_script(checkout, "parse.sh", mode, MCP_PUBLIC_URL="https://example.invalid")


def test_unexpected_template_key_stops_deployment(checkout: Path) -> None:
    with (checkout / ".env.production.template").open("a") as config:
        config.write("PATH=/unexpected\n")
    assert run_script(checkout, DEPLOY, success=False) == ""


def test_alias_override(checkout: Path) -> None:
    calls = run_script(
        checkout, DEPLOY, DEPLOY_SSH_HOST="another-host", EXPECTED_HOST="another-host"
    )
    assert "ssh -t another-host" in calls


@pytest.mark.parametrize(
    "bad_host", ["-oProxyCommand=bad", "root@host", "foo bar", "bad;echo"]
)
def test_invalid_alias(checkout: Path, bad_host: str) -> None:
    calls = run_script(checkout, DEPLOY, DEPLOY_SSH_HOST=bad_host, success=False)
    assert "ssh " not in calls


def test_sudo_failure_stops_update(checkout: Path) -> None:
    calls = run_script(checkout, DEPLOY, DENY_SUDO="yes", success=False)
    assert calls.count("ssh -t test-alias") == 1
    assert "docker " not in calls
    assert "curl " not in calls


def test_backup_and_restore_binary_stream(checkout: Path) -> None:
    archive = checkout / "test archive.der"
    calls = run_script(checkout, BACKUP, "backup", str(archive))
    assert "ssh -T test-alias" in calls
    assert "ssh -t test-alias" in calls
    assert archive.read_bytes() == b"\x00\x01binary\r\n\xff\x00"
    calls = run_script(checkout, BACKUP, "restore", str(archive))
    assert (checkout / "restored").read_bytes() == archive.read_bytes()
    assert calls.count("close\n") == 2
    assert not (checkout / "data").exists()


@pytest.mark.parametrize(
    "env", [{"REPLICAS": "1/1"}, {"TAR_EXIT": "1"}, {"DENY_SUDO": "yes"}]
)
def test_failed_backup_leaves_no_archive(checkout: Path, env: dict[str, str]) -> None:
    archive = checkout / "failed.der"
    run_script(checkout, BACKUP, "backup", str(archive), success=False, **env)
    assert not archive.exists()
    assert not (checkout / "data").exists()


def test_failed_decryption_removes_only_restore_stage(checkout: Path) -> None:
    archive = checkout / "bad.der"
    archive.write_bytes(b"incomplete")
    calls = run_script(
        checkout, BACKUP, "restore", str(archive), DECRYPT_EXIT="1", success=False
    )
    assert "cleanup" in calls
    assert archive.read_bytes() == b"incomplete"


def test_ssh_check_does_not_need_a_release_or_modify_swarm(checkout: Path) -> None:
    calls = run_script(checkout, DEPLOY, "--check-ssh", CONCLUSION="failure")
    assert "docker service inspect" in calls
    assert calls.count("ssh -t test-alias") == 1
    assert calls.count("sudo bash") == 1
    for unexpected in (
        "gh ",
        "docker service update",
        "docker ps",
        "curl ",
        "provision",
    ):
        assert unexpected not in calls


def test_ssh_check_requires_correct_service(checkout: Path) -> None:
    calls = run_script(
        checkout, DEPLOY, "--check-ssh", LIVE_DOMAIN="wrong.invalid", success=False
    )
    assert "docker service update" not in calls
    assert "docker service inspect" in calls


def test_missing_alias_never_falls_back_to_root(checkout: Path) -> None:
    template = checkout / ".env.production.template"
    template.write_text(template.read_text().replace("DEPLOY_SSH_HOST=test-alias", ""))
    calls = run_script(checkout, DEPLOY, "--check-ssh", success=False)
    assert "ssh " not in calls
    assert "sudo " not in calls


def test_unknown_deploy_mode_rejected_before_access(checkout: Path) -> None:
    assert (
        run_script(checkout, DEPLOY, "--check-ssh", "--provision", success=False) == ""
    )
