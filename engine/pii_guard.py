"""Local privacy PII redaction, NAS path jail, and anti-SSRF URL validation."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from urllib.parse import urlparse

# Chinese 18-digit resident ID (birthdate 19xx or 20xx, month 01-12, day 01-31)
_CN_ID_RE = re.compile(
    r"(?<![0-9A-Za-z])([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx])(?![0-9A-Za-z])"
)
# Mainland China passport number (E/G/D/S/P + 8 digits, or EA-EZ + 7 digits)
_PASSPORT_RE = re.compile(
    r"(?<![0-9A-Za-z])((?:[EGDSP]\d{8})|(?:E[A-Z]\d{7}))(?![0-9A-Za-z])"
)
# Chinese mobile phone number (13x-19x, 11 digits)
_CN_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
# Bank card / sensitive account number when preceded by account label (16-19 digits, optional spaces/dashes)
_LABELED_BANK_RE = re.compile(
    r"((?:银行卡号?|银行账号|银行账户|收款账号|收款账户|付款账号|付款账户|对公账号|对公账户|卡号|账号|账户)[：:\s]*)([0-9][0-9 \-]{14,22}[0-9])"
)
# Generic credential assignment
_SECRET_RE = re.compile(
    r"((?:api[_-]?key|token|secret|password|passwd)[：:=\s]+['\"]?)([^\s'\",;]{6,})(['\"]?)",
    re.IGNORECASE,
)


def _mask_bank_match(match: re.Match[str]) -> str:
    prefix, raw = match.group(1), match.group(2)
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) < 12:
        return match.group(0)
    return f"{prefix}{'*' * (len(digits) - 4)}{digits[-4:]}"


def _mask_cn_id_match(match: re.Match[str]) -> str:
    # Preserve invoice/order numbers explicitly labeled on the SAME line right before the digits
    start = match.start(1)
    line_start = match.string.rfind("\n", 0, start) + 1
    context_before = match.string[max(line_start, start - 12) : start]
    if any(k in context_before for k in ("发票号", "票号", "单据编号", "合同编号", "订单号")):
        return match.group(0)
    val = match.group(1)
    return f"{val[:6]}********{val[-4:]}"


def redact_pii(text: str) -> str:
    """Mask sensitive personal identifiers while preserving invoice/contract numbers."""
    if not text:
        return ""
    out = _LABELED_BANK_RE.sub(_mask_bank_match, text)
    out = _CN_ID_RE.sub(_mask_cn_id_match, out)
    out = _PASSPORT_RE.sub(lambda m: f"{m.group(1)[:2]}****{m.group(1)[-2:]}", out)
    out = _CN_PHONE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", out)
    out = _SECRET_RE.sub(lambda m: f"{m.group(1)}[REDACTED]{m.group(3)}", out)
    return out


def mask_identifier(value: str | None) -> str:
    """Mask an extracted sensitive certificate or account identifier."""
    if not value:
        return ""
    cleaned = value.strip()
    if len(cleaned) <= 4:
        return "*" * len(cleaned)
    if len(cleaned) >= 15:
        return f"{cleaned[:6]}{'*' * (len(cleaned) - 10)}{cleaned[-4:]}"
    return f"{cleaned[:2]}{'*' * (len(cleaned) - 4)}{cleaned[-2:]}"


def safe_resolve_under(base_dir: Path, target: str | Path) -> Path:
    """Resolve a relative or absolute path strictly within base_dir without symlink escape."""
    base_resolved = base_dir.resolve()
    target_path = Path(target)
    if target_path.is_absolute():
        candidate = target_path.resolve()
    else:
        if any(part == ".." for part in target_path.parts):
            raise ValueError(f"Path traversal segment rejected: {target}")
        raw_joined = base_resolved / target_path
        # Check intermediate symlinks before resolving
        probe = base_resolved
        for part in target_path.parts:
            if part in ("", "."):
                continue
            probe = probe / part
            if probe.exists() and probe.is_symlink():
                raise ValueError(f"Symlink escape rejected: {target}")
        candidate = raw_joined.resolve()

    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"Path escapes authorized NAS sandbox root: {target}") from exc
    return candidate


def is_local_vlm_url(url: str, allow_lan: bool = False) -> tuple[bool, str]:
    """Validate optional VLM endpoint to guarantee zero cloud upload & block SSRF."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        return False, f"Unsupported scheme '{parsed.scheme}'; only http/https allowed."
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "Missing hostname in VLM endpoint URL."
    if host in ("localhost", "127.0.0.1", "::1"):
        return True, "loopback"

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False, f"External domain '{host}' blocked to preserve pure-local privacy."

    # Always block link-local / cloud metadata (e.g., 169.254.169.254)
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False, f"Link-local or metadata address '{host}' strictly forbidden."
    if ip.is_loopback:
        return True, "loopback"
    if allow_lan and ip.is_private:
        return True, "private_lan"
    return False, f"Non-loopback host '{host}' blocked (zero cloud upload policy)."
