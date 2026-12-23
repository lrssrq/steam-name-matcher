# steam-namer-matcher

> 当前版本：**v1.0.0-rc.10**（当前数据库格式基线；不迁移旧开发版数据库）。

Steam 名称匹配工具：粘贴每行一个游戏名，自动或手动选择 Steam 游戏，并生成
`[url=...]游戏名[/url]` BBCode。

- **前端**：Next.js 16 App Router + React 19 + Tailwind CSS v4
- **后端**：Flask + SQLite（FTS5 trigram）+ Steam PICS 同步 worker
- **匹配策略**：Python 统一执行“完整精确优先、必要时去掉末尾一段价格、模糊命中
  标黄”；Next.js 只负责输入校验、会话、批次去重、按实际查询量限流和结果分发
- **部署**：Docker Compose 三个服务 `web` / `api` / `worker`；只有 `web` 发布到
  `127.0.0.1`，由 HTTPS 反向代理接入

## 架构

```text
Browser ──HTTPS──> Nginx ──> Next.js web (127.0.0.1:${WEB_PORT})
                              │ Turnstile session, batch validation
                              │ dedupe + per-source query-cost limit
                              ▼ INTERNAL_API_TOKEN, Compose network only
                         Flask api:5000 ──read-only SQLite──> /data/steam_names.db
                                                                ▲
Steam PICS / GetAppList ───────────────> worker.py ──writes─────┘
```

- `worker` 是**唯一写入者**：负责数据库格式校验、初始化、补缺、名称核对和 PICS
  增量同步。只有全部批次写入成功才推进 `change_number`。
- Steam CM 仅通过 `steam-rv` 的 WebSocket 连接工作；CM 节点按负载选择、失败冷却
  并在单轮最多尝试 3 个，首轮优先分散主机并尽量包含一个 443 节点。
  `USE_PROXY=true` 时，Steam Web API 与 WebSocket 共用 `HTTP_PROXY`，支持 `http://`
  CONNECT 代理与 `socks5://`/`socks5h://`（`socks5` 本地解析 DNS，`socks5h` 由代理
  解析；省略端口时 HTTP 默认 80、SOCKS 默认 1080）；`https://` 代理 URL 会明确
  报错。未启用代理时 HTTP Session 使用
  `trust_env=False`，不会继承环境中的 `ALL_PROXY` 等代理变量。可通过
  `REQUESTS_CA_BUNDLE`（或 `CURL_CA_BUNDLE`）指定自定义 CA 证书文件，同时用于
  Steam HTTP 与 WebSocket TLS。
- `api` 没有发布端口，只读查询共享 SQLite；不初始化、不改写数据库、不启动调度器。
- `web` 等待 `api` 的 `/ready` 健康检查通过。worker 未完成初始化/FTS 校验/核对时
  `/ready` 返回 503 `not_ready`。
- `web` 使用 `INTERNAL_API_TOKEN` 在 Compose 网络内调用内部 API；不要把 Python
  的 5000 端口发布到公网，也不要让反向代理直接指向 Python。
- 当前数据库格式：`database_format=steam-namer-matcher-catalog-v1`、
  `schema_version=1`、`fts_version=1`，SQLite 文件头 `application_id=0x534e4d31`。
  只接受空库/当前格式；旧开发版数据库会报 `DatabaseFormatError` 并保持原文件不变，
  worker 以退出码 2 停止。当前版本不做自动迁移或字段回填。

## 匹配语义

| 情况 | 结果 |
|---|---|
| 原名或任一本地化名完整精确命中且唯一 | 绿色 **精确**，自动选第一项，`match_type=exact` |
| 多个完整精确命中（同名不同 App ID） | 黄色 **待复查**，候选按 `app_id` 稳定排序 |
| 仅模糊命中 | 黄色 **待复查**，按分数降序、`app_id` 升序 |
| 无候选 | 红色 **未匹配**，不生成 BBCode |
| 数据库/请求失败 | 单独错误与重试入口，不当作“未匹配”，也不因故障触发去价 |

开启“去价格”时，先用完整名称查询；仅在没有完整精确命中时尝试删除末尾一段价格
（纯数字、`15r`、`¥15`、`15元`、`15.00 USD` 等）。`Portal 2`、`Cyberpunk 2077` 等
真实标题中的数字会保留。后端同时返回 `match_type`、`match_basis`、
`matched_language`、`score` 与候选列表，前端不会盲选第一项。

## 快速部署

需要 Docker Engine 24+、Compose v2、域名与 TLS 证书。正式部署、Nginx、备份、
恢复、升级和故障排查的完整步骤见[运维手册](deploy/OPERATIONS.md)。

