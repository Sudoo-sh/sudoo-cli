"""Sudoo.sh Products: `sudoo product check` tells whether a repository is a valid Product, ready for the panel.

A Product is a set of Odoo modules from a company's repository, described by `sudoo-product.yaml` (its schema is
`sudoo-product.schema.json` in this package). `check.py` runs the checks, `install.py` the optional install test in
Docker, `images.py` reads image sizes, `schema.py` validates against the schema and `yamlish.py` reads the YAML,
all with Python's standard library only.
"""
