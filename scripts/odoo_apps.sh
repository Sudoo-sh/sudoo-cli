#!/usr/bin/env bash
# Refresh the lists of standard Odoo Community add-ons that `sudoo product check` uses to resolve a module's depends.
# Each list is read from the official odoo:<version> Docker image (pulled when missing).
#
#   scripts/odoo_apps.sh 19.0 20.0
set -euo pipefail

out="$(cd "$(dirname "$0")/.." && pwd)/src/sudoo_cli/product/odoo_apps"
[ "$#" -gt 0 ] || set -- 17.0 18.0 19.0 20.0
for version in "$@"; do
    listing="$(docker run --rm --entrypoint sh "odoo:${version}" -c \
        'odoo --version; cd /usr/lib/python3/dist-packages/odoo/addons && for d in */; do [ -f "$d/__manifest__.py" ] && echo "${d%/}"; done')"
    build="$(printf '%s\n' "$listing" | head -n 1 | sed 's/^Odoo Server //')"
    {
        echo "# Odoo Community add-ons in the official odoo:${version} Docker image (Odoo ${build}), one per line."
        echo "# Used by \`sudoo product check\` to resolve a module's depends. Refresh with scripts/odoo_apps.sh."
        printf '%s\n' "$listing" | tail -n +2 | LC_ALL=C sort
    } > "${out}/${version}.txt"
    echo "${out}/${version}.txt: $(grep -vc '^#' "${out}/${version}.txt") add-ons (Odoo ${build})"
done
