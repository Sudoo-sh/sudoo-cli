"""docs/CLI.md names every command, option, exit code and environment variable of the code."""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterator
from pathlib import Path

from sudoo_cli import errors
from sudoo_cli.cli import build_parser

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src" / "sudoo_cli"


def _doc() -> str:
    """Read the reference.

    Returns:
        The text of docs/CLI.md.
    """
    return (ROOT / "docs" / "CLI.md").read_text(encoding="utf-8")


def _walk(parser: argparse.ArgumentParser, path: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], argparse.Action]]:
    """List every argument of a parser and of its sub-commands.

    Args:
        parser: The parser to look through.
        path: The command words that lead to this parser.

    Yields:
        The command words and each argument action.
    """
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                yield from _walk(sub, (*path, name))
        else:
            yield path, action


def test_every_command_is_documented() -> None:
    """Test: each command, with its parent words, appears as `sudoo <command>`."""
    doc = _doc()
    for path, _ in _walk(build_parser(), ()):
        if path:
            assert f"sudoo {' '.join(path)}" in doc, f"docs/CLI.md does not name `sudoo {' '.join(path)}`"


def test_every_option_is_documented() -> None:
    """Test: each option, long and short, appears in the reference."""
    doc = _doc()
    for path, action in _walk(build_parser(), ()):
        for flag in action.option_strings:
            if flag not in ("-h", "--help"):
                assert flag in doc, f"docs/CLI.md does not name {flag} of `sudoo {' '.join(path)}`"


def test_every_exit_code_is_documented() -> None:
    """Test: each exit code constant of errors.py has a row in the exit code table."""
    doc = _doc()
    section = doc[doc.index("## 7. Exit codes") :]
    codes = {value for name, value in vars(errors).items() if name.isupper() and isinstance(value, int)}
    for code in codes:
        assert re.search(rf"^\| `?{code}`? ", section, re.M), f"docs/CLI.md has no row for exit code {code}"


def test_every_environment_variable_is_documented() -> None:
    """Test: each SUDOO_ variable that the code reads appears in the reference."""
    doc = _doc()
    names = set()
    for source in SOURCE.glob("*.py"):
        names |= set(re.findall(r"SUDOO_[A-Z_]+", source.read_text(encoding="utf-8")))
    for name in names:
        assert name in doc, f"docs/CLI.md does not name {name}"


def test_the_commands_of_a_workflow_take_values_from_the_environment() -> None:
    """Test: no `run:` in the examples has a `${{ }}` in it; the values are given in `env:`."""
    for name in ("docs/CLI.md", "README.md"):
        for example in re.findall(r"```yaml\n(.*?)```", (ROOT / name).read_text(encoding="utf-8"), re.S):
            for run in re.finditer(r"^( *)(?:- )?run:(.*(?:\n\1 +.*|\n *$)*)", example, re.M):
                assert "${{" not in run[2], f"{name}: {run[2]}"
