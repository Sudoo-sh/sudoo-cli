"""`sudoo product check --install`: the install test in Docker, with a fake docker command."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from sudoo_cli.product import install
from sudoo_cli.product.check import check_product

from .product_fixtures import manifest_text, write_branch

INSTALLED = (
    "2026-11-28 10:00:00,000 1 INFO sudoo_product_check odoo.modules.loading: Loading module acme_notes\n"
    "2026-11-28 10:00:01,000 1 WARNING sudoo_product_check odoo.addons.acme_notes.models: a field has no string\n"
    "2026-11-28 10:00:01,000 1 WARNING sudoo_product_check odoo.addons.base.models: not ours\n"
)
FAILED = (
    "2026-11-28 10:00:00,000 1 INFO sudoo_product_check odoo.modules.loading: loading acme_notes/security/x.csv\n"
    "2026-11-28 10:00:01,000 1 ERROR sudoo_product_check odoo.registry: Failed to load registry\n"
    "Traceback (most recent call last):\n"
    '  File "x.py", line 1, in <module>\n'
    "KeyError: 'ir.model.access'\n"
)


class FakeDocker:
    """Stands for the docker command: records the calls and answers like docker would.

    Attributes:
        calls: Every command run.
        running: False to answer `docker info` with an error.
        images: The images present.
        log: Odoo's output for the install.
        code: Odoo's exit code.
        timeout: True to make the install time out.
    """

    def __init__(self, log: str = INSTALLED, code: int = 0) -> None:
        """Prepare a docker that works.

        Args:
            log: Odoo's output.
            code: Odoo's exit code.
        """
        self.calls: list[list[str]] = []
        self.running = True
        self.images = {"odoo:20.0", "postgres:16"}
        self.log = log
        self.code = code
        self.timeout = False

    def __call__(self, args: list[str], timeout: float | None) -> subprocess.CompletedProcess[str]:
        """Answer one docker command.

        Args:
            args: The command.
            timeout: Its timeout.

        Returns:
            What docker would return.

        Raises:
            subprocess.TimeoutExpired: For the install, when `timeout` is set.
        """
        self.calls.append(args)
        sub = args[1]
        if sub == "info":
            return subprocess.CompletedProcess(args, 0 if self.running else 1, "27.0\n", "")
        if sub == "image":
            return subprocess.CompletedProcess(args, 0 if args[3] in self.images else 1, "", "")
        if sub == "pull":
            self.images.add(args[2])
            return subprocess.CompletedProcess(args, 0, "", "")
        if sub == "run" and "odoo" in args[-12:]:
            if self.timeout:
                raise subprocess.TimeoutExpired(args, timeout or 0)
            return subprocess.CompletedProcess(args, self.code, self.log, "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def ran(self, *words: str) -> list[list[str]]:
        """The calls that start with these docker words.

        Args:
            *words: Such as "network", "rm".

        Returns:
            The matching calls.
        """
        return [call for call in self.calls if call[1 : 1 + len(words)] == list(words)]


def docker_at(name: str) -> str | None:
    """A `which` that finds docker.

    Args:
        name: The program.

    Returns:
        A path for docker, None for anything else.
    """
    return "/usr/bin/docker" if name == "docker" else None


@pytest.fixture
def branch(tmp_path: Path) -> Path:
    """A valid Odoo 20.0 branch."""
    return write_branch(tmp_path / "product", "20.0")


def test_install_passes(branch: Path) -> None:
    """Test: the modules are installed in odoo:20.0 with a throwaway database, then everything is removed."""
    docker = FakeDocker()
    report = check_product(branch, "20.0", run_install=True, runner=docker, which=docker_at)
    assert [r.status for r in report.install] == ["passed"]
    assert report.status("install") == "warning"  # Odoo's warning about the Product's own module
    assert [f.message for f in report.findings] == [
        "Odoo warned while installing: 2026-11-28 10:00:01,000 1 WARNING sudoo_product_check "
        "odoo.addons.acme_notes.models: a field has no string"
    ]
    odoo = next(call for call in docker.ran("run") if "odoo:20.0" in call)
    assert odoo[odoo.index("-i") + 1] == "acme_notes"
    assert "--stop-after-init" in odoo and "--no-http" in odoo
    assert any(part.endswith(":/mnt/extra-addons/product0:ro") for part in odoo)
    assert docker.ran("network", "create")[0][3] == "--internal"
    assert docker.ran("rm", "-f") and docker.ran("network", "rm")


def test_install_failure_shows_the_reason_and_the_log(branch: Path) -> None:
    """Test: Odoo's error and the traceback's last line make the message; the log's end is kept."""
    docker = FakeDocker(FAILED, code=255)
    report = check_product(branch, "20.0", run_install=True, runner=docker, which=docker_at)
    result = report.install[0]
    assert result.status == "failed"
    assert (
        result.message
        == "Odoo 20.0 could not install the modules: KeyError: 'ir.model.access' (Failed to load registry)"
    )
    assert result.log_tail[-1] == "KeyError: 'ir.model.access'"
    assert report.exit_code() == 1
    assert docker.ran("rm", "-f") and docker.ran("network", "rm")


