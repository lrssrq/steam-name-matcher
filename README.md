# steam-namer-matcher

Steam 名称匹配工具的合并改进版：粘贴每行一个游戏名，自动/手动挑选 Steam
游戏，并生成 `[url=...]游戏名[/url]` BBCode。

- **前端**：Next.js 16 App Router + React 19 + Tailwind CSS v4
- **后端**：Flask + SQLite（FTS5 trigram）+ Steam PICS 同步 worker
- **匹配策略**：Python 统一做“精确优先、必要时去一段末尾价格、模糊命中标黄”；
  Next.js 只做输入校验、会话、批次去重、按实际查询量限流和结果分发
- **部署**：Docker Compose 三个服务 `web` / `api` / `worker`；只有 `web`
  发布到 `127.0.0.1`，由 HTTPS 反向代理接入

> 项目已统一更名为 **steam-namer-matcher**。两个原仓库、对应 GitHub 远程仓库和
> 旧本地目录已按要求清理，完整提交历史保留在本仓库中（见
> [`docs/provenance.md`](docs/provenance.md)）。现有线上站点没有被修改，也没有
> 执行生产切换。本机没有可用的 Docker 守护进程，因此镜像构建/容器运行/真实
> Cloudflare Turnstile 仍需在目标服务器按运维手册验收；详见
> [`docs/VALIDATION.md`](docs/VALIDATION.md)。

## 仓库布局

```text
frontend/        Next.js UI、公开 /api/* 路由、Turnstile 会话、限流、前端测试
backend/         Flask 内部 API、SQLite 搜索/迁移、匹配策略、单个同步 worker
shared/          OpenAPI、JSON Schema、请求/响应样例（接口唯一事实来源）
tests/           后端自动化、契约/部署静态校验、真实 HTTP 冒烟脚本、基准脚本
deploy/          Nginx 示例、运维手册、宿主机备份包装脚本
compose.yaml     web + api + worker、共享命名卷
.env.example     所有环境变量与安全说明（敏感值故意留空）
docs/            来源审计、基准报告、验证记录
```

## 数据流

```text
Browser ──HTTPS──> Nginx ──> Next.js web (127.0.0.1:3000)
                              │  Turnstile session, batch validation
                              │  dedupe + per-source query-cost limit
                              ▼  INTERNAL_API_TOKEN, Compose network only
                         Flask api:5000  ──read-only SQLite──> /data/steam_names.db
                                                                ▲
Steam PICS / GetAppList ───────────────> worker.py ──writes──────┘
```

- `api` 没有 `ports`，公开网络无法直连 Python；`api` 不迁移数据库、不启动调度器。
- `worker` 是**唯一写入者**，负责初始化/补缺/改名核对/PICS 同步。FTS 仅在版本
  变化或完整性校验失败时重建。只有全部批次写入成功后才推进 `change_number`。
- `web` 等待 `api` 的 `/ready` 健康检查通过；worker 初始化、升级迁移未完成时
  `/ready` 返回 503 `not_ready`。只重建/重启 web 不会启动新的同步进程。
- 旧库升级时为 `app_localized_names` 添加幂等 `app_id` 索引，批量读取候选游戏
  的本地化名称（不再逐候选 N+1 查询）；有完整改名核对（`reconcile_cursor`
  可续跑），不依赖“只补缺失 ID”。

## 匹配语义

| 情况 | 结果 |
|---|---|
| 原名或任一本地化名完整精确命中且唯一 | 绿色 **精确**；自动选第一项；`match_type=exact` |
| 多个完整精确命中（同名不同 App ID） | 黄色 **待复查**；候选按 `app_id` 稳定排序；`match_type=exact_ambiguous` |
| 仅模糊命中 | 黄色 **待复查**；按分数降序、`app_id` 升序；`match_type=fuzzy` |
| 无候选 | 红色 **未匹配**；不生成 BBCode；`match_type=none` |
| 数据库/请求失败 | 单独错误 + 重试入口，不是未匹配；不因故障触发去价 |

开启“去价格”时：

1. 先查完整名称；`Portal 2`、`Cyberpunk 2077` 等真实标题中的数字保留。
2. 没有完整精确命中时才尝试去掉**末尾一段**价格：纯数字、`15r`、`¥15`、`￥15`、
   `15元`、`15 RMB`、`15.00 USD` 等。
3. 去价后的精确命中优先于原文模糊命中；`Portal 2`、`Portal 2 15`、`Portal 2 15r`
   都匹配 `Portal 2`（App ID `620`），后两者分别报告识别价格 `15`、`15r` 和
   实际查询名 `Portal 2`。保留 `original_query` 供纠正。
4. 关闭开关时始终用原文查询，不自动去价。

后端会同时返回 `match_type`、`match_basis`（如 `exact_localized`）、
`matched_language`、`score` 与候选列表，前端不再“盲选第一项”。黄色结果也进入
BBCode；用户可展开候选改选/“确认当前”，状态变为绿色“已手选”并从待复查数量
扣除，可“恢复自动”。每行身份在插行/删行后保持，候选缓存与逐行手选分开保存。
限流命中 429 或验证过期时，已完成结果、手选结果和 BBCode 保留，只重试失败/未
完成项。

## 本地开发与自动化测试

要求：Python 3.12+、Node.js 22+（开发机当前 Python 3.14 / Node 26 也已验证）。
所有 Python 依赖只安装到仓库内 `.venv`，不要装到全局环境。

```powershell
# 仓库根目录
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest

Set-Location frontend
npm ci
npm test
npm run typecheck
npm run lint
npm run build
Set-Location ..
```