```bash
git clone git@github.com:lrssrq/steam-namer-matcher.git /srv/steam-namer-matcher
cd /srv/steam-namer-matcher
cp .env.example .env
chmod 600 .env
# 必填：TURNSTILE_SITE_KEY、TURNSTILE_SECRET_KEY、TURNSTILE_EXPECTED_HOSTNAME、
#       SESSION_SECRET（>=32 字符）、INTERNAL_API_TOKEN（>=32 字符）和首次
#       初始化 GetAppList 所需的 STEAM_API_KEY

docker compose config --quiet
docker compose build --pull
docker compose up -d worker
docker compose logs -f --tail=100 worker
```

等 worker 初始化完成并输出 `Worker bootstrap complete` 后确认：

```bash
docker compose exec -T worker python -c "import db; print(db.readiness())"
# 预期：(True, 'ready')
docker compose up -d api web
docker compose ps
```

`/api/session` 应返回 `"configured": true`。worker 初始化期间 `api /ready` 返回 503
是保护行为。首次初始化会拉取完整 Steam 目录，耗时取决于 Steam 网络与重试。

- 当前版本只使用当前格式的新卷。旧开发版数据库/数据卷不会被当前 worker 打开或
  修改；确认旧数据无需保留后，为当前格式创建新的空卷。不要用 `docker compose
  down -v` 清空未确认的生产卷。
- 在线备份、当前格式卷的更新、恢复和回滚步骤见[运维手册](deploy/OPERATIONS.md)。
- 配置项及默认值见 [`.env.example`](.env.example)；`RATE_LIMIT_QUERIES` 是实际唯一
  查询数，应不小于 `SEARCH_BATCH_SIZE`。**不要提交 `.env` 或任何密钥。**

## 本地开发与测试

本地开发需要 Python **3.11+**（代码使用 `StrEnum` 与 SQLite 错误码）和
Node.js **22.22.2+（22.x）**、**24.15.0+（24.x）** 或 **26+**（由锁定测试依赖的
`engines.node` 决定；Next.js 自身最低为 20.9）。

```powershell
# 仓库根：创建并使用项目内 .venv
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m pyflakes backend tests

# 前端（项目内 node_modules）
Set-Location frontend
npm ci
npm test
npm run typecheck
npm run lint
npm run build
Set-Location ..

# 本地真实进程 HTTP 冒烟（临时 SQLite 样本库；不验证真实 Turnstile）
.\.venv\Scripts\python.exe tests\e2e\local_http_smoke.py
```

本地手工联调时，数据库路径由 `DATABASE` 指定；`worker.py` 是唯一写者，`app.py`
只读不初始化。可参考 `backend/README.md`、`frontend/README.md` 和 `.env.example`
配置后分别运行 worker、内部 API 与 Next.js 开发服务器。

## 接口

- 公开接口：`GET /api/session`、`POST /api/verify`、`POST /api/search/batch`、
  单行 `GET /api/search`
- 内部 Python（Compose 网络，Bearer `INTERNAL_API_TOKEN`）：`GET /search`、
  `POST /search/batch`、`GET /app/{id}`；探针 `GET /health`、`GET /ready`
- 单行与批量接口统一使用 `SearchOutcome` 字段；公开批量响应按原始行 `id` 返回
  `results`，并带 `unique_queries`
- 契约、错误码、限流头和字段定义：[`shared/openapi.yaml`](shared/openapi.yaml)、
  [`shared/README.md`](shared/README.md)

## 文档与目录

```text
backend/         Flask 内部 API、SQLite 存储、匹配算法、PICS 同步、备份与维护 CLI
frontend/        Next.js UI、公开 /api/* 路由、会话、限流、前端测试
shared/          OpenAPI、JSON Schema、请求/响应样例
deploy/          Nginx 示例、运维手册、宿主机备份包装脚本
tests/           后端自动化、契约/部署静态校验、真实 HTTP 冒烟
docs/VALIDATION.md 当前版本验证记录与已知限制
compose.yaml     web + api + worker 与共享命名卷
.env.example     全部环境变量与安全说明
```

- [后端说明](backend/README.md)：数据库格式、匹配实现、同步与补偿机制、维护命令。
- [前端说明](frontend/README.md)：模块职责、配置、开发与构建。
- [运维手册](deploy/OPERATIONS.md)：正式部署、Nginx/HTTPS、备份恢复、更新与故障排查。
- [验证记录](docs/VALIDATION.md)：当前版本自动化、真实进程冒烟及未验证边界。

## 当前边界

- 本机没有 Docker 守护进程，真实镜像构建、Compose 启动、容器网络和端口隔离需按
  运维手册在目标服务器验收。
- 真实 Steam 长时间同步与真实 Cloudflare Turnstile/siteverify 需在目标环境验证；
  自动化测试使用模拟 Steam 响应和测试签名会话。
- 当前发布不承担旧开发版数据库迁移、旧任务状态或旧接口响应别名的兼容义务。
