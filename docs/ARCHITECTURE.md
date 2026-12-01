# 系统架构与四专家编排设计（VaultLedger · 慧档安盾）

## 1. 总体双轨架构

为同时满足 **UGREEN SkillHub 纯净上架安全标准** 与 **无硬件开发期可运行端到端验证**，项目采用清晰隔离的双轨目录结构：

1. **纯净可上传 Skill 包（`skill/vault-ledger-archive/` → `dist/vault-ledger-archive.zip`）**
   - 严格只包含 `SKILL.md` 与 3 个由 `SKILL.md` 直接链接的 `references/*.md` 文档，零脚本、零二进制、零未声明 sidecar。
   - 通过官方 `uliya-skill-kit/scripts/check-skill.mjs`（检查契约 `2.0.0` / 能力目录 `2.2.0`）静态校验：`status: "static-pass"`，0 errors，0 warnings。
2. **本地伴随验证引擎与 Uliya 沙盒工作台（`engine/` + `demo_nas/` + `tests/`）**
   - 在没有真实 NAS 硬件的初赛开发阶段，完整复现 4 专家串行编排、真实 PDF/PNG/TXT 解析、SQLite + FTS5 中文合规检索、SHA-256 去重与完整性校验、平台审批门禁拦截、原子回滚日志以及可选本地 Ollama/Qwen2.5-VL 适配层。

---

## 2. Uliya `kimage-planb` Full Main-Agent 四专家编排时序

```mermaid
sequenceDiagram
    actor User as NAS 用户
    participant Main as Uliya Full Main-Agent<br/>(vault-ledger-archive)
    participant File as file-agent<br/>(ug-filesystem / ug-filemgr / file-workflow)
    participant Photo as photo-agent<br/>(ug-photo)
    participant Doc as document-agent<br/>(ug-document)
    participant Know as knowledge-agent<br/>(ug-knowledge)

    User->>Main: 指定文档范围 + (可选)相册范围 + 执行模式
    Main->>File: 阶段一：只读查找票据合同 + 去重盘点（严禁扩范围/删除）
    File-->>Main: completed（真实文件清单 + 重复文件组）

    opt 用户启用相册小票协同
        Main->>Photo: 阶段二：指定相册筛选票据/证件拍照并执行本地 OCR
        Photo-->>Main: completed（真实照片标识 + OCR 文本，过滤风景照）
    end

    alt 文档区与相册区均为空结果
        Main-->>User: 如实报告空结果并立即停止（不扩范围、不生成空白台账）
    else 存在真实业务材料
        Main->>Doc: 阶段三：跨模态要素抽取 + 合同票据七类对账 + 到期预警 + PII 脱敏
        Doc-->>Main: completed（七类审计结论 + 只读归档预案）

        opt 用户明确要求保存合规台账
            Main->>Know: 阶段四：请求保存脱敏 Markdown 台账
            Know-->>Main: waiting_approval（触发平台审批门禁）
            User-->>Know: 平台审批确认（口头同意不替代）
            Know-->>Main: completed（verified=true 保存路径回执）
        end

        opt 用户明确授权执行打标与归档移动
            Main->>File: 阶段五：按归档预案打标签并批量移动（重复副本仅隔离不删除）
            File-->>Main: waiting_approval（触发平台审批门禁）
            User-->>File: 平台审批确认
            File-->>Main: completed（真实迁移回执 + 回滚核对依据）
        end

        Main-->>User: 分段汇报已完成 / 保留原位 / 等待 / 失败取消明细
    end
```

---

## 3. 本地伴随引擎核心模块说明

| 模块路径 | 职责 | 关键安全与工程保障 |
| --- | --- | --- |
| `engine/pii_guard.py` | 个人敏感字段脱敏、沙盒路径牢笼、VLM 防 SSRF 校验 | 自动掩码身份证/护照/银行卡/手机号并保留 20 位全电发票号；拦截 `..` 与符号链接逃逸；VLM 默认仅放行 `localhost/127.0.0.1`，严格拦截 `169.254.169.254` |
| `engine/parsers.py` | 多格式纯本地解析器（TXT/MD/JSON/PDF/PNG） | 纯标准库实现 PDF FlateDecode + UTF-16BE 流抽取与 PNG `iTXt` 本地 OCR 读取；字段缺失直接标 `unconfirmable`，绝不估算金额 |
| `engine/vlm_adapter.py` | 可选本地 Ollama / OpenAI-Compatible VLM 适配 | 支持连接本地 NAS 上部署的 `qwen2.5vl` 等开源视觉模型；非本地地址立即阻断，服务不可达时无缝降级至确定性离线解析 |
| `engine/vault_engine.py` | SQLite + FTS5 索引、SHA-256 去重、七类对账、Dry-Run 归档、原子执行与回滚日志 | CJK 二元分词增强 FTS5 中文检索；移动前后双次 SHA-256 核验；目标冲突零静默覆盖；支持按 `journal_id` 逐字节回滚复原 |
| `engine/uliya_sandbox.py` | Uliya 四专家委派仿真器 | 忠实实现 `completed`、`failed`、`cancelled`、`waiting_user`、`waiting_approval` 五类状态，验证口头同意无法替代平台审批 |
| `engine/web_app.py` | 纯本地 Web 合规审计台 | 零外部前端 CDN 依赖，默认在临时沙盒副本上运行，支持一键体验四专家编排、审批门禁、FTS5 检索与原子回滚 |

---

## 4. 复赛 25 强真机验证检查单（2026.12.13 — 12.17）

入围复赛获取官方 UGREEN AI NAS 远程测试账号后，按以下清单逐项完成实机验证并录制终版真机 Demo 视频：

1. **安装核验**：将 `dist/vault-ledger-archive.zip` 导入真实 UGOS Pro / Uliya 环境，确认 Skill 元数据与触发描述加载正常。
2. **真机用例 1（跨模态只读审计）**：在测试账户建立文档测试目录与相册测试目录，放入 PDF 电子发票、合同、重复副本与纸质发票拍照，触发只读审计，验证 `file-agent → photo-agent → document-agent` 串联与七类明细准确性。
3. **真机用例 2（空目录边界）**：指定一个空文件夹触发 Skill，验证系统如实报告无匹配文件并停止，不自动扩大至个人目录根目录。
4. **真机用例 3（平台审批门禁）**：发出归档与保存台账请求，验证系统正确进入平台 `waiting_approval` 审批流，拒绝时零文件变动，确认后完成真实写入与标签落盘。
5. **真机用例 4（脱敏与冲突保护）**：检查保存后的 Markdown 台账无明文身份证/银行卡号，并确认目标同名文件未被覆盖、重复副本未被删除。
