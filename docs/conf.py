import tomllib
from pathlib import Path

from sphinx.application import Sphinx

project = "haxdex"

extensions = [
    "sphinx.ext.apidoc",
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
]

root = Path(__file__).resolve().parent.parent
config = tomllib.loads(root.joinpath("pyproject.toml").read_text())
workspace = config["tool"]["uv"]["workspace"]

project_dirs = {root}

for pattern in workspace["members"]:
    project_dirs.update(
        path for path in root.glob(pattern) if path.joinpath("pyproject.toml").is_file()
    )

apidoc_modules = [
    {
        "path": str(directory / "src"),
        "destination": f"reference/{directory.name}",
        "separate_modules": True,
        "module_first": True,
    }
    for directory in sorted(project_dirs)
]

autodoc_default_options = {
    "members": True,
    "undoc-members": True,
    "show-inheritance": True,
}

autodoc_typehints = "description"
napoleon_google_docstring = True
napoleon_numpy_docstring = True

exclude_patterns = ["_build"]
html_theme = "alabaster"


_reference_titles = {
    f"reference/{directory.name}/modules": directory.name for directory in project_dirs
}


def _set_reference_title(
    app: Sphinx,
    docname: str,
    source: list[str],
) -> None:
    if docname in _reference_titles:
        title = _reference_titles[docname]
        lines = source[0].splitlines()
        lines[:2] = [title, "=" * len(title)]
        source[0] = "\n".join(lines) + "\n"


def setup(app: Sphinx) -> None:
    app.connect("source-read", _set_reference_title)
