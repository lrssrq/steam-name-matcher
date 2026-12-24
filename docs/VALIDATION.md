# 验证记录

验证日期：2026-12-24（Asia/Shanghai）。版本：`1.0.0-rc.23`（schema 5，两阶段目录）。
所有命令在统一仓库运行，数据库测试使用临时目录；没有使用生产库或线上配置。

## 已执行并通过

| 检查 | 结果 |
|---|---|
| 后端 `pytest` | 151 passed |
| 后端与测试 `pyflakes` | 通过 |
| 前端 `npm test`（Vitest + Testing Library） | 49 passed，7 个测试文件 |
| 前端 `npm run typecheck` | 通过 |
| 前端 `npm run lint` | 通过（0 error / 0 warning） |
| 前端 `npm run build` | 通过，Next.js 16.2.6 production/standalone 构建 |
| 本地真实进程 HTTP 冒烟 | 10/10 通过 |
| GitHub Actions 镜像构建 | 通过：rc.21 run 51500098323；rc.22 Release run 51504977376；rc.23 Release run 51509539588（均为 release 事件），backend/web 两个 job 成功；`latest` 与 `v1.0.0-rc.23` 的 GHCR 标签可读 |
| `python -m pics_status` 状态输出 | 通过（基础目录、补全计数、冷却与同步分区） |
| 280,000 应用 PICS 局部失败恢复场景 | 通过（见下） |

## rc.15 核心验收场景

`tests/test_pics_recovery.py::test_280k_base_survives_pics_limit_and_recovers`：

- GetAppList 基础目录先完整写入 280,000 个应用并开放搜索；
- 前 50,000 个应用的 PICS 批次正常完成；
- 后续 500 应用批次全部返回空 buffer：有效比例 0%，进入 5 分钟冷却；
- 失败批次不修改应用状态，不写 `pending_products`，不把剩余应用标为不可用；
- 搜索 `/ready` 始终可用，PICS 补全未标记完成；
- 新建的 guard 从数据库读取剩余冷却时间，重启后继续冷却；
- 冷却到期后以 20 个已成功样本探测，恢复为 RECOVERING 并按 50% 速率继续；
- Steam 恢复后剩余 230,000 个应用完成补全，最终状态与 `apps`/FTS 计数一致。

## 新增/更新的测试覆盖

- `test_catalog_bootstrap.py`：GetAppList 全量验证后发布基础目录、保留 store_name、
  空名称 AppID、FTS 就绪与 `/ready`，不依赖 PICS。
- `test_catalog_refresh.py`：GetAppList 增量刷新新增 pending 应用、保留 PICS 名称和
  本地化名、不删除暂时缺席的旧应用、失败时保持旧基础目录。
- `test_pics_enrichment.py`：PICS 名称优先级、本地化名、`unavailable`/`retry` 状态、
  不覆盖 store_name、按数据库 `pics_status` 而非数字进度恢复，以及默认产品批次
  loader 的 `(client, app_ids)` 参数顺序回归（避免 worker 把 client 当作 AppID 列表）。
- `test_pics_rate_limit.py`：100/200/500/1000 AppID 的 2/4/10/20 秒间隔、最小间隔、
  `.pics_next_allowed_at` 持久化、重启/重连不借出突发额度、补偿重试共用限速器。
- `test_pics_quality.py`：90%/50%/10% 质量阈值、小批次不触发系统性冷却、探测样本
  单独判定。
- `test_pics_cooldown.py`：5→10→20→30 分钟递增退避与上限、冷却持久化、探测成功后
  RECOVERING、连续 3 个健康批次回到 NORMAL、探测失败加倍冷却。
- `test_pics_diagnostics.py`：raw PICS 分类（valid/unknown/missing_token/empty_buffer/
  metadata_only/no_common/no_name/malformed_vdf/omitted/http_eligible）、统计字段、
  样本上限与敏感字段/原始 buffer 不落盘。
- `test_pics_scheduler.py`：恢复探测最高优先、首次 `pending` 补全未完成时不进入
  增量、补全完成后才追平持续变更窗口、增量窗口完成后同 tick 可处理补偿批次、
  冷却期间不发起产品查询且搜索保持 ready。
- `test_pics_recovery.py`：上述 280,000 应用局部失败、断点、冷却重启和自动恢复。
- `test_incremental_sync.py`：Steam 变更号持续前进时固定当前增量窗口、每个 AppID
  完成后才推进基线；增量新应用即使暂时 `unavailable`/`retry` 也保持 FTS 行计数
  一致，且 FTS 可修复时不重建基础目录、不丢失 PICS 状态。
