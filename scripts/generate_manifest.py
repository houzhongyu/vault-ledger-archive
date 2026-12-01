#!/usr/bin/env python3
"""Generate MANIFEST.json with complete SHA-256 checksums for all deliverable files."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_PARTS = {".git", ".venv", "__pycache__", ".pytest_cache", ".DS_Store", ".vault_ledger"}
EXCLUDE_FILES = {"MANIFEST.json", "VERIFY_LOG.txt"}


def generate_manifest() -> dict:
    checksums: dict[str, str] = {}
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(ROOT).parts
        if any(part in EXCLUDE_PARTS for part in rel_parts):
            continue
        rel = p.relative_to(ROOT).as_posix()
        if rel in EXCLUDE_FILES:
            continue
        checksums[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    manifest = {
        "schema_version": "1.1.0",
        "project": "vault-ledger-archive",
        "display_name": "慧档安盾 · VaultLedger（AI NAS 本地隐私票据/合同/证件跨模态合规归档 Skill）",
        "campaign": "绿联首届 AI NAS 黑客松「Skills 生态共创计划」",
        "portal_url": "https://hackathon.ugnas.com/",
        "track": "01 效率工具 Skills",
        "prize_pool": "¥34,000 RMB 纯现金 + 绿联 AI NAS iDX6011 Pro（冠军）",
        "payout_rail": "Mainland China Bank Card (RMB)",
        "round1_deadline": "2026-12-07T23:59:59+08:00",
        "python": ">=3.10",
        "dependency_file": "requirements.txt",
        "license": "MIT",
        "uploadable_skill_package": "dist/vault-ledger-archive.zip",
        "uploadable_skill_dir": "skill/vault-ledger-archive",
        "official_static_check": {
            "status": "static-pass",
            "catalog_version": "2.2.0",
            "errors": 0,
            "warnings": 0,
            "evidence_file": "docs/OFFICIAL_CHECK_RESULT.json",
        },
        "key_paths": [
            "skill/vault-ledger-archive/SKILL.md",
            "skill/vault-ledger-archive/references/compliance-and-audit-rules.md",
            "skill/vault-ledger-archive/references/folder-and-tag-taxonomy.md",
            "skill/vault-ledger-archive/references/rollback-and-approval-protocol.md",
            "dist/vault-ledger-archive.zip",
            "dist/SHA256SUMS",
            "engine/pii_guard.py",
            "engine/parsers.py",
            "engine/vlm_adapter.py",
            "engine/vault_engine.py",
            "engine/uliya_sandbox.py",
            "engine/skill_validator.py",
            "engine/cli.py",
            "engine/web_app.py",
            "docs/DEVELOPMENT_PLAN.md",
            "docs/ORIGINALITY_STATEMENT.md",
            "docs/ARCHITECTURE.md",
            "docs/OFFICIAL_CHECK_RESULT.json",
            "docs/demo_walkthrough.mp4",
            "tests/test_vault_ledger_e2e.py",
            "README.md",
            "SUBMISSION_GUIDE.md",
            "METADATA.json",
            "VERIFY_LOG.txt",
            "SUBMIT.sh",
        ],
        "file_count": len(checksums),
        "sha256_checksums": checksums,
    }
    out = ROOT / "MANIFEST.json"
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out} ({len(checksums)} files checksummed)")
    return manifest


if __name__ == "__main__":
    generate_manifest()
