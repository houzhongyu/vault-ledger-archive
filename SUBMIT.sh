#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# 慧档安盾 · VaultLedger (vault-ledger-archive)
# 本地零漂移全量体检与魔搭（ModelScope）仓库一键推送助手
# Target: 绿联首届 AI NAS 黑客松「Skills 生态共创计划」 (https://hackathon.ugnas.com/)
# ==============================================================================

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
用法:
  ./SUBMIT.sh --dry-run
      执行本地完整健康检查（零外部网络请求）：
        1) 校验核心交付文件与纯净 Skill 目录结构
        2) 运行 Uliya Skill 静态契约校验（确认 static-pass、0 errors、0 warnings）
        3) 核验 dist/vault-ledger-archive.zip 包安全与 dist/SHA256SUMS
        4) 核验 MANIFEST.json SHA-256 零字节漂移与目录洁净度
        5) 离线沙盒冒烟测试（跨模态对账 + 审批拦截 + 原子回滚）

  ./SUBMIT.sh --push [MODELSCOPE_GIT_URL] [--yes]
      在临时沙箱目录组装纯净仓库，经用户确认后推送至魔搭（ModelScope）个人 Git 仓库。
      也可通过环境变量传入目标仓库：
        MODELSCOPE_REPO_URL  或  MODELSCOPE_USER + MODELSCOPE_TOKEN + MODELSCOPE_REPO_SLUG
EOF
}

