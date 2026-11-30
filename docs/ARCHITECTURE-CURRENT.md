# JoyNiu-CAD 当前架构与上线基线索引

> 本文件作为当前工程真相与运维入口索引，汇总代码架构、安全加固、稳定性基线及上线门禁。

## 1. 五大核心子系统

| 子系统 | 前端入口 | 后端核心模块 | 关键存储 |
| --- | --- | --- | --- |
| 通用 AI 图纸建模 Agent | `src/App.jsx`、`src/CadAgentPanel.jsx`、`src/DrawingReviewWorkspace.jsx` | `cad_agent.py`、`cad_source_reader.py`、`cad_source_crosscheck.py`、`cad_executor.py`、`cad_inspector.py`、`cad_drawing_reviewer.py`、`cad_projection_compare.py` | `data/cad-agent/runs.sqlite3` + 原图/修订目录 |
| 原生三维特征与工程设计 | `src/DirectFeatureWorkspace.jsx`、`src/FeatureSketchEditor.jsx`、`src/EngineeringWorkspace.jsx`、`src/ThreeDViewer.jsx` | `cad_feature_workspace.py`、`cad_design_workspace.py`、`cad_topology.py`、`cad_pmi.py`、`cad_standard_parts.py` | `data/cad-feature-workspace/features.sqlite3` |
| 原生二维 CAD 与 DWG/DXF | `src/NativeDrawingWorkspace.jsx` | `native_drawing.py`、`native_dwg.py`、`dwg_preprocessor.py`、`native_drawing_libredwg.c` | `data/joyniu.sqlite3` |
| 遗留参数白名单配方兼容 | `src/App.jsx` | `main.py`、`model_recipes.py`、`geometry.py`、`ai_proxy.py` | 进程内 `BoundedTTLCache` |
| 平台治理、交付与商业化 | `src/CustomerShell.jsx`、`src/DeliveryWorkspace.jsx`、`src/BillingWorkspace.jsx`、`src/AdminShell.jsx` | `platform.py`、`billing.py`、`billing_policy.py`、`commercial_terms.py`、`delivery_workspace.py`、`cam.py`、`support.py`、`admin_operations.py`、`operations_gate.py` | `data/joyniu.sqlite3`、`deliveries.sqlite3` |

## 2. 工程加固基线（Stage 1–3）

- **边界安全与缓存收敛**：
  - `apps/api/app/bounded_cache.py` 为遗留图形与识别缓存提供条数/字节数/TTL 上限。
  - `apps/api/app/main.py` 在 `JOYNIU_ENV=production` 下对遗留高开销接口强制 Bearer 鉴权与资源归属隔离，CORS 禁用空值通配，同步 OCCT/PDF/DWG 操作移入 `asyncio.to_thread`。
  - `deploy/nginx.conf` 启用登录/上传限流（429）与全路由安全响应头；`deploy/Dockerfile.api` 将 `--forwarded-allow-ips` 收敛至内网/回环网段；`deploy/Dockerfile.web` 支持多阶段构建与 `prebuilt` 目标。
- **前端性能与容错**：
  - `vite.config.js` 按 `vendor-three` / `vendor-react` / `vendor-qrcode` 拆包；`src/App.jsx` 对 18 个重型工作台与三维视口启用 `React.lazy` + `Suspense`。
  - `src/ErrorBoundary.jsx` 覆盖应用根节点、路由区、保活工作台与独立三维视口，避免局部异常引起整页白屏。
- **数据一致性与自动化运维**：
  - `apps/api/app/sqlite_utils.py` 统一为全仓 SQLite 存储启用 `WAL`、`busy_timeout >= 15000 ms`、`foreign_keys = ON`。
  - `CadRunStore.prune_expired_runs()` 与 `deploy/commercial_operations.py prune-scratch` 可安全回收超期失败/取消任务的 `builds/` 临时构建目录，不触碰原图和审计修订。
  - `deploy/commercial_operations.py` 支持 `cad-egress` 状态检查、可选 `/api/v1/ai/status` 巡检及脱敏 HTTPS Webhook 告警。
  - `.github/workflows/ci.yml` 运行前端测试/构建与后端核心测试回归。

## 3. CAD AI 引擎与 Compose 叠加矩阵

| 组合文件 | 用途 | CAD 引擎 |
| --- | --- | --- |
| `compose.yaml` | 基础单机服务（`web` + `api`） | 默认 `relay` |
| `compose.yaml:deploy/compose.codex.yaml` | Codex CLI + `cad-egress` 代理出站 | `codex`（`gpt-6-astra`） |
| `compose.yaml:deploy/compose.direct.yaml` | 官方直连 Responses API（无需 CLI/Mihomo） | `direct`（`gpt-5.4`） |
| `...:deploy/compose.commercial.yaml` | 商业发布冻结镜像、关闭自助注册与线上付款 | — |
| `...:deploy/compose.operations.yaml` | 启用宿主机协同备份维护锁（`OperationsGateMiddleware`） | — |
| `...:deploy/compose.currentcad.yaml` | CurrentCAD 候选发布（显式锁定镜像标签） | — |

## 4. 正式商业上线前待业务方确认项

1. **法律与计费文本**：补齐 [commercial-terms-draft.md](commercial-terms-draft.md) 中全部 `[待填写]` 经营主体、保存期限、客服与退款细则，并在管理后台正式发布三类条款。
2. **客户真实图纸闭环**：依据 [customer_acceptance_manifest.example.json](../deploy/customer_acceptance_manifest.example.json) 完成 10–20 张客户代表性图纸及目标 CAD 软件（SolidWorks / AutoCAD / UG）STEP/DWG 往返验收。
3. **上线门禁校验**：运行 `python3 deploy/commercial_readiness_check.py --terms-draft docs/commercial-terms-draft.md --acceptance-manifest <manifest.json> --base-url <url>`，全部无 blocker 后再开启收费。
4. **持续灾备与历史清理**：配置持续异地备份同步与站外监控告警；如要缩减 `.git` 历史体积，可在全量备份后使用 `git filter-repo` 清理历史镜像 `.tar` 与音视频大对象。
