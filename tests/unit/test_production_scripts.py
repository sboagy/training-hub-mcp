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

# Only the explicitly linked local utilities and these doubles are on PATH.
COMMANDS = r"""#!/bin/bash
set -eu
echo "${0##*/} $*" >> "$HOME/calls"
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
    'run watch') exit "${WATCH_EXIT:-0}" ;;
    'run list')
        printf '[{"databaseId":42,"conclusion":"%s","headSha":"%s"}]\n' \
            "${CONCLUSION:-success}" "${RUN_SHA:-$REVISION}" ;;
    'run view') echo "index build MCP_RELEASE_IMAGE=$IMAGE" ;;
    *) exit 51 ;;
    esac ;;
python3)
    [[ "$2" == "$DOMAIN" && "$3" == "$IP" ]]
    exit "${DNS_EXIT:-0}" ;;
ssh)
    [[ "$*" == *StrictHostKeyChecking=yes* && "$*" == *"root@$IP"* ]] || exit 57
    while [[ "$1" != "root@$IP" ]]; do shift; done
    shift
    case "$*" in
    "bash -s -- $IMAGE"*) exec "$@" ;;
    "docker secret inspect"*|"cloud-init status --wait") exit 0 ;;
    "bash -s -- 10.0.0.5"|"bash -s"|"cat > /etc/"*) cat >/dev/null ;;
    "docker stack deploy "*) cat >/dev/null ;;
    *) exit 52 ;;
    esac ;;
docker)
    case "$*" in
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
    for name in (PUBLISH, DEPLOY, "release-image.sh", "load-settings.sh"):
        shutil.copy(Path(__file__).parents[2] / "scripts" / name, scripts)
    executable(
        scripts / "provision-production.sh",
        '#!/bin/bash\necho provision >> "$HOME/calls"\n'
        'echo 42 > "$DEPLOY_STATE/droplet-id"\n',
    )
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
    ):
        binary = shutil.which(cmd)
        assert binary
        (tools / cmd).symlink_to(binary)
    for cmd in ("git", "gh", "ssh", "docker", "curl", "python3", "doctl"):
        executable(tools / cmd, COMMANDS)
    state = tmp_path / "private state"
    state.mkdir()
    (state / "known_hosts").write_text("fixture")
    (tmp_path / ".env.production.template").write_text(
        f"MCP_DOMAIN={DOMAIN}\nDROPLET_IP={IP}\nDEPLOY_STATE={state}\n"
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
    deploy.mkdir()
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
    [[ -n $MCP_DOMAIN && -n $DROPLET_IP && -z ${PROVIDER_KEY_REF+x} ]]
    [[ -z ${MCP_CALENDAR_WRITES+x} ]]
fi
""",
    )
    run_script(checkout, "parse.sh", mode, MCP_PUBLIC_URL="https://example.invalid")


def test_unexpected_template_key_stops_deployment(checkout: Path) -> None:
    with (checkout / ".env.production.template").open("a") as config:
        config.write("PATH=/unexpected\n")
    assert run_script(checkout, DEPLOY, success=False) == ""
