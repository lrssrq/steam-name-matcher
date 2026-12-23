# 运维手册：部署、备份、升级与回滚

> 适用版本：统一仓库 `main` 的当前数据库格式基线（Compose 项目名
> `steam-name-matcher`）。本版本只接受全新的当前格式数据库，不自动迁移旧开发版
> 数据库或数据卷。本手册不要求删除任何旧数据；确认旧数据无需保留后，请为当前
> 格式使用新的空卷。

## 0. 运行拓扑与安全边界

`compose.yaml` 只有三个服务：

| 服务 | 入口 | 持久卷 | 说明 |
|---|---|---|---|
| `worker` | `python -u worker.py` | `catalog-data:/data` | **唯一写入者**：格式校验、初始化、补缺、改名核对、PICS 增量同步 |
| `api` | `sh start.sh` → Gunicorn | `catalog-data:/data` | Flask 内部 API，`expose: 5000`，**没有 `ports`** |
| `web` | 独立 Node 镜像，Next.js standalone | 无 | 唯一发布到主机的服务：`127.0.0.1:${WEB_PORT}` |

- API 与 worker 共用 `/data/steam_names.db`（DATABASE 在 Compose 中固定）。
  API 不改写数据库、不初始化，也不启动 scheduler。
- worker 是唯一常驻写入进程，**不要扩容为多副本**，也不要同时运行手工维护命令。
- `web` 等待 `api` 的 `/ready`；worker 初始化、FTS 校验或名称核对未完成时 API 返回
  503 `not_ready`，网页不会对外开放搜索。
- 公网只经过 HTTPS 反向代理 → `127.0.0.1:${WEB_PORT}`（Next.js）。Next.js 用
  `INTERNAL_API_TOKEN` 在 Compose 网络内调用 `http://api:5000`。不要把 Python
  5000 发布到公网，也不要让反代直接指向 Python。
- `TURNSTILE_EXPECTED_HOSTNAME`、会话密钥、Turnstile 密钥、内部 token 缺失或
  无效时，公开搜索路由返回 503 `not_configured`，是预期的 fail-closed 行为。

默认项目名的卷名是 `steam-name-matcher_catalog-data`（以 `docker volume ls` 与
`docker compose config` 为准）。使用 `-p snm-rehearsal` 时卷名随之变化。

## 1. 数据库格式边界

当前格式由以下独立标识定义：

- SQLite 文件头 `PRAGMA application_id = 0x534e4d31`（`SNM1`）。
- `state.database_format = steam-namer-matcher-catalog-v1`（持久化格式标识；
  项目改名后刻意保留旧值，以兼容已有当前格式数据卷）。
- `state.schema_version = 1`、`state.fts_version = 1`。

`worker` 启动时：

- **文件不存在、零字节文件，或没有其他 application_id/user_version 且无表的
  SQLite 空库** → 在一个事务中创建完整表、索引和独立格式标识；带其他应用标识
  或版本信息的无表文件同样按不兼容格式拒绝。
- **当前格式** → 幂等加载，可重复启动。
- **任何旧格式/不匹配格式** → `db.init_db()` 抛出 `DatabaseFormatError`，worker
  记录 `Unsupported catalog database format` 并以退出码 2 停止；不建新表、不回填
  字段、不改游戏行或状态，也不会删除文件。API `/ready` 返回 `not_ready`
  （`reason=unsupported_format`）。

因此不要尝试把旧开发版数据库/旧卷直接接到当前服务。若旧数据无需保留，可为当前
格式创建新的空卷后重新从 Steam 初始化；若要留档，先做在线备份并把旧文件/卷移出
当前挂载路径。备份只在当前格式内用于恢复，旧格式备份不能直接挂载。

## 2. 上线前确认

1. 记录当前仓库提交并确认工作区干净：`git status --short --branch`。
2. 准备 Docker Engine 24+、Compose v2、正式域名与 TLS 证书；反向代理示例见
   `deploy/nginx/steam-name-matcher.conf`，应放在 Nginx 的 `http {}` 上下文。
