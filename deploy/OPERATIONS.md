# 运维手册：部署、备份、恢复、升级与回滚

> 适用版本：统一仓库 `main`（Compose 项目名 `steam-namer-matcher`；当前开发目录
> `G:\steam-namer-matcher`）。
> 本手册中的所有数据库操作都只针对**新部署的命名卷**或**隔离副本**。原站点、
> 原数据库和备份在切换前保持不动。上线前必须核实生产库位置，不能假设任何开发机
> 上的旧库就是生产库；原开发仓库已按要求清理。

## 0. 运行拓扑与安全边界

`compose.yaml` 只有三个服务：

| 服务 | 入口 | 持久卷 | 说明 |
|---|---|---|---|
| `worker` | `python -u worker.py` | `catalog-data:/data` | **唯一写入者**：迁移、初始化、补缺、改名核对、PICS 增量同步 |
| `api` | `sh start.sh` → Gunicorn | `catalog-data:/data` | Flask 内部 API，`expose: 5000`，**没有 `ports`** |
| `web` | 独立 Node 镜像，Next.js standalone | 无 | 唯一发布到主机的服务：`127.0.0.1:${WEB_PORT}` |

- API 与 worker 共用 `/data/steam_names.db`（DATABASE 在 Compose 中显式固定）。
  `/data` 是命名卷，不是镜像层。API 不执行迁移/初始化，也不启动 scheduler。
- `web` 依赖 `api` 的健康检查（`/ready`）；`api` 在 worker 初始化完成前返回
  503 `not_ready`。用户不会在未就绪时被开放搜索。
- 公网请求只经过 HTTPS 反向代理 → `127.0.0.1:${WEB_PORT}`（Next.js）。Next.js
  用 `INTERNAL_API_TOKEN` 在 Compose 网络内调用 `http://api:5000`。不要把
  Python 的 5000 端口加到 `ports`，也不要让反代直接指向 Python。
- `TURNSTILE_EXPECTED_HOSTNAME`、会话密钥、Turnstile 密钥、内部 token 缺失或
  无效时，公开搜索路由返回 503 `not_configured`，属于预期的 fail-closed 行为。

默认项目名的最终卷名是 `steam-namer-matcher_catalog-data`（以
`docker volume ls` 与 `docker compose config` 为准）。使用 `-p snm-rehearsal`
时卷名会随之变成 `snm-rehearsal_catalog-data`。

如果服务器此前已用旧 Compose 项目名 `steam-name-matcher` 启动过：改名后的新栈
默认会寻找新的 `steam-namer-matcher_catalog-data` 卷，不会自动接上旧卷。请先
停写、备份并恢复到新卷（或保留旧卷后再切换），绝不要把新空卷当成已有数据。

## 1. 上线前确认

1. 记录当前统一仓库的提交；检查工作区是否干净。原仓库基线后端
   `85886ea0672cfbfaaccf1fc1888111f4a3ba6d85`、前端
   `f4b01a5222846ff8c53a3ba95f87f941820080f6`，以及后端远程后续提交
   `6ff4abf580eaf3e4ec44ec27b15344a2bd8c6529`，都已保存在统一仓库历史中
   （标签 `legacy-backend` / `legacy-frontend`）；旧仓库已删除，见
   `docs/provenance.md`。
2. 在生产服务器/旧平台上确认**权威数据库**：旧服务的 `DATABASE` 环境变量、
   挂载卷和备份来源。不得直接把开发机 G 盘库当成生产库。
3. 准备：Docker Engine 24+、Compose v2、一个能解析的正式域名、TLS 证书、
   反向代理（示例见 `deploy/nginx/steam-namer-matcher.conf`）。
4. Cloudflare Turnstile：为正式主机名创建 widget，记录 site key / secret key；
   `TURNSTILE_EXPECTED_HOSTNAME` 必须是 Turnstile siteverify 返回的裸主机名。
   测试/预发布域名要使用独立配置，不能把生产主机名写进测试环境。
