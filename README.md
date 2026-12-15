# 慧档安盾 · VaultLedger (`vault-ledger-archive`)

## 离线体验 · Offline demo

无需 NAS、模型或 API 密钥。在项目根目录用 Python 3.10+（含 SQLite FTS5）运行下列任一命令。
第一条生成中文台账，第二条输出 JSON。演示只使用随仓库提供的合成数据，索引随临时副本一起删除。

VaultLedger reconciles contracts with invoices and receipt photos locally. Run either command
from the repository root with Python 3.10+ and SQLite FTS5. No NAS, model, API key or pip
install is needed. The demo uses synthetic fixtures and a temporary index. The report is
in Chinese and JSON uses English field names. Sample photos use embedded fixture data,
so the demo does not measure OCR accuracy on real photos.

```sh
python3 engine/cli.py demo --markdown
python3 engine/cli.py demo
```

| 预期结果 · Expected result (2026-12-01) | Value |
|---|---:|
| 索引文件 · Indexed files | 12 |
| 完全匹配 · Matched contracts | 1 |
| 发票金额减合同金额 · Invoiced minus contracted | −¥300 |
| 缺票合同 · Contracts missing invoices | 1 |
| 未关联合同的票据 · Unlinked receipts or invoices | 2 |

演示照片含预置样本信息，不能据此判断真实照片的 OCR 准确率。
如需反馈问题，请提供 Python 版本、复现命令和合成样本的输出，勿上传真实票据或证件。

To report a bug, include the Python version, command and synthetic output. Keep personal
documents out of issue reports. To run the suite, install pytest in a virtual environment
and run `python -m pytest -q`. Tests use local loopback servers.

面向 **AI NAS（UGOS Pro / Uliya `kimage-planb` full `main-agent`）** 的纯本地隐私优先 **票据、合同与相册小票跨模态合规审计与审批式归档 Skill**。

> 本项目为「绿联首届 AI NAS 黑客松 · Skills 生态共创计划」效率工具赛道独立原创参赛作品（MIT 协议，非绿联官方产品）。

---

## 为什么做这个 Skill？

很多家庭用户、自由职业者与小微工作室把发票、租赁/服务合同、体检单据和护照延保凭证存在私有 NAS 里，核心原因是不愿将高敏感财务与证件原件上传到公有云 SaaS。但在实际日常中，私有财务资料往往面临四个高频痛点：

- **文件区与相册区割裂**：PDF 电子发票和合同放在文档目录，而纸质发票拍照、医疗收据截图则自动同步在 NAS 手机备份相册里。
- **重复副本与重复报销风险**：同一张发票被反复保存为多个副本，或跨格式重复归档，人工核对容易算重金额。
- **合同对账差额与到期遗忘**：分期合同已开票多少、差额多少、哪份合同缺票、哪份租约或护照 30 天内到期，靠人眼翻目录极易遗漏。
- **害怕 AI 静默误删或泄露敏感号段**：自动化整理如果缺少审批门禁、冲突保护与脱敏机制，反而会带来更高的数据风险。

**慧档安盾（`vault-ledger-archive`）** 在严格遵守官方公开能力边界（`catalogVersion 2.2.0`）的前提下，将 `file-agent`、`photo-agent`、`document-agent` 与 `knowledge-agent` 串联为一条纯本地、默认只读、可审批、可核验的隐私归档闭环。

---

## 核心能力与安全边界

1. **四专家跨模态协同（100% 对齐 `uliya-skill-kit` 公开能力清单 `2.2.0`）**
   - `file-agent`（`ug-filesystem` / `ug-filemgr` / `file-workflow`）：仅在用户授权的最小文档范围内只读盘点与去重扫描，审批后执行标签标注与批量归档移动。
   - `photo-agent`（`ug-photo`）：按用户要求协同扫描指定相册/时间段的纸质发票拍照与报销截图，本地执行 OCR 并自动忽略无关风景照。
   - `document-agent`（`ug-document`）：跨模态抽取票据/合同/证件要素，完成七类对账（已匹配、金额差异、有合同无发票、有发票无合同、重复文件/票号、到期预警、无法确认项），绝不估算缺失金额。
   - `knowledge-agent`（`ug-knowledge`）：仅在用户明确要求且经平台审批后保存脱敏 Markdown 合规台账，并明确区分保存核验（`verified`）与索引就绪状态。
2. **三道硬安全防线**
   - **默认只读先行**：未明确请求保存或归档前零文件改动；空目录直接停止，绝不擅自扩大到个人目录根目录。
   - **隐私自动脱敏**：身份证号、护照号、银行卡号与手机号统一掩码展示，同时完整保留 20 位全电发票号等业务字段。
   - **审批门禁 + 零删除 + 零静默覆盖**：自然语言口头“好的”绝不替代平台 `waiting_approval` 审批；重复副本仅隔离至 `99-待复核重复与无法确认/`，绝不自动删除；同名冲突原地保留。

---

## 目录结构（双轨洁净设计）

为确保可上传 Skill 安装包 100% 符合《UGREEN SkillHub 内容安全上架规范》与官方静态检查器要求，同时支持无实机开发期的本地全链路验证，项目采用严格隔离的双轨目录结构：

