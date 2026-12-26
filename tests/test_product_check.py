"""`sudoo product check`: every check, on fixture Product repositories."""

from __future__ import annotations

import json
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from sudoo_cli.cli import main
from sudoo_cli.product import check
from sudoo_cli.product.check import Report, check_product

from .product_fixtures import git, git_repo, manifest_text, module_manifest, png, write_branch, write_module

# Runs `sudoo ...` in-process and returns (exit code, stdout).
Cli = Callable[..., tuple[int, str]]


@pytest.fixture
def cli(capsys: pytest.CaptureFixture[str]) -> Cli:
    """Run `sudoo ...` in-process.

    Returns:
        A function that takes the arguments and returns the exit code and stdout.
    """

    def invoke(*argv: str) -> tuple[int, str]:
        """Run the command once.

        Args:
            *argv: The arguments.

        Returns:
            (exit code, stdout).
        """
        capsys.readouterr()
        code = main(list(argv))
        return code, capsys.readouterr().out

    return invoke


@pytest.fixture
def branch(tmp_path: Path) -> Path:
    """A valid Odoo 20.0 branch, not a git repository (checked with --version 20.0)."""
    return write_branch(tmp_path / "product", "20.0")


def run(root: Path, version: str | None = "20.0") -> Report:
    """Check a folder.

    Args:
        root: The folder.
        version: The Odoo version to check.

    Returns:
        The report.
    """
    return check_product(root, version)


def messages(report: Report, level: str = "error", check_name: str | None = None) -> list[str]:
    """The messages of a report's findings.

    Args:
        report: The report.
        level: Only findings of this level.
        check_name: Only findings of this check.

    Returns:
        The messages.
    """
    return [f.message for f in report.findings if f.level == level and check_name in (None, f.check)]


def only(report: Report, level: str, check_name: str) -> str:
    """The one finding of a level and check.

    Args:
        report: The report.
        level: The level.
        check_name: The check.

    Returns:
        Its message.
    """
    found = messages(report, level, check_name)
    assert len(found) == 1, report.findings
    return found[0]


# ----- the whole thing -----


def test_a_valid_branch_is_ready(branch: Path) -> None:
    """Test: a valid branch has no finding and exit code 0; every check ran."""
    report = run(branch)
    assert report.findings == []
    assert report.exit_code() == 0
    assert report.slug == "acme-notes"
    assert all(report.status(name) == "ok" for name in check.CHECKS if name != "install")
    assert report.status("install") == "skipped"


def test_a_git_repository_on_main_checks_every_version_branch(tmp_path: Path) -> None:
    """Test: on main, each version's branch is read from git, without touching the working folder."""
    root = git_repo(tmp_path / "repo")
    report = check_product(root)
    assert report.findings == []
    assert [(t.version, t.branch, t.source) for t in report.versions] == [
        ("19.0", "19.0", "git"),
        ("20.0", "20.0", "git"),
    ]
    assert git(root, "status", "--porcelain") == ""
    assert not (root / "acme_notes").exists()


def test_a_copied_branch_is_for_its_owner_only(tmp_path: Path) -> None:
    """Test: the temporary folder stays closed to other users; the copy in it can be mounted into a container."""
    root = git_repo(tmp_path / "repo")
    into = Path(tempfile.mkdtemp(dir=tmp_path))
    copied = check._export(root, "20.0", into)
    assert copied is not None and (copied / "acme_notes" / "__manifest__.py").is_file()
    assert into in copied.parents
    assert stat.S_IMODE(into.stat().st_mode) == 0o700
    assert stat.S_IMODE(copied.stat().st_mode) == 0o755


def test_on_a_version_branch_only_that_version_is_checked(tmp_path: Path) -> None:
    """Test: the checked-out version branch is checked from the folder itself."""
    root = git_repo(tmp_path / "repo")
    git(root, "switch", "-q", "19.0")
    report = check_product(root)
    assert [(t.version, t.source) for t in report.versions] == [("19.0", "checkout")]
    assert report.exit_code() == 0


def test_version_reads_another_branch_and_origin(tmp_path: Path) -> None:
    """Test: --version reads that branch from git, also from origin/<branch> when there is no local branch."""
    origin = git_repo(tmp_path / "origin")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(clone))
    report = check_product(clone, "20.0")
    assert [(t.version, t.source) for t in report.versions] == [("20.0", "git")]
    assert report.exit_code() == 0


