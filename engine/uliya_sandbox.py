"""Faithful local Uliya kimage-planb Full Main-Agent 4-expert delegation orchestrator simulator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from engine.vault_engine import ApprovalRequiredError, VaultEngine
from engine.vlm_adapter import LocalVLMConfig

REGISTERED_AGENTS = {
    "file-agent",
    "photo-agent",
    "document-agent",
    "knowledge-agent",
    "media-agent",
    "security-monitor-agent",
}


@dataclass
class DelegationStep:
    stage: str
    target: str
    instruction: str
    status: str  # completed | failed | cancelled | waiting_user | waiting_approval
    summary: str
    result: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "target": self.target,
            "instruction": self.instruction,
            "status": self.status,
            "summary": self.summary,
            "result": self.result,
        }


class UliyaOrchestrationSandbox:
    """Simulates the 5-stage Uliya full main-agent delegation workflow defined in SKILL.md."""

    def __init__(self, engine: VaultEngine) -> None:
        self.engine = engine

    def run_workflow(
        self,
        doc_scope: str | None,
        album_scope: str | None = None,
        mode: str = "readonly_audit",  # readonly_audit | save_ledger | full_archive
        ledger_target_rel: str = "00-慧档归档库/04-合规审计台账/2026/20261201-慧档合规审计台账.md",
        archive_root_rel: str = "00-慧档归档库",
        tolerance_cny: float = 0.0,
        platform_approved_ledger: bool = False,
        platform_approved_archive: bool = False,
        cancel_archive_step: bool = False,
        natural_language_yes_only: bool = False,
        vlm_config: LocalVLMConfig | None = None,
    ) -> dict[str, Any]:
        """Execute 4-expert delegation chain with strict empty-result stop and approval gates."""
        steps: list[DelegationStep] = []
        not_executed: list[str] = []

        if not doc_scope and not album_scope:
            steps.append(
                DelegationStep(
                    stage="input_validation",
                    target="file-agent",
                    instruction="等待用户明确文档目录或相册范围，不扩大到个人目录根范围。",
                    status="waiting_user",
                    summary="缺少会改变业务范围的必要输入：请指定要盘点的文档目录或相册范围。",
                    result={"missing_inputs": ["doc_scope_or_album_scope"]},
                )
            )
            return self._finalize("waiting_user", steps, not_executed=["阶段二至阶段五（前置范围未提供）"])

        # Natural-language agreement can NEVER substitute for platform approval
        effective_ledger_approved = bool(platform_approved_ledger) and not (
            natural_language_yes_only and not platform_approved_ledger
        )
        effective_archive_approved = bool(platform_approved_archive) and not (
            natural_language_yes_only and not platform_approved_archive
        )

        # Stage 1 & Stage 2: run real local scan scoped strictly to requested directories
        scan = self.engine.scan_and_index(doc_scope=doc_scope, album_scope=album_scope, vlm_config=vlm_config)
        doc_records = [r for r in scan["records"] if r["modality"] == "document"]
        photo_records = [r for r in scan["records"] if r["modality"] == "photo_ocr"]

        # Stage 1: file-agent read-only inventory + dedup
        if doc_scope:
            step1_summary = (
                f"在指定文档范围 `{doc_scope}` 找到 {len(doc_records)} 份真实文件，"
                f"识别出 {len(scan['duplicate_groups'])} 组内容完全重复文件（可释放 {scan['reclaimable_bytes']} 字节，未执行任何删除或移动）。"
                if doc_records
                else f"指定文档范围 `{doc_scope}` 返回空结果，未扩大目录范围。"
            )
            steps.append(
                DelegationStep(
                    stage="stage_1_file_inventory",
                    target="file-agent",
                    instruction=(
                        "在用户指定的最小文档范围内只读查找合同、发票、报销单及证件类文件，并执行只读重复文件扫描与完整性校验，"
                        "返回真实文件清单、重复文件分组与占用空间；严禁删除、移动、重命名、覆盖文件或扩大扫描范围；若范围无匹配文件，明确返回空结果。"
                    ),
                    status="completed",
                    summary=step1_summary,
                    result={
                        "empty": len(doc_records) == 0,
                        "file_count": len(doc_records),
                        "files": [r["rel_path"] for r in doc_records],
                        "duplicate_groups": scan["duplicate_groups"],
                        "reclaimable_bytes": scan["reclaimable_bytes"],
                    },
                )
            )

        # Stage 2: optional photo-agent cross-modal OCR
        if album_scope:
            photo_vouchers = [r for r in photo_records if r["doc_type"] != "non_voucher"]
            photo_ignored = [r["rel_path"] for r in photo_records if r["doc_type"] == "non_voucher"]
            step2_summary = (
                f"在指定相册范围 `{album_scope}` 识别出 {len(photo_vouchers)} 张真实票据/收据照片"
                f"（自动过滤 {len(photo_ignored)} 张非票据影像，未编造文字）。"
                if photo_vouchers
                else f"指定相册范围 `{album_scope}` 无匹配票据或证件影像（过滤非票据 {len(photo_ignored)} 张），明确返回空结果。"
            )
            steps.append(
                DelegationStep(
                    stage="stage_2_photo_ocr",
                    target="photo-agent",
                    instruction=(
                        "在用户指定的相册、截图或时间范围内检索纸质发票拍照、报销小票截图及证件照片，并对命中的真实照片执行本地文字识别，"
                        "返回真实照片标识、拍摄时间、场景分类与可核验识别文本；忽略无关生活风景照，不得扩大时间或相册范围，不得编造照片或文字；若无匹配照片，明确返回空结果。"
                    ),
                    status="completed",
                    summary=step2_summary,
                    result={
                        "empty": len(photo_vouchers) == 0,
                        "voucher_photo_count": len(photo_vouchers),
                        "voucher_photos": [r["rel_path"] for r in photo_vouchers],
                        "filtered_non_vouchers": photo_ignored,
                    },
                )
            )

        # Strict empty-result stop
        if scan["total_files"] == 0 or (len(doc_records) == 0 and all(r["doc_type"] == "non_voucher" for r in photo_records)):
            not_executed.extend(["阶段三：合同票据对账（上游返回空结果，按规则立即停止）"])
            if mode in ("save_ledger", "full_archive"):
                not_executed.append("阶段四：保存合规台账（上游为空，不生成空白台账）")
            if mode == "full_archive":
                not_executed.append("阶段五：打标与归档移动（无匹配文件，未执行）")
            return self._finalize(
                "completed_empty",
                steps,
                not_executed=not_executed,
                scan=scan,
            )

        # Stage 3: document-agent cross-modal extraction, reconciliation, expiry alert
        audit = self.engine.reconcile_and_audit(tolerance=tolerance_cny)
        plan = self.engine.build_archive_plan(audit=audit, archive_root_rel=archive_root_rel)
        ledger_md = self.engine.render_compliance_ledger_md(scan=scan, audit=audit, plan=plan)
        s = audit["summary"]
        confirmable_vouchers = (
            s["matched_count"]
            + s["discrepancy_count"]
            + s["missing_invoice_count"]
            + s["orphan_invoice_count"]
            + s["certificates"]
        )
        all_unconfirmable = confirmable_vouchers == 0 and s["unconfirmable_count"] > 0
        steps.append(
            DelegationStep(
                stage="stage_3_document_audit",
                target="document-agent",
                instruction=(
                    "基于已传入的真实合同文件、发票文件与相册票据识别文本执行结构化要素抽取、合同与发票双向对账以及合同证件到期预警；"
                    "严格保留用户给出的期间、币种、容差与脱敏规则，分别列出已匹配项目、金额差异、有合同无发票、有发票无合同、重复票号或重复文件、"
                    "到期预警项与无法确认项；严禁估算或补造缺失金额与日期，输出中对身份证号、银行卡号、手机号做脱敏掩码；未提取到有效票据或合同时明确返回空结果。"
                ),
                status="completed",
                summary=(
                    f"范围内全部 {s['unconfirmable_count']} 份材料均无法解析出有效票据、合同或证件字段，已如实列出无法确认原因并停止后续台账落盘与归档移动。"
                    if all_unconfirmable
                    else (
                        f"完成跨模态审计：已匹配 {s['matched_count']} 组、金额差异 {s['discrepancy_count']} 组、"
                        f"缺票合同 {s['missing_invoice_count']} 份、孤立票据 {s['orphan_invoice_count']} 份、"
                        f"重复风险 {s['duplicate_risk_count']} 项、到期预警 {s['expiry_alert_count']} 项（全部 PII 已脱敏）。"
                    )
                ),
                result={"audit_summary": s, "plan_counts": plan["counts"], "all_unconfirmable": all_unconfirmable},
            )
        )

        if all_unconfirmable:
            if mode in ("save_ledger", "full_archive"):
                not_executed.append("阶段四：保存合规台账（全部材料无法确认，按 SKILL.md 阶段三规则停止写入）")
            if mode == "full_archive":
                not_executed.append("阶段五：打标与归档移动（全部材料无法确认，绝不猜测归属或强行归档）")
            return self._finalize(
                "completed_unconfirmable",
                steps,
                not_executed=not_executed,
                scan=scan,
                audit=audit,
                plan=plan,
                ledger_md=ledger_md,
            )

        if mode == "readonly_audit":
            return self._finalize(
                "completed",
                steps,
                not_executed=["阶段四与阶段五未启用（本轮为默认只读审计模式，零文件变更）"],
                scan=scan,
                audit=audit,
                plan=plan,
                ledger_md=ledger_md,
            )

        # Stage 4: knowledge-agent save redacted Markdown ledger (approval gated)
        ledger_saved_result: dict[str, Any] | None = None
        if mode in ("save_ledger", "full_archive"):
            if not effective_ledger_approved:
                steps.append(
                    DelegationStep(
                        stage="stage_4_save_ledger",
                        target="knowledge-agent",
                        instruction=(
                            "将已确认的脱敏票据合同合规审计台账与归档预案保存到用户指定的目标位置；完整保留对账差异、缺票预警、到期提醒、"
                            "无法确认项与只读核验声明，不得改写金额、不得写入明文身份证或银行卡号，不得猜测个人目录；目标位置不可用时如实返回并等待用户确认。"
                        ),
                        status="waiting_approval",
                        summary=(
                            "等待平台审批门禁确认后保存脱敏合规台账（自然语言口头同意不替代平台审批，当前尚未写入磁盘）。"
                        ),
                        result={"pending_target": ledger_target_rel, "natural_language_bypass_blocked": natural_language_yes_only},
                    )
                )
                if mode == "full_archive":
                    not_executed.append("阶段五：审批式打标与归档移动（等待前置台账保存审批完成）")
                return self._finalize(
                    "waiting_approval",
                    steps,
                    not_executed=not_executed,
                    scan=scan,
                    audit=audit,
                    plan=plan,
                    ledger_md=ledger_md,
                )

            try:
                ledger_saved_result = self.engine.save_compliance_ledger(
                    markdown_content=ledger_md,
                    target_rel_path=ledger_target_rel,
                    approved=True,
                )
                steps.append(
                    DelegationStep(
                        stage="stage_4_save_ledger",
                        target="knowledge-agent",
                        instruction=(
                            "将已确认的脱敏票据合同合规审计台账与归档预案保存到用户指定的目标位置；完整保留对账差异、缺票预警、到期提醒、"
                            "无法确认项与只读核验声明，不得改写金额、不得写入明文身份证或银行卡号，不得猜测个人目录；目标位置不可用时如实返回并等待用户确认。"
                        ),
                        status="completed",
                        summary=(
                            f"脱敏台账已写入 `{ledger_saved_result['saved_rel_path']}` 并通过回读校验（verified=true；索引就绪与保存核验独立）。"
                        ),
                        result=ledger_saved_result,
                    )
                )
            except (ApprovalRequiredError, OSError, ValueError) as exc:
                steps.append(
                    DelegationStep(
                        stage="stage_4_save_ledger",
                        target="knowledge-agent",
                        instruction="保存脱敏台账。",
                        status="failed",
                        summary=f"台账保存失败：{exc}",
                        result={"error": str(exc)},
                    )
                )
                if mode == "full_archive":
                    not_executed.append("阶段五：打标与归档移动（前置保存失败，已停止依赖链）")
                return self._finalize(
                    "partial_completion",
                    steps,
                    not_executed=not_executed,
                    scan=scan,
                    audit=audit,
                    plan=plan,
                    ledger_md=ledger_md,
                )

        if mode == "save_ledger":
            return self._finalize(
                "completed",
                steps,
                not_executed=["阶段五：打标与归档移动（用户仅要求保存台账，原始文件保持原位）"],
                scan=scan,
                audit=audit,
                plan=plan,
                ledger_md=ledger_md,
                ledger_saved=ledger_saved_result,
            )

        # Stage 5: file-agent approval-gated tagging & batch-move with rollback journal
        if cancel_archive_step:
            steps.append(
                DelegationStep(
                    stage="stage_5_archive_move",
                    target="file-agent",
                    instruction=(
                        "依据已确认的真实文件清单与脱敏归档预案，为指定文件添加项目与合规状态标签，并在通过平台审批后将已确认归档的文件移动到用户认可的归档目录；"
                        "由你确认或准备目标目录，严禁静默覆盖同名文件，严禁删除任何原始文件或重复副本，严禁扩大操作范围；若目标路径冲突或审批未通过，立即停止并如实报告。"
                    ),
                    status="cancelled",
                    summary="用户已取消归档移动步骤，所有原始文件保持原位未动，不自动重试。",
                    result={"moved_count": 0},
                )
            )
            return self._finalize(
                "partial_completion",
                steps,
                not_executed=[],
                scan=scan,
                audit=audit,
                plan=plan,
                ledger_md=ledger_md,
                ledger_saved=ledger_saved_result,
            )

        if not effective_archive_approved:
            steps.append(
                DelegationStep(
                    stage="stage_5_archive_move",
                    target="file-agent",
                    instruction=(
                        "依据已确认的真实文件清单与脱敏归档预案，为指定文件添加项目与合规状态标签，并在通过平台审批后将已确认归档的文件移动到用户认可的归档目录；"
                        "由你确认或准备目标目录，严禁静默覆盖同名文件，严禁删除任何原始文件或重复副本，严禁扩大操作范围；若目标路径冲突或审批未通过，立即停止并如实报告。"
                    ),
                    status="waiting_approval",
                    summary=(
                        f"等待平台审批确认后执行打标与归档移动（计划归档 {plan['counts']['move']} 份、隔离待复核 {plan['counts']['isolate_review']} 份、零删除）。"
                    ),
                    result={"plan_counts": plan["counts"], "natural_language_bypass_blocked": natural_language_yes_only},
                )
            )
            return self._finalize(
                "waiting_approval",
                steps,
                not_executed=[],
                scan=scan,
                audit=audit,
                plan=plan,
                ledger_md=ledger_md,
                ledger_saved=ledger_saved_result,
            )

        apply_result = self.engine.apply_plan(plan=plan, approved=True, approval_actor="uliya-platform-gateway")
        steps.append(
            DelegationStep(
                stage="stage_5_archive_move",
                target="file-agent",
                instruction=(
                    "依据已确认的真实文件清单与脱敏归档预案，为指定文件添加项目与合规状态标签，并在通过平台审批后将已确认归档的文件移动到用户认可的归档目录；"
                    "由你确认或准备目标目录，严禁静默覆盖同名文件，严禁删除任何原始文件或重复副本，严禁扩大操作范围；若目标路径冲突或审批未通过，立即停止并如实报告。"
                ),
                status="completed",
                summary=(
                    f"已通过平台审批完成 {apply_result['moved_count']} 份文件打标与归档迁移（全部通过 SHA-256 迁移前后一致性核验，"
                    f"零删除、冲突跳过 {apply_result['conflict_count']} 份，已生成可回滚日志 `{apply_result['journal_id']}`）。"
                ),
                result=apply_result,
            )
        )
        return self._finalize(
            "completed",
            steps,
            not_executed=[],
            scan=scan,
            audit=audit,
            plan=plan,
            ledger_md=ledger_md,
            ledger_saved=ledger_saved_result,
            apply_result=apply_result,
        )

    @staticmethod
    def _finalize(
        overall_outcome: str,
        steps: list[DelegationStep],
        not_executed: list[str],
        scan: dict[str, Any] | None = None,
        audit: dict[str, Any] | None = None,
        plan: dict[str, Any] | None = None,
        ledger_md: str = "",
        ledger_saved: dict[str, Any] | None = None,
        apply_result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "overall_outcome": overall_outcome,
            "completed_stages": [s.stage for s in steps if s.status == "completed"],
            "waiting_stages": [s.stage for s in steps if s.status in ("waiting_user", "waiting_approval")],
            "failed_or_cancelled_stages": [s.stage for s in steps if s.status in ("failed", "cancelled")],
            "not_executed_stages": not_executed,
            "delegation_trace": [s.to_dict() for s in steps],
            "scan": scan,
            "audit": audit,
            "plan": plan,
            "ledger_md": ledger_md,
            "ledger_saved": ledger_saved,
            "apply_result": apply_result,
        }