5. 磁盘至少能容纳：当前 SQLite 数据库 + WAL + 至少一份备份 + Docker 镜像与
   构建缓存。检查 `df -h`、`docker system df` 和数据库所在磁盘 inode。
6. 准备 `.env`（不要提交）：两个独立高熵值
   `SESSION_SECRET`、`INTERNAL_API_TOKEN` 可用 `openssl rand -hex 32` 生成。
   `TURNSTILE_SITE_KEY`、`TURNSTILE_SECRET_KEY` 必填；`.env.example` 里的敏感值
   故意留空，复制后必须手工填写。

Nginx 示例文件应被包含在 `http {}` 上下文（`/etc/nginx/conf.d/` 即如此），
文件头部已自带 `limit_req_zone` / `limit_conn_zone`。替换其中的证书路径和正式
域名，最后执行 `nginx -t && systemctl reload nginx`。确认反代覆盖
`X-Real-IP $remote_addr`，不能透传客户端伪造的该头。

## 2. 备份（WAL 安全的在线备份）

不要对正在写入的 SQLite 文件做普通 `cp`；旧库启用了 WAL。使用 SQLite backup
API（`backend/backup_sqlite.py`，已包含在 worker 镜像里）：

```bash
# 1) 在 worker 容器的共享卷内创建临时目录与一致性副本
docker compose exec -T worker sh -c 'mkdir -p /data/backups'
docker compose exec -T worker python backup_sqlite.py \
  --source /data/steam_names.db \
  --output /data/backups/steam_names-before-upgrade.db

# 2) 将已通过 integrity_check 的副本复制到宿主机（不要只留在同一块盘）
docker compose cp worker:/data/backups/steam_names-before-upgrade.db \
  /srv/backups/steam_names-before-upgrade.db
sha256sum /srv/backups/steam_names-before-upgrade.db

# 3) 确认已落盘、需要时再删容器内临时副本
docker compose exec -T worker rm /data/backups/steam_names-before-upgrade.db
```

脚本先写 `.partial`，执行 `PRAGMA integrity_check` 后才原子改名；默认拒绝覆盖
现有文件。JSON 报告记录 `apps`、`localized_names`、`schema_version`、
`fts_version`、`change_number`、`init_progress`、`reconcile_last_completed_at`，请把
该报告与备份一起存档。宿主机上直接运行同功能脚本：

```bash
python deploy/backup.py --source /实际路径/steam_names.db --output /srv/backups/steam_names-YYYYMMDD.db
```

**切换前的最终备份**：先暂停旧同步（或按旧平台流程停止写入），再做一致性备份；
记录旧站点/旧同步/旧数据库版本，复验备份报告后才恢复进新卷。日常在线备份可以
在 worker 运行时执行，但上线切换使用“暂停写入后的最终备份”。

## 3. 在隔离环境恢复并演练（上线前必做）

使用独立 Compose 项目名、独立卷、独立端口和独立测试域名/Turnstile 配置。下面
的 `snm-rehearsal` 只是一个示例项目名。

```bash
# 准备一份独立演练目录/配置（使用预发布域名、WEB_PORT=3001 和测试 Turnstile key）
docker compose -p snm-rehearsal build
docker compose -p snm-rehearsal up --no-start

# 把已验证的旧库恢复到一个全新卷：cat 在容器内以 app 用户写入 /data
docker compose -p snm-rehearsal run --rm --no-deps -T --entrypoint sh worker \
  -c 'cat > /data/steam_names.db' < /srv/backups/旧生产库-最终备份.db

docker compose -p snm-rehearsal up -d
docker compose -p snm-rehearsal ps
docker compose -p snm-rehearsal logs -f worker
```

