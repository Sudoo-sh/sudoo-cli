"""The optional install test of `sudoo product check --install`: install the Product's modules in a throwaway Odoo.

It starts a private Docker network, a throwaway PostgreSQL and the official `odoo:<version>` image with the
Product's module folders mounted read-only, installs the modules with `--stop-after-init`, reads Odoo's log and
removes everything again, whatever happens. Nothing is published on a port. When Docker is missing or not running
the test is skipped with a message.
"""

from __future__ import annotations

import contextlib
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# The PostgreSQL image of the throwaway database.
POSTGRES_IMAGE = "postgres:16"
# How long the whole install may take by default, in seconds (pulling the images is not counted).
DEFAULT_TIMEOUT = 1200.0
# How long pulling one image may take, in seconds.
PULL_TIMEOUT = 1800.0
# Odoo log lines that make the test fail.
_FAILURE = re.compile(r"^\S+ \S+ \d+ (ERROR|CRITICAL) \S+ ")
_WARNING = re.compile(r"^\S+ \S+ \d+ WARNING ")
# The last line of a Python traceback: "KeyError: 'ir.model.access'", "odoo.tools.convert.ParseError: ...".
_EXCEPTION = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit)\b.*")

# Runs one command: (arguments, timeout in seconds or None) -> the finished process (text output).
Runner = Callable[[list[str], float | None], "subprocess.CompletedProcess[str]"]


