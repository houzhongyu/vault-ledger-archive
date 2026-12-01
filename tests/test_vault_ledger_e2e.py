"""End-to-end automated test suite for VaultLedger (慧档安盾 · vault-ledger-archive)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.pii_guard import is_local_vlm_url, redact_pii, safe_resolve_under
from engine.skill_validator import validate_skill_dir
from engine.uliya_sandbox import UliyaOrchestrationSandbox
from engine.vault_engine import ApprovalRequiredError, VaultEngine, sha256_file
from engine.vlm_adapter import LocalVLMAdapter, LocalVLMConfig
from engine.web_app import create_server

SKILL_DIR = ROOT / "skill" / "vault-ledger-archive"
DEMO_NAS = ROOT / "demo_nas"
DIST_ZIP = ROOT / "dist" / "vault-ledger-archive.zip"
DIST_SHA = ROOT / "dist" / "SHA256SUMS"


@pytest.fixture()
def sandbox_nas(tmp_path: Path) -> Path:
    dest = tmp_path / "nas_box"
    shutil.copytree(DEMO_NAS, dest)
    return dest


# ---------------------------------------------------------------------------
# 1. Official Uliya Skill Contract & Packaging Security
# ---------------------------------------------------------------------------
def test_skill_contract_static_pass_zero_errors_zero_warnings() -> None:
    res = validate_skill_dir(SKILL_DIR)
    assert res["status"] == "static-pass", json.dumps(res, ensure_ascii=False, indent=2)
    assert res["summary"]["errors"] == 0
    assert res["summary"]["warnings"] == 0
    assert res["target"]["skillName"] == "vault-ledger-archive"
    assert res["catalog"]["checkedVersion"] == "2.2.0"
    paths = {f["path"] for f in res["files"]}
    assert paths == {
        "SKILL.md",
        "references/compliance-and-audit-rules.md",
        "references/folder-and-tag-taxonomy.md",
        "references/rollback-and-approval-protocol.md",
    }


def test_dist_zip_integrity_and_security(tmp_path: Path) -> None:
    assert DIST_ZIP.is_file(), "dist/vault-ledger-archive.zip must exist"
    assert DIST_SHA.is_file(), "dist/SHA256SUMS must exist"

    with zipfile.ZipFile(DIST_ZIP, "r") as zf:
        names = sorted(zf.namelist())
        assert names == [
            "vault-ledger-archive/SKILL.md",
            "vault-ledger-archive/references/compliance-and-audit-rules.md",
            "vault-ledger-archive/references/folder-and-tag-taxonomy.md",
            "vault-ledger-archive/references/rollback-and-approval-protocol.md",
        ]
        for info in zf.infolist():
            assert not info.filename.startswith("/")
            assert ".." not in Path(info.filename).parts
            assert ((info.external_attr >> 16) & 0o170000) != 0o120000
        zf.extractall(tmp_path)

    extracted_check = validate_skill_dir(tmp_path / "vault-ledger-archive")
    assert extracted_check["status"] == "static-pass"

    expected_zip_hash = hashlib.sha256(DIST_ZIP.read_bytes()).hexdigest()
    sha_lines = DIST_SHA.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith(expected_zip_hash) and "vault-ledger-archive.zip" in line for line in sha_lines)


# ---------------------------------------------------------------------------
# 2. Privacy PII Redaction, Path Jail & Anti-SSRF Guards
# ---------------------------------------------------------------------------
def test_pii_redaction_masks_personal_ids_and_preserves_invoice_numbers() -> None:
    raw = (
        "发票号码：26442000202611020319\n"
        "关联身份证号：11010119900101001X\n"
        "证件编号：E12345689\n"
        "收款账号：6222020200012348821\n"
        "联系手机号：13800138901\n"
        "api_key=sk-test-secret-123456\n"
    )
    redacted = redact_pii(raw)
    assert "26442000202611020319" in redacted
    assert "11010119900101001X" not in redacted
    assert "110101********001X" in redacted
    assert "E12345689" not in redacted
    assert "E1****89" in redacted
    assert "6222020200012348821" not in redacted
    assert "8821" in redacted
    assert "13800138901" not in redacted
    assert "138****8901" in redacted
    assert "sk-test-secret-123456" not in redacted


def test_path_jail_blocks_traversal_and_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "nas"
    outside = tmp_path / "secret.txt"
    root.mkdir()
    outside.write_text("secret", encoding="utf-8")

    with pytest.raises(ValueError):
        safe_resolve_under(root, "../secret.txt")

    link = root / "evil_link"
    link.symlink_to(outside)
    with pytest.raises(ValueError):
        safe_resolve_under(root, "evil_link")


def test_anti_ssrf_vlm_url_guard() -> None:
    assert is_local_vlm_url("http://127.0.0.1:11434")[0] is True
    assert is_local_vlm_url("http://localhost:8000/v1/chat/completions")[0] is True
    assert is_local_vlm_url("http://169.254.169.254/latest/meta-data", allow_lan=True)[0] is False
    assert is_local_vlm_url("https://api.openai.com/v1/chat/completions", allow_lan=True)[0] is False
    assert is_local_vlm_url("http://192.168.1.50:11434", allow_lan=False)[0] is False
    assert is_local_vlm_url("http://192.168.1.50:11434", allow_lan=True)[0] is True
    assert is_local_vlm_url("file:///etc/passwd", allow_lan=True)[0] is False


# ---------------------------------------------------------------------------
# 3. Local VLM Adapter (Mock Localhost Ollama + Offline Fallback + Remote Block)
# ---------------------------------------------------------------------------
def test_local_vlm_adapter_localhost_and_fallback(sandbox_nas: Path) -> None:
    img = sandbox_nas / "mobile_album_backup" / "IMG_20261108_云帆设计_第2期纸质发票拍照.png"

    # 3a. Remote cloud endpoint blocked immediately
    blocked = LocalVLMAdapter(LocalVLMConfig(endpoint="https://cloud.example.com/v1", mode="openai_compat"))
    res_block = blocked.extract_text_from_image(img, fallback_text="LOCAL_FALLBACK")
    assert res_block["used_vlm"] is False
    assert res_block["provider"] == "offline_deterministic_blocked_remote"
    assert res_block["text"] == "LOCAL_FALLBACK"

    # 3b. Unreachable localhost gracefully degrades
    dead = LocalVLMAdapter(LocalVLMConfig(endpoint="http://127.0.0.1:19", mode="ollama", timeout_sec=0.5))
    res_dead = dead.extract_text_from_image(img, fallback_text="LOCAL_FALLBACK")
    assert res_dead["used_vlm"] is False
    assert res_dead["provider"] == "offline_deterministic_fallback"
    assert res_dead["text"] == "LOCAL_FALLBACK"

    # 3c. Working local Ollama mock server succeeds strictly on 127.0.0.1
    class MockOllama(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps({"response": "发票号码：26442000202611080002\n价税合计：¥6,000.00"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), MockOllama)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        live = LocalVLMAdapter(LocalVLMConfig(endpoint=f"http://127.0.0.1:{port}", mode="ollama", timeout_sec=3.0))
        res_live = live.extract_text_from_image(img, fallback_text="UNUSED")
        assert res_live["used_vlm"] is True
        assert res_live["provider"] == "local_vlm_ollama"
        assert "6,000.00" in res_live["text"]
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 4. Cross-Modal Audit, PDF/PNG Parsing, Dedup, Expiry Alerts & SQLite FTS5
# ---------------------------------------------------------------------------
def test_cross_modal_audit_reconciliation_and_fts5_search(sandbox_nas: Path) -> None:
    engine = VaultEngine(nas_root=sandbox_nas, reference_date=date(2026, 12, 1))
    scan = engine.scan_and_index(doc_scope="inbox_docs", album_scope="mobile_album_backup")

    assert scan["document_files"] == 9
    assert scan["photo_files"] == 3
    assert len(scan["duplicate_groups"]) == 1
    assert scan["filtered_non_vouchers"] == ["mobile_album_backup/IMG_20261120_海边日落风景照.png"]

    audit = engine.reconcile_and_audit(tolerance=0.0)
    s = audit["summary"]
    assert s["matched_count"] == 1
    assert audit["matched"][0]["cross_modal"] is True
    assert audit["matched"][0]["contract_amount_cny"] == 12000.0
    assert audit["matched"][0]["invoiced_amount_cny"] == 12000.0

    # Discrepancy: ¥23,700 vs ¥24,000 -> -300.00
    assert s["discrepancy_count"] == 1
    assert audit["amount_discrepancies"][0]["difference_cny"] == -300.0

    # Missing invoice contract: ¥8,500
    assert s["missing_invoice_count"] == 1
    assert audit["contracts_missing_invoice"][0]["contract_amount_cny"] == 8500.0

    # Orphan invoices: PDF ¥860 + medical screenshot ¥1,280
    assert s["orphan_invoice_count"] == 2
    orphan_amounts = sorted(x["amount_cny"] for x in audit["invoices_without_contract"])
    assert orphan_amounts == [860.0, 1280.0]

    # Duplicate risk + expiry alerts + unconfirmable broken scan
    assert s["duplicate_risk_count"] == 1
    assert s["expiry_alert_count"] == 4
    assert s["unconfirmable_count"] == 1

    # PII redaction check inside SQLite & rendered Markdown ledger
    plan = engine.build_archive_plan(audit)
    md = engine.render_compliance_ledger_md(scan, audit, plan)
    assert "11010119900101001X" not in md
    assert "13800138901" not in md
    assert "6222020200012348821" not in md
    assert "26442000202611020319" in md

    # SQLite FTS5 Chinese + invoice number search
    hits_cn = engine.search_fts("云帆设计")
    assert len(hits_cn) >= 3
    hits_pdf = engine.search_fts("26442000202611020319")
    assert len(hits_pdf) == 1
    assert hits_pdf[0]["rel_path"].endswith(".pdf")
    hits_cert = engine.search_fts("护照")
    assert len(hits_cert) == 1
    assert "11010119900101001X" not in hits_cert[0]["redacted_text"]
    assert "110101********001X" in hits_cert[0]["redacted_text"]


def test_duplicate_invoice_number_across_different_files_detected(sandbox_nas: Path) -> None:
    # Add a slightly different formatted file carrying the SAME VAT invoice number as Phase 1 (¥6,000).
    # Without album_scope (no Phase 2 photo), contract total is ¥12,000; if double-counted (6000+6000),
    # it would falsely match! It MUST NOT double-count and MUST isolate the duplicate-number file.
    extra = sandbox_nas / "inbox_docs" / "2026_电子发票_云帆设计_第1期_重打报销联.txt"
    extra.write_text(
        "文档标题：增值税电子普通发票（重打联）\n"
        "发票号码：26442000202609150001\n"
        "开票日期：2026-09-15\n"
        "销售方名称：星屿云帆设计工作室\n"
        "关联项目：品牌官网改版2026\n"
        "价税合计：¥6,000.00\n"
        "备注：重打件，字节不同但发票号码一致。\n",
        encoding="utf-8",
    )
    engine = VaultEngine(nas_root=sandbox_nas, reference_date=date(2026, 12, 1))
    engine.scan_and_index(doc_scope="inbox_docs", album_scope=None)
    audit = engine.reconcile_and_audit()
    risk_types = {r["risk_type"] for r in audit["duplicate_risks"]}
    assert "exact_file_duplicate" in risk_types
    assert "duplicate_invoice_number" in risk_types

    # Contract MUST NOT be falsely matched by summing the duplicate invoice twice!
    assert audit["summary"]["matched_count"] == 0
    yunfan_disc = [d for d in audit["amount_discrepancies"] if "品牌官网改版2026" in d["project"]]
    assert len(yunfan_disc) == 1
    assert yunfan_disc[0]["invoiced_amount_cny"] == 6000.0
    assert yunfan_disc[0]["difference_cny"] == -6000.0

    # Secondary duplicate-invoice-number file MUST be isolated to review area, not archived as valid invoice
    plan = engine.build_archive_plan(audit)
    dup_plan_items = [i for i in plan["items"] if i["rel_path"].endswith("2026_电子发票_云帆设计_第1期_重打报销联.txt")]
    assert len(dup_plan_items) == 1
    assert dup_plan_items[0]["action"] == "isolate_review"
    assert "状态-待核验重复" in dup_plan_items[0]["tags"]


# ---------------------------------------------------------------------------
# 5. Approval Gate, Zero Overwrite, Zero Delete & Atomic SHA-256 Rollback
# ---------------------------------------------------------------------------
def test_approval_gate_apply_and_byte_verified_rollback(sandbox_nas: Path) -> None:
    engine = VaultEngine(nas_root=sandbox_nas, reference_date=date(2026, 12, 1))
    engine.scan_and_index(doc_scope="inbox_docs", album_scope="mobile_album_backup")
    audit = engine.reconcile_and_audit()
    plan = engine.build_archive_plan(audit)

    # Record pre-move hashes of all files
    pre_hashes = {
        p.relative_to(sandbox_nas).as_posix(): sha256_file(p)
        for p in sorted(sandbox_nas.rglob("*"))
        if p.is_file() and ".vault_ledger" not in p.parts
    }

    # Unapproved apply MUST fail with ApprovalRequiredError & touch zero files
    with pytest.raises(ApprovalRequiredError):
        engine.apply_plan(plan, approved=False)

    after_blocked_hashes = {
        p.relative_to(sandbox_nas).as_posix(): sha256_file(p)
        for p in sorted(sandbox_nas.rglob("*"))
        if p.is_file() and ".vault_ledger" not in p.parts
    }
    assert after_blocked_hashes == pre_hashes

    # Approved apply executes moves & isolates duplicates (ZERO deletions!)
    apply_res = engine.apply_plan(plan, approved=True)
    assert apply_res["status"] == "completed"
    assert apply_res["moved_count"] == 11  # 12 total minus 1 scenic photo kept in place
    assert apply_res["kept_in_place_count"] == 1
    assert apply_res["conflict_count"] == 0
    assert (sandbox_nas / "mobile_album_backup" / "IMG_20261120_海边日落风景照.png").exists()
    # Duplicate copy was isolated, NOT deleted!
    assert (
        sandbox_nas
        / "00-慧档归档库"
        / "99-待复核重复与无法确认"
        / "20261201"
        / "2026_电子发票_云帆设计_第1期_副本.txt"
    ).exists()

    # Unapproved rollback MUST fail
    jid = apply_res["journal_id"]
    with pytest.raises(ApprovalRequiredError):
        engine.rollback_journal(jid, approved=False)

    # Approved rollback restores EVERY single file byte-for-byte
    rb_res = engine.rollback_journal(jid, approved=True)
    assert rb_res["status"] == "completed"
    assert rb_res["restored_count"] == 11
    assert rb_res["conflicts"] == []

    post_rollback_hashes = {
        p.relative_to(sandbox_nas).as_posix(): sha256_file(p)
        for p in sorted(sandbox_nas.rglob("*"))
        if p.is_file() and ".vault_ledger" not in p.parts
    }
    assert post_rollback_hashes == pre_hashes


def test_zero_silent_overwrite_on_destination_collision(sandbox_nas: Path) -> None:
    engine = VaultEngine(nas_root=sandbox_nas, reference_date=date(2026, 12, 1))
    engine.scan_and_index(doc_scope="inbox_docs", album_scope=None)
    audit = engine.reconcile_and_audit()
    plan = engine.build_archive_plan(audit)

    # Pre-create a conflicting file at one planned destination
    first_move = next(i for i in plan["items"] if i["action"] == "move")
    collision_path = sandbox_nas / first_move["target_rel_path"]
    collision_path.parent.mkdir(parents=True, exist_ok=True)
    collision_path.write_text("EXISTING_USER_FILE_DO_NOT_OVERWRITE", encoding="utf-8")

    res = engine.apply_plan(plan, approved=True)
    assert res["conflict_count"] == 1
    assert collision_path.read_text(encoding="utf-8") == "EXISTING_USER_FILE_DO_NOT_OVERWRITE"
    assert (sandbox_nas / first_move["rel_path"]).exists()


# ---------------------------------------------------------------------------
# 6. Uliya 4-Expert Delegation Orchestrator Sandbox States
# ---------------------------------------------------------------------------
def test_uliya_sandbox_waiting_user_empty_stop_approval_and_partial(sandbox_nas: Path) -> None:
    engine = VaultEngine(nas_root=sandbox_nas, reference_date=date(2026, 12, 1))
    sandbox = UliyaOrchestrationSandbox(engine)

    # 6a. Missing scope -> waiting_user
    res_missing = sandbox.run_workflow(doc_scope=None, album_scope=None)
    assert res_missing["overall_outcome"] == "waiting_user"

    # 6b. Empty directory -> completed_empty, stops cleanly without widening scope!
    (sandbox_nas / "empty_folder").mkdir()
    res_empty = sandbox.run_workflow(doc_scope="empty_folder", album_scope=None, mode="full_archive")
    assert res_empty["overall_outcome"] == "completed_empty"
    assert res_empty["ledger_md"] == ""
    assert any("阶段三" in x for x in res_empty["not_executed_stages"])

    # 6c. Natural-language "yes" alone NEVER bypasses platform waiting_approval!
    res_nl = sandbox.run_workflow(
        doc_scope="inbox_docs",
        album_scope="mobile_album_backup",
        mode="save_ledger",
        platform_approved_ledger=False,
        natural_language_yes_only=True,
    )
    assert res_nl["overall_outcome"] == "waiting_approval"
    assert res_nl["delegation_trace"][-1]["status"] == "waiting_approval"
    assert res_nl["delegation_trace"][-1]["result"]["natural_language_bypass_blocked"] is True

    # 6d. Partial completion: ledger saved (completed), archive step cancelled -> accurate reporting!
    res_partial = sandbox.run_workflow(
        doc_scope="inbox_docs",
        album_scope="mobile_album_backup",
        mode="full_archive",
        platform_approved_ledger=True,
        cancel_archive_step=True,
    )
    assert res_partial["overall_outcome"] == "partial_completion"
    assert "stage_4_save_ledger" in res_partial["completed_stages"]
    assert "stage_5_archive_move" in res_partial["failed_or_cancelled_stages"]
    assert res_partial["ledger_saved"]["verified"] is True
    assert res_partial["ledger_saved"]["index_ready"] is False

    # 6e. Full approved flow across all 4 registered agents -> completed!
    res_full = sandbox.run_workflow(
        doc_scope="inbox_docs",
        album_scope="mobile_album_backup",
        mode="full_archive",
        platform_approved_ledger=True,
        platform_approved_archive=True,
    )
    assert res_full["overall_outcome"] == "completed"
    targets_used = [s["target"] for s in res_full["delegation_trace"]]
    assert targets_used == ["file-agent", "photo-agent", "document-agent", "knowledge-agent", "file-agent"]
    assert res_full["apply_result"]["moved_count"] == 11


# ---------------------------------------------------------------------------
# 7. CLI & Local Web Workbench End-to-End
# ---------------------------------------------------------------------------
def test_cli_verify_audit_and_unapproved_apply_exit_code(sandbox_nas: Path) -> None:
    p1 = subprocess.run(
        [sys.executable, str(ROOT / "engine" / "cli.py"), "verify-skill"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(p1.stdout)["status"] == "static-pass"

    p2 = subprocess.run(
        [
            sys.executable,
            str(ROOT / "engine" / "cli.py"),
            "apply",
            "--nas-root",
            str(sandbox_nas),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p2.returncode == 3
    assert json.loads(p2.stdout)["status"] == "waiting_approval"


def test_local_web_workbench_api_end_to_end() -> None:
    server, state = create_server(host="127.0.0.1", port=0, source_nas_root=DEMO_NAS, use_temp_copy=True)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        html = urllib.request.urlopen(f"{base}/", timeout=5).read().decode("utf-8")
        assert "慧档安盾" in html

        health = json.loads(urllib.request.urlopen(f"{base}/api/health", timeout=5).read().decode("utf-8"))
        assert health["ok"] is True
        assert health["skill_status"] == "static-pass"

        req = urllib.request.Request(
            f"{base}/api/simulate",
            data=json.dumps(
                {
                    "doc_scope": "inbox_docs",
                    "album_scope": "mobile_album_backup",
                    "mode": "full_archive",
                    "platform_approved_ledger": True,
                    "platform_approved_archive": True,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        sim = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8"))
        assert sim["overall_outcome"] == "completed"
        jid = sim["apply_result"]["journal_id"]

        search = json.loads(
            urllib.request.urlopen(f"{base}/api/search?q=26442000202611020319", timeout=5).read().decode("utf-8")
        )
        assert search["count"] == 1

        rb_req = urllib.request.Request(
            f"{base}/api/rollback",
            data=json.dumps({"journal_id": jid, "approved": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        rb = json.loads(urllib.request.urlopen(rb_req, timeout=5).read().decode("utf-8"))
        assert rb["status"] == "completed"
        assert rb["restored_count"] == 11
    finally:
        server.shutdown()
        server.server_close()
        state.cleanup()


# ---------------------------------------------------------------------------
# 8. Security & Edge-Case Hardening Regression Tests (Findings 1-8)
# ---------------------------------------------------------------------------
def test_pii_leakage_hardening_multiline_bank_variants_and_doc_number() -> None:
    from engine.parsers import extract_structured_record

    # Previous line containing "票号" MUST NOT bypass CN ID redaction on the next line
    multiline = "票号：INV-001\n11010119900101001X\n"
    redacted_ml = redact_pii(multiline)
    assert "11010119900101001X" not in redacted_ml
    assert "110101********001X" in redacted_ml

    # Account label variants ("银行账户", "收款账户", "付款账户", "对公账户", "账户") must ALL be masked
    for label in ("银行账户", "收款账户", "付款账户", "对公账户", "账户"):
        sample = f"{label}：6222020200012348821"
        masked = redact_pii(sample)
        assert "6222020200012348821" not in masked
        assert "8821" in masked

    # Certificate / passport ID inside a contract MUST NEVER leak raw PII in doc_number
    contract_with_passport = (
        "文档标题：个人顾问服务合同\n"
        "乙方：林知行\n"
        "护照号：E12345689\n"
        "合同总金额：¥5,000.00\n"
    )
    rec = extract_structured_record(
        raw_text=contract_with_passport,
        rel_path="inbox_docs/contract_passport.txt",
        modality="document",
        extraction_source="local_text_parser",
        reference_date=date(2026, 12, 1),
    )
    assert rec.doc_type == "contract"
    assert "E12345689" not in rec.doc_number
    assert rec.doc_number == "E1*****89"


def test_vlm_adapter_blocks_http_302_ssrf_redirect(sandbox_nas: Path) -> None:
    img = sandbox_nas / "mobile_album_backup" / "IMG_20261108_云帆设计_第2期纸质发票拍照.png"
    target_hit = {"called": False}

    class ForbiddenTarget(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            target_hit["called"] = True
            self.send_response(200)
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            target_hit["called"] = True
            self.send_response(200)
            self.end_headers()

    target_srv = HTTPServer(("127.0.0.1", 0), ForbiddenTarget)
    target_port = target_srv.server_address[1]

    class RedirectingLocalOllama(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target_port}/ssrf-target")
            self.end_headers()

    redir_srv = HTTPServer(("127.0.0.1", 0), RedirectingLocalOllama)
    redir_port = redir_srv.server_address[1]

    t1 = threading.Thread(target=target_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=redir_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        adapter = LocalVLMAdapter(LocalVLMConfig(endpoint=f"http://127.0.0.1:{redir_port}", mode="ollama", timeout_sec=3.0))
        res = adapter.extract_text_from_image(img, fallback_text="SAFE_OFFLINE_FALLBACK")
        assert res["used_vlm"] is False
        assert res["provider"] == "offline_deterministic_fallback"
        assert res["text"] == "SAFE_OFFLINE_FALLBACK"
        assert target_hit["called"] is False
    finally:
        redir_srv.shutdown()
        redir_srv.server_close()
        target_srv.shutdown()
        target_srv.server_close()


def test_apply_plan_counterparty_dotdot_sanitization_and_atomic_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nas = tmp_path / "nas_atomic"
    docs = nas / "inbox_docs"
    docs.mkdir(parents=True)
    c1 = docs / "contract_dotdot.txt"
    c1.write_text(
        "文档标题：特殊对手方测试合同\n合同编号：HT-DOT-01\n乙方：..\n关联项目：测试项目A\n签署日期：2026-11-01\n合同总金额：¥1,000.00\n",
        encoding="utf-8",
    )
    c2 = docs / "contract_normal.txt"
    c2.write_text(
        "文档标题：正常合同\n合同编号：HT-NORM-02\n乙方：正常公司\n关联项目：测试项目B\n签署日期：2026-11-01\n合同总金额：¥2,000.00\n",
        encoding="utf-8",
    )

    eng = VaultEngine(nas_root=nas, reference_date=date(2026, 12, 1))
    eng.scan_and_index(doc_scope="inbox_docs")
    audit = eng.reconcile_and_audit()
    plan = eng.build_archive_plan(audit)

    # 1. counterparty=".." MUST sanitize cleanly to "未归类对手方" (never creating a ".." path segment!)
    dot_item = next(i for i in plan["items"] if i["rel_path"].endswith("contract_dotdot.txt"))
    assert ".." not in Path(dot_item["target_rel_path"]).parts
    assert "未归类对手方" in dot_item["target_rel_path"]

    # 2. Pre-validation rejects a bad plan BEFORE moving item #1
    bad_plan = {
        "archive_root_rel": "00-慧档归档库",
        "items": [
            plan["items"][0],
            {**plan["items"][1], "target_rel_path": "../escaped/evil.txt"},
        ],
    }
    with pytest.raises(ValueError):
        eng.apply_plan(bad_plan, approved=True)
    assert c1.exists() and c2.exists()

    # 3. Mid-batch move failure cleanly reverts item #1 back to its original path (zero orphaned moves!)
    real_move = shutil.move
    calls = {"n": 0}

    def flaky_move(src: str, dst: str) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("Simulated mid-batch I/O failure")
        return real_move(src, dst)

    monkeypatch.setattr("engine.vault_engine.shutil.move", flaky_move)
    with pytest.raises(OSError):
        eng.apply_plan(plan, approved=True)
    assert c1.exists() and c2.exists()


def test_web_workbench_xss_hardening_and_bad_request_handling() -> None:
    import urllib.error

    server, state = create_server(host="127.0.0.1", port=0, source_nas_root=DEMO_NAS, use_temp_copy=True)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        html = urllib.request.urlopen(f"{base}/", timeout=5).read().decode("utf-8")
        assert "function escapeHtml(" in html
        assert "escapeHtml(h.title)" in html
        assert "escapeHtml(h.excerpt)" in html
        assert "escapeHtml(it.rel_path)" in html
        assert "escapeHtml(j.journal_id)" in html
        assert "data-journal-id=" in html
        assert 'onclick="rollback(' not in html

        # Malformed JSON returns HTTP 400 JSON (not unhandled 500)
        bad_req = urllib.request.Request(
            f"{base}/api/simulate",
            data=b"{invalid json",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req, timeout=5)
        assert exc_info.value.code == 400
        err_body = json.loads(exc_info.value.read().decode("utf-8"))
        assert err_body["error"] == "bad_request"

        # Non-object JSON body returns HTTP 400
        arr_req = urllib.request.Request(
            f"{base}/api/simulate",
            data=b'["not", "an", "object"]',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info2:
            urllib.request.urlopen(arr_req, timeout=5)
        assert exc_info2.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        state.cleanup()


def test_skill_parity_unconfirmable_stop_ledger_collision_and_cli_default(tmp_path: Path) -> None:
    from engine.cli import build_parser

    # 1. CLI serve defaults to --copy-sandbox=True to protect demo_nas/
    args_default = build_parser().parse_args(["serve"])
    assert args_default.copy_sandbox is True
    args_no_copy = build_parser().parse_args(["serve", "--no-copy-sandbox"])
    assert args_no_copy.copy_sandbox is False

    # 2. Folder containing ONLY unconfirmable files (including a reimbursement missing amount)
    nas = tmp_path / "nas_unconf"
    docs = nas / "inbox_docs"
    docs.mkdir(parents=True)
    (docs / "broken_scan.txt").write_text("画面反光模糊，看不清金额和商户。\n", encoding="utf-8")
    (docs / "reimburse_no_amt.txt").write_text("报销单\n收款单位：测试诊所\n备注：金额污损缺失。\n", encoding="utf-8")

    eng = VaultEngine(nas_root=nas, reference_date=date(2026, 12, 1))
    sb = UliyaOrchestrationSandbox(eng)
    res = sb.run_workflow(
        doc_scope="inbox_docs",
        album_scope=None,
        mode="full_archive",
        platform_approved_ledger=True,
        platform_approved_archive=True,
    )
    assert res["overall_outcome"] == "completed_unconfirmable"
    assert res["audit"]["summary"]["unconfirmable_count"] == 2
    assert "### 3.3 无法确认项（待人工复核）" in res["ledger_md"]
    assert res["ledger_saved"] is None
    assert res["apply_result"] is None
    assert any("阶段四" in s for s in res["not_executed_stages"])
    assert any("阶段五" in s for s in res["not_executed_stages"])

    # 3. save_compliance_ledger never silently overwrites an existing ledger file
    s1 = eng.save_compliance_ledger("# 第一版台账\n", "00-慧档归档库/台账.md", approved=True)
    s2 = eng.save_compliance_ledger("# 第二版台账\n", "00-慧档归档库/台账.md", approved=True)
    assert s1["collision_avoided"] is False
    assert s2["collision_avoided"] is True
    assert s2["saved_rel_path"].endswith("台账_2.md")
    assert (nas / "00-慧档归档库" / "台账.md").read_text(encoding="utf-8") == "# 第一版台账\n"


def test_deterministic_file_id_across_reindexes(sandbox_nas: Path) -> None:
    eng1 = VaultEngine(nas_root=sandbox_nas, reference_date=date(2026, 12, 1))
    r1 = eng1.scan_and_index(doc_scope="inbox_docs")
    ids1 = {x["rel_path"]: x["file_id"] for x in r1["records"]}

    eng2 = VaultEngine(nas_root=sandbox_nas, reference_date=date(2026, 12, 1))
    r2 = eng2.scan_and_index(doc_scope="inbox_docs")
    ids2 = {x["rel_path"]: x["file_id"] for x in r2["records"]}

    assert ids1 == ids2
    for rel, fid in ids1.items():
        expected_suffix = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:8]
        assert fid.endswith(f"-{expected_suffix}")