3. Cloudflare Turnstile：为正式主机名创建 widget，记录 site key / secret key；
   `TURNSTILE_EXPECTED_HOSTNAME` 必须是 siteverify 返回的裸主机名。预发布环境使用
   独立配置。
4. 磁盘至少容纳当前 SQLite + WAL + 一份备份 + Docker 镜像与缓存；检查 `df -h`、
   `docker system df`。
5. 准备未提交的 `.env`：两个独立高熵值 `SESSION_SECRET`、`INTERNAL_API_TOKEN`
   可用 `openssl rand -hex 32` 生成；Turnstile site/secret 必填。首次初始化的
   `GetAppList` 请求还需要 `STEAM_API_KEY`。检查反代会覆盖 `X-Real-IP $remote_addr`，
   不向应用透传客户端伪造头。

## 3. 首次启动与隔离演练

建议先在独立项目/端口/测试域名和独立 Turnstile widget 上演练：

```bash
cd /srv/steam-name-matcher
cp .env.example .env
chmod 600 .env
# 填好 6 个必填值：Turnstile site/secret、hostname、SESSION_SECRET、
# INTERNAL_API_TOKEN、首次初始化所需的 STEAM_API_KEY
docker compose config --quiet
docker compose build --pull
docker compose up -d worker
docker compose logs -f --tail=100 worker
```

首次初始化会拉取完整 Steam 应用目录，可能耗时较长；日志出现
`Catalog initialization progress`，最后出现 `Worker bootstrap complete`。在另一个
终端确认 worker 与就绪状态：

```bash
docker compose ps
docker compose exec -T worker python -c "import db; print(db.readiness())"
```

看到 `(True, 'ready')` 后启动其余服务：

```bash
docker compose up -d api web
docker compose ps
curl -sS http://127.0.0.1:3000/api/session
```

`/api/session` 应返回 `"configured": true`、`"verified": false`，并包含 Turnstile
`siteKey` 与限制值。`web` 会等待 `api` 的 `/ready`；503 `not_ready` 表示 worker
尚未完成初始化/核对，是预期保护。

## 4. 在线备份与恢复

不要对正在写入的 SQLite 文件做普通 `cp`；使用 SQLite backup API（worker 镜像内
的 `backend/backup_sqlite.py`）。第一段放在带 `set -euo pipefail` 的子 shell 中：
创建备份、复制、非空检查或 SHA-256 任一失败都会立即以非零状态退出，不会继续
执行后续命令：

```bash
(
  set -euo pipefail

  mkdir -p /srv/backups
  BACKUP="steam_names-$(date +%F-%H%M%S).db"
  HOST_FILE="/srv/backups/$BACKUP"
  CONTAINER_FILE="/data/backups/$BACKUP"
  HOST_TMP=""

  cleanup() {
    if [[ -n "$HOST_TMP" && -f "$HOST_TMP" ]]; then
      rm -f -- "$HOST_TMP"
    fi
  }
  trap cleanup EXIT

  docker compose exec -T worker mkdir -p /data/backups

  docker compose exec -T worker python backup_sqlite.py \
    --source /data/steam_names.db \
    --output "$CONTAINER_FILE"

  # 先在宿主机同目录创建本任务唯一的临时文件；用硬链接原子发布，目标已存在即失败
  HOST_TMP=$(mktemp "/srv/backups/.${BACKUP}.XXXXXX")
  docker compose cp "worker:$CONTAINER_FILE" "$HOST_TMP"

  test -s "$HOST_TMP"

  HOST_SHA=$(sha256sum "$HOST_TMP" | awk '{print $1}')
  CONTAINER_SHA=$(
    docker compose exec -T worker sha256sum "$CONTAINER_FILE" | awk '{print $1}'
  )

  if [[ -z "$HOST_SHA" || "$HOST_SHA" != "$CONTAINER_SHA" ]]; then
    echo "备份校验失败，保留容器内备份: $CONTAINER_FILE" >&2
    exit 1
  fi

  ln -T -- "$HOST_TMP" "$HOST_FILE"
  echo "备份校验成功: $HOST_FILE (sha256=$HOST_SHA)"
)
```