def run_command(args: list[str], timeout: float | None) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell and collect its output.

    Args:
        args: The program and its arguments.
        timeout: Seconds to wait, or None.

    Returns:
        The finished process, with stdout and stderr as text.

    Raises:
        subprocess.TimeoutExpired: When it takes longer than `timeout`.
    """
    return subprocess.run(  # noqa: S603 - fixed program, arguments built by this module
        args, capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace"
    )


@dataclass
class InstallResult:
    """How the install test of one Odoo version went.

    Attributes:
        version: The Odoo version.
        status: "passed", "failed" or "skipped".
        message: One line for people.
        errors: Odoo's ERROR and CRITICAL log lines (at most 20).
        warnings: Odoo's WARNING lines about the Product's modules (at most 20).
        log_tail: The last lines of Odoo's log (at most 40), to show when it failed.
        seconds: How long the install took.
    """

    version: str
    status: str
    message: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    log_tail: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def as_json(self) -> dict[str, object]:
        """The result for `--json`.

        Returns:
            A dict with every attribute.
        """
        return {
            "version": self.version,
            "status": self.status,
            "message": self.message,
            "errors": self.errors,
            "warnings": self.warnings,
            "log_tail": self.log_tail,
            "seconds": round(self.seconds, 1),
        }


def install_test(
    version: str,
    addons_dirs: list[Path],
    modules: list[str],
    timeout: float = DEFAULT_TIMEOUT,
    runner: Runner = run_command,
    which: Callable[[str], str | None] = shutil.which,
    progress: Callable[[str], None] | None = None,
) -> InstallResult:
    """Install the modules in a throwaway Odoo of `version` and report how it went.

    Args:
        version: The Odoo version, such as "20.0"; the image is `odoo:<version>`.
        addons_dirs: The folders that hold the Product's modules (each is mounted read-only).
        modules: The modules to install.
        timeout: Seconds the install may take.
        runner: Runs a command (tests replace it).
        which: Finds a program on PATH (tests replace it).
        progress: Called with a line of progress for people, or None.

    Returns:
        The `InstallResult`. It is "skipped" when Docker is missing or not running.

    Side effects:
        Creates and always removes a Docker network and two containers; pulls the images when they are missing.
    """
    say = progress or (lambda line: None)
    docker = which("docker")
    if not docker:
        return InstallResult(version, "skipped", "Docker is not installed, so the install test was skipped.")
    try:
        if runner([docker, "info", "--format", "{{.ServerVersion}}"], 60).returncode != 0:
            return InstallResult(
                version,
                "skipped",
                "Docker is not running (or this user cannot use it), so the install test was skipped.",
            )
    except subprocess.TimeoutExpired:
        return InstallResult(version, "skipped", "Docker did not answer, so the install test was skipped.")
    image = f"odoo:{version}"
    for name in (image, POSTGRES_IMAGE):
        if runner([docker, "image", "inspect", name], 60).returncode != 0:
            say(f"Pulling {name} (once)...")
            try:
                pulled = runner([docker, "pull", name], PULL_TIMEOUT)
            except subprocess.TimeoutExpired:
                return InstallResult(version, "failed", f"Pulling {name} took longer than {PULL_TIMEOUT:.0f} s.")
            if pulled.returncode != 0:
                return InstallResult(
                    version, "failed", f"Could not pull {name}: {(pulled.stderr or pulled.stdout).strip()[-300:]}"
                )
    ident = secrets.token_hex(4)
    network = f"sudoo-product-check-{ident}"
    database, odoo = f"{network}-db", f"{network}-odoo"
    started = time.monotonic()
    try:
        created = runner([docker, "network", "create", "--internal", network], 60)
        if created.returncode != 0:
            return InstallResult(version, "failed", f"Could not create a Docker network: {created.stderr.strip()}")
        db = runner(
            [docker, "run", "-d", "--rm", "--name", database, "--network", network,
             "-e", "POSTGRES_USER=odoo", "-e", "POSTGRES_PASSWORD=odoo", "-e", "POSTGRES_DB=postgres",
             POSTGRES_IMAGE],
            120,
        )  # fmt: skip
        if db.returncode != 0:
            return InstallResult(version, "failed", f"Could not start PostgreSQL: {db.stderr.strip()[-300:]}")
        mounts: list[str] = []
        paths: list[str] = []
        for index, folder in enumerate(addons_dirs):
            target = f"/mnt/extra-addons/product{index}"
            mounts += ["-v", f"{folder.resolve()}:{target}:ro"]
            paths.append(target)
        say(f"Installing {', '.join(modules)} in Odoo {version} (a throwaway database)...")
        done = runner(
            [docker, "run", "--rm", "--name", odoo, "--network", network,
             "-e", f"HOST={database}", "-e", "USER=odoo", "-e", "PASSWORD=odoo", *mounts,
             image, "odoo", "-d", "sudoo_product_check", "-i", ",".join(modules), "--stop-after-init",
             "--no-http", f"--addons-path={','.join(paths)}", "--log-level=info"],
            timeout,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return InstallResult(
            version, "failed", f"The install took longer than {timeout:.0f} s.", seconds=time.monotonic() - started
        )
    finally:
        for cleanup in ([docker, "rm", "-f", odoo, database], [docker, "network", "rm", network]):
            with contextlib.suppress(subprocess.TimeoutExpired):
                runner(cleanup, 120)
    seconds = time.monotonic() - started
    lines = (done.stdout + "\n" + done.stderr).splitlines()
    errors = [line for line in lines if _FAILURE.match(line)][:20]
    mentions = tuple(f"odoo.addons.{module}" for module in modules) + tuple(f" {module}:" for module in modules)
    warnings = [line for line in lines if _WARNING.match(line) and any(m in line for m in mentions)][:20]
    tail = [line for line in lines if line.strip()][-40:]
    if done.returncode != 0 or errors:
        exceptions = [line for line in lines if _EXCEPTION.match(line)]
        first = _FAILURE.sub("", errors[0]).split(": ", 1)[-1] if errors else f"exit code {done.returncode}"
        if exceptions:
            first = f"{exceptions[-1].strip()} ({first})"
        return InstallResult(
            version, "failed", f"Odoo {version} could not install the modules: {first}", errors, warnings, tail, seconds
        )
    return InstallResult(
        version,
        "passed",
        f"Odoo {version} installed {', '.join(modules)} in {seconds:.0f} s.",
        [],
        warnings,
        [],
        seconds,
    )
