"""Pure-local SQLite/FTS5 vault index, SHA-256 dedup, cross-modal reconciliation, and atomic rollback journal."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from engine.parsers import (
    IMAGE_EXTENSIONS,
    PDF_EXTENSIONS,
    TEXT_EXTENSIONS,
    extract_structured_record,
    read_file_content,
)
from engine.pii_guard import redact_pii, safe_resolve_under
from engine.vlm_adapter import LocalVLMAdapter, LocalVLMConfig

SUPPORTED_DOC_EXTS = TEXT_EXTENSIONS | PDF_EXTENSIONS
SUPPORTED_PHOTO_EXTS = IMAGE_EXTENSIONS


class ApprovalRequiredError(RuntimeError):
    """Raised whenever a state-changing operation is attempted without platform approval."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _cjk_tokenize(text: str) -> str:
    """Append CJK bigrams & unigrams so SQLite FTS5 unicode61 accurately matches Chinese phrases."""
    if not text:
        return ""
    tokens: list[str] = [text]
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", text)
    for run in cjk_runs:
        if len(run) == 1:
            tokens.append(run)
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
    return " ".join(tokens)


def _normalize_match_key(project: str, counterparty: str) -> str:
    raw = f"{project}|{counterparty}".strip().lower()
    return re.sub(r"[\s\-_—·（）()《》]+", "", raw)


@dataclass
class ArchivePlanItem:
    rel_path: str
    sha256: str
    doc_type: str
    modality: str
    action: str  # move | isolate_review | keep_in_place
    target_rel_path: str
    tags: list[str]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rel_path": self.rel_path,
            "sha256": self.sha256,
            "doc_type": self.doc_type,
            "modality": self.modality,
            "action": self.action,
            "target_rel_path": self.target_rel_path,
            "tags": self.tags,
            "reason": self.reason,
        }


