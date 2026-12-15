#!/usr/bin/env python3
"""VaultLedger (慧档安盾) CLI — local privacy-first NAS archive, FTS5 search, Uliya sandbox & Skill validator."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.skill_validator import validate_skill_dir
from engine.uliya_sandbox import UliyaOrchestrationSandbox
from engine.vault_engine import ApprovalRequiredError, VaultEngine
from engine.vlm_adapter import LocalVLMConfig


def _parse_date(raw: str | None) -> date:
    if not raw:
        return date(2026, 12, 1)
    return datetime.strptime(raw, "%Y-%m-%d").date()


def _vlm_from_args(args: argparse.Namespace) -> LocalVLMConfig:
    endpoint = getattr(args, "vlm_endpoint", "") or ""
    if not endpoint:
        return LocalVLMConfig(mode="offline")
    return LocalVLMConfig(
        endpoint=endpoint,
        model=getattr(args, "vlm_model", "qwen2.5vl:7b"),
        mode=getattr(args, "vlm_mode", "auto"),
        allow_lan=getattr(args, "allow_lan_vlm", False),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vault-ledger",
        description="慧档安盾 (VaultLedger) — 面向 AI NAS 的本地隐私票据/合同/证件归档与 Uliya 4 专家沙盒工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="在临时目录对合成样本进行离线对账")
    demo.add_argument("--markdown", action="store_true", help="输出脱敏台账")

    p_val = sub.add_parser("verify-skill", help="校验 Uliya Skill 目录静态契约（对齐官方 check-skill.mjs v2.0.0）")
    p_val.add_argument("--skill-dir", default=str(ROOT / "skill" / "vault-ledger-archive"))

    p_scan = sub.add_parser("scan", help="只读扫描指定文档与相册范围，生成 SHA-256 去重报告并更新 SQLite+FTS5 索引")
    p_scan.add_argument("--nas-root", required=True)
    p_scan.add_argument("--db-path", default="")
    p_scan.add_argument("--doc-scope", default="inbox_docs")
    p_scan.add_argument("--album-scope", default="")
    p_scan.add_argument("--ref-date", default="2026-12-01")
    p_scan.add_argument("--vlm-endpoint", default="")
    p_scan.add_argument("--vlm-model", default="qwen2.5vl:7b")
    p_scan.add_argument("--allow-lan-vlm", action="store_true")

    p_audit = sub.add_parser("audit", help="执行跨模态合同-票据对账、重复风险排查、到期预警并输出脱敏台账")
    p_audit.add_argument("--nas-root", required=True)
    p_audit.add_argument("--db-path", default="")
    p_audit.add_argument("--doc-scope", default="inbox_docs")
    p_audit.add_argument("--album-scope", default="mobile_album_backup")
    p_audit.add_argument("--tolerance", type=float, default=0.0)
    p_audit.add_argument("--ref-date", default="2026-12-01")
    p_audit.add_argument("--markdown", action="store_true", help="直接输出脱敏 Markdown 合规台账")

    p_search = sub.add_parser("search", help="使用本地 SQLite FTS5 全文合规检索（结果自动脱敏）")
    p_search.add_argument("--nas-root", required=True)
    p_search.add_argument("--db-path", default="")
    p_search.add_argument("query")
    p_search.add_argument("--doc-type", default="")
    p_search.add_argument("--limit", type=int, default=20)

    p_plan = sub.add_parser("plan", help="生成零变更 Dry-Run 归档与打标预案")
    p_plan.add_argument("--nas-root", required=True)
    p_plan.add_argument("--db-path", default="")
    p_plan.add_argument("--doc-scope", default="inbox_docs")
    p_plan.add_argument("--album-scope", default="mobile_album_backup")
    p_plan.add_argument("--archive-root", default="00-慧档归档库")
    p_plan.add_argument("--ref-date", default="2026-12-01")

    p_apply = sub.add_parser("apply", help="在显式审批确认后执行打标与归档移动，并写入 SHA-256 回滚日志")
    p_apply.add_argument("--nas-root", required=True)
    p_apply.add_argument("--db-path", default="")
    p_apply.add_argument("--doc-scope", default="inbox_docs")
    p_apply.add_argument("--album-scope", default="mobile_album_backup")
    p_apply.add_argument("--archive-root", default="00-慧档归档库")
    p_apply.add_argument("--approve", action="store_true", help="模拟平台审批门禁确认（缺少此参数将安全阻断）")
    p_apply.add_argument("--ref-date", default="2026-12-01")

    p_rb = sub.add_parser("rollback", help="按回滚日志原子撤销归档移动并逐项核验 SHA-256")
    p_rb.add_argument("--nas-root", required=True)
    p_rb.add_argument("--db-path", default="")
    p_rb.add_argument("--journal-id", required=True)
    p_rb.add_argument("--approve", action="store_true", help="显式确认执行回滚")

    p_sim = sub.add_parser("simulate", help="运行 Uliya kimage-planb Full Main-Agent 四专家委派编排全流程仿真")
    p_sim.add_argument("--nas-root", required=True)
    p_sim.add_argument("--db-path", default="")
    p_sim.add_argument("--doc-scope", default="inbox_docs")
    p_sim.add_argument("--album-scope", default="mobile_album_backup")
    p_sim.add_argument("--mode", choices=["readonly_audit", "save_ledger", "full_archive"], default="readonly_audit")
    p_sim.add_argument("--approve-ledger", action="store_true")
    p_sim.add_argument("--approve-archive", action="store_true")
    p_sim.add_argument("--ref-date", default="2026-12-01")

    p_srv = sub.add_parser("serve", help="启动纯本地 Web 合规审计台（零外部上传）")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8790)
    p_srv.add_argument("--nas-root", default=str(ROOT / "demo_nas"))
    p_srv.add_argument(
        "--copy-sandbox",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="默认在临时副本中运行，保护原目录不被改动（传入 --no-copy-sandbox 可直接操作目标目录）",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        with tempfile.TemporaryDirectory(prefix="vault-demo-") as tmp:
            for folder in ("inbox_docs", "mobile_album_backup"):
                shutil.copytree(ROOT / "demo_nas" / folder, Path(tmp) / folder, symlinks=True)
            options = ["audit", "--nas-root", tmp, "--ref-date", "2026-12-01"]
            return main(options + (["--markdown"] if args.markdown else []))

    if args.command == "verify-skill":
        res = validate_skill_dir(args.skill_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] != "not-uploadable" else 1

    if args.command == "serve":
        from engine.web_app import run_server

        run_server(
            host=args.host,
            port=args.port,
            source_nas_root=Path(args.nas_root),
            use_temp_copy=args.copy_sandbox,
        )
        return 0

    engine = VaultEngine(
        nas_root=args.nas_root,
        db_path=args.db_path or None,
        reference_date=_parse_date(getattr(args, "ref_date", None)),
    )

    if args.command == "scan":
        out = engine.scan_and_index(
            doc_scope=args.doc_scope or None,
            album_scope=args.album_scope or None,
            vlm_config=_vlm_from_args(args),
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.command == "audit":
        scan = engine.scan_and_index(doc_scope=args.doc_scope or None, album_scope=args.album_scope or None)
        audit = engine.reconcile_and_audit(tolerance=args.tolerance)
        plan = engine.build_archive_plan(audit=audit)
        if args.markdown:
            print(engine.render_compliance_ledger_md(scan, audit, plan))
        else:
            print(json.dumps({"scan_summary": {k: v for k, v in scan.items() if k != "records"}, "audit": audit}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "search":
        hits = engine.search_fts(args.query, doc_type=args.doc_type or None, limit=args.limit)
        print(json.dumps({"query": args.query, "count": len(hits), "hits": hits}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "plan":
        engine.scan_and_index(doc_scope=args.doc_scope or None, album_scope=args.album_scope or None)
        audit = engine.reconcile_and_audit()
        plan = engine.build_archive_plan(audit=audit, archive_root_rel=args.archive_root)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    if args.command == "apply":
        engine.scan_and_index(doc_scope=args.doc_scope or None, album_scope=args.album_scope or None)
        audit = engine.reconcile_and_audit()
        plan = engine.build_archive_plan(audit=audit, archive_root_rel=args.archive_root)
        try:
            res = engine.apply_plan(plan=plan, approved=args.approve)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except ApprovalRequiredError as exc:
            print(json.dumps({"status": "waiting_approval", "message": str(exc)}, ensure_ascii=False, indent=2))
            return 3

    if args.command == "rollback":
        try:
            res = engine.rollback_journal(journal_id=args.journal_id, approved=args.approve)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except ApprovalRequiredError as exc:
            print(json.dumps({"status": "waiting_approval", "message": str(exc)}, ensure_ascii=False, indent=2))
            return 3

    if args.command == "simulate":
        sandbox = UliyaOrchestrationSandbox(engine)
        res = sandbox.run_workflow(
            doc_scope=args.doc_scope or None,
            album_scope=args.album_scope or None,
            mode=args.mode,
            platform_approved_ledger=args.approve_ledger,
            platform_approved_archive=args.approve_archive,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
