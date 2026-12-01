"""Deterministic local parser for Chinese invoices, contracts, certificates, PDFs, and PNG receipt photos."""

from __future__ import annotations

import json
import re
import struct
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from engine.pii_guard import mask_identifier, redact_pii
from engine.vlm_adapter import LocalVLMAdapter

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json"}
PDF_EXTENSIONS = {".pdf"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}


@dataclass
class ExtractedDocument:
    rel_path: str
    modality: str  # document | photo_ocr
    doc_type: str  # invoice | contract | certificate | reimbursement | non_voucher | unconfirmable
    title: str
    counterparty: str
    project: str
    doc_number: str
    amount_cny: float | None
    tax_amount_cny: float | None
    issue_date: str
    expiry_date: str
    expiry_status: str  # expired | urgent_30d | upcoming_90d | valid | none
    days_to_expiry: int | None
    currency: str
    redacted_text: str
    extraction_source: str
    confidence: float
    warnings: list[str] = field(default_factory=list)


def extract_pdf_text_stdlib(path: Path) -> str:
    """Extract UTF-8/ASCII/UTF-16BE text streams and Info fields from standard PDFs using pure stdlib."""
    data = path.read_bytes()
    chunks: list[str] = []

    # 1. Inspect embedded Info strings (/Subject, /Keywords, /Title)
    for key in (b"/Title", b"/Subject", b"/Keywords"):
        for match in re.finditer(key + rb"\s*\(([^)]{1,4096})\)", data):
            chunks.append(_decode_pdf_literal(match.group(1)))
        for match in re.finditer(key + rb"\s*<([0-9A-Fa-f\s]{4,8192})>", data):
            chunks.append(_decode_pdf_hex(match.group(1)))

    # 2. Extract content streams (both uncompressed and FlateDecode)
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.S):
        stream_bytes = match.group(1)
        decoded_stream = stream_bytes
        try:
            decoded_stream = zlib.decompress(stream_bytes)
        except zlib.error:
            pass
        for lit in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", decoded_stream):
            chunks.append(_decode_pdf_literal(lit.group(1)))
        for hex_tok in re.finditer(rb"<([0-9A-Fa-f]{4,8192})>\s*Tj", decoded_stream):
            chunks.append(_decode_pdf_hex(hex_tok.group(1)))
        for arr in re.finditer(rb"\[(.*?)\]\s*TJ", decoded_stream, flags=re.S):
            inner = arr.group(1)
            for lit in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", inner):
                chunks.append(_decode_pdf_literal(lit.group(1)))

    cleaned = "\n".join(c.strip() for c in chunks if c and c.strip())
    return cleaned


def _decode_pdf_literal(raw: bytes) -> str:
    unescaped = (
        raw.replace(rb"\n", b"\n")
        .replace(rb"\r", b"\r")
        .replace(rb"\t", b"\t")
        .replace(rb"\(", b"(")
        .replace(rb"\)", b")")
        .replace(rb"\\", b"\\")
    )
    if unescaped.startswith(b"\xfe\xff"):
        return unescaped[2:].decode("utf-16-be", errors="ignore")
    try:
        return unescaped.decode("utf-8")
    except UnicodeDecodeError:
        return unescaped.decode("latin-1", errors="ignore")


def _decode_pdf_hex(raw_hex: bytes) -> str:
    cleaned = re.sub(rb"\s+", b"", raw_hex)
    if len(cleaned) % 2 == 1:
        cleaned += b"0"
    try:
        raw = bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return ""
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="ignore")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-16-be", errors="ignore")


def extract_png_embedded_text(path: Path) -> str:
    """Read PNG tEXt / iTXt metadata chunks (local OCR sideband text or camera memo)."""
    raw = path.read_bytes()
    if len(raw) < 8 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        return ""
    pos = 8
    texts: list[str] = []
    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        chunk_data = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"tEXt" and b"\x00" in chunk_data:
            key, val = chunk_data.split(b"\x00", 1)
            if key.decode("latin-1", errors="ignore").lower() in ("ocr_text", "vault_ocr", "description", "comment"):
                texts.append(val.decode("utf-8", errors="replace"))
        elif ctype == b"iTXt" and b"\x00" in chunk_data:
            key, rest = chunk_data.split(b"\x00", 1)
            if len(rest) >= 2:
                comp_flag = rest[0]
                after_flags = rest[2:]
                parts = after_flags.split(b"\x00", 2)
                if len(parts) == 3:
                    payload = parts[2]
                    if comp_flag == 1:
                        try:
                            payload = zlib.decompress(payload)
                        except zlib.error:
                            payload = b""
                    if key.decode("latin-1", errors="ignore").lower() in ("ocr_text", "vault_ocr", "description", "comment"):
                        texts.append(payload.decode("utf-8", errors="replace"))
        if ctype == b"IEND":
            break
    return "\n".join(t.strip() for t in texts if t.strip())


