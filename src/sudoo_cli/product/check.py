"""`sudoo product check`: is a repository a valid Sudoo.sh Product, ready to be added in the panel?

A Product repository has `sudoo-product.yaml` at the top of every version branch, and one branch per Odoo version,
named in the manifest's `versions`, holding that version's modules (under `path`, else at the top). The format is the
panel's own JSON Schema (`sudoo-product.schema.json`, a copy of the panel's `docs/schemas/sudoo-product.schema.json`).

The checks, run on each version branch:

* manifest: the file reads as YAML and matches the schema; it names this branch for its version; the changelog and
  Starter Data files it names exist inside the repository;
* images: the logo (PNG of at least 128x128, or a safe SVG), the banner (at least 1600x400) and the screenshots
  exist, have a supported format and size, and are at most 5 MB;
* modules: every module in `modules` is in the branch with a valid `__manifest__.py` whose version starts with the
  Odoo version, is installable and has the data files it lists;
* depends: every module's depends is one of the Product's modules, a declared dependency, or a standard Odoo
  Community app of that version (the lists in `odoo_apps/`);
* enterprise: no Odoo Enterprise code inside the Product (licence OEEL-1, author Odoo S.A., or an Enterprise
  module's name);
* python: every Python file compiles; xml: every XML file is well-formed;
* translations (warnings only): the manifest's texts have Arabic, and every module has `i18n/ar.po`;
* install (with --install): the modules install in the official `odoo:<version>` Docker image.

Each branch is read from the folder itself when it is checked out, else from git (`git archive` of the local branch
or of `origin/<branch>`), so `sudoo product check` on the main branch checks every version.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

from . import images, install, schema, yamlish

# The manifest's file name, at the top of every version branch.
MANIFEST = "sudoo-product.yaml"

# The checks, in report order, with the line shown for each.
CHECKS: dict[str, str] = {
    "manifest": "sudoo-product.yaml matches the schema",
    "images": "logo, banner and screenshots",
    "modules": "modules and their __manifest__.py",
    "depends": "every depends can be found",
    "enterprise": "no Odoo Enterprise code",
    "python": "Python files compile",
    "xml": "XML files are well-formed",
    "translations": "English and Arabic texts",
    "install": "install test in Docker (--install)",
}


@dataclass(frozen=True)
class ImageRule:
    """What an image must be.

    Attributes:
        formats: The accepted formats.
        min_width: Minimum width in pixels.
        min_height: Minimum height in pixels.
        max_bytes: Largest accepted file.
        square: True when a non-square image gets a warning.
        soft: True when a smaller image only gets a warning.
    """

    formats: tuple[str, ...]
    min_width: int
    min_height: int
    max_bytes: int = 5 * 1024 * 1024
    square: bool = False
    soft: bool = False


# The image rules: the panel's (logo, banner, 5 MB), and a recommended size for screenshots.
LOGO = ImageRule(("svg", "png"), 128, 128, square=True)
BANNER = ImageRule(("png", "jpeg", "webp"), 1600, 400)
SCREENSHOT = ImageRule(("png", "jpeg", "webp"), 1280, 720, soft=True)

# Names of Odoo Enterprise modules: a Product's own module must never use one.
ENTERPRISE_MODULES = frozenset(
    {
        "web_enterprise", "web_studio", "website_studio", "web_gantt", "web_map", "web_cohort", "web_grid",
        "web_dashboard", "web_mobile", "account_accountant", "account_reports", "account_asset", "account_budget",
        "account_consolidation", "accountant", "sale_subscription", "sale_renting", "helpdesk", "planning",
        "appointment", "sign", "documents", "knowledge", "social", "marketing_automation", "quality",
        "quality_control", "mrp_plm", "mrp_workorder", "mrp_maintenance", "voip", "industry_fsm", "approvals",
        "timesheet_grid", "hr_appraisal", "hr_payroll", "hr_referral", "stock_barcode", "data_cleaning",
        "data_merge", "iot", "pos_enterprise", "spreadsheet_edition", "website_enterprise", "sale_amazon",
        "frontdesk", "room", "whatsapp",
    }
)  # fmt: skip
_ODOO_SA = re.compile(r"\bodoo\s*s\.?\s*a\b\.?", re.IGNORECASE)
# The fields of a Starter Data file (the panel's template format).
_STARTER_FIELDS = {"name", "description", "demo", "language", "company", "modules", "records", "versions"}
# Folders never read inside a module.
_SKIP_DIRS = {"__pycache__", "node_modules"}


@dataclass
class Finding:
    """One problem found.

    Attributes:
        level: "error" (the Product cannot be used), "warning" (should be fixed) or "info" (for the record).
        check: The check that found it, a key of `CHECKS`.
        message: What is wrong.
        fix: How to fix it.
        file: The file concerned, relative to the branch's top ("" when none).
        version: The Odoo version concerned ("" for the folder that was checked as a whole).
    """

    level: str
    check: str
    message: str
    fix: str = ""
    file: str = ""
    version: str = ""

    def as_json(self) -> dict[str, str]:
        """The finding for `--json`.

        Returns:
            A dict with every attribute.
        """
        return {
            "level": self.level,
            "check": self.check,
            "message": self.message,
            "fix": self.fix,
            "file": self.file,
            "version": self.version,
        }


@dataclass
class VersionTree:
    """Where the files of one Odoo version's branch were read from.

    Attributes:
        version: The Odoo version, such as "20.0".
        branch: The branch named for it in `versions`.
        root: The folder holding the branch's files, or None when the branch could not be read.
        source: "checkout" (the folder itself), "git" (read from git) or "missing".
    """

    version: str
    branch: str
    root: Path | None
    source: str


@dataclass
class Report:
    """Everything `sudoo product check` found.

    Attributes:
        path: The checked folder.
        slug: The Product's slug, when the manifest has one.
        findings: The problems, in the order found.
        versions: The Odoo versions checked and where their files came from.
        ran: The checks that ran.
        install: The install test results, one per version (with --install).
    """

    path: Path
    slug: str = ""
    findings: list[Finding] = field(default_factory=list)
    versions: list[VersionTree] = field(default_factory=list)
    ran: list[str] = field(default_factory=list)
    install: list[install.InstallResult] = field(default_factory=list)

    def add(self, level: str, check: str, message: str, fix: str = "", file: str = "", version: str = "") -> None:
        """Record a finding (once: the same finding twice is kept once).

        Args:
            level: "error", "warning" or "info".
            check: The check's key.
            message: What is wrong.
            fix: How to fix it.
            file: The file concerned.
            version: The Odoo version concerned.
        """
        self.mark(check)
        finding = Finding(level, check, message, fix, file, version)
        if finding not in self.findings:
            self.findings.append(finding)

    def mark(self, *checks: str) -> None:
        """Record that checks ran.

        Args:
            *checks: The checks' keys.
        """
        self.ran.extend(check for check in checks if check not in self.ran)

    def count(self, level: str) -> int:
        """How many findings have a level.

        Args:
            level: "error", "warning" or "info".

        Returns:
            The number.
        """
        return sum(1 for finding in self.findings if finding.level == level)

    def status(self, check: str) -> str:
        """The outcome of one check.

        Args:
            check: The check's key.

        Returns:
            "error", "warning", "ok" or "skipped" (did not run; for "install": every install test was skipped).
        """
        if check not in self.ran or (check == "install" and all(r.status == "skipped" for r in self.install)):
            return "skipped"
        levels = {finding.level for finding in self.findings if finding.check == check}
        return "error" if "error" in levels else "warning" if "warning" in levels else "ok"

    def exit_code(self, strict: bool = False) -> int:
        """The exit code: 0 ready, 1 errors, 2 warnings only when `strict`.

        Args:
            strict: True when warnings make the check fail too.

        Returns:
            The exit code.
        """
        if self.count("error"):
            return 1
        if strict and self.count("warning"):
            return 2
        return 0

    def as_json(self, strict: bool = False) -> dict[str, Any]:
        """The report for `--json`.

        Args:
            strict: Whether --strict was given (it changes the exit code).

        Returns:
            A dict: product, path, versions, checks, findings, install, errors, warnings and exit_code.
        """
        return {
            "product": self.slug or None,
            "path": str(self.path),
            "versions": [{"version": v.version, "branch": v.branch, "source": v.source} for v in self.versions],
            "checks": {check: self.status(check) for check in CHECKS},
            "findings": [finding.as_json() for finding in self.findings],
            "install": [result.as_json() for result in self.install],
            "errors": self.count("error"),
            "warnings": self.count("warning"),
            "exit_code": self.exit_code(strict),
        }


@cache
def standard_apps(version: str) -> frozenset[str] | None:
    """The standard Odoo Community apps of a version, from the list shipped in `odoo_apps/`.

    Args:
        version: The Odoo version, such as "19.0".

    Returns:
        The technical names, or None when no list is shipped for that version.
    """
    entry = resources.files(__package__).joinpath("odoo_apps", f"{version}.txt")
    if not entry.is_file():
        return None
    lines = entry.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def _git(root: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess[Any]:
    """Run git in a folder.

    Args:
        root: The folder.
        *args: git's arguments.
        binary: True to keep stdout as bytes.

    Returns:
        The finished process (an exit code 127 when git is not installed).
    """
    empty: Any = b"" if binary else ""
    try:
        return subprocess.run(  # noqa: S603 - fixed program, arguments built here
            ["git", "-C", str(root), *args],  # noqa: S607 - git from PATH
            capture_output=True,
            text=not binary,
            check=False,
            timeout=120,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(args, 127, empty, empty)


def current_branch(root: Path) -> str | None:
    """The branch checked out in a folder.

    Args:
        root: The folder.

    Returns:
        The branch name; in CI with a detached checkout, GITHUB_HEAD_REF or GITHUB_REF_NAME; None otherwise.
    """
    found = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
    if found.returncode == 0 and found.stdout.strip():
        return str(found.stdout.strip())
    return os.environ.get("GITHUB_HEAD_REF") or os.environ.get("GITHUB_REF_NAME") or None


def _export(root: Path, branch: str, into: Path) -> Path | None:
    """Copy a branch's files out of git, without touching the working folder.

    Args:
        root: A folder inside the repository (the Product's top).
        branch: The branch; the local one is used, else `origin/<branch>`.
        into: An empty folder that only its owner can open; the files go to a folder in it.

    Returns:
        The folder that matches `root` inside the copy, or None when the branch does not exist.
    """
    prefix = str(_git(root, "rev-parse", "--show-prefix").stdout).strip()
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        if _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").returncode == 0:
            archive = _git(root, "archive", "--format=tar", ref, binary=True)
            if archive.returncode != 0:
                return None
            # the install test's container runs as another user and mounts folders below `files`, which it can read;
            # `into` itself stays closed to the other users of this computer
            files = into / "files"
            files.mkdir()
            with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
                tar.extractall(files, filter="data")
            files.chmod(0o755)
            return files / prefix if prefix else files
    return None


def _text_of(value: Any, lang: str) -> str:
    """One language of a {en, ar} text.

    Args:
        value: The text mapping (anything; non-mappings give "").
        lang: "en" or "ar".

    Returns:
        The text, or "" when missing.
    """
    if isinstance(value, dict) and isinstance(value.get(lang), str):
        return str(value[lang]).strip()
    return ""


def _inside(root: Path, relative: str) -> Path | None:
    """A path from the manifest, only when it stays inside the branch.

    Args:
        root: The branch's top folder.
        relative: The path written in the manifest.

    Returns:
        The full path, or None when it leaves the branch.
    """
    try:
        target = (root / relative).resolve()
        return target if target.is_relative_to(root.resolve()) else None
    except (OSError, ValueError):
        return None


def _files(folder: Path) -> Iterator[Path]:
    """Every file of a module, skipping hidden folders and caches.

    Args:
        folder: The module's folder.

    Yields:
        The files' paths.
    """
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


# How to fix a schema problem, by the manifest's top-level field.
_SCHEMA_FIXES = {
    "schema": "Start the file with: schema: 1",
    "slug": "Lowercase letters, digits and dashes, at most 40, starting with a letter or digit: slug: acme-sales",
    "name": "Give the name per language, at most 200 characters: name: {en: Sales Pack, ar: حزمة المبيعات}",
    "summary": "One or two sentences per language, at most 200 characters each: summary: {en: ..., ar: ...}",
    "description": "A Markdown text per language, under description: en: | (and ar: |).",
    "author": "author: {name: Acme, website: https://acme.example, email: support@acme.example}",
    "logo": "logo: assets/logo.svg (an SVG, or a square PNG of at least 128x128).",
    "banner": "banner: assets/banner.png (PNG, JPEG or WebP, at least 1600x400).",
    "screenshots": "screenshots: a list of paths, such as [assets/screenshots/list.png] (at most 12).",
    "category": "One of: accounting, sales, crm, inventory, manufacturing, point_of_sale, website, ecommerce, "
    "human_resources, project, services, marketing, productivity, localisation, reporting, integrations, technical, "
    "industry, other.",
    "tags": "Up to 12 short words: lowercase letters, digits and dashes.",
    "licence": "licence: LGPL-3 (or OPL-1, Proprietary, ...); note the spelling licence.",
    "versions": 'Map each Odoo version to its branch, both quoted: versions: {"19.0": "19.0", "20.0": "20.0"}',
    "path": "path: the folder that holds the modules (leave it out when they are at the top).",
    "modules": "List the technical names of the Product's modules: modules: [acme_sales]",
    "depends": "depends: {products: [other-product-slug], odoo: [sale_management]}",
    "starter_data": "starter_data: a list of {id: sample-notes, path: starter-data/sample-notes.yaml}",
    "changelog": "changelog: CHANGELOG.md",
}


class _Checker:
    """Runs the checks of one Product folder and fills a `Report`."""

    def __init__(self, path: Path, report: Report, stack: contextlib.ExitStack) -> None:
        """Prepare.

        Args:
            path: The Product's folder.
            report: The report to fill.
            stack: Holds the temporary folders of branches read from git until the check ends.
        """
        self.root = path
        self.report = report
        self.stack = stack
        self.checked: set[str] = set()

    # ----- manifest -----

    def load(self, root: Path, version: str = "") -> dict[str, Any] | None:
        """Read a branch's `sudoo-product.yaml` and check it against the schema.

        Args:
            root: The branch's top folder.
            version: The Odoo version of the branch ("" for the folder given on the command line).

        Returns:
            The manifest as a dict, or None when it cannot be read as one.
        """
        self.report.mark("manifest")
        file = root / MANIFEST
        if not file.is_file():
            others = [name for name in ("sudoo-product.yml", "sudoo_product.yaml") if (root / name).is_file()]
            where = f"branch for Odoo {version}" if version else str(root)
            self.report.add(
                "error",
                "manifest",
                f"There is no {MANIFEST} at the top of the {where}.",
                f"Rename {others[0]} to {MANIFEST}." if others else f"Copy {MANIFEST} from the Product template.",
                MANIFEST,
                version,
            )
            return None
        try:
            data = yamlish.loads(file.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            self.report.add(
                "error", "manifest", f"{MANIFEST} is not UTF-8 text.", "Save it as UTF-8.", MANIFEST, version
            )
            return None
        except yamlish.YamlError as error:
            self.report.add(
                "error",
                "manifest",
                f"{MANIFEST} is not valid YAML ({error}).",
                "Fix the line shown; compare with the template's sudoo-product.yaml.",
                MANIFEST,
                version,
            )
            return None
        if not isinstance(data, dict):
            self.report.add(
                "error",
                "manifest",
                f"{MANIFEST} must hold 'field: value' lines.",
                "Start from the template's sudoo-product.yaml.",
                MANIFEST,
                version,
            )
            return None
        if isinstance(data.get("slug"), str) and not self.report.slug:
            self.report.slug = data["slug"]
        for problem in schema.validate(data):
            top = problem.path.split(".", 1)[0].split("[", 1)[0]
            self.report.add(
                "error",
                "manifest",
                f"{problem.path or 'the manifest'}: {problem.message}.",
                _SCHEMA_FIXES.get(top, "Compare with the template's sudoo-product.yaml."),
                MANIFEST,
                version,
            )
        return data

    def branch_checks(self, root: Path, manifest: dict[str, Any], version: str) -> None:
        """The checks of a branch's own files: images, Starter Data, changelog and texts.

        The same manifest and files on several branches are checked once.

        Args:
            root: The branch's top folder.
            manifest: Its manifest.
            version: The Odoo version ("" for the folder given on the command line).
        """
        names = [manifest.get("logo"), manifest.get("banner"), manifest.get("changelog")]
        names += list(manifest.get("screenshots") or []) if isinstance(manifest.get("screenshots"), list) else []
        starter = manifest.get("starter_data")
        names += (
            [entry.get("path") for entry in starter or [] if isinstance(entry, dict)]
            if isinstance(starter, list)
            else []
        )
        digest = hashlib.sha256(repr(sorted(manifest.items(), key=str)).encode())
        for name in names:
            target = _inside(root, name) if isinstance(name, str) else None
            digest.update(target.read_bytes() if target is not None and target.is_file() else b"-")
        if digest.hexdigest() in self.checked:
            return
        self.checked.add(digest.hexdigest())
        self.check_images(root, manifest, version)
        self.check_files(root, manifest, version)
        self.check_texts(manifest, version)

    def check_files(self, root: Path, manifest: dict[str, Any], version: str) -> None:
        """Check the changelog, the Starter Data files and the licence.

        Args:
            root: The branch's top folder.
            manifest: Its manifest.
            version: The Odoo version.
        """
        if isinstance(manifest.get("changelog"), str):
            self.existing(root, manifest["changelog"], "changelog", "manifest", version)
        starter = manifest.get("starter_data")
        for entry in starter if isinstance(starter, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                target = self.existing(root, entry["path"], f"starter data {entry.get('id')}", "manifest", version)
                if target is not None:
                    self.check_starter(target, entry["path"], version)
        depends = manifest.get("depends")
        products = depends.get("products") if isinstance(depends, dict) else None
        if isinstance(products, list) and manifest.get("slug") in products:
            self.report.add(
                "error",
                "manifest",
                "depends.products names the Product itself.",
                "Remove its own slug from depends.products.",
                MANIFEST,
                version,
            )
        if str(manifest.get("licence") or "").strip().upper() == "OEEL-1":
            self.report.add(
                "error",
                "enterprise",
                "The Product's licence is OEEL-1, the Odoo Enterprise licence.",
                "A Product never holds Odoo Enterprise code; use your own licence (LGPL-3, OPL-1, Proprietary, ...).",
                MANIFEST,
                version,
            )

    def check_starter(self, target: Path, relative: str, version: str) -> None:
        """Check that a Starter Data file is in the panel's template format (YAML or JSON).

        Args:
            target: The file.
            relative: Its path in the branch.
            version: The Odoo version.
        """
        fix = "Use the panel's template format: name, description, demo, language, company, modules, records, versions."
        try:
            data = yamlish.loads(target.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, yamlish.YamlError) as error:
            self.report.add("error", "manifest", f"{relative} cannot be read ({error}).", fix, relative, version)
            return
        if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
            self.report.add("error", "manifest", f"{relative} has no name.", fix, relative, version)
            return
        unknown = sorted(str(key) for key in data if key not in _STARTER_FIELDS)
        if unknown:
            self.report.add(
                "error", "manifest", f"{relative}: unknown field(s) {', '.join(unknown)}.", fix, relative, version
            )
        records = data.get("records") or []
        for index, record in enumerate(records if isinstance(records, list) else [None]):
            if not isinstance(record, dict) or not isinstance(record.get("model"), str) or not record.get("values"):
                self.report.add(
                    "error",
                    "manifest",
                    f"{relative}: records[{index + 1}] needs a model and values.",
                    "Each record is {model: example.note, values: {name: ...}, key: optional_key}.",
                    relative,
                    version,
                )

    def existing(self, root: Path, relative: str, what: str, check: str, version: str) -> Path | None:
        """A file the manifest names, when it is inside the branch and exists; else record an error.

        Args:
            root: The branch's top folder.
            relative: The path written in the manifest.
            what: What the file is, for the message.
            check: The check to record the error under.
            version: The Odoo version.

        Returns:
            The full path, or None.
        """
        target = _inside(root, relative)
        if target is None:
            self.report.add(
                "error",
                check,
                f"The {what} {relative} points outside the repository.",
                "Use a path inside it.",
                relative,
                version,
            )
            return None
        if not target.is_file():
            self.report.add(
                "error",
                check,
                f"The {what} {relative} is not in the branch.",
                f"Add the file at {relative}, or correct the path in {MANIFEST}.",
                relative,
                version,
            )
            return None
        return target

    # ----- images -----

    def check_images(self, root: Path, manifest: dict[str, Any], version: str) -> None:
        """Check the logo, the banner and the screenshots.

        Args:
            root: The branch's top folder.
            manifest: Its manifest.
            version: The Odoo version.
        """
        self.report.mark("images")
        for key, rule in (("logo", LOGO), ("banner", BANNER)):
            if isinstance(manifest.get(key), str):
                self.check_image(root, manifest[key], key, rule, version)
            elif key not in manifest:
                self.report.add(
                    "warning",
                    "images",
                    f"The manifest names no {key}.",
                    f"Add {_SCHEMA_FIXES[key]}",
                    MANIFEST,
                    version,
                )
        shots = manifest.get("screenshots")
        for index, shot in enumerate(shots if isinstance(shots, list) else []):
            if isinstance(shot, str):
                self.check_image(root, shot, f"screenshot {index + 1}", SCREENSHOT, version)
        if not shots:
            self.report.add(
                "warning",
                "images",
                "The Product has no screenshots.",
                "Add a few screenshots (1280x720 or larger) under screenshots: in the manifest.",
                MANIFEST,
                version,
            )

    def check_image(self, root: Path, relative: str, what: str, rule: ImageRule, version: str) -> None:
        """Check one image against its rule.

        Args:
            root: The branch's top folder.
            relative: The path written in the manifest.
            what: "logo", "banner" or "screenshot N".
            rule: The rule it must follow.
            version: The Odoo version.
        """
        target = self.existing(root, relative, what, "images", version)
        if target is None:
            return
        size = target.stat().st_size
        if size > rule.max_bytes:
            self.report.add(
                "error",
                "images",
                f"The {what} {relative} is {size / 1024 / 1024:.1f} MB; at most {rule.max_bytes // 1024 // 1024} MB.",
                "Compress it (for example with oxipng, or a lower JPEG or WebP quality).",
                relative,
                version,
            )
            return
        info = images.read(target)
        formats = " or ".join(f.upper() for f in rule.formats)
        if info.format is None or info.format not in rule.formats:
            kind = "not an image" if info.format is None else f"a {info.format.upper()} image"
            self.report.add(
                "error", "images", f"The {what} {relative} is {kind}.", f"Use a {formats} image.", relative, version
            )
            return
        for problem in info.problems:
            self.report.add(
                "error", "images", f"The {what} {relative}: {problem}.", "Export the image again.", relative, version
            )
        if info.width is None or info.height is None:
            return
        if info.format != "svg" and (info.width < rule.min_width or info.height < rule.min_height):
            self.report.add(
                "warning" if rule.soft else "error",
                "images",
                f"The {what} {relative} is {info.width}x{info.height} pixels; "
                f"{'it should be' if rule.soft else 'it must be'} at least {rule.min_width}x{rule.min_height}.",
                f"Export it at {rule.min_width}x{rule.min_height} or larger.",
                relative,
                version,
            )
        elif rule.square and info.width != info.height:
            self.report.add(
                "warning",
                "images",
                f"The {what} {relative} is {info.width}x{info.height}; a square image looks best.",
                "Crop it to a square.",
                relative,
                version,
            )

    # ----- translations of the manifest -----

    def check_texts(self, manifest: dict[str, Any], version: str) -> None:
        """Warn about manifest texts without Arabic.

        Args:
            manifest: The manifest.
            version: The Odoo version.
        """
        self.report.mark("translations")
        for name in ("name", "summary", "description"):
            value = manifest.get(name)
            if isinstance(value, dict) and _text_of(value, "en") and not _text_of(value, "ar"):
                self.report.add(
                    "warning",
                    "translations",
                    f"{name} has no Arabic text.",
                    f"Add {name}: ar: ... next to en: (Arabic readers see it in Arabic).",
                    MANIFEST,
                    version,
                )

    # ----- versions and branches -----

    def version_trees(self, manifest: dict[str, Any], wanted: str | None) -> list[VersionTree]:
        """Find the files of each Odoo version to check.

        Args:
            manifest: The manifest of the folder given on the command line.
            wanted: The version given with --version, or None for the checked-out one (or every one).

        Returns:
            One `VersionTree` per version to check; errors are recorded for versions that cannot be read.
        """
        raw = manifest.get("versions")
        versions = {str(k): str(v) for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}
        if not versions:
            return []
        if wanted is not None and wanted not in versions:
            self.report.add(
                "error",
                "manifest",
                f"Odoo {wanted} is not in versions ({', '.join(versions)}).",
                f'Add "{wanted}": "<its branch>" under versions, or check another version.',
                MANIFEST,
            )
            return []
        is_git = _git(self.root, "rev-parse", "--is-inside-work-tree").returncode == 0
        here = current_branch(self.root) if is_git else None
        if wanted is not None:
            chosen = [wanted]
        elif here is not None and here in versions.values():
            chosen = [version for version, branch in versions.items() if branch == here][:1]
        elif not is_git and len(versions) > 1:
            self.report.add(
                "error",
                "modules",
                "This folder is not a git repository, so its Odoo version cannot be told from its branch.",
                f"Say which version it holds: --version {next(iter(versions))}",
            )
            return []
        else:
            chosen = list(versions)
        trees: list[VersionTree] = []
        for version in chosen:
            branch = versions[version]
            if not is_git or branch == here:
                trees.append(VersionTree(version, branch, self.root, "checkout"))
                continue
            folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="sudoo-product-"))).resolve()
            exported = _export(self.root, branch, folder)
            if exported is None:
                self.report.add(
                    "error",
                    "modules",
                    f"Branch {branch} (Odoo {version}) is not in this repository.",
                    f"Create and push the branch {branch}, or fetch it: git fetch origin {branch}",
                    version=version,
                )
                trees.append(VersionTree(version, branch, None, "missing"))
                continue
            trees.append(VersionTree(version, branch, exported, "git"))
        return trees

    # ----- modules -----

    def check_version(self, tree: VersionTree, manifest: dict[str, Any]) -> dict[str, Path]:
        """Run the module checks on one version's files.

        Args:
            tree: The version's files.
            manifest: That branch's manifest.

        Returns:
            {module: folder} for the Product's modules that were found.
        """
        self.report.mark("modules", "depends", "enterprise", "python", "xml", "translations")
        if tree.root is None:
            return {}
        version, root = tree.version, tree.root
        versions = manifest.get("versions")
        if isinstance(versions, dict) and versions.get(version) != tree.branch:
            named = versions.get(version)
            self.report.add(
                "error",
                "manifest",
                f"The {MANIFEST} of branch {tree.branch} "
                + (f"maps Odoo {version} to branch {named}." if named else f"does not list Odoo {version}."),
                f'Set versions: "{version}": "{tree.branch}" in the {MANIFEST} of branch {tree.branch}.',
                MANIFEST,
                version,
            )
        relative = manifest.get("path") if isinstance(manifest.get("path"), str) else ""
        folder = _inside(root, relative or ".")
        if folder is None or not folder.is_dir():
            self.report.add(
                "error",
                "modules",
                f"The modules folder {relative} is not in branch {tree.branch}.",
                f"Create it, or correct path: in {MANIFEST}.",
                MANIFEST,
                version,
            )
            return {}
        listed = [m for m in manifest.get("modules") or [] if isinstance(m, str)]
        present = {p.name for p in folder.iterdir() if (p / "__manifest__.py").is_file()}
        found: dict[str, Path] = {}
        where = f" in {relative}" if relative else ""
        for module in listed:
            if module not in present:
                fix = (
                    f"Put the folder {module}/ with its __manifest__.py{where} on branch {tree.branch}, "
                    "or remove it from modules."
                )
                if (root / ".gitmodules").is_file() and tree.source == "git":
                    fix += " If it is a git submodule, check that branch out with its submodules and check it there."
                self.report.add(
                    "error",
                    "modules",
                    f"Module {module} is not in branch {tree.branch}{where}.",
                    fix,
                    version=version,
                )
                continue
            found[module] = folder / module
        datas = {module: self.check_module(module, path, tree) for module, path in found.items()}
        self.check_depends(tree, manifest, listed, present, found, datas)
        for module, path in found.items():
            self.check_sources(module, path, root, version)
        return found

    def check_depends(
        self,
        tree: VersionTree,
        manifest: dict[str, Any],
        listed: list[str],
        present: set[str],
        found: dict[str, Path],
        datas: dict[str, dict[str, Any] | None],
    ) -> None:
        """Check that every module's depends can be found.

        Args:
            tree: The version's files.
            manifest: That branch's manifest.
            listed: The Product's modules.
            present: The modules in the branch's modules folder.
            found: The Product's modules found, with their folders.
            datas: Their `__manifest__.py` as dicts (None when unreadable).
        """
        version = tree.version
        root = tree.root or Path()
        apps = standard_apps(version)
        raw = manifest.get("depends")
        depends: dict[str, Any] = raw if isinstance(raw, dict) else {}
        declared = {a for a in depends.get("odoo") or [] if isinstance(a, str)}
        products = [p for p in depends.get("products") or [] if isinstance(p, str)]
        unchecked: set[str] = set()
        for module, data in datas.items():
            needs = data.get("depends") if data is not None else None
            for dep in needs if isinstance(needs, list) else []:
                if not isinstance(dep, str) or dep in listed or dep in declared or (apps is not None and dep in apps):
                    continue
                rel = str((found[module] / "__manifest__.py").relative_to(root))
                if dep in present:
                    self.report.add(
                        "error",
                        "depends",
                        f"{module} depends on {dep}, which is in the branch but not in the Product's modules.",
                        f"Add {dep} to modules in {MANIFEST}.",
                        rel,
                        version,
                    )
                elif apps is None:
                    unchecked.add(dep)
                elif products:
                    self.report.add(
                        "warning",
                        "depends",
                        f"{module} depends on {dep}, which is not a standard Odoo {version} app; "
                        f"it is taken to come from {', '.join(products)}.",
                        f"If it does not, add it to modules or to depends.odoo in {MANIFEST}.",
                        rel,
                        version,
                    )
                else:
                    self.report.add(
                        "error",
                        "depends",
                        f"{module} depends on {dep}, which is neither a standard Odoo {version} Community app "
                        "nor one of the Product's modules.",
                        f"Add {dep} to modules (if it is yours), to depends.odoo (an Enterprise or other app the "
                        "customer needs) or to depends.products (the Product that has it).",
                        rel,
                        version,
                    )
        if unchecked:
            self.report.add(
                "warning",
                "depends",
                f"No list of standard apps for Odoo {version}; not checked: {', '.join(sorted(unchecked))}.",
                "Update sudoo-cli for a newer list.",
                version=version,
            )

    def check_module(self, module: str, folder: Path, tree: VersionTree) -> dict[str, Any] | None:
        """Check one module's `__manifest__.py`, its data files and that it is not Odoo Enterprise code.

        Args:
            module: The technical name.
            folder: The module's folder.
            tree: The version's files.

        Returns:
            The manifest as a dict, or None when it cannot be read.
        """
        version = tree.version
        rel = str((folder / "__manifest__.py").relative_to(tree.root or folder.parent))
        try:
            source = (folder / "__manifest__.py").read_text(encoding="utf-8")
            body = ast.parse(source, filename=rel).body
            if len(body) != 1 or not isinstance(body[0], ast.Expr):
                raise ValueError("it must hold only one Python dict")
            data = ast.literal_eval(body[0].value)
            if not isinstance(data, dict):
                raise ValueError("it must hold only one Python dict")
        except (SyntaxError, ValueError, UnicodeDecodeError) as error:
            self.report.add(
                "error",
                "modules",
                f"{module}: __manifest__.py cannot be read ({error}).",
                "It must be one Python dict of plain values: {'name': ..., 'version': ..., 'depends': [...]}.",
                rel,
                version,
            )
            return None

        def problem(level: str, message: str, fix: str, check: str = "modules") -> None:
            """Record a finding about this module.

            Args:
                level: "error" or "warning".
                message: What is wrong (after the module's name).
                fix: How to fix it.
                check: The check's key.
            """
            self.report.add(level, check, f"{module}: {message}", fix, rel, version)

        if not isinstance(data.get("name"), str) or not data["name"].strip():
            problem("error", "__manifest__.py has no 'name'.", "Add 'name': '...'.")
        own = data.get("version")
        if not isinstance(own, str) or not own.startswith(f"{version}."):
            problem(
                "error",
                f"version {own!r} does not start with {version}.",
                f"Set 'version': '{version}.1.0.0' in its __manifest__.py on branch {tree.branch}.",
            )
        elif not re.fullmatch(r"\d+\.\d+\.\d+\.\d+\.\d+", own):
            problem("warning", f"version {own!r} is not of the form {version}.x.y.z.", f"Use {version}.1.0.0.")
        if data.get("installable") is False:
            problem("error", "'installable' is False.", "Make it installable, or remove it from the Product's modules.")
        if "license" not in data:
            problem(
                "warning",
                "__manifest__.py has no 'license' (Odoo then assumes LGPL-3).",
                "Add 'license': '...' with the licence you chose.",
            )
        depends = data.get("depends")
        if depends is None:
            problem("warning", "__manifest__.py has no 'depends'.", "Add 'depends': ['base'].")
        elif not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
            problem("error", "'depends' must be a list of module names.", "'depends': ['base'].")
        for key in ("data", "demo"):
            files = data.get(key) or []
            for name in files if isinstance(files, list) else []:
                if isinstance(name, str) and not (folder / name).is_file():
                    problem(
                        "error", f"'{key}' lists {name}, which does not exist.", f"Add it or remove it from '{key}'."
                    )
        reasons = []
        if data.get("license") == "OEEL-1":
            reasons.append("its licence is OEEL-1 (Odoo Enterprise)")
        author = str(data.get("author") or "")
        if _ODOO_SA.search(author):
            reasons.append(f"its author is {author.strip()}")
        if module in ENTERPRISE_MODULES:
            reasons.append("it has the name of an Odoo Enterprise module")
        if reasons:
            problem(
                "error",
                f"looks like Odoo Enterprise code: {'; '.join(reasons)}.",
                "A Product must not contain Odoo's own (Enterprise) modules. Remove it; if the Product needs an "
                "Enterprise app, list it under depends.odoo instead.",
                "enterprise",
            )
        return data

    def check_sources(self, module: str, folder: Path, root: Path, version: str) -> None:
        """Compile every Python file and parse every XML file of a module; warn when Arabic is missing.

        Args:
            module: The technical name.
            folder: The module's folder.
            root: The branch's top folder.
            version: The Odoo version.
        """
        for file in _files(folder):
            rel = str(file.relative_to(root))
            if file.suffix == ".py":
                try:
                    compile(file.read_bytes(), rel, "exec", dont_inherit=True)
                except SyntaxError as error:
                    self.report.add(
                        "error",
                        "python",
                        f"{rel}, line {error.lineno}: {error.msg}.",
                        "Fix the Python syntax there.",
                        rel,
                        version,
                    )
                except ValueError as error:  # null bytes
                    self.report.add("error", "python", f"{rel}: {error}.", "Save it as plain UTF-8 text.", rel, version)
            elif file.suffix == ".xml":
                data = file.read_bytes()
                if b"<!ENTITY" in data:
                    self.report.add(
                        "error",
                        "xml",
                        f"{rel} declares XML entities.",
                        "Remove the <!ENTITY> declarations.",
                        rel,
                        version,
                    )
                    continue
                try:
                    ET.fromstring(data)  # noqa: S314 - entity declarations are refused above
                except ET.ParseError as error:
                    line, column = error.position
                    self.report.add(
                        "error",
                        "xml",
                        f"{rel}, line {line}, column {column}: {str(error).split(':')[0]}.",
                        "Fix the XML there (a tag not closed, a stray & or <, ...).",
                        rel,
                        version,
                    )
        if not (folder / "i18n" / "ar.po").is_file():
            self.report.add(
                "warning",
                "translations",
                f"{module}: no Arabic translation (i18n/ar.po).",
                "Export the terms (Settings > Translations > Export, Arabic, PO file) and translate them into "
                f"{module}/i18n/ar.po.",
                str((folder / "i18n" / "ar.po").relative_to(root)),
                version,
            )

    # ----- install -----

    def install(
        self,
        tree: VersionTree,
        manifest: dict[str, Any] | None,
        found: dict[str, Path],
        timeout: float,
        runner: install.Runner,
        which: Callable[[str], str | None],
        progress: Callable[[str], None] | None,
    ) -> None:
        """Run the install test of one version, when its checks found no error.

        Args:
            tree: The version's files.
            manifest: That branch's manifest.
            found: The Product's modules that were found, with their folders.
            timeout: Seconds the install may take.
            runner: Runs a command (tests replace it).
            which: Finds a program (tests replace it).
            progress: Prints progress, or None.
        """
        self.report.mark("install")
        version = tree.version
        blocking = [f for f in self.report.findings if f.level == "error" and f.version in ("", version)]
        raw = (manifest or {}).get("depends")
        depends: dict[str, Any] = raw if isinstance(raw, dict) else {}
        apps = standard_apps(version) or frozenset()
        outside = [a for a in depends.get("odoo") or [] if a not in apps] + list(depends.get("products") or [])
        if tree.root is None or not found or blocking:
            result = install.InstallResult(
                version, "skipped", f"Odoo {version}: fix the errors first; the install test did not run."
            )
        elif outside:
            result = install.InstallResult(
                version,
                "skipped",
                f"Odoo {version}: the Product needs {', '.join(map(str, outside))}, which the official Community "
                "image does not have; the install test did not run.",
            )
        else:
            folders = sorted({path.parent for path in found.values()})
            result = install.install_test(version, folders, list(found), timeout, runner, which, progress)
        self.report.install.append(result)
        if result.status == "failed":
            self.report.add(
                "error",
                "install",
                result.message,
                "Read the end of Odoo's log below, fix the module and run the check again.",
                version=version,
            )
        elif result.status == "skipped":
            self.report.add("info", "install", result.message, version=version)
        for line in result.warnings:
            self.report.add("warning", "install", f"Odoo warned while installing: {line}", version=version)


def check_product(
    path: Path,
    version: str | None = None,
    run_install: bool = False,
    install_timeout: float = install.DEFAULT_TIMEOUT,
    runner: install.Runner = install.run_command,
    which: Callable[[str], str | None] | None = None,
    progress: Callable[[str], None] | None = None,
) -> Report:
    """Run every check on a Product folder.

    Args:
        path: The Product's folder (a checkout of its repository).
        version: Only check this Odoo version (its branch is read from git when it is not checked out).
        run_install: Also run the install test in Docker.
        install_timeout: Seconds each install may take.
        runner: Runs docker commands (tests replace it).
        which: Finds programs (tests replace it); shutil.which when None.
        progress: Prints progress for people, or None.

    Returns:
        The `Report`.
    """
    root = path.resolve()
    report = Report(root)
    if not root.is_dir():
        report.add("error", "manifest", f"{path} is not a folder.", "Give the path of the Product's repository.")
        return report
    with contextlib.ExitStack() as stack:
        checker = _Checker(root, report, stack)
        manifest = checker.load(root)
        if manifest is None:
            return report
        trees = checker.version_trees(manifest, version)
        report.versions = trees
        if not any(tree.source == "checkout" for tree in trees):
            checker.branch_checks(root, manifest, "")  # not a version branch (main, say): its own files too
        results: list[tuple[VersionTree, dict[str, Any] | None, dict[str, Path]]] = []
        for tree in trees:
            own = None
            if tree.root is not None:
                own = manifest if tree.source == "checkout" else checker.load(tree.root, tree.version)
            if tree.root is None or own is None:
                results.append((tree, own, {}))
                continue
            checker.branch_checks(tree.root, own, tree.version)
            results.append((tree, own, checker.check_version(tree, own)))
        if run_install:
            for tree, own, found in results:
                checker.install(tree, own, found, install_timeout, runner, which or shutil.which, progress)
    return report


def render(report: Report, strict: bool = False) -> str:
    """The report as text for people.

    Args:
        report: The report.
        strict: Whether --strict was given (it changes the result line).

    Returns:
        The text, ending with a newline.
    """
    out = [f"Product {report.slug or '(no slug)'}  ({report.path})"]
    sources = {"checkout": "this folder", "git": "read from git", "missing": "branch not found"}
    out.extend(f"  Odoo {t.version}: branch {t.branch} ({sources[t.source]})" for t in report.versions)
    out.append("")
    marks = {"ok": "ok", "error": "ERROR", "warning": "warn", "skipped": "-"}
    for check, label in CHECKS.items():
        status = report.status(check)
        if check != "install" or report.install:
            out.append(f"  {marks[status]:<6} {check:<13} {label}")
    for level, title in (("error", "Errors"), ("warning", "Warnings")):
        items = [f for f in report.findings if f.level == level]
        if items:
            out += ["", f"{title} ({len(items)})"]
        for number, finding in enumerate(items, 1):
            where = f"Odoo {finding.version}: " if finding.version else ""
            out.append(f"  {number}. [{finding.check}] {where}{finding.message}")
            if finding.fix:
                out.append(f"     Fix: {finding.fix}")
    notes = [r.message for r in report.install if r.status == "passed"]
    notes += [f.message for f in report.findings if f.level == "info"]
    if notes:
        out += ["", "Notes", *(f"  - {note}" for note in notes)]
    for result in report.install:
        if result.status == "failed" and result.log_tail:
            out += ["", f"End of Odoo {result.version}'s log", *(f"  {line}" for line in result.log_tail)]
    errors, warnings = report.count("error"), report.count("warning")
    summary = f"{errors} error{'s' * (errors != 1)}, {warnings} warning{'s' * (warnings != 1)}"
    code = report.exit_code(strict)
    if code == 1:
        verdict = "Not ready: fix the errors above."
    elif code == 2:
        verdict = "Not ready with --strict: fix the warnings above."
    elif warnings:
        verdict = "Ready to add in the panel; the warnings are worth fixing."
    else:
        verdict = "Ready to add in the panel."
    out += ["", f"Result: {summary}. {verdict} (exit {code})"]
    return "\n".join(out) + "\n"
