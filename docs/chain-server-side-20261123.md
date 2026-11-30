# JoyNiu CAD 服务器端完整链路

> 生成于 2026-11-23，依据仓库内实际代码与部署记录，未改动任何配置。凡是从代码或文档确认的事实都标注来源；凡是仓库无法确认、需要登录服务器核对的，明确写"待核对"，不做推测。

## 0. 先说一件会改变结论的事

服务器上的 CAD 建模链路**已经不走 gptx 中转**了。

依据 `deploy/README.md`（2026-09-10 节）与 `docs/deployment-2026-09-10.md`：

| 项目 | 服务器 CAD 实际使用 | 服务器通用中转 |
| --- | --- | --- |
| 引擎 | `codex` / `codex-cli` 子进程 | `relay` / Responses HTTP |
| 模型 | `gpt-6-astra` | `gpt-5.6-sol` |
| 鉴权 | CLI 管理的 ChatGPT 账号登录 | API 密钥 |
| 网络出口 | `cad-egress` 容器（Mihomo 代理） | 直接出站 |

所以之前在**本机**实测到的"单次调用 60.8 秒被掐"（`RemoteDisconnected`），命中对象是 gptx 中转。服务器上 CAD 的读图、规划、复核都不经过中转，理论上不存在那面墙。生产如果仍出现超时，成因与 60 秒墙不是同一个，需要另查。

这一点我上一轮说错了方向：我把本机 `.env.local` 的配置当成了服务器实况。`docs/deployment-2026-09-10.md` 第 17 行明确写着"说明『本地和服务器使用同一模型』的原假设不成立"。

## 1. 公网入口

域名拓扑（`docs/website-gateway-20261120.md`）：

```
用户浏览器
  https://cad.joyniu.com/          原生 CAD 站点，不注入路径兼容脚本
  https://joyniu.com/  (www.)      公司官网
  http://122.51.168.205/cad/       旧 IP 入口，保留，注入路径兼容脚本
        ↓
  主机 Nginx 网关  /opt/joyniu-gateway      ← 占用公网 80/443
  Let's Encrypt 由主机 Certbot timer 续期
        ↓  接入 joyniu-cad_default 网络
  CAD web 容器 127.0.0.1:18080
```

关键约束：`JOYNIU_HTTP_PORT=127.0.0.1:18080` 必须保留。cad web 容器不再直接占公网 80，抢 80 会撞官网网关。（`deploy/README.md` 顶部、`docs/website-gateway-20261120.md`）

## 2. web 容器（Nginx）

`deploy/Dockerfile.web` 只做两件事：拷 `deploy/nginx.conf`、拷前端 `dist/`。前端构建时 `VITE_API_BASE=/api/v1`，所以前端与 API 同源。

`deploy/nginx.conf` 的要点：

- `client_max_body_size 20m` 为默认；批量图纸路由单独放宽到 **84m**（四张 20MiB 图 + multipart 头 + 模型/历史字段）；单文件导入路由放宽到 **20544k**。
- 反向代理目标用变量 `set $api_backend api:8010` 加 `resolver 127.0.0.11`，**API 容器替换后不需要重启 web**。
- `proxy_read_timeout 1300s` / `proxy_send_timeout 1300s`，高于 API 自己的整轮预算 1200 秒，保证"应用还没跑完，代理先超时"这种事不会发生。
- `proxy_buffering off`、`proxy_request_buffering off`、`gzip off`、`add_header X-Accel-Buffering no`——这一组是为了长任务和流式响应能真正逐段透传，不被 Nginx 攒着。
- 访问日志格式 `joyniu_access` **不记录查询串**，因为查询串里可能带短期有效的原图下载令牌。

## 3. api 容器

`compose.yaml` 的基础定义：

- 单进程，`USER 10001`，`mem_limit 6g`，`cpus 3.5`，`init: true`。
- 只 `expose 8010`，不对宿主发布端口。
- `./data:/data` 绑定宿主机目录：SQLite 在 `/data/joyniu.sqlite3`，CAD 原图与修订在 `/data/cad-agent`。
- `env_file: ./deploy/.env.production`（宿主机 600 权限，不进镜像）。
- 健康检查同时验证两件事：`/api/v1/health` 里 `geometry.available` 为真（OCCT 可用），以及 `/api/v1/cad-agent/capabilities` 返回 `cad-agent-v1`。也就是说**几何内核不可用时容器会被判为不健康**，不只是存活检查。
- `stop_grace_period 60s`；日志 `json-file`，10m × 3。

部署目标机型：至少 4 核 8GB 单机。

## 4. 引擎选择：两条路，只选一条

`apps/api/app/cad_provider.py` 是唯一的分叉点：

