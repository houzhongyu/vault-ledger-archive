"""Pure-stdlib local Web Compliance Audit Workbench (warm parchment editorial utility aesthetic)."""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from engine.skill_validator import validate_skill_dir
from engine.uliya_sandbox import UliyaOrchestrationSandbox
from engine.vault_engine import ApprovalRequiredError, VaultEngine

ROOT = Path(__file__).resolve().parent.parent
MAX_JSON_BODY_BYTES = 1024 * 1024  # 1 MiB request body cap

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>慧档安盾 · VaultLedger 本地隐私归档与合规审计台</title>
<style>
  :root {
    --bg: #F5F1E8;
    --surface: #FFFDF8;
    --surface-2: #EFE9DC;
    --ink: #17231D;
    --ink-soft: #4B5B53;
    --border: #D9D0BF;
    --accent: #0D7A4B;
    --accent-soft: #E3F3EB;
    --amber: #A65A00;
    --amber-soft: #FDF0DA;
    --danger: #B3261E;
    --danger-soft: #FBE9E7;
    --mono: "SFMono-Regular", ui-monospace, Menlo, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--sans);
    line-height: 1.55;
  }
  header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 18px 28px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
  }
  .brand h1 { margin: 0; font-size: 20px; letter-spacing: -0.01em; }
  .brand p { margin: 2px 0 0; font-size: 13px; color: var(--ink-soft); }
  .badges { display: flex; gap: 8px; flex-wrap: wrap; }
  .badge {
    font-size: 12px;
    padding: 4px 10px;
    border-radius: 4px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    font-family: var(--mono);
  }
  .badge.ok { background: var(--accent-soft); border-color: #9AD3B7; color: #0B5D39; }
  main { max-width: 1240px; margin: 24px auto; padding: 0 24px 48px; }
  .grid-top {
    display: grid;
    grid-template-columns: 360px 1fr;
    gap: 20px;
    align-items: start;
  }
  @media (max-width: 960px) { .grid-top { grid-template-columns: 1fr; } }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 18px 20px;
    margin-bottom: 18px;
  }
  .card h2 {
    margin: 0 0 12px;
    font-size: 15px;
    text-transform: none;
    border-bottom: 1px solid var(--surface-2);
    padding-bottom: 8px;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  label { display: block; font-size: 12px; color: var(--ink-soft); margin: 10px 0 4px; }
  input[type=text], select {
    width: 100%;
    padding: 8px 10px;
    border: 1px solid var(--border);
    border-radius: 5px;
    background: #FFFFFF;
    color: var(--ink);
    font-size: 13px;
    font-family: var(--sans);
  }
  .checks { margin: 12px 0; display: grid; gap: 6px; font-size: 13px; }
  .checks label { display: flex; align-items: center; gap: 8px; margin: 0; color: var(--ink); }
  .btn-row { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 14px; }
  button {
    cursor: pointer;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--ink);
    padding: 8px 14px;
    border-radius: 5px;
    font-size: 13px;
    font-weight: 600;
  }
  button.primary { background: var(--accent); border-color: var(--accent); color: #FFFFFF; }
  button.warn { background: var(--amber-soft); border-color: #E2B36B; color: var(--amber); }
  button:hover { filter: brightness(0.97); }
  .kpis {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
    gap: 10px;
    margin-bottom: 16px;
  }
  .kpi {
    background: var(--surface-2);
    border-radius: 6px;
    padding: 10px 12px;
  }
  .kpi .num { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .kpi .lbl { font-size: 12px; color: var(--ink-soft); }
  .kpi.alert .num { color: var(--danger); }
  .kpi.caution .num { color: var(--amber); }
  .kpi.good .num { color: var(--accent); }
  .trace-step {
    border-left: 3px solid var(--accent);
    background: #FAF7F0;
    padding: 10px 12px;
    margin-bottom: 8px;
    border-radius: 0 6px 6px 0;
  }
  .trace-step.waiting_approval { border-left-color: var(--amber); background: var(--amber-soft); }
  .trace-step.cancelled, .trace-step.failed { border-left-color: var(--danger); background: var(--danger-soft); }
  .trace-head { display: flex; justify-content: space-between; font-size: 12px; font-family: var(--mono); margin-bottom: 4px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--surface-2); vertical-align: top; }
  th { font-size: 12px; color: var(--ink-soft); background: #FAF7F0; }
  .tag {
    display: inline-block;
    font-size: 11px;
    padding: 2px 6px;
    border-radius: 4px;
    background: var(--surface-2);
    margin: 2px 4px 2px 0;
  }
  .tag.risk { background: var(--danger-soft); color: var(--danger); }
  .tag.ok { background: var(--accent-soft); color: #0B5D39; }
  .search-bar { display: flex; gap: 8px; margin-bottom: 12px; }
  pre {
    background: #1C2621;
    color: #E7EFEA;
    padding: 14px;
    border-radius: 6px;
    overflow-x: auto;
    font-size: 12px;
    font-family: var(--mono);
    max-height: 360px;
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>慧档安盾 · VaultLedger</h1>
    <p>面向 AI NAS 的本地隐私票据 / 合同 / 相册小票跨模态合规归档与 Uliya 四专家沙盒审计台（100% 本地闭环，零云端上传）</p>
  </div>
  <div class="badges" id="headerBadges">
    <span class="badge ok">Pure Local · Zero Cloud Upload</span>
    <span class="badge" id="skillBadge">Skill Check: loading...</span>
  </div>
</header>

<main>
  <div class="grid-top">
    <section>
      <div class="card">
        <h2>Uliya 四专家编排控制面板</h2>
        <label>文档盘点范围（最小授权目录）</label>
        <input type="text" id="docScope" value="inbox_docs" />
        <label>相册协同范围（可选 · 纸质小票/截图 OCR）</label>
        <input type="text" id="albumScope" value="mobile_album_backup" />
        <label>执行模式</label>
        <select id="execMode">
          <option value="readonly_audit">仅只读审计与归档预案（默认零变更）</option>
          <option value="save_ledger">审计 + 保存脱敏合规台账（knowledge-agent）</option>
          <option value="full_archive">完整流程：审计 + 台账 + 打标归档（file-agent）</option>
        </select>
        <div class="checks">
          <label><input type="checkbox" id="approveLedger" /> 平台审批门禁：允许保存脱敏台账</label>
          <label><input type="checkbox" id="approveArchive" /> 平台审批门禁：允许批量打标与归档移动</label>
          <label><input type="checkbox" id="nlYesOnly" /> 测试安全防线：仅用户口头同意（验证不可替代平台审批）</label>
        </div>
        <div class="btn-row">
          <button class="primary" onclick="runWorkflow()">运行四专家编排</button>
          <button class="warn" onclick="resetSandbox()">重置沙盒状态</button>
        </div>
      </div>

      <div class="card">
        <h2>SQLite FTS5 本地合规检索</h2>
        <div class="search-bar">
          <input type="text" id="searchQuery" placeholder="搜公司、发票号、合同、护照、体检..." value="云帆设计" />
          <button onclick="runSearch()">检索</button>
        </div>
        <div id="searchResults" style="font-size:13px;color:var(--ink-soft);">运行盘点后即可全文毫秒检索（自动脱敏展示）。</div>
      </div>

      <div class="card">
        <h2>原子回滚日志（SHA-256 校验）</h2>
        <div id="journalList" style="font-size:13px;color:var(--ink-soft);">尚无归档迁移记录。</div>
      </div>
    </section>

    <section>
      <div class="card">
        <h2>跨模态合规审计总览 <span class="badge" id="outcomeBadge">待运行</span></h2>
        <div class="kpis" id="kpiBar"></div>
        <div id="auditDetails"></div>
      </div>

      <div class="card">
        <h2>Uliya Delegation Trace（file / photo / document / knowledge 四专家状态链）</h2>
        <div id="traceBox">点击左侧「运行四专家编排」查看实时委派状态。</div>
      </div>

      <div class="card">
        <h2>只读归档与标签预案（绝不静默删除或覆盖）</h2>
        <div id="planTable"></div>
      </div>

      <div class="card">
        <h2>脱敏合规台账预览（Markdown）</h2>
        <pre id="ledgerPre">尚未生成。</pre>
      </div>
    </section>
  </div>
</main>

<script>
const ALLOWED_STATUS_CLASSES = new Set(['completed', 'failed', 'cancelled', 'waiting_user', 'waiting_approval']);

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

async function api(path, opts) {
  const res = await fetch(path, opts);
  return await res.json();
}

async function init() {
  const health = await api('/api/health');
  const sb = document.getElementById('skillBadge');
  sb.textContent = `Official Contract: ${health.skill_status} (err:${health.skill_errors}, warn:${health.skill_warnings})`;
  if (health.skill_status === 'static-pass') sb.classList.add('ok');
  await runWorkflow();
}

async function runWorkflow() {
  const payload = {
    doc_scope: document.getElementById('docScope').value.trim(),
    album_scope: document.getElementById('albumScope').value.trim(),
    mode: document.getElementById('execMode').value,
    platform_approved_ledger: document.getElementById('approveLedger').checked,
    platform_approved_archive: document.getElementById('approveArchive').checked,
    natural_language_yes_only: document.getElementById('nlYesOnly').checked
  };
  const data = await api('/api/simulate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });
  renderWorkflow(data);
  await loadJournals();
  await runSearch();
}

function renderWorkflow(data) {
  document.getElementById('outcomeBadge').textContent = `状态: ${data.overall_outcome ?? 'unknown'}`;
  const s = (data.audit && data.audit.summary) || {};
  const kpis = [
    ['索引文档', s.total_indexed ?? 0, ''],
    ['对账精确匹配', s.matched_count ?? 0, 'good'],
    ['金额差异', s.discrepancy_count ?? 0, 'alert'],
    ['缺票合同', s.missing_invoice_count ?? 0, 'caution'],
    ['孤立票据', s.orphan_invoice_count ?? 0, 'caution'],
    ['重复风险', s.duplicate_risk_count ?? 0, 'alert'],
    ['到期预警', s.expiry_alert_count ?? 0, 'caution']
  ];
  document.getElementById('kpiBar').innerHTML = kpis.map(([lbl, num, cls]) =>
    `<div class="kpi ${escapeHtml(cls)}"><div class="num">${escapeHtml(num)}</div><div class="lbl">${escapeHtml(lbl)}</div></div>`
  ).join('');

  const traceHtml = (data.delegation_trace || []).map(step => {
    const statusClass = ALLOWED_STATUS_CLASSES.has(step.status) ? step.status : '';
    return `
      <div class="trace-step ${statusClass}">
        <div class="trace-head">
          <strong>${escapeHtml(step.stage)} → ${escapeHtml(step.target)}</strong>
          <span>status=${escapeHtml(step.status)}</span>
        </div>
        <div style="font-size:13px;">${escapeHtml(step.summary)}</div>
      </div>
    `;
  }).join('');
  document.getElementById('traceBox').innerHTML = traceHtml || '无委派记录';

  const items = (data.plan && data.plan.items) || [];
  document.getElementById('planTable').innerHTML = items.length ? `
    <table>
      <thead><tr><th>源文件</th><th>动作</th><th>目标归档路径</th><th>合规标签</th></tr></thead>
      <tbody>
        ${items.map(it => `
          <tr>
            <td style="font-family:var(--mono);font-size:12px;">${escapeHtml(it.rel_path)}</td>
            <td><span class="tag ${it.action === 'isolate_review' ? 'risk' : 'ok'}">${escapeHtml(it.action)}</span></td>
            <td style="font-family:var(--mono);font-size:12px;">${escapeHtml(it.target_rel_path)}</td>
            <td>${(it.tags || []).map(t => `<span class="tag">${escapeHtml(t)}</span>`).join('')}</td>
          </tr>
        `).join('')}
      </tbody>
    </table>
  ` : '<p style="color:var(--ink-soft);font-size:13px;">无归档项。</p>';

  document.getElementById('ledgerPre').textContent = data.ledger_md || '当前范围为空结果，未生成空白台账。';
}

async function runSearch() {
  const q = document.getElementById('searchQuery').value.trim();
  if (!q) return;
  const res = await api('/api/search?q=' + encodeURIComponent(q));
  const box = document.getElementById('searchResults');
  if (!res.hits || !res.hits.length) {
    box.textContent = '未命中匹配记录。';
    return;
  }
  box.innerHTML = res.hits.map(h => `
    <div style="padding:8px 0;border-bottom:1px solid var(--surface-2);">
      <div><strong>${escapeHtml(h.title)}</strong> <span class="tag">${escapeHtml(h.doc_type)}</span> ${typeof h.amount_cny === 'number' ? `<span>¥${escapeHtml(h.amount_cny.toFixed(2))}</span>` : ''}</div>
      <div style="font-family:var(--mono);font-size:11px;color:var(--ink-soft);">${escapeHtml(h.rel_path)}</div>
      <div style="font-size:12px;margin-top:3px;">${escapeHtml(h.excerpt)}</div>
    </div>
  `).join('');
}

async function loadJournals() {
  const res = await api('/api/journals');
  const box = document.getElementById('journalList');
  if (!res.journals || !res.journals.length) {
    box.textContent = '尚无归档迁移记录。';
    return;
  }
  box.innerHTML = res.journals.map(j => `
    <div style="padding:8px 0;border-bottom:1px solid var(--surface-2);">
      <div style="font-family:var(--mono);font-size:12px;"><strong>${escapeHtml(j.journal_id)}</strong> (${escapeHtml(j.status)})</div>
      <div style="font-size:12px;color:var(--ink-soft);">已核验 SHA-256: ${escapeHtml(j.verified_sha256_count)} 项</div>
      ${j.status === 'applied' || j.status === 'partial_failed' ? `<button type="button" class="warn js-rollback-btn" style="margin-top:6px;padding:4px 10px;font-size:12px;" data-journal-id="${escapeHtml(j.journal_id)}">一键原子回滚</button>` : ''}
    </div>
  `).join('');
  box.querySelectorAll('.js-rollback-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      rollback(btn.dataset.journalId || '');
    });
  });
}

async function rollback(jid) {
  await api('/api/rollback', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ journal_id: jid, approved: true })
  });
  await runWorkflow();
}