def test_a_detached_checkout_in_ci_uses_the_branch_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test: a detached HEAD (pull requests on GitHub Actions) takes the branch from GITHUB_HEAD_REF."""
    root = git_repo(tmp_path / "repo")
    git(root, "switch", "-q", "--detach", "20.0")
    monkeypatch.setenv("GITHUB_HEAD_REF", "20.0")
    report = check_product(root)
    assert [(t.version, t.source) for t in report.versions] == [("20.0", "checkout")]


def test_a_missing_branch(tmp_path: Path) -> None:
    """Test: a version whose branch does not exist."""
    root = git_repo(tmp_path / "repo", versions=("19.0",))
    report = check_product(root)
    assert "Branch 20.0 (Odoo 20.0) is not in this repository." in messages(report)
    assert report.exit_code() == 1


def test_a_version_not_in_the_manifest(branch: Path) -> None:
    """Test: --version names a version the manifest does not list."""
    assert "Odoo 18.0 is not in versions (19.0, 20.0)." in messages(run(branch, "18.0"))


def test_a_plain_folder_needs_the_version(branch: Path) -> None:
    """Test: without git and with several versions, --version is needed."""
    report = run(branch, None)
    assert "cannot be told from its branch" in messages(report)[0]
    write_branch(branch, "20.0", manifest_text(versions='\n  "20.0": "20.0"'))
    assert run(branch, None).exit_code() == 0


def test_identical_branches_are_reported_once(tmp_path: Path) -> None:
    """Test: the same image problem on main and on two branches is one finding."""
    root = git_repo(tmp_path / "repo")
    for name in ("main", "19.0", "20.0"):
        git(root, "switch", "-q", name)
        (root / "assets" / "shot.png").write_bytes(png(640, 360))
        git(root, "commit", "-q", "-am", "small shot")
    git(root, "switch", "-q", "main")
    report = check_product(root)
    assert len(messages(report, "warning", "images")) == 1


# ----- manifest -----


def test_no_manifest(tmp_path: Path) -> None:
    """Test: a folder without sudoo-product.yaml; a .yml is pointed at."""
    (tmp_path / "sudoo-product.yml").write_text("schema: 1\n")
    report = run(tmp_path)
    assert "There is no sudoo-product.yaml" in only(report, "error", "manifest")
    assert "Rename sudoo-product.yml" in report.findings[0].fix
    assert run(tmp_path / "nothing").exit_code() == 1


def test_invalid_yaml(branch: Path) -> None:
    """Test: a manifest that is not valid YAML gives the line."""
    (branch / "sudoo-product.yaml").write_text("slug: a\nname: x: y\n")
    assert "line 2" in only(run(branch), "error", "manifest")
    (branch / "sudoo-product.yaml").write_text("- a\n")
    assert "must hold 'field: value' lines" in only(run(branch), "error", "manifest")
    (branch / "sudoo-product.yaml").write_bytes(b"slug: \xff\n")
    assert "not UTF-8" in only(run(branch), "error", "manifest")


def test_schema_errors_have_fixes(branch: Path) -> None:
    """Test: schema problems become errors with a fix for the field."""
    (branch / "sudoo-product.yaml").write_text(manifest_text(versions="\n  19.0: 19.0\n  20.0: 20.0", tags="[Bad Tag]"))
    report = run(branch)
    found = {f.message: f.fix for f in report.findings if f.check == "manifest"}
    assert any('put it in quotes: "20.0"' in message for message in found)
    assert any("tags[0]" in message for message in found)
    assert any("versions:" in fix for fix in found.values())


def test_a_branch_manifest_that_names_another_branch(tmp_path: Path) -> None:
    """Test: the manifest of branch 20.0 must map 20.0 to itself."""
    root = git_repo(tmp_path / "repo")
    git(root, "switch", "-q", "20.0")
    (root / "sudoo-product.yaml").write_text(manifest_text(versions='\n  "19.0": "19.0"\n  "20.0": "release-20"'))
    git(root, "commit", "-q", "-am", "other branch")
    git(root, "switch", "-q", "main")
    report = check_product(root, "20.0")
    assert "maps Odoo 20.0 to branch release-20" in only(report, "error", "manifest")


def test_changelog_and_starter_data(branch: Path) -> None:
    """Test: the changelog and Starter Data files must exist; Starter Data must be in the template format."""
    (branch / "CHANGELOG.md").unlink()
    (branch / "starter-data" / "sample.yaml").write_text("title: x\n")
    report = run(branch)
    found = messages(report, "error", "manifest")
    assert "The changelog CHANGELOG.md is not in the branch." in found
    assert "starter-data/sample.yaml has no name." in found
    (branch / "starter-data" / "sample.yaml").write_text("name: x\nextra: 1\nrecords:\n  - model: res.partner\n")
    found = messages(run(branch), "error", "manifest")
    assert "starter-data/sample.yaml: unknown field(s) extra." in found
    assert "starter-data/sample.yaml: records[1] needs a model and values." in found
    (branch / "starter-data" / "sample.yaml").write_text("name: [\n")
    assert any("cannot be read" in m for m in messages(run(branch), "error", "manifest"))


def test_paths_never_leave_the_repository(branch: Path) -> None:
    """Test: a symbolic link out of the repository is refused."""
    outside = branch.parent / "outside.md"
    outside.write_text("x")
    (branch / "CHANGELOG.md").unlink()
    (branch / "CHANGELOG.md").symlink_to(outside)
    assert "points outside the repository" in only(run(branch), "error", "manifest")


def test_a_product_that_depends_on_itself(branch: Path) -> None:
    """Test: depends.products must not name the Product's own slug."""
    (branch / "sudoo-product.yaml").write_text(manifest_text(depends="\n  products: [acme-notes]"))
    assert "depends.products names the Product itself." in messages(run(branch))