run_dry_run() {
  echo "============================================================"
  echo "[1/5] 校验核心交付文件与目录结构..."
  echo "============================================================"
  local required_files=(
    "skill/vault-ledger-archive/SKILL.md"
    "skill/vault-ledger-archive/references/compliance-and-audit-rules.md"
    "skill/vault-ledger-archive/references/folder-and-tag-taxonomy.md"
    "skill/vault-ledger-archive/references/rollback-and-approval-protocol.md"
    "dist/vault-ledger-archive.zip"
    "dist/SHA256SUMS"
    "engine/__init__.py"
    "engine/pii_guard.py"
    "engine/parsers.py"
    "engine/vlm_adapter.py"
    "engine/vault_engine.py"
    "engine/uliya_sandbox.py"
    "engine/skill_validator.py"
    "engine/cli.py"
    "engine/web_app.py"
    "docs/DEVELOPMENT_PLAN.md"
    "docs/ORIGINALITY_STATEMENT.md"
    "docs/ARCHITECTURE.md"
    "docs/OFFICIAL_CHECK_RESULT.json"
    "docs/demo_walkthrough.mp4"
    "tests/test_vault_ledger_e2e.py"
    "README.md"
    "SUBMISSION_GUIDE.md"
    "METADATA.json"
    "MANIFEST.json"
    "LICENSE"
    "requirements.txt"
  )
  for f in "${required_files[@]}"; do
    if [[ ! -s "${DIR}/${f}" ]]; then
      echo "[ERROR] 缺失或为空文件: ${f}" >&2
      exit 1
    fi
  done
  echo "  -> 核心交付文件齐全 (${#required_files[@]} 项)。"

  echo "============================================================"
  echo "[2/5] 校验 Uliya Skill 静态契约与安装包安全性..."
  echo "============================================================"
  PYTHONDONTWRITEBYTECODE=1 python3 - "${DIR}" <<'PY'
import hashlib
import json
import sys
import zipfile
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from engine.skill_validator import validate_skill_dir

res = validate_skill_dir(root / "skill" / "vault-ledger-archive")
if res["status"] != "static-pass" or res["summary"]["errors"] != 0 or res["summary"]["warnings"] != 0:
    raise SystemExit(f"Skill 静态契约未达 static-pass:\n{json.dumps(res, ensure_ascii=False, indent=2)}")
print("  -> skill/vault-ledger-archive 校验通过: status=static-pass (errors=0, warnings=0)")

zip_path = root / "dist" / "vault-ledger-archive.zip"
with zipfile.ZipFile(zip_path, "r") as zf:
    members = sorted(zf.namelist())
    expected = [
        "vault-ledger-archive/SKILL.md",
        "vault-ledger-archive/references/compliance-and-audit-rules.md",
        "vault-ledger-archive/references/folder-and-tag-taxonomy.md",
        "vault-ledger-archive/references/rollback-and-approval-protocol.md",
    ]
    if members != expected:
        raise SystemExit(f"dist/vault-ledger-archive.zip 成员不匹配: {members}")
    for info in zf.infolist():
        if info.filename.startswith("/") or ".." in Path(info.filename).parts:
            raise SystemExit(f"检测到危险 zip 路径: {info.filename}")
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            raise SystemExit(f"检测到非法符号链接: {info.filename}")

zip_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
sha_text = (root / "dist" / "SHA256SUMS").read_text(encoding="utf-8")
if f"{zip_sha}  vault-ledger-archive.zip" not in sha_text:
    raise SystemExit("dist/SHA256SUMS 与 dist/vault-ledger-archive.zip 不一致！")
print(f"  -> dist/vault-ledger-archive.zip 安全校验 & SHA-256 一致 ({zip_sha[:16]}...)")
PY

  echo "============================================================"
  echo "[3/5] 校验 MANIFEST.json SHA-256 零字节漂移..."
  echo "============================================================"
  PYTHONDONTWRITEBYTECODE=1 python3 - "${DIR}" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
manifest = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
checksums = manifest.get("sha256_checksums", {})
if not checksums:
    raise SystemExit("MANIFEST.json 缺少 sha256_checksums")
drifts = []
for rel, expected in checksums.items():
    fp = root / rel
    if not fp.is_file():
        drifts.append(f"missing:{rel}")
        continue
    actual = hashlib.sha256(fp.read_bytes()).hexdigest()
    if actual != expected:
        drifts.append(f"mismatch:{rel}")
if drifts:
    raise SystemExit(f"MANIFEST.json SHA-256 存在漂移: {drifts}")
print(f"  -> MANIFEST.json 零字节漂移校验通过 ({len(checksums)} 个文件)。")
PY

  echo "============================================================"
  echo "[4/5] 校验目录洁净度（零临时缓存与垃圾文件）..."
  echo "============================================================"
  local bad_items
  bad_items="$(find "${DIR}" \( -name '.venv' -o -name '__pycache__' -o -name '.pytest_cache' -o -name '.DS_Store' -o -name '*.pyc' -o -name '.vault_ledger' \) -print)"
  if [[ -n "${bad_items}" ]]; then
    echo "[ERROR] 检测到未清理的临时文件或缓存:" >&2
    echo "${bad_items}" >&2
    exit 1
  fi
  echo "  -> 零 .venv / __pycache__ / .pytest_cache / .DS_Store / .vault_ledger 残留。"

  echo "============================================================"
  echo "[5/5] 运行纯本地离线沙盒冒烟自检（零外部请求）..."
  echo "============================================================"
  PYTHONDONTWRITEBYTECODE=1 python3 - "${DIR}" <<'PY'
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from engine.uliya_sandbox import UliyaOrchestrationSandbox
from engine.vault_engine import VaultEngine

with tempfile.TemporaryDirectory(prefix="vault_dryrun_") as td:
    work = Path(td) / "nas"
    shutil.copytree(root / "demo_nas", work)
    eng = VaultEngine(nas_root=work, reference_date=date(2026, 12, 1))
    sb = UliyaOrchestrationSandbox(eng)

    # 1. Verify NL-only approval cannot bypass waiting_approval
    blocked = sb.run_workflow("inbox_docs", "mobile_album_backup", mode="save_ledger", natural_language_yes_only=True)
    assert blocked["overall_outcome"] == "waiting_approval"

    # 2. Verify full approved 4-agent workflow + SHA-256 rollback
    full = sb.run_workflow("inbox_docs", "mobile_album_backup", mode="full_archive", platform_approved_ledger=True, platform_approved_archive=True)
    assert full["overall_outcome"] == "completed"
    assert full["audit"]["summary"]["matched_count"] == 1
    assert full["audit"]["summary"]["discrepancy_count"] == 1
    assert full["apply_result"]["moved_count"] == 11
    rb = eng.rollback_journal(full["apply_result"]["journal_id"], approved=True)
    assert rb["status"] == "completed" and rb["restored_count"] == 11
print("  -> 离线四专家编排、审批门禁拦截、跨模态对账与 SHA-256 原子回滚冒烟测试全部通过！")
PY

  echo "============================================================"
  echo "DRY-RUN 全部通过！本地交付包处于可随时提交官网与推送魔搭的洁净状态。"
  echo "============================================================"
}

