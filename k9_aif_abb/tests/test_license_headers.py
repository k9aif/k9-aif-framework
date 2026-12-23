# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Every framework source file names its license and its copyright holder.

Property: a file copied out of K9-AIF on its own still says it is Apache-2.0 and whose it is, so the
attribution Apache-2.0 requires (section 4(c)) travels with it. The repository's NOTICE file covers whole
copies (section 4(d)) and is checked here too.

The header is exactly three lines, the same in every file (1.41.0: before, only the first two were checked,
and 36 files had a third line of their own or a second, older header below the first).
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "k9_aif_abb"
HEADER = ["# SPDX-License-Identifier: Apache-2.0", "# Copyright 2026 Ravi Natarajan", "# K9-AIF Framework"]


def _first_lines(path, n=4):
    lines = path.read_text(encoding="utf-8").splitlines()[:n]
    return [l for l in lines if not l.startswith("#!") and "coding" not in l]


def test_every_source_file_has_license_and_copyright():
    missing = [str(p.relative_to(ROOT)) for p in sorted(PACKAGE.rglob("*.py"))
               if _first_lines(p)[:3] != HEADER]
    assert not missing, "start with exactly these lines (" + " / ".join(HEADER) + "): " + ", ".join(missing)


def test_the_header_appears_once():
    twice = [str(p.relative_to(ROOT)) for p in sorted(PACKAGE.rglob("*.py"))
             if sum(1 for l in p.read_text(encoding="utf-8").splitlines()[:40]
                    if l.strip() == HEADER[0]) > 1]
    assert not twice, "a second license header below the first: " + ", ".join(twice)


def test_notice_names_the_project_and_holder():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "K9-AIF" in notice and "Copyright 2026 Ravi Natarajan" in notice