# ----- images -----


def test_images_sizes_formats_and_files(branch: Path) -> None:
    """Test: too small, wrong format, too large, missing; small screenshots and non-square logos only warn."""
    (branch / "assets" / "banner.png").write_bytes(png(1200, 300))
    (branch / "assets" / "logo.png").write_bytes(png(300, 150))
    (branch / "assets" / "shot.png").write_bytes(png(800, 600))
    (branch / "sudoo-product.yaml").write_text(manifest_text(logo="assets/logo.png"))
    report = run(branch)
    assert "it must be at least 1600x400" in only(report, "error", "images")
    warnings = messages(report, "warning", "images")
    assert any("a square image looks best" in w for w in warnings)
    assert any("it should be at least 1280x720" in w for w in warnings)
    (branch / "assets" / "logo.png").write_bytes(png(64, 64))
    assert any("at least 128x128" in m for m in messages(run(branch), "error", "images"))
    (branch / "assets" / "logo.png").write_text("not an image")
    assert any("is not an image" in m for m in messages(run(branch), "error", "images"))
    (branch / "assets" / "banner.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (5 * 1024 * 1024))
    assert any("at most 5 MB" in m for m in messages(run(branch), "error", "images"))
    (branch / "assets" / "banner.png").unlink()
    assert any(m == "The banner assets/banner.png is not in the branch." for m in messages(run(branch)))


def test_banner_of_another_kind(branch: Path) -> None:
    """Test: an SVG banner is refused (PNG, JPEG or WebP only)."""
    (branch / "assets" / "banner.svg").write_text((branch / "assets" / "logo.svg").read_text())
    (branch / "sudoo-product.yaml").write_text(manifest_text(banner="assets/banner.svg"))
    assert any("is a SVG image" in m for m in messages(run(branch), "error", "images"))


def test_unsafe_svg_logo(branch: Path) -> None:
    """Test: an SVG logo with a script is an error."""
    (branch / "assets" / "logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><script>alert(1)</script></svg>'
    )
    assert "contains <script>" in only(run(branch), "error", "images")


def test_missing_images_only_warn(branch: Path) -> None:
    """Test: no logo, no banner and no screenshots are warnings (the panel's rule)."""
    (branch / "sudoo-product.yaml").write_text(manifest_text(logo=None, banner=None, screenshots=None))
    report = run(branch)
    assert report.exit_code() == 0
    assert report.exit_code(strict=True) == 2
    assert len(messages(report, "warning", "images")) == 3


# ----- modules -----


def test_a_missing_module(branch: Path) -> None:
    """Test: a module listed in the manifest but not in the branch."""
    (branch / "sudoo-product.yaml").write_text(manifest_text(modules="[acme_notes, acme_more]"))
    assert "Module acme_more is not in branch 20.0." in messages(run(branch), "error", "modules")


def test_modules_in_a_folder(branch: Path) -> None:
    """Test: with path, the modules are looked for in that folder."""
    (branch / "addons").mkdir()
    (branch / "acme_notes").rename(branch / "addons" / "acme_notes")
    (branch / "sudoo-product.yaml").write_text(manifest_text(path="addons"))
    assert run(branch).findings == []
    (branch / "sudoo-product.yaml").write_text(manifest_text(path="nowhere"))
    assert "The modules folder nowhere is not in branch 20.0." in messages(run(branch))


def test_module_manifest_rules(branch: Path) -> None:
    """Test: version prefix, version form, installable, data files, licence, depends, unreadable manifests."""
    manifest = branch / "acme_notes" / "__manifest__.py"
    manifest.write_text(module_manifest("19.0"))
    assert "acme_notes: version '19.0.1.0.0' does not start with 20.0." in messages(run(branch), "error", "modules")
    manifest.write_text(module_manifest("20.0", version="20.0.1"))
    assert "not of the form 20.0.x.y.z" in only(run(branch), "warning", "modules")
    manifest.write_text(module_manifest("20.0", installable=False, data=["views/nothing.xml"]))
    found = messages(run(branch), "error", "modules")
    assert "acme_notes: 'installable' is False." in found
    assert "acme_notes: 'data' lists views/nothing.xml, which does not exist." in found
    manifest.write_text(module_manifest("20.0", license=None, depends=None))
    warnings = messages(run(branch), "warning", "modules")
    assert any("no 'license'" in w for w in warnings) and any("no 'depends'" in w for w in warnings)
    manifest.write_text(module_manifest("20.0", depends="base"))
    assert "acme_notes: 'depends' must be a list of module names." in messages(run(branch), "error", "modules")
    manifest.write_text(module_manifest("20.0", name=""))
    assert "acme_notes: __manifest__.py has no 'name'." in messages(run(branch), "error", "modules")
    manifest.write_text("import os\n{'name': 'x'}\n")
    assert "cannot be read" in only(run(branch), "error", "modules")
    manifest.write_text("{'name': open('x')}\n")
    assert "cannot be read" in only(run(branch), "error", "modules")


# ----- depends -----


def test_depends_resolution(branch: Path) -> None:
    """Test: standard apps, the Product's modules and declared apps resolve; others are errors."""
    write_module(branch, "acme_extra", "20.0")
    write_module(branch, "acme_base", "20.0")
    (branch / "sudoo-product.yaml").write_text(manifest_text(modules="[acme_notes, acme_base]"))
    manifest = branch / "acme_notes" / "__manifest__.py"
    manifest.write_text(module_manifest("20.0", depends=["sale", "acme_base", "acme_extra", "acme_unknown"]))
    found = messages(run(branch), "error", "depends")
    assert found == [
        "acme_notes depends on acme_extra, which is in the branch but not in the Product's modules.",
        "acme_notes depends on acme_unknown, which is neither a standard Odoo 20.0 Community app nor one of the "
        "Product's modules.",
    ]
    (branch / "sudoo-product.yaml").write_text(
        manifest_text(modules="[acme_notes, acme_base, acme_extra]", depends="\n  odoo: [acme_unknown]")
    )
    assert messages(run(branch), "error", "depends") == []


def test_depends_from_another_product_only_warns(branch: Path) -> None:
    """Test: with depends.products, an unknown depends is taken to come from those Products."""
    (branch / "acme_notes" / "__manifest__.py").write_text(module_manifest("20.0", depends=["other_module"]))
    (branch / "sudoo-product.yaml").write_text(manifest_text(depends="\n  products: [acme-base]"))
    report = run(branch)
    assert "it is taken to come from acme-base" in only(report, "warning", "depends")
    assert report.exit_code() == 0


def test_depends_on_a_version_without_a_list(tmp_path: Path) -> None:
    """Test: for a version with no shipped list of standard apps, depends are not checked (one warning)."""
    root = write_branch(tmp_path / "p", "99.0", manifest_text(versions='\n  "99.0": "99.0"'))
    report = run(root, "99.0")
    assert only(report, "warning", "depends") == "No list of standard apps for Odoo 99.0; not checked: base, web."
    assert check.standard_apps("99.0") is None
    apps = check.standard_apps("19.0")
    assert apps is not None and {"base", "web", "sale", "account", "stock"} <= apps
    assert "web_enterprise" not in apps


# ----- enterprise -----


@pytest.mark.parametrize(
    ("changes", "name", "words"),
    [
        ({"license": "OEEL-1"}, "acme_notes", "OEEL-1"),
        ({"author": "Odoo S.A."}, "acme_notes", "its author is Odoo S.A."),
        ({"author": "Acme, Odoo SA"}, "acme_notes", "its author is"),
        ({}, "web_studio", "name of an Odoo Enterprise module"),
    ],
)
def test_enterprise_code_is_refused(tmp_path: Path, changes: dict[str, str], name: str, words: str) -> None:
    """Test: modules with the Enterprise licence, Odoo S.A. as author, or an Enterprise name are refused."""
    root = write_branch(tmp_path / "p", "20.0", manifest_text(modules=f"[{name}]"))
    if name != "acme_notes":
        write_module(root, name, "20.0")
    (root / name / "__manifest__.py").write_text(module_manifest("20.0", **changes))
    assert words in only(run(root), "error", "enterprise")


def test_an_enterprise_licence_for_the_product(branch: Path) -> None:
    """Test: the Product's own licence cannot be OEEL-1."""
    (branch / "sudoo-product.yaml").write_text(manifest_text(licence="OEEL-1"))
    assert "OEEL-1" in only(run(branch), "error", "enterprise")


# ----- python, xml, translations -----


def test_python_must_compile(branch: Path) -> None:
    """Test: a syntax error gives the file and the line."""
    (branch / "acme_notes" / "models.py").write_text("def broken(:\n    pass\n")
    assert only(run(branch), "error", "python").startswith("acme_notes/models.py, line 1:")
    (branch / "acme_notes" / "models.py").write_bytes(b"x = 1\x00\n")
    assert "acme_notes/models.py" in only(run(branch), "error", "python")


def test_xml_must_be_well_formed(branch: Path) -> None:
    """Test: broken XML gives the line and column; entities are refused."""
    (branch / "acme_notes" / "views" / "views.xml").write_text("<odoo>\n<record>\n</odoo>\n")
    assert only(run(branch), "error", "xml").startswith("acme_notes/views/views.xml, line 3, column")
    (branch / "acme_notes" / "views" / "views.xml").write_text('<!DOCTYPE x [<!ENTITY a "b">]><odoo>&a;</odoo>')
    assert "declares XML entities" in only(run(branch), "error", "xml")


def test_translations_only_warn(branch: Path) -> None:
    """Test: missing Arabic texts and i18n/ar.po are warnings, exit 0 (2 with --strict)."""
    (branch / "acme_notes" / "i18n" / "ar.po").unlink()
    (branch / "sudoo-product.yaml").write_text(manifest_text(summary="\n  en: Short notes next to your work."))
    report = run(branch)
    warnings = messages(report, "warning", "translations")
    assert "summary has no Arabic text." in warnings
    assert "acme_notes: no Arabic translation (i18n/ar.po)." in warnings
    assert (report.exit_code(), report.exit_code(strict=True)) == (0, 2)


# ----- the command line -----


def test_command_line_text_and_exit_codes(branch: Path, cli: Cli) -> None:
    """Test: `sudoo product check PATH --version`: the report, exit 0, 1, and 2 with --strict."""
    code, out = cli("product", "check", str(branch), "--version", "20.0")
    assert code == 0
    assert "Product acme-notes" in out and "Result: 0 errors, 0 warnings. Ready to add in the panel. (exit 0)" in out
    (branch / "acme_notes" / "i18n" / "ar.po").unlink()
    assert cli("product", "check", str(branch), "--version", "20.0")[0] == 0
    code, out = cli("product", "check", str(branch), "--version", "20.0", "--strict")
    assert code == 2 and "Not ready with --strict" in out
    (branch / "acme_notes" / "models.py").write_text("def (\n")
    code, out = cli("product", "check", str(branch), "--version", "20.0")
    assert code == 1
    assert "Errors (1)" in out and "Fix: Fix the Python syntax there." in out


def test_command_line_json(branch: Path, cli: Cli) -> None:
    """Test: --json prints the report for scripts."""
    (branch / "acme_notes" / "i18n" / "ar.po").unlink()
    code, out = cli("product", "check", str(branch), "--odoo-version", "20.0", "--json", "--strict")
    data = json.loads(out)
    assert code == 2 == data["exit_code"]
    assert data["product"] == "acme-notes"
    assert data["versions"] == [{"version": "20.0", "branch": "20.0", "source": "checkout"}]
    assert data["checks"]["translations"] == "warning" and data["checks"]["install"] == "skipped"
    assert data["findings"][0]["file"] == "acme_notes/i18n/ar.po"
    assert data["errors"] == 0 and data["warnings"] == 1


def test_command_line_default_path(branch: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test: PATH defaults to the current folder."""
    monkeypatch.chdir(branch)
    assert cli("product", "check", "--version", "20.0")[0] == 0