run_push() {
  local repo_url="${1:-}"
  local auto_yes="${2:-false}"

  if [[ -z "${repo_url}" ]]; then
    if [[ -n "${MODELSCOPE_REPO_URL:-}" ]]; then
      repo_url="${MODELSCOPE_REPO_URL}"
    elif [[ -n "${MODELSCOPE_USER:-}" && -n "${MODELSCOPE_TOKEN:-}" && -n "${MODELSCOPE_REPO_SLUG:-}" ]]; then
      repo_url="https://${MODELSCOPE_USER}:${MODELSCOPE_TOKEN}@www.modelscope.cn/${MODELSCOPE_USER}/${MODELSCOPE_REPO_SLUG}.git"
    else
      echo "[ERROR] 请提供魔搭 Git URL 或设置 MODELSCOPE_REPO_URL / (MODELSCOPE_USER + MODELSCOPE_TOKEN + MODELSCOPE_REPO_SLUG)。" >&2
      exit 1
    fi
  fi

  run_dry_run

  if [[ "${auto_yes}" != "true" ]]; then
    read -r -p "确认将《慧档安盾 · VaultLedger》推送至远端魔搭仓库吗？[y/N] " ans
    if [[ ! "${ans}" =~ ^[Yy]$ ]]; then
      echo "已取消外部推送。"
      exit 0
    fi
  fi

  local work_tmp
  work_tmp="$(mktemp -d)"
  trap 'rm -rf "${work_tmp}"' EXIT

  mkdir -p "${work_tmp}/ms_repo"
  rsync -a \
    --exclude='.git' \
    --exclude='.venv' \
    --exclude='__pycache__' \
    --exclude='.pytest_cache' \
    --exclude='.DS_Store' \
    --exclude='.vault_ledger' \
    --exclude='PR_BODY.md' \
    "${DIR}/" "${work_tmp}/ms_repo/"

  cd "${work_tmp}/ms_repo"
  git init -b main
  git config user.name "${GIT_AUTHOR_NAME:-vault-ledger-author}"
  git config user.email "${GIT_AUTHOR_EMAIL:-vault-ledger@users.noreply.modelscope.cn}"
  git add .
  git commit -m "feat: add vault-ledger-archive UGREEN AI NAS Skill & local compliance workbench"
  git remote add origin "${repo_url}"
  git push -u origin main
  echo "已成功推送至魔搭仓库！接下来请前往 https://hackathon.ugnas.com/ 上传 dist/vault-ledger-archive.zip、docs/demo_walkthrough.mp4 并填写开发规划书。"
}

case "${1:---dry-run}" in
  --dry-run)
    run_dry_run
    ;;
  --push)
    shift
    URL_ARG=""
    YES_FLAG="false"
    for arg in "$@"; do
      if [[ "${arg}" == "--yes" ]]; then
        YES_FLAG="true"
      elif [[ -z "${URL_ARG}" ]]; then
        URL_ARG="${arg}"
      fi
    done
    run_push "${URL_ARG}" "${YES_FLAG}"
    ;;
  -h|--help)
    usage
    ;;
  *)
    usage
    exit 1
    ;;
esac