```python
def uses_codex():
    return os.environ.get("JOYNIU_CAD_PROVIDER", "relay").strip().casefold() == "codex"

def configured_cad_provider():
    if uses_codex():
        return CodexCadProvider()
    return None          # None → 调用方回落到 ai_proxy._call_provider（中转）
```

默认值是 `relay`。服务器上是通过 `deploy/compose.codex.yaml` 显式覆盖成 `codex` 的。

### 4a. Codex 路径（服务器实际使用）

`deploy/compose.codex.yaml` 覆盖 API：

```yaml
JOYNIU_CAD_PROVIDER: codex
JOYNIU_CAD_CODEX_BINARY: /usr/local/bin/codex
JOYNIU_CAD_CODEX_MODEL: gpt-6-astra
JOYNIU_CAD_CODEX_PROXY_URL: http://cad-egress:7890
CODEX_HOME: /run/joyniu-codex
```

并新增 `cad-egress` 服务：Mihomo `v1.19.30`，`read_only`、`cap_drop: ALL`、`no-new-privileges`、`user 10001`、128 MiB / 0.5 CPU，**只 expose 7890，不映射宿主端口**。

CLI 调用形态（`apps/api/app/cad_codex_provider.py` 的 `_argv`）：

```
codex exec --ephemeral --ignore-user-config --skip-git-repo-check \
  -s read-only -C <临时目录> -m gpt-6-astra --json --color never -o <目录>/final.json \
  -c approval_policy="never" -c web_search="disabled" -c mcp_servers={} \
  -c "model_reasoning_effort=<effort>" -c "model_instructions_file=<临时目录>/instructions.txt" \
  -c history.persistence="none" -c skills.bundled.enabled=false ... \
  [-i <图片> ...] -
```

要点：每次推理都是**临时目录 + 只读沙箱 + 工具全关 + 无持久会话**，提示词从 stdin 走，图片用 `-i` 传，结果从 `final.json` 读。适配器只把验证过的显式代理传给子进程，**不继承宿主代理，也不继承 API 密钥**。

登录态在宿主机 `deploy/.secrets/codex/`，UID/GID 10001，目录 700、`auth.json` 600，可写挂载（CLI 会在使用中刷新），`authentication=cli-managed`。HTTP 接口只报告布尔值 `binaryAvailable` / `proxyConfigured`，不读取、不探测、不外传账号信息。

一个容易踩的坑：**二进制缺失不会静默回落中转**。`CodexCadProvider.__call__` 检查不到可执行文件会直接抛 `not_configured`。界面上显示"已配置"只代表找到了可执行文件，不代表认证或额度可用（`README.md` 有这句话）。

### 4b. relay 路径（本机、以及服务器的通用聊天）

`ai_proxy._call_provider` 打 `${JOYNIU_LLM_BASE_URL 或 JOYNIU_AI_BASE_URL}/responses`，强制 HTTPS（除非显式设 `JOYNIU_AI_ALLOW_INSECURE_BASE_URL=1`）。请求体固定带 `"stream": True`，`Accept: text/event-stream`，**不发送 `max_output_tokens`**（注释说明：不让 JoyNiu 用应用层上限截断高推理模型的输出）。默认 `JOYNIU_AI_TIMEOUT_SECONDS=600`。

**旧配方聊天（`/api/v1/ai/conversation`、`/ai/chat`）走这条 relay，不走 codex。** README 明确写了"旧配方聊天仍使用原中转站配置"。所以即使服务器 CAD 全用 codex，通用对话那部分的 60 秒墙依然在。

## 5. 一次 `/cad-agent/run` 服务端全流程

### 5.1 接口层（`apps/api/app/cad_agent_api.py`）

`POST /api/v1/cad-agent/run`，multipart 表单：`message`、`modelState`、`history`、`files[]`、`requestId`。

1. `owner_for(request, authorization)` 取归属人。
2. 尺寸门禁：`message ≤ 16000` 字符、`modelState ≤ 750000`、`history ≤ 100000`，`files ≤ 4`。
3. 每份文件按后缀白名单校验（`.pdf .dxf .dwg .png .jpg .jpeg .webp .gif .bmp`），读入时只读 `MAX_FILE_BYTES + 1` 字节来判超限，落地到 `store.directory(run_id)/source-<n><suffix>`，并记 SHA-256。
4. 若是"在原图上继续改"（带 `parent runId` 且本次无新文件）：从**服务端**持久存储恢复附件全文、完整工具状态和计划，绝不信客户端回传的 trace 或"已通过几何检查"的声明。
5. `registry.claim(...)` 以 `requestId` 做幂等；重复提交返回同一身份而不是再跑一遍；已取消的直接返回 `cancelled`。
6. `register_billing_attempt` + `check_billing_provider`：计费准入在**把任务送入队列之前**完成，并把本次任务实际选用的 provider 写死，之后配置变化不会回头改写这一单。
7. `RunCallContext` 拿到 `admission_check` 和 `provider_check` 两个回调——运行中还会再审。
8. 建 `asyncio.Queue`，后台线程跑建模，SSE 把 `progress` 推回浏览器（`loop.call_soon_threadsafe`）。
9. 初始记录状态 `running`，`drawingReview.status = "unverified"`、`humanConfirmed: false`。