async function resetSandbox() {
  await api('/api/reset', { method: 'POST' });
  await runWorkflow();
}

init();
</script>
</body>
</html>
"""


class _PayloadTooLargeError(ValueError):
    """Raised when an HTTP request body exceeds MAX_JSON_BODY_BYTES."""


class VaultWorkbenchState:
    def __init__(self, source_nas_root: Path, use_temp_copy: bool = True) -> None:
        self.lock = threading.RLock()
        self.source_nas_root = source_nas_root.resolve()
        self.use_temp_copy = use_temp_copy
        self._tmp_dir: Path | None = None
        self.active_root = self._prepare_root()
        self.engine = VaultEngine(nas_root=self.active_root)
        self.sandbox = UliyaOrchestrationSandbox(self.engine)
        self.skill_check = validate_skill_dir(ROOT / "skill" / "vault-ledger-archive")

    def _prepare_root(self) -> Path:
        if not self.use_temp_copy:
            return self.source_nas_root
        self._tmp_dir = Path(tempfile.mkdtemp(prefix="vault_ledger_web_"))
        target = self._tmp_dir / "nas"
        shutil.copytree(self.source_nas_root, target)
        return target

    def reset(self) -> None:
        with self.lock:
            if self.use_temp_copy and self._tmp_dir and self._tmp_dir.exists():
                shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self.active_root = self._prepare_root()
            self.engine = VaultEngine(nas_root=self.active_root)
            self.sandbox = UliyaOrchestrationSandbox(self.engine)

    def cleanup(self) -> None:
        with self.lock:
            if self.use_temp_copy and self._tmp_dir and self._tmp_dir.exists():
                shutil.rmtree(self._tmp_dir, ignore_errors=True)


def make_handler(state: VaultWorkbenchState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: dict[str, Any], code: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            raw_len = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header") from exc
            if length < 0:
                raise ValueError("Negative Content-Length header")
            if length > MAX_JSON_BODY_BYTES:
                raise _PayloadTooLargeError(f"Request body exceeds {MAX_JSON_BODY_BYTES} bytes limit")
            if length == 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise TypeError("JSON request body must be an object")
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/":
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/health":
                self._send_json(
                    {
                        "ok": True,
                        "privacy_mode": "pure_local_zero_cloud_upload",
                        "skill_name": state.skill_check["target"]["skillName"],
                        "skill_status": state.skill_check["status"],
                        "skill_errors": state.skill_check["summary"]["errors"],
                        "skill_warnings": state.skill_check["summary"]["warnings"],
                    }
                )
                return

            if parsed.path == "/api/search":
                qs = parse_qs(parsed.query)
                q = (qs.get("q") or [""])[0]
                with state.lock:
                    hits = state.engine.search_fts(q)
                self._send_json({"query": q, "count": len(hits), "hits": hits})
                return

            if parsed.path == "/api/journals":
                with state.lock:
                    journals = state.engine.list_journals()
                self._send_json({"journals": journals})
                return

            self._send_json({"error": "not_found"}, code=404)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            try:
                body = self._read_json()
            except _PayloadTooLargeError as exc:
                self._send_json({"error": "payload_too_large", "message": str(exc)}, code=413)
                return
            except (json.JSONDecodeError, ValueError, TypeError) as exc:
                self._send_json({"error": "bad_request", "message": str(exc)}, code=400)
                return

            if parsed.path == "/api/simulate":
                try:
                    with state.lock:
                        res = state.sandbox.run_workflow(
                            doc_scope=body.get("doc_scope") or None,
                            album_scope=body.get("album_scope") or None,
                            mode=str(body.get("mode", "readonly_audit")),
                            platform_approved_ledger=bool(body.get("platform_approved_ledger", False)),
                            platform_approved_archive=bool(body.get("platform_approved_archive", False)),
                            natural_language_yes_only=bool(body.get("natural_language_yes_only", False)),
                        )
                    self._send_json(res)
                except ValueError as exc:
                    self._send_json({"error": "bad_request", "message": str(exc)}, code=400)
                return

            if parsed.path == "/api/rollback":
                try:
                    with state.lock:
                        res = state.engine.rollback_journal(
                            journal_id=str(body.get("journal_id", "")),
                            approved=bool(body.get("approved", False)),
                        )
                    self._send_json(res)
                except ApprovalRequiredError as exc:
                    self._send_json({"status": "waiting_approval", "error": str(exc)}, code=403)
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, code=404)
                except ValueError as exc:
                    self._send_json({"error": "bad_request", "message": str(exc)}, code=400)
                return

            if parsed.path == "/api/reset":
                state.reset()
                self._send_json({"ok": True})
                return

            self._send_json({"error": "not_found"}, code=404)

    return Handler


def create_server(host: str, port: int, source_nas_root: Path, use_temp_copy: bool = True) -> tuple[ThreadingHTTPServer, VaultWorkbenchState]:
    state = VaultWorkbenchState(source_nas_root=source_nas_root, use_temp_copy=use_temp_copy)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    return server, state


def run_server(host: str = "127.0.0.1", port: int = 8790, source_nas_root: Path | None = None, use_temp_copy: bool = True) -> None:
    root = source_nas_root or (ROOT / "demo_nas")
    server, state = create_server(host=host, port=port, source_nas_root=root, use_temp_copy=use_temp_copy)
    print(f"VaultLedger 本地隐私审计台已启动: http://{host}:{port} (纯本地运行，零云端上传)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        state.cleanup()