Linux/macOS 对应把 `.venv\Scripts\python.exe` 换成 `.venv/bin/python`。前端测试
使用 Vitest + Testing Library，包含真实组件交互：两行相同名称分别手选不同候选、
插入新行后检查 BBCode 归属、429 保留已完成结果并只重试失败行等。后端测试包含
价格格式、精确/模糊/同名歧义、数据库故障不触发去价、FTS/索引幂等迁移、SQL
次数、批次失败不推进同步编号、中断续跑与改名核对、共享 Schema 样例、Compose
静态约束和 SQLite 在线备份。

运行真实进程的本地 HTTP 冒烟（需先完成上面的 `npm run build`）：

```powershell
# 启动本地 Flask + Next 生产服务器，走公开 /api/*、签名会话、限流和内部 API 边界
# 不验证真实 Cloudflare token；使用同一测试密钥签发短期会话
.\.venv\Scripts\python.exe tests\e2e\local_http_smoke.py
```

### 手工本地联调（不使用 Docker）

在 `.env` 之外设置（示例为 PowerShell；Linux 用 `export`）：

```powershell
$env:DATABASE = "$PWD\steam_names.db"; $env:INTERNAL_API_TOKEN = "<至少 32 字符>"
$env:PYTHONPATH = "$PWD\backend"
# 首次需要真实 Steam 网络，可长时间运行；如已有开发库可直接跳过
.\.venv\Scripts\python.exe backend\init_db.py

# 终端 A：单 worker（唯一写者）
.\.venv\Scripts\python.exe backend\worker.py

# 终端 B：内部 API（仅本机监听）
Set-Location backend
..\.venv\Scripts\python.exe app.py
```

前端 `frontend/.env.local` 填 `BACKEND_URL=http://127.0.0.1:5000`、
`INTERNAL_API_TOKEN`、`SESSION_SECRET`、`TURNSTILE_SECRET_KEY`、
`TURNSTILE_SITE_KEY`、`TURNSTILE_EXPECTED_HOSTNAME=localhost`、
`TRUST_PROXY=false`，然后在 `frontend/` 运行 `npm run dev`。Turnstile 仍要求
配置有效 site/secret；不配置时服务会关闭搜索（这是预期的 fail-closed）。

## Docker Compose 部署（目标服务器）

1. 准备服务器目录、正式域名、TLS、Turnstile（为正式主机名创建 widget）。
2. `cp .env.example .env`，填写所有空白的必填值；用 `openssl rand -hex 32`
   分别生成 `SESSION_SECRET` 和 `INTERNAL_API_TOKEN`。**不要提交 `.env`。**
3. `docker compose build && docker compose up -d`。只有 `127.0.0.1:3000`
   （或 `.env` 里的 `WEB_PORT`）发布到宿主机；在宿主机反代到它。
4. 按 [`deploy/nginx/steam-namer-matcher.conf`](deploy/nginx/steam-namer-matcher.conf)
   配置 HTTPS 反向代理（替换域名/证书；文件放在 `/etc/nginx/conf.d/` 时自带的
   `limit_req_zone` 位于 http 上下文）。
5. 首次/迁移前按 [`deploy/OPERATIONS.md`](deploy/OPERATIONS.md) 做在线一致性备份、
   隔离卷演练、计数核对和真实 Turnstile 验收；不要直接切换生产。

Compose 显式设置 API/worker 共享 `DATABASE=/data/steam_names.db`。数据只存在
`catalog-data` 命名卷；重建容器不会丢失，`docker compose down -v` 会删卷，除非
明确要清空隔离副本，否则不要加 `-v`。环境变量说明见
[`.env.example`](.env.example)。

> 如果某台服务器曾用旧项目名 `steam-name-matcher` 启动过，改名会改变 Compose
> 的默认项目名和卷名（`steam-namer-matcher_catalog-data`）。不要把新的空卷误当
> 已有数据；先停写并按运维手册备份/恢复命名卷，或保留旧卷后再切换。全新服务器
> 直接按本 README 部署即可。

## 接口与文档

- 公开接口：`GET /api/session`、`POST /api/verify`、`POST /api/search/batch`、
  兼容单行 `GET /api/search`
- 内部 Python（Compose 网络，Bearer `INTERNAL_API_TOKEN`）：`GET /search`、
  `POST /search/batch`、`GET /app/{id}`；存活/就绪：`GET /health`、`GET /ready`
- 契约、错误码、限流头和字段定义：[`shared/openapi.yaml`](shared/openapi.yaml) 与
  [`shared/README.md`](shared/README.md)
- 来源与提交历史：[`docs/provenance.md`](docs/provenance.md)
- 性能对比：[`docs/benchmark-report.md`](docs/benchmark-report.md)
- 验证记录与残余限制：[`docs/VALIDATION.md`](docs/VALIDATION.md)
- 部署、备份、恢复、升级、回滚：[`deploy/OPERATIONS.md`](deploy/OPERATIONS.md)

## 已知边界与交付状态

- 仓库、自动化测试、Docker/Compose 配置、环境变量示例、OpenAPI/Schema/样例、
  性能对比报告和含备份/恢复/升级/回滚的运维手册均已交付。
- 本机没有 Docker CLI/守护进程，无法在此执行 `docker compose config`（用真实
  Compose 引擎）、镜像构建、Compose 启动/重建与端口隔离实测；已做 YAML/结构与
  入口静态校验（见验证记录），**容器验收状态必须在目标服务器补跑**。
- 未使用真实 Cloudflare 密钥/公开域名执行 siteverify；已用路由单测覆盖
  hostname 不匹配、会话过期/重新验证和签发 cookie，实际 Turnstile 需在演练环境
  按运维手册完成。
- 没有读取或修改生产库、旧站点或任何线上配置；没有执行生产迁移/切换。