- `test_readiness.py`：基础目录/搜索就绪与 PICS 补全/冷却解耦、空目录/FTS 缺失
  fail-closed、`/ready` 只返回安全的 PICS 进度供前端提示、`python -m pics_status`
  部分进度和冷却输出。
- `test_db.py`：schema 5、新表/索引、格式拒绝且不改旧文件、名称优先级、FTS 重建、
  pending 退避与状态、事务回滚。
- `test_worker.py`：worker 仅靠基础目录即可 bootstrap 就绪；基础目录失败不标记
  ready；不兼容数据库退出码 2 且原文件不变。
- 保留的 `test_steam_client.py`、`test_rc4_edges.py` 覆盖 WebSocket TLS、分片、
  Ping/Pong、超时、代理（socks5/socks5h、ALL_PROXY 隔离、HTTPS 代理拒绝）。
- 保留的 `test_matching.py`、`test_api.py`、`test_contract.py`、
  `test_deploy_config.py`、`test_backup_concurrent_publish.py` 覆盖匹配语义、API
  契约、部署静态检查、GHCR 发布工作流触发/权限/镜像名、Compose 镜像变量和在线备份。
- 前端 `game-matcher.test.tsx` 与 `api-routes.test.ts`：PICS 补全中显示
  “正在准备本地化名字/可先搜索英文名或商店默认名称”提示与进度；`/api/catalog-status`
  代理只暴露安全计数，未就绪时隐藏提示。布局测试覆盖视口高度根容器、桌面左右分栏、
  结果窗口 `flex-1/min-h-0/overflow-y-auto` 内部滚动和 BBCode 底部面板。

## 本机无法执行、需在目标环境补验

1. **真实 Docker 引擎**：本机没有 Docker CLI/守护进程，未执行真实 Compose 构建、
   容器启动、`/data/logs` 自动创建和容器日志轮转；静态检查覆盖 Compose 服务、
   环境变量、数据卷与 `json-file` 选项，诊断测试覆盖嵌套目录自动创建。
2. **真实 Steam 全量 GetAppList/PICS**：本机没有生产 `STEAM_API_KEY`，完整分页
   和 28 万应用的服务器网络行为需在目标 Docker 环境观察；单元/集成测试用模拟
   PICS 响应覆盖限速、冷却和恢复逻辑。
3. **真实 Cloudflare Turnstile 与公网域名**：未使用生产 key；按部署步骤在服务器
   验收真实挑战、session 和域名匹配。
4. **长时间运行**：内存/连接稳定性、24 小时 GetAppList 刷新与 7 天核对需在目标
   环境观察。

## 当前边界

- 仅支持 schema 5 / `steam-name-matcher-catalog-v2` 的全新数据库；旧库直接拒绝，
  不提供迁移、修复或兼容。
- 基础目录（GetAppList）与 PICS 补全状态分离；PICS 未完成或冷却时 `/ready` 仍为
  200，页面可搜索基础目录。
- 所有 PICS 产品查询（补全、增量、补偿、定期核对）共享同一持久化限速与冷却保护。
- rc.16 起诊断目录由 `PICS_LOG_DIR` 指定，Compose 默认 `/data/logs`；worker 自动
  创建该目录并写入，不再需要宿主机 `./logs` 绑定、`mkdir` 或 `chown`。
- rc.19 起首次 PICS 补全完成前不再被持续到达的 Steam 增量窗口抢占；基线仍在首个
  补全批次前记录，补全完成后再追平基线以来的所有变更。
- rc.20 起前端在后台补全未完成时显示本地化名字准备提示；同一 `/ready` 响应提供
  `pics` 进度计数，基础目录/FTS 完成后 API 即可按英文或商店默认名搜索。
- rc.21 起 GitHub Actions 自动构建并发布后端/web 镜像到 GHCR；服务器部署使用
  `docker compose pull`，仍保留 `docker compose build` 本地备用路径，并已实际验证
  两个镜像标签可匿名拉取。
- rc.22 起改为发布 GitHub Release 触发镜像构建；每个 Release 只给两个镜像增加
  一个版本标签并移动 `latest`，不再追加 `sha-...` 标签。rc.22 Release 已实际
  触发成功（run 51504977376）；rc.21 遗留的 `sha-5c37bad` 标签保留，之后不再新增。
- rc.23 起桌面端为左输入/右结果分栏、BBCode 在底部，根容器使用视口高度且不产生
  页面级滚动；结果窗口随可用高度伸缩并只在内部滚动。rc.23 Release 已触发镜像
  构建成功（run 51509539588），GHCR 中 `latest` 与 `v1.0.0-rc.23` 均存在。
