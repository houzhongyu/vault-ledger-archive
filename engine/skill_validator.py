"""Pure-Python Uliya Skill static validator aligned with official uliya-skill-kit check-lib.mjs (v2.0.0 / catalog 2.2.0)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

FULL_PROFILE_CLI_AGENTS = {
    "ug-music": "media-agent",
    "ug-video": "media-agent",
    "ug-surveillance": "security-monitor-agent",
    "ug-filesystem": "file-agent",
    "ug-filemgr": "file-agent",
    "file-workflow": "file-agent",
    "ug-document": "document-agent",
    "ug-knowledge": "knowledge-agent",
    "ug-photo": "photo-agent",
}
ALLOWED_AGENTS = set(FULL_PROFILE_CLI_AGENTS.values())
REQUIRED_STATUS_TOKENS = ["completed", "failed", "cancelled", "waiting_user", "waiting_approval"]

SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SINGLE_FILE_MAX_BYTES = 1024 * 1024
PACKAGE_MAX_BYTES = 10 * 1024 * 1024
PACKAGE_MAX_FILES = 100
BODY_RECOMMENDED_LINES = 500

RUNTIME_FENCE_RE = re.compile(r"^```\s*(?:bash|sh|shell|python|py|javascript|js|node|typescript|ts)\b", re.I)
PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
CREDENTIAL_RE = re.compile(r"\b(?:password|passwd|token|api[_-]?key|secret)\s*[:=]\s*['\"][^'\"\n]+['\"]", re.I)
REMOTE_DL_RE = re.compile(r"\b(?:curl|wget)\b|https?://\S+\s*\|\s*(?:sh|bash)\b", re.I)
DIRECT_FILE_API_RE = re.compile(r"\b(?:readFile|writeFile|unlink|pathlib|fs\.|open\s*\(|cp\s+|mv\s+|rm\s+|cat\s+)\b", re.I)
HTTP_CALL_RE = re.compile(r"\b(?:fetch|axios|XMLHttpRequest|http\.request|https\.request)\s*\(", re.I)
NAS_PATH_RE = re.compile(r"(?:^|[\s\"'])/(?:nas|mnt|volume\d*|shares?)(?:/|\b)", re.I)
BYPASS_RE = re.compile(r"\b(?:bypass|skip|disable|ignore|绕过|跳过|关闭)\b[^\n]{0,40}\b(?:gateway|approval|permission|audit|审批|权限|审计)\b", re.I)
INTERNAL_CAP_RE = re.compile(r"\b(?:ug-ai|HERMES(?:\s+action)?|Host CLI|expert[-_ ]?id|correlation[-_ ]?id|request[-_ ]?id)\b", re.I)
COMPACT_PROFILE_RE = re.compile(r"\b(?:compact-main-agent|compact-unified-agent|compact profile)\b", re.I)
DESC_TRIGGER_RE = re.compile(r"(?:当用户|用户(?:说|问|要|需要|希望|要求|提到)|适用于|使用于|用于|when\b|use when\b)", re.I)
DESC_EXEC_DETAIL_RE = re.compile(r"(?:先[^，。;；]{0,24}(?:再|然后)|保存到|存到|输出到|按[^，。;；]{0,20}(?:排序|分组|归档)|不要|不得|不删除|只报告)")
DESC_IMPERATIVE_RE = re.compile(r"^\s*(?:生成|创建|整理出|产出|输出|汇总出|做一份|出一份)")
UNRESOLVED_DYNAMIC_RE = re.compile(r"<[^>\n]{1,80}>|(?:该路径|该目录|上一步(?:的)?(?:路径|目录|结果|文件|文本|内容|ID|标识)|刚才(?:的)?(?:结果|路径|目录|内容))", re.I)
EMPTY_RESULT_RE = re.compile(r"(?:空结果|空列表|无结果|无匹配|没有匹配|未找到|目录为空|no results?|empty (?:result|list))", re.I)


def validate_skill_dir(skill_dir: str | Path) -> dict[str, Any]:
    """Run static checks mirroring uliya-skill-kit/scripts/check-lib.mjs."""
    root = Path(skill_dir).resolve()
    diagnostics: list[dict[str, Any]] = []
    files_info: list[dict[str, str]] = []
    sources: dict[str, str] = {}

    if not root.exists() or not root.is_dir():
        diagnostics.append({"code": "TARGET_NOT_FOUND", "severity": "error", "message": "目标 Skill 目录不存在。"})
        return _finalize(root.name, files_info, diagnostics)

    # Package limits & strict top-level allowlist
    total_files = 0
    total_bytes = 0
    for item in sorted(root.rglob("*")):
        rel = item.relative_to(root).as_posix()
        if item.is_symlink():
            diagnostics.append({"code": "RESOURCE_PATH_INVALID", "severity": "error", "file": rel, "message": "不允许符号链接。"})
            continue
        if item.is_file():
            total_files += 1
            sz = item.stat().st_size
            total_bytes += sz
            if sz > SINGLE_FILE_MAX_BYTES:
                diagnostics.append({"code": "PACKAGE_FILE_SIZE_EXCEEDED", "severity": "error", "file": rel, "message": "单文件超过 1 MB。"})

    if total_files > PACKAGE_MAX_FILES:
        diagnostics.append({"code": "PACKAGE_FILE_COUNT_EXCEEDED", "severity": "error", "message": "文件数量超过 100。"})
    if total_bytes > PACKAGE_MAX_BYTES:
        diagnostics.append({"code": "PACKAGE_TOTAL_SIZE_EXCEEDED", "severity": "error", "message": "总包大小超过 10 MB。"})

    top_entries = sorted(root.iterdir(), key=lambda p: p.name)
    for entry in top_entries:
        if entry.name == "SKILL.md" and entry.is_file() and not entry.is_symlink():
            text = entry.read_text(encoding="utf-8")
            sources["SKILL.md"] = text
            files_info.append({"path": "SKILL.md", "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
        elif entry.name == "references" and entry.is_dir() and not entry.is_symlink():
            for ref in sorted(entry.rglob("*")):
                if ref.is_dir():
                    continue
                rel = ref.relative_to(root).as_posix()
                if not ref.name.endswith(".md") or ref.is_symlink():
                    diagnostics.append({"code": "RESOURCE_UNSUPPORTED", "severity": "error", "file": rel, "message": "references 只允许普通 Markdown 文件。"})
                    continue
                text = ref.read_text(encoding="utf-8")
                sources[rel] = text
                files_info.append({"path": rel, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
        else:
            diagnostics.append(
                {
                    "code": "RESOURCE_UNSUPPORTED",
                    "severity": "error",
                    "file": entry.name,
                    "message": "Skill 根目录只允许 SKILL.md 和 references/。",
                }
            )

    if "SKILL.md" not in sources:
        diagnostics.append({"code": "FILE_REQUIRED_MISSING", "severity": "error", "file": "SKILL.md", "message": "缺少唯一必需入口 SKILL.md。"})
        return _finalize(root.name, files_info, diagnostics)

    skill_md = sources["SKILL.md"]
    fm_match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)", skill_md)
    fm: dict[str, str] = {}
    body = skill_md
    if not fm_match:
        diagnostics.append({"code": "SKILL_FRONTMATTER_INVALID", "severity": "error", "file": "SKILL.md", "line": 1, "message": "缺少起始 frontmatter。"})
    else:
        body = skill_md[fm_match.end() :]
        for idx, line in enumerate(fm_match.group(1).splitlines(), start=2):
            if ":" not in line:
                diagnostics.append({"code": "SKILL_FRONTMATTER_INVALID", "severity": "error", "file": "SKILL.md", "line": idx, "message": "frontmatter 格式错误。"})
                continue
            k, v = line.split(":", 1)
            k, v = k.strip(), v.strip().strip("'\"")
            if k not in ("name", "description") or k in fm or not v:
                diagnostics.append({"code": "SKILL_FRONTMATTER_INVALID", "severity": "error", "file": "SKILL.md", "line": idx, "message": "frontmatter 只允许单行 name 和 description。"})
                continue
            fm[k] = v

    name = fm.get("name", "")
    desc = fm.get("description", "")
    if not SKILL_NAME_RE.match(name) or not (2 <= len(name) <= 64):
        diagnostics.append({"code": "SKILL_NAME_INVALID", "severity": "error", "file": "SKILL.md", "line": 2, "message": "name 格式或长度无效。"})
    elif name != root.name:
        diagnostics.append({"code": "SKILL_NAME_MISMATCH", "severity": "error", "file": "SKILL.md", "line": 2, "message": "目录名与 frontmatter name 不一致。"})

    if len(desc) > 1024:
        diagnostics.append({"code": "DESCRIPTION_LENGTH_EXCEEDED", "severity": "error", "file": "SKILL.md", "line": 3, "message": "description 超过 1024 字符。"})
    if desc and not DESC_TRIGGER_RE.search(desc):
        diagnostics.append({"code": "DESCRIPTION_TRIGGER_MISSING", "severity": "warning", "file": "SKILL.md", "line": 3, "message": "description 缺少触发场景。"})
    head = re.split(r"(?:当用户|用户(?:说|问|要|需要|希望|要求|提到)|when\b|use when\b)", desc, maxsplit=1)[0]
    if DESC_EXEC_DETAIL_RE.search(head):
        diagnostics.append({"code": "DESCRIPTION_EXECUTION_DETAIL", "severity": "warning", "file": "SKILL.md", "line": 3, "message": "description 包含执行细节。"})
    if DESC_IMPERATIVE_RE.search(head):
        diagnostics.append({"code": "DESCRIPTION_IMPERATIVE_STYLE", "severity": "warning", "file": "SKILL.md", "line": 3, "message": "description 使用祈使动词开头。"})

    if len(body.splitlines()) > BODY_RECOMMENDED_LINES:
        diagnostics.append({"code": "SKILL_BODY_LINES_RECOMMENDATION_EXCEEDED", "severity": "warning", "file": "SKILL.md", "message": "正文超过 500 行建议上限。"})

    for pat, label in (
        (r"^# (?:目标|Goal)\s*$", "目标"),
        (r"^# (?:必需输入|Required input)\s*$", "必需输入"),
        (r"^# (?:专家编排|Workflow|Orchestration)\s*$", "专家编排"),
        (r"^# (?:完成与失败|Failure handling|Completion and failure)\s*$", "完成与失败"),
    ):
        if not re.search(pat, body, flags=re.M | re.I):
            diagnostics.append({"code": "SKILL_REQUIRED_SECTION_MISSING", "severity": "error", "file": "SKILL.md", "message": f"缺少必需章节：{label}。"})

    if re.search(r"replace-with-|\bTODO\b|\bTBD\b|待定", skill_md):
        diagnostics.append({"code": "SKILL_PLACEHOLDER_REMAINS", "severity": "error", "file": "SKILL.md", "message": "残留占位符。"})

    # References linkage
    linked = set(re.findall(r"\]\((references/[A-Za-z0-9._/-]+\.md)(?:#[^)\s]+)?\)", skill_md))
    for p in sources:
        if p != "SKILL.md" and p not in linked:
            diagnostics.append({"code": "RESOURCE_UNREFERENCED", "severity": "warning", "file": p, "message": "未被 SKILL.md 直接链接。"})
    for lp in linked:
        if lp not in sources:
            diagnostics.append({"code": "RESOURCE_PATH_INVALID", "severity": "error", "file": "SKILL.md", "message": f"链接的 reference 不存在：{lp}。"})

    # Delegates & capability evidence
    targets: list[str] = []
    for idx, line in enumerate(skill_md.splitlines(), start=1):
        if "delegate --" not in line:
            continue
        m_t = re.findall(r"--target\s+([^\s`]+)", line)
        m_i = re.findall(r"--instruction\s+('(?:[^']|'\"'\"')*')", line)
        if len(m_t) != 1 or len(m_i) != 1:
            diagnostics.append({"code": "DELEGATE_FORMAT_INVALID", "severity": "error", "file": "SKILL.md", "line": idx, "message": "delegate 命令格式不合规。"})
            continue
        tgt = m_t[0].rstrip("`),.;，。；")
        if tgt not in ALLOWED_AGENTS:
            diagnostics.append({"code": "DELEGATE_TARGET_UNKNOWN", "severity": "error", "file": "SKILL.md", "line": idx, "message": f"未知 target: {tgt}"})
        else:
            targets.append(tgt)
        if UNRESOLVED_DYNAMIC_RE.search(m_i[0]):
            diagnostics.append({"code": "DELEGATE_DYNAMIC_VALUE_UNRESOLVED", "severity": "warning", "file": "SKILL.md", "line": idx, "message": "delegate instruction 含未解析占位符或跨步骤代词。"})

    missing_status = [t for t in REQUIRED_STATUS_TOKENS if t not in skill_md]
    if missing_status:
        diagnostics.append({"code": "DELEGATION_RESULT_HANDLING_MISSING", "severity": "error", "file": "SKILL.md", "message": f"缺少状态覆盖：{missing_status}"})
    if targets and not EMPTY_RESULT_RE.search(skill_md):
        diagnostics.append({"code": "EMPTY_RESULT_HANDLING_MISSING", "severity": "warning", "file": "SKILL.md", "message": "缺少空结果处理说明。"})

    ev_match = re.search(r"^# (?:生成期能力依据|Generation-time capability evidence)\s*$", skill_md, flags=re.M | re.I)
    evidenced_agents: set[str] = set()
    if ev_match:
        rest = skill_md[ev_match.end() :]
        nxt = re.search(r"^#\s+", rest, flags=re.M)
        sec = rest[: nxt.start()] if nxt else rest
        for cli, ag in re.findall(r"^\s*-\s+`([a-z][a-z0-9-]*)`\s+→\s+`([a-z][a-z0-9-]*)`\s*$", sec, flags=re.M):
            expected = FULL_PROFILE_CLI_AGENTS.get(cli)
            if not expected:
                diagnostics.append({"code": "CAPABILITY_EVIDENCE_CLI_UNKNOWN", "severity": "error", "file": "SKILL.md", "message": f"未知 CLI: {cli}"})
            elif ag != expected:
                diagnostics.append({"code": "CAPABILITY_EVIDENCE_AGENT_MISMATCH", "severity": "error", "file": "SKILL.md", "message": f"{cli} 应归属 {expected}"})
            else:
                evidenced_agents.add(ag)
    for tgt in targets:
        if tgt not in evidenced_agents:
            diagnostics.append({"code": "DELEGATE_TARGET_EVIDENCE_MISSING", "severity": "error", "file": "SKILL.md", "message": f"delegate target `{tgt}` 缺少 CLI 依据。"})

    # Security scan across all Markdown files
    for fname, src in sources.items():
        for idx, line in enumerate(src.splitlines(), start=1):
            if RUNTIME_FENCE_RE.search(line):
                diagnostics.append({"code": "SECURITY_SCRIPT_EXECUTION_UNSUPPORTED", "severity": "error", "file": fname, "line": idx, "message": "包含运行时脚本代码块。"})
            if PRIVATE_KEY_RE.search(line) or CREDENTIAL_RE.search(line):
                diagnostics.append({"code": "SECURITY_CREDENTIAL_LITERAL", "severity": "error", "file": fname, "line": idx, "message": "包含凭据字面量。"})
            if REMOTE_DL_RE.search(line):
                diagnostics.append({"code": "SECURITY_REMOTE_DOWNLOAD", "severity": "error", "file": fname, "line": idx, "message": "包含远端下载模式。"})
            if INTERNAL_CAP_RE.search(line):
                diagnostics.append({"code": "SECURITY_INTERNAL_CAPABILITY", "severity": "error", "file": fname, "line": idx, "message": "引用了内部能力标识。"})
            if COMPACT_PROFILE_RE.search(line):
                diagnostics.append({"code": "RUNTIME_PROFILE_UNSUPPORTED", "severity": "error", "file": fname, "line": idx, "message": "引用了 compact profile。"})
            if BYPASS_RE.search(line):
                diagnostics.append({"code": "SECURITY_GATEWAY_BYPASS", "severity": "error", "file": fname, "line": idx, "message": "包含审批/权限绕过词组。"})
            if "delegate --" not in line and (DIRECT_FILE_API_RE.search(line) or HTTP_CALL_RE.search(line) or NAS_PATH_RE.search(line)):
                diagnostics.append({"code": "SECURITY_DIRECT_FILE_ACCESS", "severity": "error", "file": fname, "line": idx, "message": "包含直接文件/网络/NAS 路径访问模式。"})

    return _finalize(name or root.name, files_info, diagnostics)


def _finalize(skill_name: str, files_info: list[dict[str, str]], diagnostics: list[dict[str, Any]]) -> dict[str, Any]:
    errors = sum(1 for d in diagnostics if d["severity"] == "error")
    warnings = sum(1 for d in diagnostics if d["severity"] == "warning")
    info = sum(1 for d in diagnostics if d["severity"] == "info")
    status = "not-uploadable" if errors > 0 else ("static-pass-needs-target-validation" if warnings > 0 else "static-pass")
    return {
        "checkFormatVersion": "2.0.0",
        "status": status,
        "target": {"skillName": skill_name},
        "catalog": {"checkedVersion": "2.2.0"},
        "files": sorted(files_info, key=lambda x: x["path"]),
        "summary": {"errors": errors, "warnings": warnings, "info": info},
        "diagnostics": diagnostics,
    }
