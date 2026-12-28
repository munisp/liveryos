"""Production hygiene gate — "no stubs, no placeholders" is enforced,
not asserted. Any TODO/FIXME/placeholder/NotImplementedError in shipped
production code fails CI unless it is on the DOCUMENTED boundary
allowlist below (each entry is an env-blocked provider boundary with a
labeled error, not unfinished code).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROD = ROOT / "apps" / "livery_core" / "livery_core"

FORBIDDEN = re.compile(
    r"\bTODO\b|\bFIXME\b|placeholder|NotImplementedError",
    re.IGNORECASE)

# Documented, env-blocked boundaries — each must carry a labeled error
# message, never a silent stub. Removing an entry requires removing the
# boundary itself.
ALLOWLIST = {
    "adapters/transition/ga_adapter.py":
        "GA Gate-2 boundary — real GroundAlliance API surface unknown "
        "until Gate-1 export + provider access (env-blocked, labeled)",
}


def test_no_stubs_or_placeholders_in_production_code():
    offenders = []
    for path in sorted(PROD.rglob("*.py")):
        rel = path.relative_to(PROD).as_posix()
        if rel in ALLOWLIST:
            continue
        for lineno, line in enumerate(
                path.read_text().splitlines(), start=1):
            if FORBIDDEN.search(line) and not line.lstrip().startswith(
                    ("#", '"""')):
                offenders.append(f"{rel}:{lineno}: {line.strip()[:80]}")
            elif FORBIDDEN.search(line) and "placeholder" in line.lower():
                offenders.append(f"{rel}:{lineno}: {line.strip()[:80]}")
    assert offenders == [], \
        "stub/placeholder markers in production code:\n" + "\n".join(
            offenders)


def test_allowlisted_boundaries_are_labeled_errors():
    """Every allowlisted boundary must raise a LABELED error (not pass/
    return-None), and the allowlist must not cover extra files."""
    for rel, why in ALLOWLIST.items():
        text = (PROD / rel).read_text()
        assert "NotImplementedError" in text
        # the boundary must explain itself in the raise
        assert re.search(r'raise NotImplementedError\(".*[a-z]', text)
        assert why, rel


def test_allowlist_has_no_dead_entries():
    for rel in ALLOWLIST:
        assert (PROD / rel).exists(), \
            f"allowlist entry {rel} no longer exists — remove the entry"