```text
.
├── skill/vault-ledger-archive/        # ★ 纯净可上传 Uliya Skill 目录（零脚本/零二进制，static-pass）
│   ├── SKILL.md
│   └── references/
│       ├── compliance-and-audit-rules.md
│       ├── folder-and-tag-taxonomy.md
│       └── rollback-and-approval-protocol.md
├── dist/
│   ├── vault-ledger-archive.zip       # ★ 初赛必交 Skill 预测试安装包（9.8 KB）
│   └── SHA256SUMS                     # 安装包及包内文件 SHA-256 校验清单
├── engine/                            # 本地隐私伴随引擎 & Uliya 四专家沙盒工作台（Python 3.10+ 纯标准库）
│   ├── pii_guard.py                   # PII 脱敏、路径牢笼、VLM 防 SSRF 守卫
│   ├── parsers.py                     # 本地 TXT/MD/JSON/PDF 流/PNG 本地 OCR 解析器
│   ├── vlm_adapter.py                 # 可选本地 Ollama / Qwen2.5-VL 适配层（默认仅 localhost，自动降级离线）
│   ├── vault_engine.py                # SQLite + FTS5 全文合规检索、SHA-256 去重、七类对账与原子回滚日志
│   ├── uliya_sandbox.py               # Uliya Full Main-Agent 五状态委派仿真器
│   ├── skill_validator.py             # Python 版静态契约校验器（对齐官方 check-skill.mjs v2.0.0）
│   ├── cli.py                         # 命令行入口
│   └── web_app.py                     # 纯本地 Web 合规审计台（127.0.0.1:8790）
├── demo_nas/                          # 100% 合成虚构示例私有 NAS 数据（TXT + 原生 PDF + 仿真纸质小票 PNG）
├── docs/
│   ├── DEVELOPMENT_PLAN.md            # 初赛开发规划书（可直接填报官网表单）
│   ├── ORIGINALITY_STATEMENT.md       # 原创声明与上架安全规范逐条自查表
│   ├── ARCHITECTURE.md                # 四专家编排架构图与 25 强实机测试清单
│   ├── OFFICIAL_CHECK_RESULT.json     # 官方 uliya-skill-kit check-skill.mjs 实测 static-pass 报告
│   └── demo_walkthrough.mp4           # 1080p Skill 功能与演示视频
├── scripts/                           # 示例生成、打包校验与演示视频渲染脚本
├── tests/test_vault_ledger_e2e.py     # 19 项端到端与安全回归自动化测试
└── SUBMIT.sh                          # ModelScope 仓库本地体检（--dry-run）与推送助手
```

---

## 快速本地验证（无需 NAS 硬件即可全流程体验）

核心运行引擎仅使用 **Python 3.10+ 标准库**（零外部强依赖）：

```bash
# 1. 校验 Skill 静态契约（与官方 uliya-skill-kit/scripts/check-skill.mjs 一致）
python3 engine/cli.py verify-skill

# 2. 在临时副本上运行跨模态只读审计（输出脱敏 Markdown 台账）
cp -R demo_nas /tmp/vault_demo_nas
python3 engine/cli.py audit --nas-root /tmp/vault_demo_nas --markdown

# 3. 体验 SQLite FTS5 本地合规检索（支持中文词组与 20 位发票号）
python3 engine/cli.py search --nas-root /tmp/vault_demo_nas 云帆设计
python3 engine/cli.py search --nas-root /tmp/vault_demo_nas 26442000202611020319

# 4. 运行 Uliya 四专家全流程编排仿真（可切换只读 / 保存台账 / 审批归档）
python3 engine/cli.py simulate --nas-root /tmp/vault_demo_nas --mode full_archive --approve-ledger --approve-archive

# 5. 启动纯本地交互式 Web 合规审计台（默认开启临时沙盒副本，保护原 demo_nas 不被改动）
python3 engine/cli.py serve
# 浏览器打开 http://127.0.0.1:8790

# 6. 运行端到端测试与交付包零漂移体检
python3 -m pytest -v
./SUBMIT.sh --dry-run
```

---

## 验证状态如实声明

- **已完成（初赛本地阶段）**：
  - 官方 `uliya-skill-kit/scripts/check-skill.mjs` 对 `skill/vault-ledger-archive` 与解压后的 `dist/vault-ledger-archive.zip` 静态检查均为 **`status: "static-pass"`（0 errors，0 warnings）**，完整输出见 `docs/OFFICIAL_CHECK_RESULT.json`。
  - 配套本地伴随引擎与 Uliya 四专家沙盒已通过 **19/19 `pytest` 端到端与安全回归测试**（详见 `VERIFY_LOG.txt`）。
- **待复赛实机验证（2026.12.13 — 12.17）**：
  - 尚未在真实 UGREEN AI NAS 硬件设备执行实机运行；入围 25 强并获取官方远程 AI NAS 账号后，将按 `docs/ARCHITECTURE.md` 中的 5 组真机用例完成实测并提交 100% 真机演示视频。

---

## 许可证

本项目采用 [MIT License](LICENSE) 开源。
