# Backend — Flask 内部 API + 单 worker

后端统一计算价格识别、匹配类型与排序。完整架构、环境变量和部署说明见
[仓库根 README](../README.md) 与[运维手册](../deploy/OPERATIONS.md)。

> 项目名已改为 `steam-name-matcher`。持久化格式标识
> `steam-namer-matcher-catalog-v1` 为兼容已有数据而保留，不属于品牌名称；
> 当前格式卷无需重建或迁移。

## 入口

| 命令 | 用途 |
|---|---|
| `sh start.sh` | 仅 Gunicorn API；不改写数据库、不初始化、不同步。Compose 的 `api` |
| `python -u worker.py` | **唯一**的常驻写入者：格式校验、初始化、补缺、改名核对和定时同步。Compose 的 `worker` |
| `python app.py` | 本地开发用 Flask 服务器（仅监听 127.0.0.1；不初始化/不同步） |
| `python init_db.py` | 非交互维护 CLI；正常运行请停 worker 后使用 |
| `python init_db.py --reconcile [--force]` | 续跑普通核对；`--force` 从游标 0 开始一次严格强制核对 |
| `python init_db.py --changes` | 手动执行一次 PICS 变更窗口（失败不推进编号） |
| `python backup_sqlite.py --source ... --output ...` | WAL 安全在线备份 + 完整性/计数报告；每任务唯一临时文件、`os.link` 原子发布、拒绝覆盖并发备份 |

`INTERNAL_API_TOKEN` 必填且至少 32 字符；`/search`、`/search/batch`、`/app/<id>`
需要 `Authorization: Bearer ...`，`/health` 是进程存活探针，`/ready` 才表示
worker 已完成目录初始化与核对（服务就绪标志为 1，数据库为当前格式且目录/FTS
非空）。缺失 token、格式不符或目录未就绪时返回 503，不会返回空搜索结果。

## 数据库格式基线

当前版本只使用一种完整数据库格式，不做旧版数据库迁移、字段回填或在线升级。
`db.init_db()` 的行为：

- 文件不存在、零字节文件，或没有其他标识/版本（`application_id=0`,
  `user_version=0`）且没有任何表的 SQLite 空库：在一个事务内创建完整表结构与索引，写入
  `database_format=steam-namer-matcher-catalog-v1`、`schema_version=1`、
  `fts_version=1`，并设置 SQLite 文件头 `application_id=0x534e4d31`。
- 已有无表 SQLite 文件若带有其他 `application_id` 或 `user_version`，同样拒绝，
  不会覆盖其文件头。
- 当前格式：校验格式标识和 schema 版本后幂等打开；可重复调用，不重复插行。
- 其他任何已有数据库：抛出 `DatabaseFormatError`，不创建表、不修改字段、不改
  行或状态。worker 会明确记录错误并以退出码 2 停止，API `/ready` 返回
  `not_ready` 且原因 `unsupported_format`。
- SQLite 错误按 `sqlite_errorcode` 分类：只有 `SQLITE_NOTADB` 会转为格式错误；
  `SQLITE_BUSY` / `SQLITE_LOCKED` 原样抛出交由 worker 重试，`SQLITE_IOERR` /
  `SQLITE_CORRUPT` 等也原样报告，不会被误判为“不兼容格式”。

因此误挂旧开发版数据卷不会破坏原文件；确认无需保留后，应使用全新的空卷重新
初始化。SQLite WAL、事务、索引、FTS 完整性校验/重建、在线备份仍是当前格式的
正常运行能力。

## 测试与维护

