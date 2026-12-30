"""P0-8: the secret scan job in CI, and what the pinned scanner does.

The workflow tests always run. The scanner tests need the gitleaks binary (GITLEAKS_BIN, or
`gitleaks` on PATH) and are skipped without it, unless REQUIRE_GITLEAKS is set, as it is in the
scan job. Keys are made up at run time, so that no key-shaped text is ever committed here.
"""

import os
import secrets
import shlex
import shutil
import string
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
VERSION = "8.30.1"
SHA256 = "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
# gitleaks puts `log -p -U0` in front of these. Without the last one, merge commits show no diff.
LOG_OPTS = "--all --full-history --diff-merges=first-parent"
SCAN_ARGS = ["git", "--redact", "--no-banner", f"--log-opts={LOG_OPTS}", "."]


def _job() -> dict[str, Any]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job: dict[str, Any] = workflow["jobs"]["secrets"]
    return job


def _scripts() -> str:
    return "\n".join(step.get("run", "") for step in _job()["steps"])


# The workflow


def test_scan_job_runs_on_push_and_pull_request_read_only() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    # YAML 1.1 reads the key `on` as the boolean True.
    assert {"push", "pull_request"} <= set(workflow[True])
    assert _job()["permissions"] == {"contents": "read"}
    assert "if" not in _job()
    assert not _job().get("continue-on-error", False)


def test_scan_job_checks_out_the_full_history() -> None:
    checkout = _job()["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 0


def test_version_and_checksum_are_written_in_the_workflow() -> None:
    assert _job()["env"] == {"GITLEAKS_VERSION": VERSION, "GITLEAKS_SHA256": SHA256}
    assert "checksums.txt" not in _scripts()


def test_checksum_is_checked_before_unpacking() -> None:
    scripts = _scripts()
    assert "set -euo pipefail" in scripts
    check = scripts.index("sha256sum --check")
    assert "${GITLEAKS_SHA256}" in scripts[:check]
    assert check < scripts.index("tar -x")


def test_scan_command_is_the_approved_one() -> None:
    scans = [line for line in _scripts().splitlines() if '"$GITLEAKS_BIN"' in line]
    assert [shlex.split(line) for line in scans] == [["$GITLEAKS_BIN", *SCAN_ARGS]]
    # A verbose report would print commit authors' names and addresses in the CI log.
    assert "--verbose" not in _scripts()
    assert not any("gitleaks-action" in step.get("uses", "") for step in _job()["steps"])


def test_scan_job_runs_these_tests_with_the_scanner_required() -> None:
    step = _job()["steps"][-1]
    assert "tests/test_secret_scanning.py" in step["run"]
    assert step["env"] == {"REQUIRE_GITLEAKS": "1"}


# The scanner


@pytest.fixture(scope="module")
def gitleaks() -> str:
    binary = os.environ.get("GITLEAKS_BIN") or shutil.which("gitleaks")
    if binary is None:
        if os.environ.get("REQUIRE_GITLEAKS"):
            pytest.fail("REQUIRE_GITLEAKS is set and the gitleaks binary was not found")
        pytest.skip("gitleaks binary not found: set GITLEAKS_BIN")
    version = subprocess.run([binary, "version"], capture_output=True, text=True, check=True)
    assert version.stdout.strip() == VERSION
    return binary


def _env() -> dict[str, str]:
    """Keep the user's own git settings out of the temporary repository."""
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo: Path, *args: str, check: bool = True) -> None:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    subprocess.run(
        ["git", *identity, *args], cwd=repo, env=_env(), check=check, capture_output=True
    )


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)


def _scan(binary: str, repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [binary, *SCAN_ARGS], cwd=repo, env=_env(), capture_output=True, text=True
    )


def _made_up_key() -> str:
    """A random string in the format of a GitHub personal access token. It opens nothing."""
    alphabet = string.ascii_letters + string.digits
    return "ghp_" + "".join(secrets.choice(alphabet) for _ in range(36))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit(tmp_path, "readme.txt", "nothing secret here\n")
    return tmp_path


def test_clean_repository_passes(gitleaks: str, repo: Path) -> None:
    assert _scan(gitleaks, repo).returncode == 0


def test_made_up_key_fails_and_is_not_repeated(gitleaks: str, repo: Path) -> None:
    key = _made_up_key()
    _git(repo, "checkout", "-q", "-b", "leak")
    _commit(repo, "settings.txt", f"token = {key}\n")
    result = _scan(gitleaks, repo)
    assert result.returncode == 1
    assert key[4:] not in result.stdout + result.stderr


def test_key_removed_in_a_later_commit_still_fails(gitleaks: str, repo: Path) -> None:
    _commit(repo, "settings.txt", f"token = {_made_up_key()}\n")
    _git(repo, "rm", "-q", "settings.txt")
    _git(repo, "commit", "-q", "-m", "remove")
    assert _scan(gitleaks, repo).returncode == 1


def test_key_on_a_branch_that_is_not_checked_out_fails(gitleaks: str, repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "settings.txt", f"token = {_made_up_key()}\n")
    _git(repo, "checkout", "-q", "main")
    assert _scan(gitleaks, repo).returncode == 1


def test_key_added_only_in_a_merge_resolution_fails(gitleaks: str, repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "readme.txt", "side\n")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "readme.txt", "main\n")
    _git(repo, "merge", "side", check=False)  # conflicts
    _commit(repo, "readme.txt", f"token = {_made_up_key()}\n")
    assert _scan(gitleaks, repo).returncode == 1