def test_install_error_lines_fail_even_with_exit_code_zero(branch: Path) -> None:
    """Test: an ERROR line in Odoo's log fails the install test even when Odoo ends with 0."""
    docker = FakeDocker(FAILED.splitlines()[1] + "\n", code=0)
    report = check_product(branch, "20.0", run_install=True, runner=docker, which=docker_at)
    assert report.install[0].status == "failed"
    assert report.install[0].message.endswith("Failed to load registry")


def test_install_timeout_still_cleans_up(branch: Path) -> None:
    """Test: an install that takes too long fails, and the containers and network are removed."""
    docker = FakeDocker()
    docker.timeout = True
    report = check_product(branch, "20.0", run_install=True, install_timeout=5, runner=docker, which=docker_at)
    assert report.install[0].message == "The install took longer than 5 s."
    assert docker.ran("rm", "-f") and docker.ran("network", "rm")


def test_missing_images_are_pulled(branch: Path) -> None:
    """Test: images that are not there are pulled first."""
    docker = FakeDocker()
    docker.images = set()
    lines: list[str] = []
    check_product(branch, "20.0", run_install=True, runner=docker, which=docker_at, progress=lines.append)
    assert [call[2] for call in docker.ran("pull")] == ["odoo:20.0", "postgres:16"]
    assert lines[0] == "Pulling odoo:20.0 (once)..."


def test_no_docker_skips_with_a_message(branch: Path) -> None:
    """Test: without docker, or with docker not running, the test is skipped; it is a note, not a warning."""
    report = check_product(branch, "20.0", run_install=True, runner=FakeDocker(), which=lambda name: None)
    assert report.install[0].status == "skipped"
    assert report.findings[0].level == "info"
    assert "Docker is not installed" in report.findings[0].message
    assert report.exit_code(strict=True) == 0
    assert report.status("install") == "skipped"
    docker = FakeDocker()
    docker.running = False
    report = check_product(branch, "20.0", run_install=True, runner=docker, which=docker_at)
    assert "Docker is not running" in report.install[0].message
    assert docker.ran("run") == []


def test_install_skipped_when_the_checks_fail(branch: Path) -> None:
    """Test: with errors, the install test does not run."""
    (branch / "acme_notes" / "models.py").write_text("def (\n")
    docker = FakeDocker()
    report = check_product(branch, "20.0", run_install=True, runner=docker, which=docker_at)
    assert report.install[0].status == "skipped"
    assert docker.calls == []


def test_install_skipped_for_apps_outside_community(branch: Path) -> None:
    """Test: a Product that needs an Enterprise app or another Product cannot be installed in the Community image."""
    (branch / "sudoo-product.yaml").write_text(manifest_text(depends="\n  odoo: [web_studio]\n  products: [acme-base]"))
    docker = FakeDocker()
    report = check_product(branch, "20.0", run_install=True, runner=docker, which=docker_at)
    assert "needs web_studio, acme-base" in report.install[0].message
    assert docker.calls == []


def test_run_command_runs_without_a_shell(tmp_path: Path) -> None:
    """Test: the real runner returns the output and the exit code."""
    done = install.run_command(["python3", "-c", "print('ok')"], 30)
    assert (done.returncode, done.stdout.strip()) == (0, "ok")
    assert install.InstallResult("20.0", "passed", "ok").as_json()["status"] == "passed"
