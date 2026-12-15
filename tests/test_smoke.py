import tomllib
from pathlib import Path


def test_package_version_matches_pyproject():
    import diffkitsune

    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert diffkitsune.__version__ == pyproject["project"]["version"]
