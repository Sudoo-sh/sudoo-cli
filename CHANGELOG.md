# Changelog

All notable changes to `sudoo-cli` are listed here. The format follows [Keep a Changelog](https://keepachangelog.com),
and the project uses [semantic versioning](https://semver.org). Its version follows the panel's major version.

## [Unreleased]

### Fixed

- `sudoo product check` keeps the copy it makes of a version's branch readable by the person who runs it only; the
  install test still reads it.

### Documentation

- `docs/CLI.md`: the pull request example passes the branch name and the other values of the event as environment
  variables.
- `docs/CLI.md`: exit code 7 also covers a 422 answer; the abbreviated `--auto-upgrade/...` and `--auto-pause/...`
  are written out; the range and default of `instances logs -n` and the meaning of `backups download -o` are given.
- README and `docs/CLI.md`: the pinned CI install example uses 3.0.1, the current version.
- `tests/test_docs.py` fails when the reference misses a command, an option (long or short), an exit code or a
  `SUDOO_` environment variable of the code.

### Added

- `sudoo product check [PATH] [--version 20.0] [--strict] [--install] [--json]`: checks that a repository is a
  valid Sudoo.sh Product before it is added in the panel, offline: `sudoo-product.yaml` against the panel's JSON
  Schema (a copy is shipped), the logo, banner and screenshots (format, size in pixels, file size, safe SVG), every
  module of every version branch (present, a readable `__manifest__.py` whose version starts with the Odoo version,
  installable, its data files there), depends resolvable (the Product's modules, `depends.odoo`, or the standard
  Odoo Community apps of 17.0 to 20.0, shipped as lists), no Odoo Enterprise code (licence OEEL-1, author Odoo S.A.,
  Enterprise module names), Python that compiles and well-formed XML, and English and Arabic texts (warnings). Each
  problem comes with a fix; exit code 0 ready, 1 errors, 2 warnings with `--strict`. On main, each version's branch
  is read from git without touching the working folder. `--install` installs the modules in the official
  `odoo:<version>` Docker image with a throwaway PostgreSQL on an internal network, and removes everything
  afterwards; it is skipped with a note when Docker is missing. Still no dependency: the YAML and the schema are
  read with the standard library.
- `.pre-commit-hooks.yaml`: the `sudoo-product-check` hook, for Product repositories.
- `scripts/odoo_apps.sh`: refreshes the lists of standard Odoo apps from the official images.

### Fixed

- Two `sudoo` commands that change the profiles at the same moment (two terminals, two CI jobs on one runner) no
  longer corrupt `credentials.json` or `config.json`, or lose one of the two changes. Each file is written to a
  temporary file of its own (before, both processes used the same `.tmp` name and could mix their writes) and then
  replaces the old one in one step, and `login`, `logout` and the credential changes read, change and write the files
  while holding a lock on `.lock` in the config folder (flock; not on Windows).

### Changed

- Formatting and lint setup: black, ruff and mypy now run on every commit with pre-commit, and an `.editorconfig` is
  added. The existing code is unchanged. No behaviour change.
- Docstrings on every module, class, function and method (Google style), and ruff's docstring rules (`D`) so new
  code keeps them. Code is unchanged (checked by comparing the syntax trees with docstrings removed).

## 3.0.1 - 2026-11-19

### Added

- `sudoo teams`: `list`, `show`, `create`, `rename`, `delete`, `members add` and `members remove`, and `grants list`,
  `grants set` and `grants remove` for a team's level in a project or one of its branches, matching the panel's
  teams and project access API. A team is named by its id or its name. Teams are a premium feature (Pro and
  Business); the help says so. `--json` and the usual exit codes apply.

### Changed

- The README and the guide link to the package on PyPI, and the README shows `pip install sudoo-cli` too.

## 3.0.0 - 2026-11-18

First release, for Sudoo.sh panels 3.x (`/api/v1`).

### Added

- Signed requests (API token and HMAC-SHA256 signing secret, optional `X-Sudoo-Acting-For`) exactly as the panel's
  API describes, with TLS verification always on and `--ca-cert` for a private certificate authority.
- `sudoo login`, `logout` and `profiles`: several panels, credentials in the OS keyring (optional extra `keyring`)
  or in a 0600 file; `SUDOO_URL`, `SUDOO_TOKEN` and `SUDOO_SECRET` for CI.
- Commands: `status`, `version`, `projects` (list, show, create, link), `branches` (list, set-stage,
  create-instance), `instances` (list, show, create, start, pause, restart, stop, delete, set, logs with `--follow`,
  open), `deploy`, `backups` (list, create, restore, download, verify, offsite; off-site copies included),
  `domains` (list, add, remove, status, primary), `mail` (list, show), `resources` (show, set), `jobs` (list, show,
  follow, log), `users` (list, roles), `completion` (bash, zsh, fish).
- Jobs are followed live through the event stream, or by polling when it is not available; 429 answers are retried
  after `Retry-After`.
- `--json` output and documented exit codes for scripts.
- A single-file zipapp (`sudoo.pyz`) attached to each GitHub release.
