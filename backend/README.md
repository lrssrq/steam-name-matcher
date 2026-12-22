# Backend — Flask 内部 API + 单 worker

后端统一计算价格识别、匹配类型与排序。完整
架构、环境变量和部署说明见[仓库根 README](../README.md) 与
[运维手册](../deploy/OPERATIONS.md)。

## 入口

| 命令 | 用途 |
|---|---|
| `sh start.sh` | 仅 Gunicorn API；不做迁移/初始化/同步。Compose 的 `api` |
| `python -u worker.py` | **唯一**的迁移、初始化、补缺、改名核对和定时同步进程。Compose 的 `worker` |
| `python app.py` | 本地开发用 Flask 服务器（仅监听 127.0.0.1；不迁移/不同步） |
| `python init_db.py` | 非交互维护 CLI；正常运行请停 worker 后使用 |
| `python init_db.py --reconcile [--force]` | 续跑/强制执行全量改名核对（按 `reconcile_cursor`） |
| `python init_db.py --changes` | 手动执行一次 PICS 变更窗口（失败不推进编号） |
| `python backup_sqlite.py --source ... --output ...` | WAL 安全在线备份 + 完整性/计数报告 |
| `python scheduler_daemon.py` | 兼容旧部署脚本，内部直接委托 `worker.main()`，不要与 `worker.py` 同时运行 |

`INTERNAL_API_TOKEN` 必填且至少 32 字符；`/search`、`/search/batch`、`/app/<id>`
需要 `Authorization: Bearer ...`，`/health` 是进程存活探针，`/ready` 才表示
worker 已完成迁移/初始化/核对（`service_ready=1` 且 schema 正确）。缺失 token
或目录未就绪时返回 503，不会返回空搜索结果。

## 环境变量

见[根 `.env.example`](../.env.example)。Compose 对 API 与 worker 显式设置
`DATABASE=/data/steam_names.db`。本地开发至少设置 `DATABASE`、
`INTERNAL_API_TOKEN`；worker 还需要 Steam 网络（可选 `STEAM_API_KEY`、
`USE_PROXY`/`HTTP_PROXY`），自己设置 `CHUNK_SIZE`、重试参数与同步间隔。

## 测试与维护

```powershell
# 在仓库根
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

- 匹配策略/价格/DB 服务测试：`tests/test_matching.py`
- API 鉴权、就绪、限流边界与错误：`tests/test_api.py`
- 迁移、索引、N+1 与 FTS：`tests/test_db.py`
- 同步中断/重试/改名核对：`tests/test_sync.py`
- 共享接口契约与部署静态检查：`tests/test_contract.py`、`tests/test_deploy_config.py`
- 只读快照旧版/新版性能对比：`tests/benchmarks/compare_search.py`

## 状态键（`state` 表）

| Key | 含义 |
|---|---|
| `schema_version` / `fts_version` | 兼容迁移版本 / 全文索引格式版本 |
| `service_ready` | worker 启动即先清 0；迁移、初始化、核对完成才置 1 |
| `init_status` / `init_progress` / `init_total` / `last_init_error` | 初始化可续跑状态与最近错误 |
| `change_number` | **已完整写入**的 PICS 变更窗口编号；失败批次不推进 |
| `last_sync_attempt_at` / `last_sync_success_at` / `last_sync_result` / `last_sync_error` | 同步可观测性；`last_sync_error` 保留失败详情，成功清空 |
| `last_sync_unavailable_ids` / `last_sync_parked_ids` | 明确不可用/无名称和已进入持久化补偿队列的 AppID（逗号分隔，最多记录 200 个） |
| `reconcile_running` / `reconcile_cursor` / `reconcile_required` / `reconcile_task_key` / `reconcile_task_mode` / `reconcile_last_task_key` / `reconcile_last_task_mode` / `reconcile_last_completed_at` / `last_reconcile_error` | 全量改名核对的续跑游标、任务标识、持久化严格模式（`force`/`routine`）与时间；新的强制刷新任务不复用旧任务的游标，同一任务失败重试才续跑，恢复时由持久化模式而不是本次调用参数决定严格性 |

`pending_products` 表保存无法解释、重试后仍缺失的 AppID（尝试次数、首次/最近
尝试时间、下次重试时间、退避、最近错误、关联 change number）。worker 每轮在
正常同步和核对之后调用 `scheduler.retry_pending_products()`，只选取已到期的
记录并按 `next_attempt_at`、`last_attempt`、AppID 排序；失败项按
`PENDING_PRODUCT_RETRY_BASE_SECONDS` 指数退避，避免队首饿死后续记录。每个 AppID
独立累计尝试次数，全部缺失 ID 各自达到 `PENDING_PRODUCT_PARK_AFTER` 后才放行
游标，避免一个 ID 的失败次数把其它 ID 提前带入补偿。VDF 解析失败的条目按缺失
重试并进入补偿队列，不会标成不可用。PICS 的
`force_full_update` / `force_full_app_update` 会触发全量应用列表刷新与既有名称
核对，成功后才推进 `change_number`。原始 PICS 产品响应中的 `unknown_appids`
会作为明确不可用项记录，不进入补偿队列。

首次 `worker.bootstrap()` 会在 `GetAppList` 前执行
`scheduler.capture_change_baseline()`：若 `change_number` 为空，则先持久化当前
PICS 变更编号，初始化中断后不会覆盖；全量初始化与核对完成后，就绪前会先执行
一次 `check_changelist()`，从保存的基线追赶初始化期间发生的变更。整批超时等
请求异常也会更新补偿记录的退避，游戏数据写入与对应 `pending_products` 清理在
同一个 `upsert_apps(..., clear_pending_ids=...)` 事务内完成。

`_fetch_catalog_chunk()` 统一处理全量初始化、普通定期名称核对及增量同步的
批次：先严格获取未达到阈值的普通 ID，再把 `attempts >=
PENDING_PRODUCT_PARK_AFTER` 的已放行 ID 放入独立批次尝试。已放行批次仍缺失或
`SteamRequestError` 超时时，只累计尝试次数、设置退避并返回 deferred，保留原
数据与补偿记录，其余普通游戏照常写入和推进；`allow_parked=False`（Steam 强制
全量刷新）保持完整性的严格要求。未达到阈值的缺失 ID 仍严格抛出异常；初始化、
名称核对、增量同步和补偿重试中所有成功写入路径都传入 `clear_pending_ids`，
与游戏数据同事务提交。最终仍检查数据库至少有一个可搜索 App，空目录不会置为
就绪。

`_perform_force_refresh()` 调用 `initialize_catalog(..., allow_parked=False)`，
因此强制刷新在补缺阶段也不会跳过已放行但仍未入库的 ID；第二阶段的任务模式
持久化为 `reconcile_task_mode=force`。普通 `reconcile_catalog()` 恢复这个未完成
任务时沿用持久化的 force 模式并继续严格校验。只有两个阶段都完整成功，才写入
`reconcile_last_task_key` 并允许 `check_changelist()` 推进变更编号。

完成记录只有在 `reconcile_last_task_mode` 与强制任务类型一致时才可复用；旧版
没有模式或模式为 `routine` 的 `force:*` 完成记录会被忽略并严格重验。任务编号
以 `force:` 开头时，即使旧状态中的模式缺失或为 `routine`，恢复时也强制采用
严格模式。`db.set_states()` 是状态事务入口：核对任务创建/模式升级/完成，以及
基线与每次同步成功时的 `change_number`、成功时间、结果和错误字段均通过它在
单个 SQLite 事务内提交。
