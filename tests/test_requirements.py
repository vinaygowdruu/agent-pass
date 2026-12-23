import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent


def test_every_requirement_has_a_test_that_exists():
    found = set(
        re.findall(
            r"^def (test_\w+)",
            "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests").glob("test_*.py")),
            re.M,
        )
    )
    needs = yaml.safe_load((ROOT / "docs" / "requirements.yaml").read_text(encoding="utf-8"))
    assert len(needs) == 19
    for name, r in needs.items():
        assert r["tests"] or r.get("planned"), f"{name} has no test"
        assert set(r["tests"]) <= found, f"{name} names a test that does not exist"