### 5.2 计费包装（`apps/api/app/metered_cad_provider.py`）

`instrument_runner(runner, context)` 把 runner 的每次 provider 调用包成 `MeteredCadProvider`，用途有两层：按真实 token 计数记账；在每个操作前后复查准入（余额/策略在长任务中途被改也能中途叫停）。`CadOperationCancelled` 用于把取消传进去。

### 5.3 读图（`apps/api/app/cad_source_reader.py`）

`CadSourceReader(provider_call=...)`——**读图复用同一个 provider**，服务器上就是 codex，不是另一条通道。

- 窗口：`JOYNIU_CAD_READING_TIMEOUT_SECONDS` 默认 300 秒，且受两道夹逼——不超过整轮预算的 `READING_BUDGET_SHARE = 0.5`，也不超过扣掉建模收尾预留后的剩余时间。
- 推理档：`_reading_effort()` 优先 `JOYNIU_CAD_SOURCE_REASONING_EFFORT`，否则"全局是 low 就 low，否则 medium"。读图刻意比建模低一档。
- 分片：按实际墨迹和留白把每张栅格图切最多 **4 个内容区域**，最多 4 个请求并行，共享同一个读图窗口；没有可靠分区就整图读。区域只是导航范围，不被当成已识别的投影视图。
- 失败策略：**单个区域瞬态失败，只在剩余预算内重试该区域一次，其他成功区域不重读**；认证/权限/额度/上下文这类永久错误不重试。但——**任一区域最终未完成，整图仍报告失败**。这是我上一轮说的"最直接的减损改动"要动的那条线，README 里写得很死。
- 双读（产品的一步，不是实验）：默认对同一原图做第二次独立转录，逐项比对。一致→记为稳定；位置相邻但数值不同→合并成一条"该处尺寸两次独立读数不一致：A 或 B"，两个候选都留档，程序不替人选。只要还有未确认冲突，服务端就拒绝确认交付。人逐项点选后走 `POST /cad-agent/runs/{runId}/crosscheck`，确认值会回灌，并自动发起一轮建模用确认值更新参数。`JOYNIU_CAD_SOURCE_CROSSCHECK=0` 可关（关掉就不产生一致性结论，也不阻断确认）。窗口分配保证第二遍至少 25 秒，不够就标"未完成"，不冒充一致。
- 复用：原图 SHA-256 + 预处理图 SHA-256 + 读图器版本三者都一致才复用候选转录。

### 5.4 建模循环（`apps/api/app/cad_agent.py`）

`CadAgentService.run(...)`，`max_turns` 上限 20（生产接口传 20，默认 8），整轮预算 `JOYNIU_CAD_AGENT_TIMEOUT_SECONDS` 默认 1200 秒。

模型只能通过工具动作推进，动作集合固定：`inspect_source`、`record_observations`、`edit_plan`、`execute_plan`、`ask_user`、`finish`。其中只有 `execute_plan` / `edit_plan` / `ask_user` 会改计划。

- `edit_plan`：先只存 1–3 个特征的**第一份**可执行草稿，之后小批量扩；每批 features + removeFeatures ≤ 12，总数 ≤ 12；每次改动服务端都跑一次真实 OCCT 构造检查（`draftInspection`），失败的先修再加——这是"进度能扛住后续超时"的设计。
- `execute_plan`：省略 `plan` 就执行当前已存草稿。执行交给**隔离子进程**里的 `execute_cad_plan`（`cad_executor.py`），模型无法自称几何结果。
- `finish`：要求当前有成功的执行、独立检查通过、且在**后续回合**里做过实际投影与源轮廓的视觉比对。有效的实体不等于图纸对得上。
- 推理档：首份计划前默认 `medium`（`JOYNIU_CAD_INITIAL_REASONING_EFFORT`），之后用原模型配置。
- 时间切分（`JOYNIU_CAD_PLANNER_TIMEOUT_SECONDS` 默认 180 秒、允许 30–180；`JOYNIU_CAD_FINISH_RESERVE_SECONDS` 默认 120 秒、允许 0–180）：为执行与复核预留时间，这些参数**不会延长整轮期限**。

