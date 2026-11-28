"""Builds Product repositories for the `sudoo product check` tests: a valid one, which each test then breaks."""

from __future__ import annotations

import os
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Any

# The owner of the commits made in fixture repositories.
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}

LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
    '<rect width="512" height="512" rx="96" fill="#714b67"/></svg>'
)


def png(width: int, height: int) -> bytes:
    """A small valid PNG of one colour.

    Args:
        width: Width in pixels.
        height: Height in pixels.

    Returns:
        The PNG file's bytes.
    """

    def chunk(kind: bytes, data: bytes) -> bytes:
        """One PNG chunk with its length and CRC.

        Args:
            kind: The chunk type.
            data: The chunk data.

        Returns:
            The chunk's bytes.
        """
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    rows = b"".join(b"\x00" + b"\x71\x4b\x67" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def manifest_text(**changes: Any) -> str:
    """A valid `sudoo-product.yaml`, with some top-level fields replaced or removed.

    Args:
        **changes: Field -> YAML text of its value (a line or an indented block), or None to remove the field.

    Returns:
        The manifest's text.
    """
    fields: dict[str, str | None] = {
        "schema": "1",
        "slug": "acme-notes",
        "name": "\n  en: Acme Notes\n  ar: ملاحظات أكمي",
        "summary": "\n  en: Short notes next to your work.\n  ar: ملاحظات قصيرة بجانب عملك.",
        "description": "\n  en: |\n    **Acme Notes** keeps notes.\n  ar: |\n    **ملاحظات أكمي** تحفظ الملاحظات.",
        "author": "\n  name: Acme\n  website: https://acme.example\n  email: support@acme.example",
        "logo": "assets/logo.svg",
        "banner": "assets/banner.png",
        "screenshots": "\n  - assets/shot.png",
        "category": "productivity",
        "tags": "[notes]",
        "licence": "LGPL-3",
        "versions": '\n  "19.0": "19.0"\n  "20.0": "20.0"',
        "modules": "[acme_notes]",
        "depends": "\n  products: []\n  odoo: []",
        "starter_data": "\n  - id: sample\n    path: starter-data/sample.yaml",
        "changelog": "CHANGELOG.md",
    }
    fields.update(changes)
    lines = []
    for key, value in fields.items():
        if value is None:
            continue
        lines.append(f"{key}:{value}" if value.startswith("\n") else f"{key}: {value}")
    return "\n".join(lines) + "\n"


def module_manifest(odoo: str, **changes: Any) -> str:
    """A module's `__manifest__.py`.

    Args:
        odoo: The Odoo version its version starts with.
        **changes: Keys to replace (a value of None removes the key).

    Returns:
        The file's text.
    """
    data: dict[str, Any] = {
        "name": "Acme Notes",
        "version": f"{odoo}.1.0.0",
        "license": "LGPL-3",
        "author": "Acme",
        "depends": ["base", "web"],
        "data": ["views/views.xml"],
        "installable": True,
    }
    data.update(changes)
    return repr({key: value for key, value in data.items() if value is not None}) + "\n"


def write_module(folder: Path, name: str, version: str, **changes: Any) -> Path:
    """Write a small valid module.

    Args:
        folder: Where the module's folder goes.
        name: Its technical name.
        version: The Odoo version.
        **changes: Changes to its `__manifest__.py`.

    Returns:
        The module's folder.
    """
    module = folder / name
    (module / "views").mkdir(parents=True, exist_ok=True)
    (module / "i18n").mkdir(exist_ok=True)
    (module / "__init__.py").write_text("from . import models\n")
    (module / "models.py").write_text("X = 1\n")
    (module / "__manifest__.py").write_text(module_manifest(version, **changes))
    (module / "views" / "views.xml").write_text('<?xml version="1.0"?>\n<odoo><data/></odoo>\n')
    (module / "i18n" / "ar.po").write_text('msgid ""\nmsgstr ""\n')
    return module


def write_branch(root: Path, version: str, manifest: str | None = None, modules: bool = True) -> Path:
    """Write the files of one version branch (or of main, without modules).

    Args:
        root: The folder.
        version: The Odoo version of its modules.
        manifest: The manifest's text; a valid one when None.
        modules: False to leave the modules out (the main branch).

    Returns:
        The folder.
    """
    (root / "assets").mkdir(parents=True, exist_ok=True)
    (root / "starter-data").mkdir(exist_ok=True)
    (root / "sudoo-product.yaml").write_text(manifest if manifest is not None else manifest_text())
    (root / "assets" / "logo.svg").write_text(LOGO_SVG)
    (root / "assets" / "banner.png").write_bytes(png(1600, 400))
    (root / "assets" / "shot.png").write_bytes(png(1280, 720))
    (root / "starter-data" / "sample.yaml").write_text(
        "name: Sample\ndemo: false\nrecords:\n  - model: res.partner\n    values: {name: Acme}\n"
    )
    (root / "CHANGELOG.md").write_text("# Changelog\n")
    if modules:
        write_module(root, "acme_notes", version)
    return root


def git(root: Path, *args: str) -> str:
    """Run git in a folder.

    Args:
        root: The folder.
        *args: git's arguments.

    Returns:
        Its output.
    """
    done = subprocess.run(  # noqa: S603 - fixed program, test arguments
        ["git", "-C", str(root), *args],  # noqa: S607 - git from PATH
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **GIT_ENV},
    )
    return done.stdout


def git_repo(root: Path, versions: tuple[str, ...] = ("19.0", "20.0")) -> Path:
    """A Product repository: main without modules, and one branch per version with its module. main is checked out.

    Args:
        root: The folder to create it in.
        versions: The version branches.

    Returns:
        The folder.
    """
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    write_branch(root, versions[0], modules=False)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "main")
    for version in versions:
        git(root, "switch", "-q", "-c", version, "main")
        write_module(root, "acme_notes", version)
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", version)
    git(root, "switch", "-q", "main")
    return root