备份脚本为每个任务创建唯一的临时文件，`PRAGMA integrity_check` 通过后用
`os.link()` 原子发布，目标已存在时失败，不会覆盖其他任务的备份；失败时只清理
本任务创建的临时路径。宿主机复制阶段也在同目录使用唯一临时文件，校验通过后
用 `ln -T --` 原子发布，已有同名文件或目录都会让第一段失败并保留原对象。JSON 报告包含
`apps`、`localized_names`、`schema_version`、`fts_version`、
`change_number`、`init_progress`、`reconcile_last_completed_at`。把报告与备份一起
存档，并复制到另一台机器或对象存储；不要只留在 Docker 卷内。可用 cron/systemd
timer 定时执行。第一段返回非零时必须保留容器内临时备份并先排查，不得执行删除。

只有确认宿主机文件已经复制到异地/对象存储并归档成功后，才单独执行下面的清理；
把 `BACKUP` 替换为第一段输出的精确文件名（变量不会跨 shell 保留）：

```bash
cd /srv/steam-name-matcher
BACKUP="steam_names-YYYY-MM-DD-HHMMSS.db"   # 替换为已校验备份的精确文件名
docker compose exec -T worker rm "/data/backups/$BACKUP"
```

恢复时必须先停写（`docker compose stop worker`），保留失败卷，使用独立的新卷/项目
导入经过校验的**当前格式**备份；不要覆盖正在运行的数据库或直接复制 WAL 文件。
确认恢复后计数、`PRAGMA integrity_check` 和 `db.readiness()` 一致，再启动 worker
和切换入口。旧格式备份没有可用的本地迁移路径。

## 5. 核对数量、进度与状态

worker 日志会报告初始化进度、核对结果与 `last_sync_error`。以下命令输出当前状态：

```bash
docker compose exec -T worker python - <<'PY'
import json
import db
conn = db.get_conn(readonly=True)
state = {
    "database_format": db.get_state("database_format", conn),
    "schema_version": db.get_state("schema_version", conn),
    "fts_version": db.get_state("fts_version", conn),
    "change_number": db.get_state("change_number", conn),
    "init_status": db.get_state("init_status", conn),
    "init_progress": db.get_state("init_progress", conn),
    "last_sync_success_at": db.get_state("last_sync_success_at", conn),
    "last_sync_result": db.get_state("last_sync_result", conn),
    "last_sync_error": db.get_state("last_sync_error", conn),
    "last_sync_unavailable_ids": db.get_state("last_sync_unavailable_ids", conn),
    "last_sync_parked_ids": db.get_state("last_sync_parked_ids", conn),
    "reconcile_last_task_key": db.get_state("reconcile_last_task_key", conn),
    "reconcile_last_task_mode": db.get_state("reconcile_last_task_mode", conn),
    "reconcile_last_completed_at": db.get_state("reconcile_last_completed_at", conn),
    "last_reconcile_error": db.get_state("last_reconcile_error", conn),
}
print(json.dumps({
    "ready": db.readiness(),
    "apps": conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0],
    "localized_names": conn.execute("SELECT COUNT(*) FROM app_localized_names").fetchone()[0],
    "fts_rows": conn.execute("SELECT COUNT(*) FROM apps_fts").fetchone()[0],
    "pending_products": conn.execute("SELECT COUNT(*) FROM pending_products").fetchone()[0],
    "state": state,
}, ensure_ascii=False, indent=2))
PY
```

