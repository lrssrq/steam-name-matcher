# 运维手册：部署、备份、升级与故障排查

适用版本：`v1.0.0-rc.23`（schema 5）。Compose 项目名
`steam-name-matcher`，默认数据卷 `steam-name-matcher_catalog-data`；后端/web
镜像默认从 GHCR 拉取 `ghcr.io/lrssrq/steam-name-matcher-backend:${IMAGE_TAG}`、
`ghcr.io/lrssrq/steam-name-matcher-web:${IMAGE_TAG}`（默认 `latest`）。
完整首次部署命令见[仓库根 README](../README.md#完整部署流程)。

## 1. 拓扑与健康

| 服务 | 入口 | 卷 | 说明 |
|---|---|---|---|
| `worker` | `python -u worker.py` | `catalog-data:/data` | 唯一写入者；先发布 GetAppList 基础目录，再后台补全 PICS |
| `api` | Gunicorn，`expose: 5000` | `/data` | 只读 Flask API，无宿主机端口 |
| `web` | Next.js standalone | 无 | 仅 `127.0.0.1:${WEB_PORT}` 发布到主机，由 HTTPS 反代 |

- `/health` 只表示 API 进程存活。
- `/ready` 只在 schema 5、基础目录已发布、`service_ready=1` 且 FTS 行数与
  `apps` 一致时返回 200。PICS 补全未完成、冷却中、Steam 暂时不可连接均不影响它。
- 后台 PICS 状态：`docker compose exec -T worker python -m pics_status`
  （`--json` 可给监控脚本）。

## 2. Schema 与只接受新卷

- `database_format=steam-name-matcher-catalog-v2`、`schema_version=5`、
  `fts_version=1`、`PRAGMA application_id=0x534e4d31`。
- worker 只创建 schema 5 或打开完全匹配的 schema 5。旧 schema、其他格式、
  损坏文件均以退出码 2 拒绝，原文件不被修改；不做迁移/修复。
- **rc.15 必须使用新的空数据卷**。停止旧服务后删除或归档旧卷，重新从
  GetAppList 初始化；不要将 rc.14 或更早的数据卷挂载给 rc.15。

## 3. 首次部署检查

1. Docker Engine 24+、Compose v2、正式域名 DNS 和 TLS 证书已准备。
2. 从新仓库获取代码到 `/srv/steam-name-matcher`；复制 `.env.example` 为 `.env`
   并 `chmod 600`。`PICS_LOG_DIR` 默认 `/data/logs`，worker 会自行创建，无需在
   宿主机执行 `mkdir`/`chown` 或配置日志绑定目录。
3. 必填 `TURNSTILE_SITE_KEY`、`TURNSTILE_SECRET_KEY`、
   `TURNSTILE_EXPECTED_HOSTNAME`、`SESSION_SECRET`、`INTERNAL_API_TOKEN`、
   `STEAM_API_KEY`。密钥不要出现在 commit、日志或聊天中。
4. `docker compose config --quiet`、`docker compose pull`、
   `docker compose up -d worker`；等待日志出现
   `Catalog base is search-ready`，然后 `docker compose up -d api web`。
5. 确认 `curl -fsS http://127.0.0.1:3000/api/session` 返回配置正常，按 README
   配置 Nginx/Certbot 并完成真实 Turnstile 搜索验收。

## 4. 日志与状态

- `PICS_LOG_DIR` 默认 `/data/logs`（在 `catalog-data` 卷内）；worker 自动创建目录，
  诊断文件为 `/data/logs/pics-diagnostics.jsonl`，20 MiB 轮转并保留 `.1`、`.2`。
- Compose 为 worker 设置 `json-file` 日志驱动：`max-size=20m`、`max-file=5`。
- 诊断日志随数据卷保留；删除数据卷会一并删除，升级/迁移前可随数据库一起备份或
  复制该 JSONL 文件。
- 诊断只包含白名单数值统计和脱敏 AppID 样本；不会输出 API Key、Token、代理
  密码、完整 PICS buffer。
- 常用命令：

```bash
docker compose logs --tail=200 worker
docker compose exec -T worker python -m pics_status
docker compose exec -T worker python -m pics_status --json
docker compose exec -T worker python -c "import db; print(db.readiness())"
```

## 5. 备份与恢复

不要在 worker 写入时直接复制活动的 SQLite 文件/卷。使用 SQLite backup API：

```bash
cd /srv/steam-name-matcher
BACKUP="steam_names-$(date +%F-%H%M%S).db"
docker compose exec -T worker mkdir -p /data/backups
docker compose exec -T worker python backup_sqlite.py \
  --source /data/steam_names.db --output "/data/backups/$BACKUP"
docker compose cp "worker:/data/backups/$BACKUP" "/srv/backups/$BACKUP"
```

检查报告中的 `integrity_check`、`apps`、`localized_names`、state schema/version，
并把备份复制到另一台机器。恢复时先 `docker compose stop worker`，用当前格式的
全新卷/项目导入经过校验的备份，再先启动 worker 验证 `/ready` 与 `pics_status`，
最后启动 api/web。不要覆盖运行中的数据库或失败卷。

## 6. 升级

```bash
cd /srv/steam-name-matcher
# 1) 先在线备份数据库与 /data/logs 诊断日志
# 2) 拉取代码与已发布镜像
git pull --ff-only
docker compose pull
docker compose up -d
docker compose ps
docker compose logs -f --tail=100 worker
```

升级不会删除数据卷。若发布说明声明数据库格式已变化（例如 rc.15），按发布说明
使用新空卷；worker 的格式错误是保护行为，不应手工修改 `application_id` 或
`database_format`。

镜像在 GitHub Actions 的 `Publish container images` 工作流中由 GitHub Release
发布事件自动构建并推送 GHCR（每个 Release 一个版本标签并移动 `latest`）；
`IMAGE_TAG` 可在 `.env` 中固定版本。服务器无法拉取时检查
package 可见性（public 仓库可将 package 设为 Public）或 `docker login ghcr.io`
的 `read:packages` 凭据。需要本地修改验证时直接 `docker compose build` 仍可用。

## 7. 故障排查

| 现象 | 检查 | 处理 |
|---|---|---|
| worker 退出码 2，`Unsupported catalog database format` | `PRAGMA application_id`、state `database_format`/`schema_version`、挂载卷 | 旧/不兼容格式不修改；停 worker 后改用新空卷重新部署 rc.15 |
| `/ready` 503 `catalog_not_ready` | worker 日志、GetAppList API Key/网络、`catalog_status`、`catalog_updated_at` | 基础目录尚未完成；检查 Steam Web API 与 `STEAM_API_KEY`，不要手工设置 `service_ready` |
| `/ready` 503 `fts_incomplete`/`database_unavailable` | FTS 计数、SQLite 日志/磁盘、`PRAGMA integrity_check` | 保留现场并修复基础搜索；不要期待 PICS 冷却能修复 FTS |
| 搜索正常但无 PICS 名称 | `python -m pics_status`、`pics_guard_state`、`pics_cooldown_until`、诊断日志 | 这是正常部分完成；等待冷却/自动探测恢复。检查 `pics_last_failure_reason` 与 `pics-diagnostics.jsonl` |
| PICS 冷却持续/反复 | `pics_cooldown_count`、`pics_last_valid_ratio`、诊断文件、代理/出口 | 冷却期间自动暂停产品查询；不要频繁换代理/匿名会话绕过限制；确认 Steam 恢复后探测会自动继续 |
| PICS 补全卡住 | `pics_status` 的 Pending/Retry、worker 日志、`pics_cursor`、`apps.pics_status` | 按数据库状态继续处理；个别失败在 `pending_products` 退避，系统性异常不写补偿 |
| API 报数据库错误/空结果 | `/health`、`/ready`、worker 日志、SQLite 锁/磁盘 | 区分 API 可用与目录就绪；不要将失败当作“未匹配” |
| 公网能连 5000 | `docker compose ps` / `ss -ltnp` | 立即移除 Python `ports`；只有 web 的 loopback 发布 |

## 8. 回滚与交付检查

- 回滚代码前先停 worker、保留数据库与日志副本；如果回滚目标不接受当前 schema 5，
  使用经过校验的当前格式备份与新卷，不要编辑数据库降级。
- 交付检查：`.env` 未提交；只有 web 发布 `127.0.0.1`；基础目录 `/ready` 通过且
`pics_status` 正确显示部分完成/冷却；`/data/logs` 已写诊断；备份恢复演练通过；
  不兼容数据卷从未被修改。
