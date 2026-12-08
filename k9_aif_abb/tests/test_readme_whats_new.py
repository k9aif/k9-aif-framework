# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Keeps README.md's "What's new" section on the released version.

README.md is the PyPI long description, so it is the first page a developer
reads. 1.32.0 to 1.36.0 shipped with "What's new in 1.31". Property: the
"What's new in <major.minor>" heading names the major.minor version in
pyproject.toml. A patch release (1.36.1) needs no new heading.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
PYPROJECT = ROOT / "pyproject.toml"


def _project_minor():
    match = re.search(r'^version\s*=\s*"(\d+)\.(\d+)', PYPROJECT.read_text(), re.MULTILINE)
    assert match, "no version in pyproject.toml"
    return f"{match.group(1)}.{match.group(2)}"


@pytest.mark.skipif(not README.exists() or not PYPROJECT.exists(), reason="source checkout only")
def test_whats_new_heading_names_the_current_version():
    headings = re.findall(r"^## What's new in (\d+\.\d+)\s*$", README.read_text(), re.MULTILINE)
    assert len(headings) == 1, f"README.md needs exactly one '## What's new in X.Y' heading, found {headings}"
    expected = _project_minor()
    assert headings[0] == expected, (
        f"README.md says 'What's new in {headings[0]}' but pyproject.toml is {expected}: "
        "update the section (CHANGELOG.md has the entries)"
    )