class VaultEngine:
    """Privacy-first local NAS document & photo receipt audit, search, archive, and rollback engine."""

    def __init__(
        self,
        nas_root: str | Path,
        db_path: str | Path | None = None,
        reference_date: date | None = None,
        urgent_days: int = 30,
        warn_days: int = 90,
    ) -> None:
        self.nas_root = Path(nas_root).resolve()
        self.nas_root.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path).resolve() if db_path else (self.nas_root / ".vault_ledger" / "vault.sqlite3")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.reference_date = reference_date or date(2026, 12, 1)
        self.urgent_days = urgent_days
        self.warn_days = warn_days
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path))
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS documents (
                    file_id TEXT PRIMARY KEY,
                    rel_path TEXT UNIQUE NOT NULL,
                    modality TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    doc_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    counterparty TEXT NOT NULL,
                    project TEXT NOT NULL,
                    doc_number TEXT NOT NULL,
                    amount_cny REAL,
                    tax_amount_cny REAL,
                    issue_date TEXT NOT NULL,
                    expiry_date TEXT NOT NULL,
                    expiry_status TEXT NOT NULL,
                    days_to_expiry INTEGER,
                    currency TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    redacted_text TEXT NOT NULL,
                    extraction_source TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    warnings_json TEXT NOT NULL,
                    indexed_at TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
                    file_id UNINDEXED,
                    rel_path,
                    title,
                    counterparty,
                    project,
                    doc_number,
                    doc_type,
                    searchable_text,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS rollback_journals (
                    journal_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    approval_actor TEXT NOT NULL,
                    operations_json TEXT NOT NULL,
                    verified_sha256_count INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_runs (
                    run_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    scope_docs TEXT NOT NULL,
                    scope_album TEXT NOT NULL,
                    summary_json TEXT NOT NULL
                );
                """
            )

    def _clear_index(self, con: sqlite3.Connection) -> None:
        con.execute("DELETE FROM documents")
        con.execute("DELETE FROM documents_fts")

    def scan_and_index(
        self,
        doc_scope: str | None = None,
        album_scope: str | None = None,
        vlm_config: LocalVLMConfig | None = None,
    ) -> dict[str, Any]:
        """Strictly scan authorized minimal scopes, compute SHA-256 dedup, and update SQLite+FTS5."""
        vlm_adapter = LocalVLMAdapter(vlm_config)
        scanned_records: list[dict[str, Any]] = []
        hash_groups: dict[str, list[dict[str, Any]]] = {}

        def _collect_scope(scope_rel: str, modality: str, allowed_exts: set[str]) -> list[Path]:
            target_dir = safe_resolve_under(self.nas_root, scope_rel)
            if not target_dir.exists() or not target_dir.is_dir():
                return []
            found: list[Path] = []
            for p in sorted(target_dir.rglob("*")):
                if p.is_symlink() or not p.is_file():
                    continue
                if any(part.startswith(".") for part in p.relative_to(self.nas_root).parts):
                    continue
                if p.suffix.lower() in allowed_exts:
                    found.append(p)
            return found

        targets: list[tuple[Path, str]] = []
        if doc_scope:
            for p in _collect_scope(doc_scope, "document", SUPPORTED_DOC_EXTS):
                targets.append((p, "document"))
        if album_scope:
            for p in _collect_scope(album_scope, "photo_ocr", SUPPORTED_PHOTO_EXTS):
                targets.append((p, "photo_ocr"))

        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as con:
            self._clear_index(con)
            for abs_path, modality in targets:
                rel_path = abs_path.relative_to(self.nas_root).as_posix()
                digest = sha256_file(abs_path)
                st = abs_path.stat()
                raw_text, extraction_source = read_file_content(abs_path, modality=modality, vlm_adapter=vlm_adapter)
                extracted = extract_structured_record(
                    raw_text=raw_text,
                    rel_path=rel_path,
                    modality=modality,
                    extraction_source=extraction_source,
                    reference_date=self.reference_date,
                    urgent_days=self.urgent_days,
                    warn_days=self.warn_days,
                )
                path_hash = hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:8]
                file_id = f"doc-{digest[:12]}-{path_hash}"
                record = {
                    "file_id": file_id,
                    "rel_path": rel_path,
                    "modality": modality,
                    "sha256": digest,
                    "size_bytes": st.st_size,
                    "mtime": st.st_mtime,
                    "doc_type": extracted.doc_type,
                    "title": extracted.title,
                    "counterparty": extracted.counterparty,
                    "project": extracted.project,
                    "doc_number": extracted.doc_number,
                    "amount_cny": extracted.amount_cny,
                    "tax_amount_cny": extracted.tax_amount_cny,
                    "issue_date": extracted.issue_date,
                    "expiry_date": extracted.expiry_date,
                    "expiry_status": extracted.expiry_status,
                    "days_to_expiry": extracted.days_to_expiry,
                    "currency": extracted.currency,
                    "tags": [],
                    "redacted_text": extracted.redacted_text,
                    "extraction_source": extracted.extraction_source,
                    "confidence": extracted.confidence,
                    "warnings": extracted.warnings,
                    "indexed_at": now_iso,
                }
                scanned_records.append(record)
                hash_groups.setdefault(digest, []).append(record)

                con.execute(
                    """
                    INSERT INTO documents (
                        file_id, rel_path, modality, sha256, size_bytes, mtime,
                        doc_type, title, counterparty, project, doc_number,
                        amount_cny, tax_amount_cny, issue_date, expiry_date,
                        expiry_status, days_to_expiry, currency, tags_json,
                        redacted_text, extraction_source, confidence, warnings_json, indexed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["file_id"],
                        record["rel_path"],
                        record["modality"],
                        record["sha256"],
                        record["size_bytes"],
                        record["mtime"],
                        record["doc_type"],
                        record["title"],
                        record["counterparty"],
                        record["project"],
                        record["doc_number"],
                        record["amount_cny"],
                        record["tax_amount_cny"],
                        record["issue_date"],
                        record["expiry_date"],
                        record["expiry_status"],
                        record["days_to_expiry"],
                        record["currency"],
                        json.dumps(record["tags"], ensure_ascii=False),
                        record["redacted_text"],
                        record["extraction_source"],
                        record["confidence"],
                        json.dumps(record["warnings"], ensure_ascii=False),
                        record["indexed_at"],
                    ),
                )
                searchable = _cjk_tokenize(
                    " ".join(
                        [
                            record["rel_path"],
                            record["title"],
                            record["counterparty"],
                            record["project"],
                            record["doc_number"],
                            record["redacted_text"],
                        ]
                    )
                )
                con.execute(
                    """
                    INSERT INTO documents_fts (
                        file_id, rel_path, title, counterparty, project, doc_number, doc_type, searchable_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["file_id"],
                        record["rel_path"],
                        record["title"],
                        record["counterparty"],
                        record["project"],
                        record["doc_number"],
                        record["doc_type"],
                        searchable,
                    ),
                )

        duplicate_groups: list[dict[str, Any]] = []
        reclaimable_bytes = 0
        for digest, items in hash_groups.items():
            if len(items) > 1:
                items_sorted = sorted(items, key=lambda x: (len(x["rel_path"]), x["rel_path"]))
                keep = items_sorted[0]["rel_path"]
                dups = [x["rel_path"] for x in items_sorted[1:]]
                group_reclaim = sum(x["size_bytes"] for x in items_sorted[1:])
                reclaimable_bytes += group_reclaim
                duplicate_groups.append(
                    {
                        "sha256": digest,
                        "keep_suggestion": keep,
                        "duplicates": dups,
                        "reclaimable_bytes": group_reclaim,
                    }
                )

        return {
            "scope_docs": doc_scope or "",
            "scope_album": album_scope or "",
            "total_files": len(scanned_records),
            "document_files": sum(1 for r in scanned_records if r["modality"] == "document"),
            "photo_files": sum(1 for r in scanned_records if r["modality"] == "photo_ocr"),
            "voucher_files": sum(1 for r in scanned_records if r["doc_type"] not in ("non_voucher", "unconfirmable")),
            "filtered_non_vouchers": [r["rel_path"] for r in scanned_records if r["doc_type"] == "non_voucher"],
            "duplicate_groups": duplicate_groups,
            "reclaimable_bytes": reclaimable_bytes,
            "records": scanned_records,
        }

    def list_documents(self) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM documents ORDER BY rel_path ASC").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["tags"] = json.loads(d.pop("tags_json"))
            d["warnings"] = json.loads(d.pop("warnings_json"))
            out.append(d)
        return out

    def reconcile_and_audit(self, tolerance: float = 0.0) -> dict[str, Any]:
        """Run 7-category cross-modal contract/invoice audit, duplicate check, and expiry alerting."""
        docs = self.list_documents()
        if not docs:
            return {
                "empty": True,
                "reference_date": self.reference_date.isoformat(),
                "tolerance_cny": tolerance,
                "matched": [],
                "amount_discrepancies": [],
                "contracts_missing_invoice": [],
                "invoices_without_contract": [],
                "duplicate_risks": [],
                "expiry_alerts": [],
                "unconfirmable_items": [],
                "filtered_non_vouchers": [],
                "summary": {
                    "total_indexed": 0,
                    "contracts": 0,
                    "invoices_and_receipts": 0,
                    "certificates": 0,
                    "matched_count": 0,
                    "discrepancy_count": 0,
                    "missing_invoice_count": 0,
                    "orphan_invoice_count": 0,
                    "duplicate_risk_count": 0,
                    "expiry_alert_count": 0,
                    "unconfirmable_count": 0,
                },
            }

        # 1. Exact SHA-256 duplicate identification (exclude duplicate copies from double-counting totals)
        by_sha: dict[str, list[dict[str, Any]]] = {}
        for d in docs:
            by_sha.setdefault(d["sha256"], []).append(d)

        duplicate_risks: list[dict[str, Any]] = []
        duplicate_secondary_paths: set[str] = set()
        for sha, group in by_sha.items():
            if len(group) > 1:
                ordered = sorted(group, key=lambda x: (len(x["rel_path"]), x["rel_path"]))
                keep = ordered[0]
                for dup in ordered[1:]:
                    duplicate_secondary_paths.add(dup["rel_path"])
                duplicate_risks.append(
                    {
                        "risk_type": "exact_file_duplicate",
                        "sha256": sha,
                        "keep_path": keep["rel_path"],
                        "duplicate_paths": [x["rel_path"] for x in ordered[1:]],
                        "reclaimable_bytes": sum(x["size_bytes"] for x in ordered[1:]),
                        "advice": "建议保留主本并将副本隔离至待复核区，不自动删除。",
                    }
                )

        # 2. Same invoice number across different files (e.g. PDF + photo receipt of same invoice)
        by_inv_no: dict[str, list[dict[str, Any]]] = {}
        for d in docs:
            if d["rel_path"] in duplicate_secondary_paths:
                continue
            if d["doc_type"] in ("invoice", "reimbursement") and d["doc_number"]:
                by_inv_no.setdefault(d["doc_number"], []).append(d)
        duplicate_invoice_secondary_paths: set[str] = set()
        for inv_no, group in by_inv_no.items():
            if len(group) > 1:
                ordered = sorted(group, key=lambda x: (len(x["rel_path"]), x["rel_path"]))
                for dup in ordered[1:]:
                    duplicate_invoice_secondary_paths.add(dup["rel_path"])
                duplicate_risks.append(
                    {
                        "risk_type": "duplicate_invoice_number",
                        "doc_number": inv_no,
                        "keep_path": ordered[0]["rel_path"],
                        "duplicate_paths": [x["rel_path"] for x in ordered[1:]],
                        "paths": [x["rel_path"] for x in ordered],
                        "advice": "不同文件出现相同发票/收据编号，存在重复报销风险，已排除重复项计入合计并建议隔离复核。",
                    }
                )

        contracts = [d for d in docs if d["doc_type"] == "contract" and d["rel_path"] not in duplicate_secondary_paths]
        invoices = [
            d
            for d in docs
            if d["doc_type"] in ("invoice", "reimbursement")
            and d["rel_path"] not in duplicate_secondary_paths
            and d["rel_path"] not in duplicate_invoice_secondary_paths
        ]
        certificates = [d for d in docs if d["doc_type"] == "certificate" and d["rel_path"] not in duplicate_secondary_paths]
        unconfirmable_items = [
            {
                "rel_path": d["rel_path"],
                "modality": d["modality"],
                "warnings": d["warnings"] or ["缺少可确认的核心财务/合同字段"],
            }
            for d in docs
            if d["doc_type"] == "unconfirmable"
            or (d["doc_type"] in ("invoice", "contract", "reimbursement") and d["amount_cny"] is None)
        ]
        filtered_non_vouchers = [d["rel_path"] for d in docs if d["doc_type"] == "non_voucher"]

        # 3. Cross-modal contract <-> invoice matching
        matched: list[dict[str, Any]] = []
        amount_discrepancies: list[dict[str, Any]] = []
        contracts_missing_invoice: list[dict[str, Any]] = []
        matched_invoice_paths: set[str] = set()

        for c in contracts:
            if c["amount_cny"] is None:
                continue
            c_proj = _normalize_match_key(c["project"], "")
            c_party = _normalize_match_key("", c["counterparty"])
            linked: list[dict[str, Any]] = []
            for inv in invoices:
                if inv["amount_cny"] is None:
                    continue
                i_proj = _normalize_match_key(inv["project"], "")
                i_party = _normalize_match_key("", inv["counterparty"])
                project_hit = bool(c_proj and i_proj and (c_proj in i_proj or i_proj in c_proj))
                party_hit = bool(c_party and i_party and (c_party in i_party or i_party in c_party))
                if project_hit or (party_hit and not c_proj):
                    linked.append(inv)
                elif party_hit and c_proj and not i_proj:
                    linked.append(inv)

            if not linked:
                contracts_missing_invoice.append(
                    {
                        "contract_path": c["rel_path"],
                        "contract_number": c["doc_number"],
                        "counterparty": c["counterparty"],
                        "project": c["project"],
                        "contract_amount_cny": c["amount_cny"],
                        "note": "扫描范围内未找到关联发票或小票，请核查是否尚未开票或位于其他目录。",
                    }
                )
                continue

            for inv in linked:
                matched_invoice_paths.add(inv["rel_path"])
            inv_total = float(sum((Decimal(str(x["amount_cny"])) for x in linked), Decimal("0.00")))
            diff = float((Decimal(str(inv_total)) - Decimal(str(c["amount_cny"]))).quantize(Decimal("0.01")))
            modalities = sorted({x["modality"] for x in linked})
            entry = {
                "contract_path": c["rel_path"],
                "contract_number": c["doc_number"],
                "counterparty": c["counterparty"],
                "project": c["project"],
                "contract_amount_cny": c["amount_cny"],
                "invoiced_amount_cny": inv_total,
                "difference_cny": diff,
                "linked_invoices": [
                    {
                        "rel_path": x["rel_path"],
                        "modality": x["modality"],
                        "doc_number": x["doc_number"],
                        "amount_cny": x["amount_cny"],
                        "issue_date": x["issue_date"],
                    }
                    for x in linked
                ],
                "cross_modal": len(modalities) > 1 or ("photo_ocr" in modalities),
            }
            if abs(diff) <= tolerance:
                matched.append(entry)
            else:
                entry["note"] = (
                    f"已开票合计 ¥{inv_total:,.2f} 与合同金额 ¥{c['amount_cny']:,.2f} 存在差额 {diff:+,.2f} 元。"
                )
                amount_discrepancies.append(entry)

        invoices_without_contract = [
            {
                "rel_path": inv["rel_path"],
                "modality": inv["modality"],
                "doc_type": inv["doc_type"],
                "doc_number": inv["doc_number"],
                "counterparty": inv["counterparty"],
                "project": inv["project"],
                "amount_cny": inv["amount_cny"],
                "issue_date": inv["issue_date"],
                "note": "本次扫描范围内未找到对应合同，建议确认是否为零星支出或补存合同原件。",
            }
            for inv in invoices
            if inv["rel_path"] not in matched_invoice_paths and inv["amount_cny"] is not None
        ]

        # 4. Expiry alerts across contracts, certificates, and reimbursement deadlines
        expiry_alerts = [
            {
                "rel_path": d["rel_path"],
                "doc_type": d["doc_type"],
                "title": d["title"],
                "doc_number": d["doc_number"],
                "expiry_date": d["expiry_date"],
                "expiry_status": d["expiry_status"],
                "days_to_expiry": d["days_to_expiry"],
            }
            for d in docs
            if d["rel_path"] not in duplicate_secondary_paths
            and d["expiry_status"] in ("expired", "urgent_30d", "upcoming_90d")
        ]
        expiry_alerts.sort(key=lambda x: x["days_to_expiry"] if x["days_to_expiry"] is not None else 99999)

        result = {
            "empty": False,
            "reference_date": self.reference_date.isoformat(),
            "tolerance_cny": tolerance,
            "matched": matched,
            "amount_discrepancies": amount_discrepancies,
            "contracts_missing_invoice": contracts_missing_invoice,
            "invoices_without_contract": invoices_without_contract,
            "duplicate_risks": duplicate_risks,
            "expiry_alerts": expiry_alerts,
            "unconfirmable_items": unconfirmable_items,
            "filtered_non_vouchers": filtered_non_vouchers,
            "summary": {
                "total_indexed": len(docs),
                "contracts": len(contracts),
                "invoices_and_receipts": len(invoices),
                "certificates": len(certificates),
                "matched_count": len(matched),
                "discrepancy_count": len(amount_discrepancies),
                "missing_invoice_count": len(contracts_missing_invoice),
                "orphan_invoice_count": len(invoices_without_contract),
                "duplicate_risk_count": len(duplicate_risks),
                "expiry_alert_count": len(expiry_alerts),
                "unconfirmable_count": len(unconfirmable_items),
            },
        }
        return result

    def search_fts(self, query: str, doc_type: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Hybrid SQLite FTS5 + CJK tokenized compliance search returning redacted records."""
        q = query.strip()
        if not q:
            return []
        tokens = re.findall(r"[A-Za-z0-9\-_.]+|[\u4e00-\u9fff]+", q)
        fts_parts: list[str] = []
        for tok in tokens:
            if re.fullmatch(r"[\u4e00-\u9fff]+", tok) and len(tok) > 1:
                bigrams = [tok[i : i + 2] for i in range(len(tok) - 1)]
                fts_parts.append("(" + " AND ".join(f'"{b}"' for b in bigrams) + ")")
            else:
                fts_parts.append(f'"{tok}"')
        fts_query = " AND ".join(fts_parts)

        sql = """
            SELECT d.*, bm25(documents_fts) AS rank_score
            FROM documents_fts
            JOIN documents d ON d.file_id = documents_fts.file_id
            WHERE documents_fts MATCH ?
        """
        params: list[Any] = [fts_query]
        if doc_type:
            sql += " AND d.doc_type = ?"
            params.append(doc_type)
        sql += " ORDER BY rank_score ASC LIMIT ?"
        params.append(limit)

        with self._connect() as con:
            try:
                rows = con.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                rows = []

        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["tags"] = json.loads(item.pop("tags_json"))
            item["warnings"] = json.loads(item.pop("warnings_json"))
            item["excerpt"] = item["redacted_text"][:220].replace("\n", " ")
            results.append(item)
        return results

    def build_archive_plan(
        self,
        audit: dict[str, Any],
        archive_root_rel: str = "00-慧档归档库",
    ) -> dict[str, Any]:
        """Generate a zero-mutation dry-run archive & tagging plan adhering to folder-and-tag-taxonomy.md."""
        docs = self.list_documents()
        if not docs:
            return {"archive_root_rel": archive_root_rel, "items": [], "counts": {"move": 0, "isolate_review": 0, "keep_in_place": 0}}

        dup_secondary: set[str] = set()
        dup_invoice_secondary: set[str] = set()
        for risk in audit.get("duplicate_risks", []):
            if risk.get("risk_type") == "exact_file_duplicate":
                dup_secondary.update(risk.get("duplicate_paths", []))
            elif risk.get("risk_type") == "duplicate_invoice_number":
                dup_invoice_secondary.update(risk.get("duplicate_paths", []))

        matched_paths: set[str] = set()
        for m in audit.get("matched", []):
            matched_paths.add(m["contract_path"])
            for li in m["linked_invoices"]:
                matched_paths.add(li["rel_path"])

        discrepancy_paths: set[str] = set()
        for d in audit.get("amount_discrepancies", []):
            discrepancy_paths.add(d["contract_path"])
            for li in d["linked_invoices"]:
                discrepancy_paths.add(li["rel_path"])

        missing_inv_contracts = {x["contract_path"] for x in audit.get("contracts_missing_invoice", [])}
        orphan_invoices = {x["rel_path"] for x in audit.get("invoices_without_contract", [])}
        unconfirmable_paths = {x["rel_path"] for x in audit.get("unconfirmable_items", [])}
        expiry_map = {x["rel_path"]: x["expiry_status"] for x in audit.get("expiry_alerts", [])}

        items: list[ArchivePlanItem] = []
        batch_stamp = self.reference_date.strftime("%Y%m%d")

        for doc in docs:
            rel = doc["rel_path"]
            fname = Path(rel).name
            year = (doc["issue_date"] or self.reference_date.isoformat())[:4]
            raw_party = re.sub(r"[\\/:*?\"<>|\s]+", "_", doc["counterparty"] or "")
            party_folder = raw_party.strip("._")[:28]
            if not party_folder or party_folder in {".", ".."}:
                party_folder = "未归类对手方"

            if doc["doc_type"] == "non_voucher":
                items.append(
                    ArchivePlanItem(
                        rel_path=rel,
                        sha256=doc["sha256"],
                        doc_type="non_voucher",
                        modality=doc["modality"],
                        action="keep_in_place",
                        target_rel_path=rel,
                        tags=[],
                        reason="非票据/非合同影像，保持原位置不动。",
                    )
                )
                continue

            if rel in dup_secondary or rel in dup_invoice_secondary:
                target = f"{archive_root_rel}/99-待复核重复与无法确认/{batch_stamp}/{fname}"
                reason = (
                    "与主本 SHA-256 完全一致，绝不静默删除，建议审批后隔离至待复核区。"
                    if rel in dup_secondary
                    else "与主本存在相同发票/收据编号，疑似重复报销，绝不静默删除，建议审批后隔离至待复核区。"
                )
                items.append(
                    ArchivePlanItem(
                        rel_path=rel,
                        sha256=doc["sha256"],
                        doc_type=doc["doc_type"],
                        modality=doc["modality"],
                        action="isolate_review",
                        target_rel_path=target,
                        tags=["状态-待核验重复"],
                        reason=reason,
                    )
                )
                continue

            if doc["doc_type"] == "unconfirmable" or rel in unconfirmable_paths:
                target = f"{archive_root_rel}/99-待复核重复与无法确认/{batch_stamp}/{fname}"
                items.append(
                    ArchivePlanItem(
                        rel_path=rel,
                        sha256=doc["sha256"],
                        doc_type=doc["doc_type"],
                        modality=doc["modality"],
                        action="isolate_review",
                        target_rel_path=target,
                        tags=["状态-待人工复核"],
                        reason="核心字段缺失或无法确认，建议隔离至待复核区由人工核对。",
                    )
                )
                continue

            tags: list[str] = []
            if doc["doc_type"] == "contract":
                tags.append("慧档-合同")
                if rel in matched_paths:
                    tags.append("状态-已对账匹配")
                elif rel in discrepancy_paths:
                    tags.append("状态-金额有差额")
                elif rel in missing_inv_contracts:
                    tags.append("状态-缺发票")
                if rel in expiry_map:
                    tags.append("状态-临期预警")
                target = f"{archive_root_rel}/01-合同协议/{year}/{party_folder}/{fname}"
                reason = "按年度与对手方归档至合同协议专区。"
            elif doc["doc_type"] in ("invoice", "reimbursement"):
                tags.append("慧档-小票OCR" if doc["modality"] == "photo_ocr" else "慧档-发票")
                if rel in matched_paths:
                    bucket = "已匹配"
                    tags.append("状态-已对账匹配")
                elif rel in discrepancy_paths:
                    bucket = "差额复核"
                    tags.append("状态-金额有差额")
                elif rel in orphan_invoices:
                    bucket = "待补合同"
                    tags.append("状态-缺合同")
                else:
                    bucket = "待补合同"
                    tags.append("状态-待人工复核")
                if rel in expiry_map:
                    tags.append("状态-临期预警")
                target = f"{archive_root_rel}/02-发票与报销票据/{year}/{bucket}/{fname}"
                reason = f"按年度与对账状态归档至发票与报销票据/{bucket}。"
            else:
                tags.append("慧档-证件延保")
                if rel in expiry_map:
                    tags.append("状态-临期预警")
                    bucket = "临期需续办"
                else:
                    bucket = "有效期内"
                target = f"{archive_root_rel}/03-证件与延保凭证/{bucket}/{fname}"
                reason = f"按有效期状态归档至证件与延保凭证/{bucket}。"

            items.append(
                ArchivePlanItem(
                    rel_path=rel,
                    sha256=doc["sha256"],
                    doc_type=doc["doc_type"],
                    modality=doc["modality"],
                    action="move",
                    target_rel_path=target,
                    tags=tags,
                    reason=reason,
                )
            )

        return {
            "archive_root_rel": archive_root_rel,
            "items": [i.to_dict() for i in items],
            "counts": {
                "move": sum(1 for i in items if i.action == "move"),
                "isolate_review": sum(1 for i in items if i.action == "isolate_review"),
                "keep_in_place": sum(1 for i in items if i.action == "keep_in_place"),
            },
        }

    def render_compliance_ledger_md(self, scan: dict[str, Any], audit: dict[str, Any], plan: dict[str, Any]) -> str:
        """Render a clean, PII-redacted Markdown compliance ledger suitable for knowledge-agent save-text."""
        s = audit["summary"]
        lines: list[str] = [
            f"# 慧档安盾 · 私有票据与合同合规审计台账（{audit['reference_date']}）",
            "",
            "> 本台账由纯本地隐私引擎生成，所有身份证号、护照号、银行卡号与手机号均已自动脱敏；金额与日期严格取自真实解析结果，未做任何估算。",
            "",
            "## 1. 盘点范围与总览",
            "",
            f"- 文档区范围：`{scan.get('scope_docs') or '未指定'}`（{scan.get('document_files', 0)} 份）",
            f"- 相册区范围：`{scan.get('scope_album') or '未启用'}`（{scan.get('photo_files', 0)} 张，已过滤非票据影像 {len(audit.get('filtered_non_vouchers', []))} 张）",
            f"- 合同协议：{s['contracts']} 份 ｜ 有效发票与小票：{s['invoices_and_receipts']} 份 ｜ 证件与延保：{s['certificates']} 份",
            f"- 对账匹配：{s['matched_count']} 组 ｜ 金额差异：{s['discrepancy_count']} 组 ｜ 缺票合同：{s['missing_invoice_count']} 份 ｜ 孤立票据：{s['orphan_invoice_count']} 份",
            f"- 重复文件/票号风险：{s['duplicate_risk_count']} 项 ｜ 到期预警：{s['expiry_alert_count']} 项 ｜ 无法确认项：{s['unconfirmable_count']} 项",
            "",
            "## 2. 合同与票据跨模态对账明细",
            "",
            "### 2.1 已完全匹配",
        ]
        if audit["matched"]:
            for m in audit["matched"]:
                tag = "（含相册小票跨模态合并）" if m["cross_modal"] else ""
                invs = "、".join(f"`{x['rel_path']}` (¥{x['amount_cny']:,.2f})" for x in m["linked_invoices"])
                lines.append(
                    f"- **{m['project'] or m['counterparty']}**{tag}：合同 `{m['contract_path']}` ¥{m['contract_amount_cny']:,.2f} == 票据合计 ¥{m['invoiced_amount_cny']:,.2f}（{invs}）"
                )
        else:
            lines.append("- 无")

        lines.extend(["", "### 2.2 金额差异项"])
        if audit["amount_discrepancies"]:
            for d in audit["amount_discrepancies"]:
                lines.append(
                    f"- **{d['project'] or d['counterparty']}**：合同 ¥{d['contract_amount_cny']:,.2f} vs 已开票 ¥{d['invoiced_amount_cny']:,.2f}，差额 **{d['difference_cny']:+,.2f} 元**（合同：`{d['contract_path']}`）"
                )
        else:
            lines.append("- 无")

        lines.extend(["", "### 2.3 有合同无发票（缺票预警）"])
        if audit["contracts_missing_invoice"]:
            for c in audit["contracts_missing_invoice"]:
                lines.append(
                    f"- **{c['project'] or c['counterparty']}**（`{c['contract_path']}`）：合同金额 ¥{c['contract_amount_cny']:,.2f}，当前范围内未找到对应发票。"
                )
        else:
            lines.append("- 无")

        lines.extend(["", "### 2.4 有发票无合同（孤立票据）"])
        if audit["invoices_without_contract"]:
            for inv in audit["invoices_without_contract"]:
                lines.append(
                    f"- `{inv['rel_path']}`（{inv['counterparty'] or '未知商户'} / 票号 `{inv['doc_number'] or '无'}` / ¥{inv['amount_cny']:,.2f}）：未匹配到关联合同。"
                )
        else:
            lines.append("- 无")

        lines.extend(["", "## 3. 重复风险与到期预警", "", "### 3.1 重复文件与重复票号"])
        if audit["duplicate_risks"]:
            for r in audit["duplicate_risks"]:
                if r["risk_type"] == "exact_file_duplicate":
                    lines.append(
                        f"- **内容完全重复**（SHA-256 `{r['sha256'][:12]}...`）：建议保留 `{r['keep_path']}`，重复副本 {', '.join(f'`{p}`' for p in r['duplicate_paths'])}（可释放 {r['reclaimable_bytes']} 字节，绝不静默删除）。"
                    )
                else:
                    lines.append(
                        f"- **重复票号风险**（票号 `{r['doc_number']}`）：涉及 {', '.join(f'`{p}`' for p in r['paths'])}。"
                    )
        else:
            lines.append("- 无")

        lines.extend(["", "### 3.2 证件与合同到期预警"])
        if audit["expiry_alerts"]:
            for e in audit["expiry_alerts"]:
                status_zh = {"expired": "已过期", "urgent_30d": "30天内紧急预警", "upcoming_90d": "90天内常规提醒"}.get(
                    e["expiry_status"], e["expiry_status"]
                )
                lines.append(
                    f"- **{status_zh}**（剩余 {e['days_to_expiry']} 天，到期日 `{e['expiry_date']}`）：`{e['rel_path']}`（{e['title']}）"
                )
        else:
            lines.append("- 无")

        lines.extend(["", "### 3.3 无法确认项（待人工复核）"])
        if audit.get("unconfirmable_items"):
            for item in audit["unconfirmable_items"]:
                reasons = "；".join(item.get("warnings") or ["缺少可核验关键字段"])
                lines.append(f"- `{item['rel_path']}`（来源：`{item['modality']}`）：{reasons}")
        else:
            lines.append("- 无")

        lines.extend(["", "## 4. 只读归档与打标预案（须平台审批后方可执行）", ""])
        for item in plan["items"]:
            tag_str = "、".join(item["tags"]) if item["tags"] else "无"
            if item["action"] == "keep_in_place":
                lines.append(f"- `[保持原位]` `{item['rel_path']}` — {item['reason']}")
            else:
                lines.append(
                    f"- `[{item['action']}]` `{item['rel_path']}` → `{item['target_rel_path']}` ｜ 标签：{tag_str} ｜ 依据：{item['reason']}"
                )

        return redact_pii("\n".join(lines) + "\n")

    def save_compliance_ledger(
        self,
        markdown_content: str,
        target_rel_path: str,
        approved: bool = False,
        allow_overwrite: bool = False,
    ) -> dict[str, Any]:
        """Save redacted compliance ledger with explicit approval gate, collision suffixing, & read-back verification."""
        if not approved:
            raise ApprovalRequiredError("保存合规台账属于写入操作，必须先通过平台审批门禁（waiting_approval）。")
        requested_dest = safe_resolve_under(self.nas_root, target_rel_path)
        dest = requested_dest
        collision_avoided = False
        if dest.exists() and not allow_overwrite:
            collision_avoided = True
            stem, suffix = requested_dest.stem, requested_dest.suffix
            counter = 2
            while dest.exists():
                dest = safe_resolve_under(
                    self.nas_root,
                    requested_dest.parent.relative_to(self.nas_root) / f"{stem}_{counter}{suffix}",
                )
                counter += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        safe_content = redact_pii(markdown_content)
        dest.write_text(safe_content, encoding="utf-8")
        # Read-back verification (distinct from index-ready per Uliya contract!)
        verified_read = dest.read_text(encoding="utf-8")
        digest = sha256_file(dest)
        return {
            "status": "completed",
            "requested_rel_path": requested_dest.relative_to(self.nas_root).as_posix(),
            "saved_rel_path": dest.relative_to(self.nas_root).as_posix(),
            "collision_avoided": collision_avoided,
            "sha256": digest,
            "bytes_written": len(verified_read.encode("utf-8")),
            "verified": verified_read == safe_content,
            "index_ready": False,
            "note": (
                "目标位置已存在同名台账，已按绝不静默覆盖原则自动追加序号保存并通过回读校验（verified=true）；索引就绪状态独立。"
                if collision_avoided
                else "文件已保存并通过回读校验（verified=true）；知识检索索引就绪状态与落盘核验独立，后续请优先按真实路径直接读取。"
            ),
        }

    def apply_plan(
        self,
        plan: dict[str, Any],
        approved: bool = False,
        approval_actor: str = "platform-gateway",
    ) -> dict[str, Any]:
        """Execute archive moves & tag updates ONLY after explicit approval, pre-validating all paths and guaranteeing journal atomicity."""
        if not approved:
            raise ApprovalRequiredError("批量打标与归档移动属于状态变更操作，必须等待平台审批通过（waiting_approval）。")

        journal_id = f"jrn-{self.reference_date.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
        executed_ops: list[dict[str, Any]] = []
        skipped_conflicts: list[dict[str, Any]] = []
        kept_in_place: list[str] = []

        # Phase 1: Pre-validate EVERY planned path inside sandbox root BEFORE mutating any file on disk
        validated_work: list[tuple[dict[str, Any], Path, Path]] = []
        for item in plan.get("items", []):
            action = item["action"]
            src_rel = item["rel_path"]
            if action == "keep_in_place":
                kept_in_place.append(src_rel)
                continue
            dst_rel = item["target_rel_path"]
            src_abs = safe_resolve_under(self.nas_root, src_rel)
            dst_abs = safe_resolve_under(self.nas_root, dst_rel)
            validated_work.append((item, src_abs, dst_abs))

        # Phase 2: Execute moves with clean rollback-on-failure or durable partial_failed journal
        try:
            with self._connect() as con:
                for item, src_abs, dst_abs in validated_work:
                    src_rel = item["rel_path"]
                    dst_rel = item["target_rel_path"]
                    action = item["action"]
                    tags = item.get("tags", [])

                    if not src_abs.exists():
                        skipped_conflicts.append({"rel_path": src_rel, "reason": "源文件不存在或已移动"})
                        continue
                    if dst_abs.exists() and dst_abs != src_abs:
                        skipped_conflicts.append(
                            {"rel_path": src_rel, "target_rel_path": dst_rel, "reason": "目标路径已存在同名文件，严格禁止静默覆盖"}
                        )
                        continue

                    pre_sha = sha256_file(src_abs)
                    dst_abs.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src_abs), str(dst_abs))
                    post_sha = sha256_file(dst_abs)
                    if pre_sha != post_sha:
                        shutil.move(str(dst_abs), str(src_abs))
                        raise RuntimeError(f"SHA-256 verification failed during move for {src_rel}")

                    executed_ops.append(
                        {
                            "action": action,
                            "src_rel": src_rel,
                            "dst_rel": dst_rel,
                            "sha256": post_sha,
                            "tags": tags,
                        }
                    )
                    con.execute(
                        "UPDATE documents SET rel_path = ?, tags_json = ? WHERE rel_path = ?",
                        (dst_rel, json.dumps(tags, ensure_ascii=False), src_rel),
                    )
                    con.execute("UPDATE documents_fts SET rel_path = ? WHERE rel_path = ?", (dst_rel, src_rel))

                con.execute(
                    """
                    INSERT INTO rollback_journals (journal_id, created_at, status, approval_actor, operations_json, verified_sha256_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        journal_id,
                        datetime.now(timezone.utc).isoformat(),
                        "applied",
                        approval_actor,
                        json.dumps(executed_ops, ensure_ascii=False),
                        len(executed_ops),
                    ),
                )
        except Exception:
            # Attempt clean in-flight revert of already moved files; persist any un-reverted moves in a durable journal
            unreverted: list[dict[str, Any]] = []
            for op in reversed(executed_ops):
                s_abs = safe_resolve_under(self.nas_root, op["src_rel"])
                d_abs = safe_resolve_under(self.nas_root, op["dst_rel"])
                try:
                    if d_abs.exists() and not s_abs.exists():
                        s_abs.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(d_abs), str(s_abs))
                        parent = d_abs.parent
                        while parent != self.nas_root:
                            try:
                                parent.rmdir()
                            except OSError:
                                break
                            parent = parent.parent
                    elif d_abs.exists():
                        unreverted.append(op)
                except OSError:
                    unreverted.append(op)

            if unreverted:
                unreverted.reverse()
                with self._connect() as recovery_con:
                    for op in unreverted:
                        recovery_con.execute(
                            "UPDATE documents SET rel_path = ?, tags_json = ? WHERE rel_path = ?",
                            (op["dst_rel"], json.dumps(op["tags"], ensure_ascii=False), op["src_rel"]),
                        )
                        recovery_con.execute(
                            "UPDATE documents_fts SET rel_path = ? WHERE rel_path = ?",
                            (op["dst_rel"], op["src_rel"]),
                        )
                    recovery_con.execute(
                        """
                        INSERT INTO rollback_journals (journal_id, created_at, status, approval_actor, operations_json, verified_sha256_count)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            journal_id,
                            datetime.now(timezone.utc).isoformat(),
                            "partial_failed",
                            approval_actor,
                            json.dumps(unreverted, ensure_ascii=False),
                            len(unreverted),
                        ),
                    )
            raise

        return {
            "status": "completed",
            "journal_id": journal_id,
            "moved_count": len(executed_ops),
            "verified_sha256_count": len(executed_ops),
            "conflict_count": len(skipped_conflicts),
            "kept_in_place_count": len(kept_in_place),
            "executed_ops": executed_ops,
            "skipped_conflicts": skipped_conflicts,
            "kept_in_place": kept_in_place,
        }

    def list_journals(self) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM rollback_journals ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["operations"] = json.loads(d.pop("operations_json"))
            out.append(d)
        return out

    def rollback_journal(self, journal_id: str, approved: bool = False) -> dict[str, Any]:
        """Atomically reverse an applied journal with SHA-256 verification and zero-overwrite safety."""
        if not approved:
            raise ApprovalRequiredError("回滚恢复同样涉及文件移动，必须经过显式审批确认。")

        with self._connect() as con:
            row = con.execute("SELECT * FROM rollback_journals WHERE journal_id = ?", (journal_id,)).fetchone()
            if not row:
                raise KeyError(f"未找到回滚日志：{journal_id}")
            if row["status"] == "rolled_back":
                return {"status": "already_rolled_back", "journal_id": journal_id, "restored_count": 0, "conflicts": []}

            ops: list[dict[str, Any]] = json.loads(row["operations_json"])
            restored: list[dict[str, Any]] = []
            conflicts: list[dict[str, Any]] = []

            for op in reversed(ops):
                src_abs = safe_resolve_under(self.nas_root, op["src_rel"])
                dst_abs = safe_resolve_under(self.nas_root, op["dst_rel"])
                if not dst_abs.exists():
                    conflicts.append({"dst_rel": op["dst_rel"], "reason": "归档位置文件缺失，无法回滚"})
                    continue
                if src_abs.exists():
                    conflicts.append({"src_rel": op["src_rel"], "reason": "原位置已有新文件，拒绝覆盖"})
                    continue
                current_sha = sha256_file(dst_abs)
                if current_sha != op["sha256"]:
                    conflicts.append({"dst_rel": op["dst_rel"], "reason": "归档后文件 SHA-256 已变化，拒绝自动回滚"})
                    continue

                src_abs.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst_abs), str(src_abs))
                restored_sha = sha256_file(src_abs)
                if restored_sha != op["sha256"]:
                    raise RuntimeError(
                        f"Rollback SHA-256 verification failed for {op['src_rel']}: expected {op['sha256']}, got {restored_sha}"
                    )
                con.execute(
                    "UPDATE documents SET rel_path = ?, tags_json = ? WHERE rel_path = ?",
                    (op["src_rel"], "[]", op["dst_rel"]),
                )
                con.execute("UPDATE documents_fts SET rel_path = ? WHERE rel_path = ?", (op["src_rel"], op["dst_rel"]))
                restored.append({"from": op["dst_rel"], "to": op["src_rel"], "sha256": restored_sha})

                # Clean up now-empty archive subdirectories safely inside nas_root
                parent = dst_abs.parent
                while parent != self.nas_root:
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent

            new_status = "rolled_back" if not conflicts else "partial_rollback"
            con.execute("UPDATE rollback_journals SET status = ? WHERE journal_id = ?", (new_status, journal_id))

        return {
            "status": "completed" if not conflicts else "partial_rollback",
            "journal_id": journal_id,
            "restored_count": len(restored),
            "verified_sha256_count": len(restored),
            "restored": restored,
            "conflicts": conflicts,
        }
