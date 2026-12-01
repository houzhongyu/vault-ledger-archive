#!/usr/bin/env python3
"""Build a clean, deterministic, audit-safe dist/vault-ledger-archive.zip + dist/SHA256SUMS."""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.skill_validator import validate_skill_dir

SKILL_NAME = "vault-ledger-archive"
SKILL_DIR = ROOT / "skill" / SKILL_NAME
DIST_DIR = ROOT / "dist"
ZIP_PATH = DIST_DIR / f"{SKILL_NAME}.zip"
CHECKSUM_PATH = DIST_DIR / "SHA256SUMS"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_package() -> dict:
    # 1. Validate pure Skill directory before packaging
    check = validate_skill_dir(SKILL_DIR)
    if check["status"] != "static-pass":
        raise SystemExit(f"Skill failed static check before packaging:\n{json.dumps(check, ensure_ascii=False, indent=2)}")

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    files_added: list[tuple[str, str, int]] = []

    with zipfile.ZipFile(ZIP_PATH, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(SKILL_DIR.rglob("*")):
            if path.is_dir():
                continue
            if path.is_symlink():
                raise SystemExit(f"Symlink forbidden in Skill package: {path}")
            rel_inside = path.relative_to(SKILL_DIR).as_posix()
            if rel_inside != "SKILL.md" and not (rel_inside.startswith("references/") and rel_inside.endswith(".md")):
                raise SystemExit(f"Forbidden file inside Skill package: {rel_inside}")
            arcname = f"{SKILL_NAME}/{rel_inside}"
            data = path.read_bytes()
            zi = zipfile.ZipInfo(filename=arcname, date_time=(2026, 12, 1, 12, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, data)
            files_added.append((arcname, sha256_bytes(data), len(data)))

    # 2. Verify archive security (no absolute paths, no .., no symlinks)
    with zipfile.ZipFile(ZIP_PATH, mode="r") as zf:
        for info in zf.infolist():
            if info.filename.startswith("/") or ".." in Path(info.filename).parts:
                raise SystemExit(f"Unsafe zip member path: {info.filename}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise SystemExit(f"Symlink member forbidden in zip: {info.filename}")

    zip_sha = sha256_bytes(ZIP_PATH.read_bytes())
    lines = [f"{zip_sha}  {ZIP_PATH.name}"]
    for arcname, digest, _ in files_added:
        lines.append(f"{digest}  {arcname}")
    CHECKSUM_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")

    summary = {
        "zip_path": str(ZIP_PATH.relative_to(ROOT)),
        "zip_bytes": ZIP_PATH.stat().st_size,
        "zip_sha256": zip_sha,
        "member_count": len(files_added),
        "members": [{"path": p, "sha256": h, "bytes": sz} for p, h, sz in files_added],
        "static_check_status": check["status"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    build_package()