首次启动在旧库上会自动执行：幂等 schema 迁移（补 `name_key` 与
`app_localized_names(app_id)` 索引）→ FTS 版本/完整性检查 → 自动续跑初始化 →
缺口补全 → 全量改名核对。核对可能耗时较长，期间 `worker` 未健康、`web` 不启动是
预期行为；不要手工修改 `service_ready`。

### 核对数量、进度与状态

worker 日志会报告 `Catalog initialization progress`、`Catalog reconciliation`、
`last_sync_error` 等。下面命令输出与备份报告可对照的实时计数（不要把命令里的
`-p snm-rehearsal` 省略为生产项目，直到正式切换）：

```bash
docker compose -p snm-rehearsal exec -T worker python - <<'PY'
import json
import db
conn = db.get_conn(readonly=True)
state = {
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

预期：`ready == [True, "ready"]`、`schema_version == "4"`、旧库的 `fts_version`
仍为 `"2"` 且行数相等（仅在格式变化或校验失败时重建）、应用数/本地化名称数
与备份报告一致或随同步合理增长、`init_status == "complete"`、
`reconcile_last_completed_at` 已写入、`last_sync_error` 为空（`pending_products`
通常为 0；偶发异常响应的长期缺失补偿项会在后续循环重试并在此计数）。

### 用一条真实流程验收

通过测试域名的 HTTPS 入口打开网页，完成一次真实 Turnstile（测试用 widget 与
测试主机名）：

1. 输入 `Portal 2`、`Portal 2 15`、`Portal 2 15r`，勾选“去价格”并搜索：三行都
   应为绿色“精确”，链接 App ID 为 `620`，后两行分别显示识别价格 `15`、`15r`。
   再输入 `Cyberpunk 2077`：应为绿色“精确”且不被去价（App ID `1091500`）。
2. 输入一个本地化别名（例如正式库中存在的中文名）确认绿色“精确”；输入同名
   歧义或仅模糊命中名称确认黄色“待复查”；输入不存在的名称确认红色“未匹配”且
   不生成 BBCode。请求失败必须显示独立错误/重试，不得显示“未匹配”。
3. 两行相同名称分别手选不同候选，再在上方插入一行；确认 BBCode 的每个 App ID
   仍对应各自的手选、黄色行也进入复制内容、未匹配/失败行没有链接；重新搜索时
   不应再次查询已完成的行。
4. 让验证会话过期（默认 30 秒）后再搜索：应重新出现 Turnstile；通过后只重试
   未完成的条目，已完成和已手选结果保留。
5. 触发一次限流（临时在测试环境调低 `RATE_LIMIT_QUERIES`）：应提示等待秒数，
   保留已选结果；等待窗口后重试失败项成功。查看 worker 日志确认 PICS 同步成功，
   制造一次可恢复的更新失败时 `change_number` 不前进、恢复后改名落库且不重复。

### 重建检查

```bash
docker compose -p snm-rehearsal up -d --force-recreate
# 再执行上面的计数/状态命令，并在网页重跑第 1–3 步
docker compose -p snm-rehearsal restart web
docker compose -p snm-rehearsal ps        # worker 容器不应因重建 web 而新增/重启
docker compose -p snm-rehearsal logs --tail=100 worker
```

只重建 web 不应触发第二次初始化或第二个同步进程。验收通过后才清理演练环境：
先确认项目名和卷名，再执行 `docker compose -p snm-rehearsal down -v`
（`-v` 会删除这个演练卷，绝不能用于未确认的生产卷）。

## 4. 正式迁移与切换

1. 暂停旧同步，制作并校验最终备份（见第 2 节）；记录旧站点版本、数据库路径/
   卷、备份 SHA256、应用/本地化名称数量、`change_number`、`init_progress`。
2. 在正式部署目录准备 `.env` 和正式域名、证书、Turnstile；确认新部署使用**新
   命名卷**，不要把旧卷直接挂给新 stack 作为首次迁移（保留旧卷只作回滚证据）。
3. 用经过演练的恢复命令把最终备份导入正式新卷，启动 `docker compose up -d
   --build`，等待 worker / api 健康。不要跳过隔离演练直接切换正式入口。
4. 先通过测试入口（独立测试主机名/端口/测试 Turnstile 配置或受控 hosts 验证）
   完成“一条真实流程 + 批量 + 验证过期 + 限流 + 同步检查”；全部通过后再切换
   正式 DNS/入口，保留旧站点仍可访问。
5. 切换后观察 worker 日志、`/api/session` 可配置状态，以及一次 PICS 成功轮询。
   确认旧同步已真正停止且不会与新的 worker 同时写旧库。原站点、原库、备份和
   版本记录至少保留到稳定运行周期结束。

### 停止/回退触发条件

出现以下任一情况就停止切换：备份或新卷核对不一致；Turnstile/HTTPS 无法完成真
实验证；核心链接 App ID 出错；重复行/插行后手选或 BBCode 错位；worker 初始化
无法完成；同步持续失败；公开入口缺少必要配置却仍可搜索。已经切换时：先停止新
worker，把流量切回旧站点，再恢复旧同步；排查只在隔离副本进行，不覆盖原库。

## 5. 升级（已有卷）

```bash
# 1) 必做备份（见第 2 节）并记录当前提交/镜像摘要
docker compose exec -T worker sh -c 'mkdir -p /data/backups'
docker compose exec -T worker python backup_sqlite.py \
  --source /data/steam_names.db \
  --output /data/backups/steam_names-before-upgrade.db
