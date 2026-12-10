"""Mechanical guards against documentation drift (#26 D-3, D-7)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_prd_header_version_matches_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_version = pyproject["project"]["version"]
    prd = (ROOT / "docs" / "PRD.md").read_text(encoding="utf-8")
    m = re.search(r"\*\*v(\d+\.\d+\.\d+)\*\*", prd)
    assert m is not None, "docs/PRD.md header is missing a **vX.Y.Z** version tag"
    assert m.group(1) == pkg_version


def test_changelog_versions_are_in_strictly_descending_order() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = [
        tuple(int(part) for part in m.group(1).split("."))
        for m in re.finditer(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE)
    ]
    assert versions, "CHANGELOG.md has no versioned sections"
    assert versions == sorted(versions, reverse=True), f"CHANGELOG versions out of order: {versions}"
    assert len(versions) == len(set(versions)), f"Duplicate CHANGELOG versions: {versions}"