预期：`ready == [True, "ready"]`、`database_format ==
"steam-namer-matcher-catalog-v1"`、`schema_version == "1"`、`fts_version == "1"`；
应用数/本地化名称数随同步合理增长；`init_status == "complete"`；
`reconcile_last_completed_at` 已写入；`last_sync_error` 为空。`pending_products`
通常为 0；偶发异常响应的长期缺失补偿项会保留在此并在后续循环按退避重试。

## 6. 真实流程验收

通过测试域名的 HTTPS 入口打开网页，完成真实 Turnstile：

1. 输入 `Portal 2`、`Portal 2 15`、`Portal 2 15r`，勾选“去价格”并搜索：三行应为
   绿色“精确”，App ID 为 `620`，后两行分别显示价格 `15`、`15r`。输入
   `Cyberpunk 2077`：应为绿色“精确”且不被去价（App ID `1091500`）。
2. 输入本地化别名应绿色“精确”；同名歧义/模糊命中为黄色“待复查”；不存在名称
   为红色“未匹配”且不生成 BBCode。请求失败应显示独立错误/重试。
3. 两行同名分别手选不同候选，再插入一行；BBCode 的 App ID 应保持对应，黄色行
   参与复制，未匹配/失败行不生成链接；重新搜索不重复查询已完成行。
4. 会话过期后应重新出现 Turnstile；通过后只重试未完成项。临时调低限流触发 429，
   应提示等待秒数并保留已选结果。
5. worker 日志应显示一次成功的 PICS 同步；制造可恢复的更新失败时
   `change_number` 不前进，恢复后改名落库且不重复。

只重建 web 不应触发第二次初始化或第二个同步进程：

```bash
docker compose up -d --force-recreate web
docker compose ps
docker compose logs --tail=100 worker
```

隔离演练完成后可删除演练项目/卷（`docker compose -p snm-rehearsal down -v`）；
执行前必须确认项目名和卷名，`-v` 绝不能用于未确认的生产卷。

## 7. 升级到后续版本（保留当前格式卷）

```bash
cd /srv/steam-name-matcher
# 1) 先按第 4 节做在线备份并记录提交/镜像摘要
git pull --ff-only
# 2) 构建并重建服务（卷保留）
docker compose build --pull
docker compose up -d
docker compose ps
docker compose logs -f --tail=100 worker
```

- worker 启动先校验当前格式，再清 `service_ready`、检查 FTS、保存 PICS 基线、
  初始化/补缺、恢复到期核对、追赶增量；`/ready` 503 期间网页不会对外开放。
- FTS 仅在 `fts_version` 不匹配或完整性/行数校验失败时重建，不修改游戏表结构。
- 当前格式的核对任务通过 `reconcile_running` / `reconcile_cursor` /
  `reconcile_task_mode` 续跑；不要中途删卷或修改 `change_number`。
- **只更新网页**：`docker compose up -d --no-deps --build web`，不要重启 worker。
- 不要把 worker 扩容到多副本，也不要绕过 Compose 另起 `init_db.py`。
- worker 的 Steam CM 传输仅使用 WebSocket。直连无法匿名登录时，确认
  `USE_PROXY=true` 且 `HTTP_PROXY` 是可用的 `http://` CONNECT 代理或
  `socks5://`/`socks5h://` URL（`https://` 代理 URL 会明确报错）；修改 `.env` 后
  需重建 worker。不要把旧的匿名 TCP 登录当作回退方案。

如果新版本改变了数据库格式且不提供迁移，worker 会用明确的格式错误退出，不会
损坏原卷。此时回滚到仍支持该格式的版本，或确认旧数据无需保留后使用新卷重新初始化。

## 8. 回滚

1. `docker compose stop worker` 停止写入，保留当前卷与日志。
2. 若是代码回滚到仍支持当前格式的版本：部署该版本并先核对备份。
3. 若必须回到之前的数据快照：创建新的 Compose 项目和全新卷，用经过校验的当前
   格式备份按第 4 节恢复，验收 `db.readiness()` 后再切换入口。