### 5.5 独立复核

两条互不替代的证据线：

1. **独立模型复核**：服务端另起一次调用，只给原图和实际投影，**不给规划者的计划和结论**。它返回 `consistent` 或列出差异。自报的 `consistent` 不能覆盖未解决的独立差异。
2. **像素配准比对（`projectionComparison`）**：把源图像素与执行后的真实轮廓配准后测量，输出具体残差区域和对比图。注意 README 的措辞：**配准不确定既不等于不一致，也不等于一致**，不能拿来当通过证明。

真正的差异必须对应真实的构造改动再执行一次；不允许靠重复 `finish` 或改特征名把不一致糊过去。

### 5.6 交付与确认

- 状态可达 `ready` / `review_required`；`review_required` 是正常结果，不是失败。
- 人工确认是**产品上的一个按钮**，不是让模型自称通过：`POST /cad-agent/confirm`。
- 原图、计划、每一步修订、计费记录都落 `/data/cad-agent` 与 SQLite，历史绑定当时实际使用的引擎与模型。

## 6. 时间预算怎么分配（默认 1200 秒）

```
整轮预算 1200s
├─ 读图窗口 300s（= min(0.5×1200, 剩余)，即 300）
│   ├─ 第一遍 ≈ 186s（FIRST_PASS_SHARE）
│   └─ 第二遍 ≥ 25s（至少，不够就标未完成）
└─ 建模 + 执行 + 复核 ≈ 900s
    ├─ 单次规划动作上限 180s
    └─ 收尾预留 120s
```

Nginx 的 1300 秒压在最外层，保证代理不会比应用先断。

## 7. 服务器上的其它覆盖层

除 `compose.codex.yaml`，`deploy/` 下还有几层可选叠加，按需 `COMPOSE_FILE` 组合：

- `compose.operations.yaml`：`JOYNIU_OPERATIONS_DIR: /data/operations`，并把 `/var/lib/joyniu-cad-operations` 只读挂进来；借 `./data:/data` 提供宿主机/容器共享的准入锁。
- `compose.commercial.yaml`：关公开注册、关计费、关在线支付、关退款、关 legacy 文件令牌（`JOYNIU_CAD_ALLOW_LEGACY_FILE_TOKENS: "false"`）。
- `compose.currentcad.yaml`：镜像标签用必填变量（`${...:?}`）钉死，防止候选版本覆盖已发布标签。

服务器根 `.env` 里持久化的 `COMPOSE_FILE=compose.yaml:deploy/compose.codex.yaml` 决定了常规 `docker compose up -d` 之后仍是 codex 引擎——这是防止"某次更新悄悄退回中转"的关键一行。

## 8. 我目前无法从仓库确认的部分（需要登录服务器核对）

这些我不猜：

1. 服务器当前**实际**运行的是哪套 `COMPOSE_FILE` 组合、`JOYNIU_CAD_PROVIDER` 当前值。用 `docker compose exec -T api env | grep JOYNIU_CAD_PROVIDER` 和 `docker compose ps` 可查。
2. 11-20 官网网关切换之后，CAD 容器是否仍是 09-13 那批镜像（记录说容器 ID、镜像、启动时间均未变，但那是 11-20 时点）。
3. `codex login status` 现在是否仍为 `Logged in using ChatGPT`（CLI 会刷新登录态，也可能过期）。
4. `/api/v1/ai/status` 现在实际返回的 `cadProvider`、`model`、`configured`、`binaryAvailable`、`proxyConfigured`。
5. `cad-egress` 的 Mihomo 节点是否仍可用（订阅节点会失效或换 IP）。

第 4 项一条命令就能验，且不调用 AI：

```sh
python3 deploy/verify.py --base-url http://127.0.0.1 \
  --expected-cad-provider codex --expected-cad-model gpt-6-astra
```

## 9. 因此，超时问题的正确问法

- **本机 / 旧配方聊天**：走 gptx 中转，60 秒墙是真实存在的，成因在中转的反向代理读超时（我们自己的 Nginx 是 1300s，客户端 600s，都不是它）。
- **服务器 CAD**：走 codex 子进程，不经过中转，那面墙不该存在。若生产仍有超时，成因更可能是：整轮 1200 秒预算耗尽（读图 + 建模回合累积）、Codex 额度或速率限制、`cad-egress` 节点不可用、或 CLI 登录过期。这几项的报错形态和 60 秒 `RemoteDisconnected` 完全不同，值得用 `docker compose logs --tail 200 api` 里的 `errorCategory` 对一下。

先确认第 3、4 项的实际值，再谈要不要动代码。