docker compose cp worker:/data/backups/steam_names-before-upgrade.db \
  /srv/backups/steam_names-before-upgrade.db

# 2) 构建并滚动重建全部服务（卷保留）
docker compose build --pull
docker compose up -d
docker compose ps
docker compose logs -f worker
```

- worker 是唯一迁移者；每次都先清 `service_ready`，执行幂等迁移，再核对/补全。
  FTS 版本未变且校验通过时**不会**重建全文索引；只有版本变化或完整性/行数校验
  失败才重建。
- 升级旧代码数据库时会触发一次全量改名核对（`reconcile_running` /
  `reconcile_cursor` 可续跑），因为老 scheduler 可能在批次失败后仍推进过
  `change_number`，仅补缺失 ID 不足以修复旧改名。不要中途删卷或改
  `change_number`；失败后重启 worker 会从游标续跑。
- `/ready` 503 期间网页不会对外开放；等待 worker 健康并由 `web` 健康检查通过。
- **只更新网页**：`docker compose up -d --no-deps --build web`。不要执行
  `docker compose restart worker` 或重建/扩容 worker；同步应继续运行。
- 不要在 Compose 中把 `worker` 扩容到多副本。唯一写者约束由服务入口保证，
  `docker compose up` 的正常重建会先停止旧 worker；不要绕过 Compose 另起
  `scheduler_daemon.py`/`init_db.py`。

## 6. 回滚

### 6.1 切换后发现核心问题

1. 立即确认新项目与旧项目身份：`docker compose ps`、`docker volume ls`。
2. 停止新 worker：`docker compose stop worker`（必须停写，防止继续同步）。
3. 将反向代理/DNS 切回旧站点；确认旧站点健康后恢复旧同步。
4. 保留新站点容器日志、新卷和旧备份用于取证；不要覆盖旧库或新卷。

### 6.2 已切到新站点但必须回到旧数据

优先回到仍保留的旧站点 + 旧数据库，而不是在故障新卷上原地“修复”。若必须在新
stack 上用旧快照恢复，创建**全新卷**并把它作为一个隔离项目跑起来，再改入口：

```bash
# 先停写；保留旧卷，不执行 down -v 或删除卷
docker compose stop worker
# 使用新的 Compose 项目/卷恢复已验证备份（示例项目名 snm-rollback）
docker compose -p snm-rollback up --no-start
docker compose -p snm-rollback run --rm --no-deps -T --entrypoint sh worker \
  -c 'cat > /data/steam_names.db' < /srv/backups/切换前最终备份.db
