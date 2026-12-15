import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def snapshot():
    return {p: hashlib.sha256(p.read_bytes()).digest()
            for p in (ROOT / "demo_nas").rglob("*") if p.is_file()}


@pytest.mark.parametrize("flags", [[], ["--markdown"]])
def test_demo_isolated(tmp_path, flags):
    before = snapshot()
    result = subprocess.run(
        [sys.executable, str(ROOT / "engine/cli.py"), "demo", *flags],
        cwd=tmp_path, env=dict(os.environ, TMPDIR=str(tmp_path)),
        capture_output=True, text=True, check=True,
    )
    assert snapshot() == before
    assert not list(tmp_path.iterdir())
    if flags:
        assert "2026-12-01" in result.stdout
        assert "金额差异：1 组" in result.stdout
    else:
        audit = json.loads(result.stdout)["audit"]
        assert audit["summary"]["total_indexed"] == 12
        assert audit["amount_discrepancies"][0]["difference_cny"] == -300