def read_file_content(
    path: Path,
    modality: str,
    vlm_adapter: LocalVLMAdapter | None = None,
) -> tuple[str, str]:
    """Read raw text content from supported local NAS files."""
    ext = path.suffix.lower()
    if ext in TEXT_EXTENSIONS:
        raw = path.read_bytes()
        for enc in ("utf-8", "utf-8-sig", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = raw.decode("utf-8", errors="replace")
        if ext == ".json":
            try:
                obj = json.loads(text)
                if isinstance(obj, dict):
                    text = "\n".join(f"{k}: {v}" for k, v in obj.items())
            except json.JSONDecodeError:
                pass
        return text, "local_text_parser"

    if ext in PDF_EXTENSIONS:
        return extract_pdf_text_stdlib(path), "local_pdf_stream_parser"

    if ext in IMAGE_EXTENSIONS:
        embedded = extract_png_embedded_text(path) if ext == ".png" else ""
        adapter = vlm_adapter or LocalVLMAdapter()
        res = adapter.extract_text_from_image(path, fallback_text=embedded)
        return res["text"], res["provider"]

    return "", "unsupported_format"


def _search_field(text: str, patterns: list[str]) -> str:
    for pat in patterns:
        m = re.search(pat, text, flags=re.MULTILINE)
        if m:
            val = m.group(1).strip().strip("：: \t\"'《》")
            if val:
                return val
    return ""


def _parse_amount(raw: str) -> float | None:
    if not raw:
        return None
    cleaned = re.sub(r"[,，\s¥￥元RMB人民币CNY]", "", raw)
    m = re.search(r"-?\d+(?:\.\d{1,2})?", cleaned)
    if not m:
        return None
    try:
        dec = Decimal(m.group(0)).quantize(Decimal("0.01"))
        return float(dec)
    except InvalidOperation:
        return None


def _normalize_date(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r"(20\d{2})[年\-/.](\d{1,2})[月\-/.](\d{1,2})", raw)
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return ""


def classify_expiry(expiry_iso: str, reference_date: date, urgent_days: int = 30, warn_days: int = 90) -> tuple[str, int | None]:
    if not expiry_iso:
        return "none", None
    try:
        exp = datetime.strptime(expiry_iso, "%Y-%m-%d").date()
    except ValueError:
        return "none", None
    delta = (exp - reference_date).days
    if delta < 0:
        return "expired", delta
    if delta <= urgent_days:
        return "urgent_30d", delta
    if delta <= warn_days:
        return "upcoming_90d", delta
    return "valid", delta


def extract_structured_record(
    raw_text: str,
    rel_path: str,
    modality: str,
    extraction_source: str,
    reference_date: date,
    urgent_days: int = 30,
    warn_days: int = 90,
) -> ExtractedDocument:
    """Parse Chinese invoice / contract / certificate / reimbursement fields deterministically."""
    text = raw_text or ""
    lower_name = Path(rel_path).name.lower()
    warnings: list[str] = []

    # Determine document category
    if any(k in text for k in ("非票据", "风景照", "旅行合影")) or (
        modality == "photo_ocr" and not any(k in text for k in ("发票", "收据", "小票", "合同", "证件", "保修", "延保", "金额", "合计"))
    ):
        return ExtractedDocument(
            rel_path=rel_path,
            modality=modality,
            doc_type="non_voucher",
            title=Path(rel_path).stem,
            counterparty="",
            project="",
            doc_number="",
            amount_cny=None,
            tax_amount_cny=None,
            issue_date="",
            expiry_date="",
            expiry_status="none",
            days_to_expiry=None,
            currency="CNY",
            redacted_text=redact_pii(text[:600]),
            extraction_source=extraction_source,
            confidence=0.95 if text else 0.2,
            warnings=["非票据/非合同影像，已自动过滤。"],
        )

    doc_type = "unconfirmable"
    if any(k in text for k in ("电子发票", "增值税", "发票号码", "纸质发票", "开票日期")) or "发票" in lower_name:
        doc_type = "invoice"
    elif any(k in text for k in ("合同编号", "服务合同", "租赁合同", "采购合同", "合同协议", "合同总金额")) or "合同" in lower_name:
        doc_type = "contract"
    elif any(k in text for k in ("证件类型", "护照", "身份证", "延保", "保修凭证", "有效期至")) or any(
        k in lower_name for k in ("证件", "护照", "延保", "保修")
    ):
        doc_type = "certificate"
    elif any(k in text for k in ("报销单", "医疗收据", "体检收据", "费用清单", "收据编号")) or any(
        k in lower_name for k in ("报销", "收据", "小票")
    ):
        doc_type = "reimbursement"

    title = _search_field(
        text,
        [
            r"(?:文档标题|标题|名称|凭证名称)[：:]\s*([^\n]+)",
            r"^#\s+([^\n]+)",
        ],
    ) or Path(rel_path).stem

    counterparty = _search_field(
        text,
        [
            r"(?:销售方名称|销售方|开票方|收款单位|服务方|乙方|出租方|机构名称|签发机构)[：:]\s*([^\n]+)",
            r"(?:商户名称|商家)[：:]\s*([^\n]+)",
        ],
    )
    project = _search_field(
        text,
        [
            r"(?:关联项目|项目名称|合同标的|服务项目|费用项目|项目)[：:]\s*([^\n]+)",
        ],
    )
    doc_num_match = re.search(
        r"(发票号码|发票号|合同编号|收据编号|单据编号|延保单号|证件编号|护照号)[：:]\s*([A-Za-z0-9\-]{4,32})",
        text,
        flags=re.MULTILINE,
    )
    doc_num_label = doc_num_match.group(1) if doc_num_match else ""
    doc_number = doc_num_match.group(2).strip().strip("：: \t\"'《》") if doc_num_match else ""

    if doc_number and (doc_type == "certificate" or doc_num_label in ("证件编号", "护照号")):
        doc_number = mask_identifier(doc_number)
    elif doc_number:
        doc_number = redact_pii(doc_number)

    amount_raw = _search_field(
        text,
        [
            r"(?:价税合计|含税金额|合同总金额|合同金额|实付金额|总金额|合计金额|应付金额|金额)[（(]?[^：:\n]*[）)]?[：:]\s*([^\n]+)",
        ],
    )
    tax_raw = _search_field(
        text,
        [
            r"(?:税额|增值税额)[（(]?[^：:\n]*[）)]?[：:]\s*([^\n]+)",
        ],
    )
    amount_cny = _parse_amount(amount_raw)
    tax_amount_cny = _parse_amount(tax_raw)

    issue_date = _normalize_date(
        _search_field(
            text,
            [
                r"(?:开票日期|签署日期|签发日期|消费日期|单据日期|日期)[：:]\s*([^\n]+)",
            ],
        )
    )
    expiry_date = _normalize_date(
        _search_field(
            text,
            [
                r"(?:到期日期|合同到期日|到期日|有效期至|报销截止日期|报销截止日|延保到期)[：:]\s*([^\n]+)",
            ],
        )
    )

    expiry_status, days_to_expiry = classify_expiry(
        expiry_date, reference_date=reference_date, urgent_days=urgent_days, warn_days=warn_days
    )

    if doc_type in ("invoice", "contract", "reimbursement") and amount_cny is None:
        warnings.append("未能提取明确金额，已按规则标记为待人工复核，不进行估算。")
        if doc_type == "unconfirmable" or not counterparty:
            doc_type = "unconfirmable"
    if doc_type == "unconfirmable":
        warnings.append("文件缺少可核验的票据、合同或证件关键字段。")

    confidence = 0.96 if (doc_type != "unconfirmable" and not warnings) else 0.55

    return ExtractedDocument(
        rel_path=rel_path,
        modality=modality,
        doc_type=doc_type,
        title=redact_pii(title),
        counterparty=redact_pii(counterparty),
        project=redact_pii(project),
        doc_number=redact_pii(doc_number),
        amount_cny=amount_cny,
        tax_amount_cny=tax_amount_cny,
        issue_date=issue_date,
        expiry_date=expiry_date,
        expiry_status=expiry_status,
        days_to_expiry=days_to_expiry,
        currency="CNY",
        redacted_text=redact_pii(text),
        extraction_source=extraction_source,
        confidence=confidence,
        warnings=warnings,
    )
