# Backend — Steam Name Matcher

Flask 内部 API、SQLite/FTS 目录、匹配算法与单 worker PICS 同步。完整部署与配置见
[仓库根 README](../README.md)、[运维手册](../deploy/OPERATIONS.md) 和
[`.env.example`](../.env.example)。

## 模块

| 模块 | 职责 |
|---|---|
| `app.py` | 搜索 API、`/health`、`/ready` |
| `matching.py` | 精确/本地化/价格/模糊匹配策略 |
| `db.py` | schema 5、事务、FTS、应用状态与持久化统计 |
| `catalog.py` | GetAppList 基础目录、PICS 补全/增量/补偿/核对批次 |
| `scheduler.py` | 单 worker 优先级调度与持久 Steam 会话 |
| `steam_api.py` | IStoreService `GetAppList`（保留名称） |
| `steam_pics.py` | PICS 变更与产品请求、raw 诊断及分类 |
| `pics_guard.py` | 全局限速、质量阈值、冷却、探测与恢复 |
| `pics_diagnostics.py` | 脱敏 JSONL 诊断与摘要日志 |
| `pics_status.py` | `python -m pics_status` 只读状态命令 |
| `steam_client.py` | 仅 WebSocket 的 CM 连接、代理与登录 |
| `worker.py` | 启动基础目录然后在后台循环处理 PICS 任务 |

## 两阶段目录

1. **基础目录**：`catalog.bootstrap_base_catalog()` 获取并严格验证全部分页
   GetAppList，保存每个 AppID 的 `store_name`（名称可为空），重建 FTS 并设置
   `catalog_status=ready`、`service_ready=1`。该阶段不连接 Steam WebSocket。
2. **PICS 背景补全**：worker 逐个处理 `apps.pics_status='pending'` 批次。有效
   `pics_name` 优先，空主名回退 `store_name`；本地化名写入
   `app_localized_names`。补全完成前或冷却时基础搜索保持可用。

`apps.pics_status` 取值：`pending`、`complete`、`unavailable`、`retry`。系统性
异常批次只在 `pics_guard` 中进入 `SUSPECT`/`COOLDOWN`，不提交数据、不修改应用
状态、不生成逐应用补偿记录。个别异常才进入 `pending_products`。

## Schema 5

- `database_format=steam-name-matcher-catalog-v2`、`schema_version=5`、
  `fts_version=1`，SQLite `application_id=0x534e4d31`。
- `apps`：`store_name`、`pics_name`、最终 `name`/`name_key`、`pics_status`、
  `change_number`、`pics_checked_at`、整数 epoch `updated_at`。
- `app_localized_names` 主键 `(app_id, lang)`，外键级联删除。
- `pending_products` 仅记录逐应用补偿（尝试次数、下次重试、最近错误）。
- `state` 只保存当前目录/PICS/保护/同步所需状态，不使用旧的 `init_*` 进度或历史
  任务模式字段。

`db.init_db()` 只创建新 schema 5 或验证完全匹配的已有 schema 5；任何其他格式
直接抛出 `DatabaseFormatError`，不修改文件，不执行迁移或修复。

## 常用命令

```bash
# 仅内部 API（Compose 的 api 服务）
sh start.sh

# 唯一常驻写入者
python -u worker.py

# 只读目录/PICS/冷却/同步状态
python -m pics_status
python -m pics_status --json

# 基础目录维护（停止 worker 后使用）
python init_db.py --status
python init_db.py --refresh

# SQLite 在线备份
python backup_sqlite.py --source /data/steam_names.db --output /data/backups/catalog.db
```

`/ready` 只检查基础目录和 FTS 是否已发布，不受 PICS 补全、冷却或 Steam 连接状态
影响。`/health` 是进程存活探针。`/ready` 503 表示数据库格式/基础目录/FTS 尚未
就绪；不要手工设置 `service_ready`。

## PICS 保护与诊断

- 限速按 AppID 数量计算：
  `max(PICS_MIN_REQUEST_INTERVAL_SECONDS, app_count * 60 / (PICS_APPIDS_PER_MINUTE * rate_factor))`，
  `pics_next_allowed_at` 持久化，重启/重连不重置、不借出突发额度。
- 至少 `PICS_QUALITY_MIN_BATCH_SIZE` 的普通批次按有效名称比例分为
  HEALTHY/WARNING/SUSPECT/CRITICAL；CRITICAL 立即冷却，SUSPECT 先探测健康样本。
- 冷却 5→10→20→30 分钟封顶；到期用 `PICS_RECOVERY_PROBE_SIZE` 个已完成应用探测，
  成功后以 `PICS_RECOVERY_RATE_FACTOR` 降速，连续
  `PICS_RECOVERY_HEALTHY_BATCHES` 个健康批次回到 NORMAL；失败重新加倍冷却。
- 结构化诊断写入 `PICS_DIAGNOSTICS_FILE`（Compose 默认
  `/data/logs/pics-diagnostics.jsonl`，目录由 worker 自动创建），只包含数值统计和
  白名单样本字段，不记录
  API Key、Token、代理密码或原始 buffer。

## 测试

```powershell
Set-Location ..
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m pyflakes backend tests
```

重点测试见 `tests/test_catalog_*.py`、`tests/test_pics_*.py`、
`tests/test_readiness.py`、`tests/test_worker.py` 与 `tests/test_db.py`。