```powershell
# 在仓库根
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

- 匹配策略/价格/DB 服务测试：`tests/test_matching.py`
- API 鉴权、就绪、限流边界与错误：`tests/test_api.py`
- 当前格式创建/拒绝旧库、索引、N+1 与 FTS：`tests/test_db.py`
- 同步中断/重试/改名核对：`tests/test_sync.py`
- 共享接口契约与部署静态检查：`tests/test_contract.py`、`tests/test_deploy_config.py`
- 补偿队列、重启恢复和强制刷新边界：`tests/test_sync_*.py`、`tests/test_force_*.py`、
  `tests/test_parked_boundaries.py`

## 状态键（`state` 表）

| Key | 含义 |
|---|---|
| `database_format` | 独立格式标识；只有与当前常量一致的本格式数据库才会被打开 |
| `schema_version` / `fts_version` | 当前格式版本（均为 `1`）/ 全文索引格式版本 |
| `service_ready` | worker 启动即先清 0；初始化、核对完成才置 1 |
| `init_status` / `init_progress` / `init_total` / `last_init_error` | 初始化可续跑状态与最近错误 |
| `change_number` | **已完整写入**的 PICS 变更窗口编号；失败批次不推进 |
| `last_sync_attempt_at` / `last_sync_success_at` / `last_sync_result` / `last_sync_error` | 同步可观测性；`last_sync_error` 保留失败详情，成功清空 |
| `last_sync_unavailable_ids` / `last_sync_parked_ids` | 明确不可用/无名称和已进入持久化补偿队列的 AppID（逗号分隔，最多记录 200 个） |
| `reconcile_running` / `reconcile_cursor` / `reconcile_task_key` / `reconcile_task_mode` / `reconcile_last_task_key` / `reconcile_last_task_mode` / `reconcile_last_completed_at` / `last_reconcile_error` | 当前核对任务的续跑游标、任务标识与持久化模式（`ReconcileMode.routine` 或 `.force`）、最近完成记录和时间 |

`schema_version`/`database_format` 不符会被直接拒绝；`ensure_fts()` 只根据
`fts_version` 或完整性校验结果重建 FTS 索引，不修改游戏表结构。

`pending_products` 表保存无法解释、重试后仍缺失的 AppID（尝试次数、首次/最近
尝试时间、下次重试时间、最近错误、关联 change number）。worker 每轮在正常同步
和核对之后调用 `scheduler.retry_pending_products()`，只选取已到期的记录并按
`next_attempt_at`、`last_attempt`、AppID 排序；失败项按
`PENDING_PRODUCT_RETRY_BASE_SECONDS` 指数退避。每个 AppID 独立累计尝试次数，
全部缺失 ID 各自达到 `PENDING_PRODUCT_PARK_AFTER` 后才放行游标。VDF 解析失败按
缺失重试并进入补偿队列；原始 PICS 响应的 `unknown_appids` 明确记为不可用，不进入
补偿队列。

## 调度与初始化

`_fetch_catalog_chunk(..., mode=ReconcileMode.ROUTINE)` 统一处理全量初始化、普通
名称核对及增量同步的批次：普通/未达阈值 ID 严格获取，已达到阈值的 ID 放入独立
批次尝试；已放行批次仍缺失或请求超时时只更新退避并返回 deferred，保留旧数据与
补偿记录。`ReconcileMode.FORCE` 不使用该隔离，任何缺失都会失败。所有核对入口都
只接受 `ReconcileMode`，不再通过布尔 `force` / `allow_parked` / 任务键前缀推断
策略。

首次 `worker.bootstrap()` 会先调用 `db.init_db()` 校验/建立格式，然后清
`service_ready`、检查 FTS，并在 `GetAppList` 前执行
`scheduler.capture_change_baseline()` 保存 PICS 基线。初始化完成并处理到期核对
后，就绪前执行一次 `check_changelist()` 追赶基线之后的变更；初始化、首次核对
或强制任务中断后都使用当前格式的持久游标续跑。首次初始化后由正常间隔调度核对，
不会在刚拉完名称后立刻重复全量拉取：完整成功时以 `db.set_states()` 原子写入
`reconcile_last_task_key=standard`、`reconcile_last_task_mode=routine` 与完成
时间；如果存在 `reconcile_running=1` 的未完成任务，则不覆盖该状态，继续按原
任务恢复。

Steam 的 `force_full_update` / `force_full_app_update` 会创建
`reconcile_task_key=force:<target>`、`reconcile_task_mode=force` 的任务，并让
补缺初始化与名称核对都使用 `ReconcileMode.FORCE`。核对任务创建、完成、强制升级
以及同步成功状态通过 `db.set_states()` 在单个 SQLite 事务内提交。恢复任务时只
读取持久化的合法模式；模式缺失、非法或与任务标识不一致会报告错误并从游标 0
重新核对。游标必须是非负且在 SQLite 整数范围内的十进制整数；非法游标会记录
错误并丢弃任务状态，从游标 0 重新核对。完成记录只有在任务键和模式都一致时才
复用。所有成功写入路径都通过
`upsert_apps(..., clear_pending_ids=...)` 与补偿记录清理同事务提交；空目录始终
禁止就绪。