4. 不要用 `docker cp`、`cp` 或 SQLite 命令覆盖正在运行的数据库；不要在未核对
   完整性前启动同步。保留失败卷和镜像直到问题关闭。

## 9. 故障定位

| 现象 | 检查 | 处理 |
|---|---|---|
| worker 退出码 2，日志 `Unsupported catalog database format` | 挂载卷/路径；`PRAGMA application_id` 与 `state.database_format`；`schema_version` | 不要删除或编辑旧文件。当前版本不迁移旧库；保留旧卷留档，改用新的空卷；`/ready` 的 `unsupported_format` 同样表示数据库不是当前格式 |
| worker 反复提示 PICS 无响应或 `Steam anonymous login failed` | 日志中是否有 `Connected ... via WebSocket`；`USE_PROXY`、`HTTP_PROXY` 与出口网络；`STEAM_LOGIN_TIMEOUT_SECONDS` | 当前只支持 WebSocket 匿名登录。确认节点获取、TLS 与匿名登录；需要时配置 `http://` CONNECT 代理或 `socks5://`/`socks5h://` 代理并重建 worker，不要回退到 TCP |
| `/ready` 503 `not_ready` / 原因 `initializing` | worker 日志、`init_status`、`last_init_error`、`last_reconcile_error` | 检查 Steam 连通性、磁盘、权限；让 worker 自动续跑；不要手工伪造 `service_ready=1` |
| `/ready` 503 `reason=catalog_empty` 或 `fts_empty` | `apps` 与 `apps_fts` 行数、worker 初始化日志、磁盘 | 等待/修复初始化与 FTS；空目录或空 FTS 不得对外服务 |
| `/ready` 503 `reason=unsupported_format` | 文件名/挂载卷是否旧开发版数据库 | 确认后使用当前格式新卷；不要尝试回填旧库 |
| 503 `database_error` | API/worker 日志、磁盘满、锁、`PRAGMA integrity_check` | 先停写再备份/隔离排查；不要把它当“未匹配” |
| 403 `verification_required` / `verification_failed` | 系统时钟、会话 TTL、cookie 域名、Turnstile widget/hostname | 使用正确域名与 widget 重新验证；不要绕过验证 |
| 429 `rate_limited` | `RATE_LIMIT_QUERIES`、窗口、反代 `X-Real-IP` | 等待 `Retry-After`；确认来源头；保持查询上限 ≥ 批大小 |
| 同步失败/卡住 | `last_sync_error`、`last_sync_success_at`、`change_number`、worker 日志 | 失败窗口保持旧编号并自动重试；修复网络/权限后重启 worker 自动续跑当前任务 |
| 手动维护 | 先停 worker，再在隔离副本演练 | `docker compose stop worker` 后运行 `python init_db.py --reconcile` / `--changes`；完成后启动 worker |
| 公开网络能连 5000 | `docker compose ps` / `ss -ltnp` | 立即移除 Python `ports`，仅保留 web 的 loopback 发布 |

## 10. 交付前检查清单

- [ ] `.env` 未提交；密钥足够长且互不相同；Cloudflare 主机名一致。
- [ ] `docker compose config` 有效；仅 web 发布 `127.0.0.1` 端口；api 没有 `ports`。
- [ ] 新卷首次初始化后 `database_format`、`schema_version=1`、`fts_version=1`、
      `change_number` 与 `ready` 状态正确；重复重启仍幂等。
- [ ] 备份报告与恢复后计数、完整性、样例查询一致。
- [ ] 真实 Turnstile 通过/失败、会话过期恢复、429 保留结果、插行手选、BBCode、
      worker 中断续跑和名称核对都在隔离环境验证。
- [ ] 确认旧数据库/旧卷未被当前版本修改；若保留则与当前新卷分开归档。
