"""Sphinx configuration for szuncover Read the Docs documentation."""

import sys
import tomllib
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

with (ROOT_DIR / "pyproject.toml").open("rb") as pyproject_file:
    pyproject_data = tomllib.load(pyproject_file)

project_meta = pyproject_data["project"]

project = project_meta["name"]
author = ", ".join(entry["name"] for entry in project_meta.get("authors", []))
copyright = f"2026, {author}"
release = project_meta["version"]
version = release

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
    "myst_parser",
]

myst_enable_extensions = [
    "tasklist",
]

source_suffix = {
    ".rst": "restructuredtext",
    ".md": "markdown",
}

root_doc = "index"
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

autodoc_member_order = "bysource"
autodoc_typehints = "description"

html_theme = "sphinx_rtd_theme"
html_static_path: list[str] = []