docker compose -p snm-rollback up -d
# 验收 new rollback 项目后再切换反代到它的 127.0.0.1:${WEB_PORT}
```

不要用 `docker cp`、`cp` 或 `sqlite3 old.db .restore` 覆盖正在运行的
`/data/steam_names.db`；不要在未核对完整性前启动 sync。回滚后记录事故原因并把
失败的卷/镜像保留到问题关闭。

## 7. 故障定位

| 现象 | 检查 | 处理 |
|---|---|---|
| 网页显示“搜索服务配置不完整”/API 503 `not_configured` | `.env` 是否填满 5 个必填值；`docker compose config`；`docker compose logs web` | 补全 `SESSION_SECRET`(>=32)、`INTERNAL_API_TOKEN`(>=32)、Turnstile site/secret、`TURNSTILE_EXPECTED_HOSTNAME`；重建 web |
| `/ready` 503 `not_ready`/worker 重启 | `docker compose logs --tail=200 worker`；state 的 `init_status`/`last_init_error`/`last_reconcile_error` | 检查 Steam 连通性、磁盘、权限；让 worker 继续自动续跑；不要手工伪造 `service_ready=1` |
| 503 `database_error` | API/worker 日志、磁盘满、锁、`PRAGMA integrity_check`、卷挂载 | 先停写再备份/隔离排查；不要把它当“未匹配”手动去价格 |
| 403 `verification_required` 反复出现 | 系统时钟、会话 TTL、Turnstile token 一次性、cookie 是否 HTTPS/正确域名 | 重新完成 Turnstile；核对 host、`TURNSTILE_EXPECTED_HOSTNAME`、证书；不要绕过验证 |
| 403 `verification_failed` | siteverify 的 hostname 是否在 `TURNSTILE_EXPECTED_HOSTNAME`；是否用了另一个域名的 widget key | 给新域名单独配置 Turnstile widget/key，并更新 `.env` 后重建 web |
| 429 `rate_limited` | `RATE_LIMIT_QUERIES`、`RATE_LIMIT_WINDOW_SECONDS`、反代 `X-Real-IP` 覆盖 | 等待 `Retry-After`；确认每来源头正确；按实际流量调限流（保持查询上限 ≥ 批大小） |
| 同步卡住/失败 | `last_sync_error`、`last_sync_success_at`、worker 日志中的 chunk/批次与 change number | 保持当前 `change_number`，让失败窗口重试；修复网络后重启 worker 自动重跑或续跑 reconcile |
| 手动补数据 | 先停 worker，再在隔离副本演练 | `docker compose stop worker` 后手动运行 `python init_db.py --reconcile`/`--changes`；`init_db.py` 不提供交互提示，完成后启动 worker |
| 公开网络能连 5000 | `docker compose ps` / `ss -ltnp` / 防火墙 | 立即移除任何 Python `ports` 映射，只保留 `web` 的 loopback 发布，重新检查反代 |

## 8. 交付前检查清单

- [ ] 两个原始提交仍在历史：`git merge-base --is-ancestor 85886ea HEAD` 与
      `f4b01a5`；`git rev-parse HEAD:backend` / `HEAD:frontend` 在合并提交时与原始树
      一致。
- [ ] `.env` 未提交；密钥足够长且不同；Cloudflare 主机名与 `TURNSTILE_EXPECTED_HOSTNAME` 一致。
- [ ] `docker compose config` 有效；仅 web 的 `127.0.0.1` 端口发布；api 无 `ports`。
- [ ] 基线备份报告与恢复后计数、完整性、样例查询一致。
- [ ] 真实 Turnstile 通过/失败、会话过期恢复、429 保留结果、插行手选、BBCode、
      worker 中断续跑和改名核对都在隔离环境验证。
- [ ] 回滚路径可用，旧站点/旧库/备份/版本记录未删除。
