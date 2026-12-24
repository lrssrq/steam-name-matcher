# steam-name-matcher

> 当前版本：**v1.0.0-rc.23**（两阶段目录架构，schema 5；只使用全新卷）。

Steam 名称匹配工具：粘贴每行一个游戏名，自动或手动选择 Steam 游戏，并生成
`[url=...]游戏名[/url]` BBCode。

- **前端**：Next.js 16 App Router + React 19 + Tailwind CSS v4
- **后端**：Flask + SQLite（FTS5 trigram）+ GetAppList 基础目录 + 后台 PICS 补全 worker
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

- `worker` 是**唯一写入者**，初始化严格分两阶段：
  1. 只用 `GetAppList` 建立包含全部 `AppID + store_name` 的基础目录并重建 FTS；
     不依赖 WebSocket/PICS，基础目录和索引通过校验后立即令 `/ready` 成功。
  2. 在后台用 PICS 补全 `pics_name` 与本地化名称。`name` 优先级为有效
     `pics_name` → `store_name`；补全中或冷却中搜索服务仍可用。
- 首次 PICS 补全未完成前持续以 `pending` 补全批次优先，同时记录变更基线；补全
  完成后才追平基线以来的增量变化，避免 Steam 持续产生的变更窗口饿死首次补全。
- `apps.pics_status` 为 `pending`、`complete`、`unavailable` 或 `retry`；补全、
  补偿、增量与定期核对共享按 AppID 数量计算的均匀限速器。PICS 批次出现系统性
  异常空响应时只进入持久化冷却、不把整批标为不可用、不写补偿队列；冷却、探测和
  恢复状态保存在 `state` 中，重启后继续遵守冷却截止时间。
- 原始 PICS 诊断统计（响应分片、`empty_buffer`、声明大小/实际 buffer、有效名称
  比例等）写入 `/data/logs/pics-diagnostics.jsonl`，只记录白名单数值和脱敏 AppID 样本。
- `/ready` 的 `pics` 字段提供补全进度；前端在 PICS 尚未完成时显示“正在准备本地化
  名字”，提示当前可先搜索英文名或商店默认名称。基础目录与 FTS 就绪后 API 即可
  按 `store_name` 搜索，不等待后台本地化补全。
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
- `web` 等待 `api` 的 `/ready` 健康检查通过。`/ready` 只取决于基础目录和搜索 FTS
  是否发布成功；PICS 补全未完成、冷却中或 Steam 暂不可连接时仍返回 200。可用
  `docker compose exec -T worker python -m pics_status` 查看后台 PICS 状态。
- `web` 使用 `INTERNAL_API_TOKEN` 在 Compose 网络内调用内部 API；不要把 Python
  的 5000 端口发布到公网，也不要让反向代理直接指向 Python。
- 当前数据库格式：`database_format=steam-name-matcher-catalog-v2`、
  `schema_version=5`、`fts_version=1`，SQLite 文件头 `application_id=0x534e4d31`。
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

匹配结果列表使用随可用高度伸缩的内部滚动窗口，行数较多时不会把页面无限拉长；窗口下方
会说明精确、待复查和未匹配的触发条件。待复查只会在同名多候选或没有精确命中时
的模糊候选中出现，普通唯一精确命中的结果始终只显示一个候选。

桌面端采用左输入、右结果的左右分栏，BBCode 输出固定在下方面板；整体高度限制在
视口高度内，结果列表与输入区域各自内部滚动。移动端自动变为单列滚动布局。

开启“去价格”时，先用完整名称查询；仅在没有完整精确命中时尝试删除末尾一段价格
（纯数字、`15r`、`¥15`、`15元`、`15.00 USD` 等）。`Portal 2`、`Cyberpunk 2077` 等
真实标题中的数字会保留。后端同时返回 `match_type`、`match_basis`、
`matched_language`、`score` 与候选列表，前端不会盲选第一项。

## 完整部署流程

以下流程适用于新的 Ubuntu/Debian 服务器，以安装目录 `/srv/steam-name-matcher`
为例。你的服务器若使用 `/usr/src`，替换路径即可。更细的备份原子发布、演练与
故障排查见[运维手册](deploy/OPERATIONS.md)。

### 1. 准备服务器与 DNS

- 一台可运行 Docker 的 Linux 服务器，建议至少 2 GiB 内存和足够容纳 Steam
  目录、SQLite/WAL、备份与镜像缓存的磁盘；用 `df -h`、`docker system df` 确认。
- 域名的 DNS `A`/`AAAA` 记录指向服务器公网地址；云安全组或防火墙放行
  `22/tcp`、`80/tcp`、`443/tcp`。不要向公网开放 `3000`、`5000` 或 Docker API。
- 安装 Git、Docker Engine 24+ 与 Compose v2；以下是 Ubuntu 的示例，Debian 请把
  `ubuntu`/`noble` 换为 `debian` 与 `bookworm`，或按 Docker 官方文档安装：

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl git openssl nginx certbot
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo tee /etc/apt/keyrings/docker.asc >/dev/null
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

重新登录后确认 `docker --version` 和 `docker compose version` 正常。

### 2. 获取代码与填写配置

```bash
sudo mkdir -p /srv
sudo chown "$USER:$USER" /srv
git clone https://github.com/lrssrq/steam-name-matcher.git /srv/steam-name-matcher
cd /srv/steam-name-matcher
cp .env.example .env
chmod 600 .env
openssl rand -hex 32   # 运行两次，分别用于 SESSION_SECRET 与 INTERNAL_API_TOKEN
```

编辑 `.env`（例如 `nano .env`），至少填写：

| 变量 | 要求 |
|---|---|
| `TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY` | Cloudflare Turnstile 的 site key / secret key |
| `TURNSTILE_EXPECTED_HOSTNAME` | 裸主机名，例如 `matcher.example.com`，不含协议或路径 |
| `SESSION_SECRET` | 至少 32 字符的高熵随机值，独立于其他密钥 |
| `INTERNAL_API_TOKEN` | 至少 32 字符的高熵随机值，独立于其他密钥 |
| `STEAM_API_KEY` | Steam Web API Key；首次全量 `GetAppList` 必需 |

确认 `.env` 没有被 Git 跟踪：`git status --short` 不应出现 `.env`。配置项和默认值
见 [`.env.example`](.env.example)。如需代理，设置 `USE_PROXY=true` 和
`HTTP_PROXY=http://host:port` 或 `socks5(h)://host:port`（`socks5` 本地解析 DNS，
`socks5h` 由代理解析；`https://` 代理 URL 不支持）。代理或自定义 CA 变更后需重建
worker；`.env` 中只保存服务器本地密钥，不要提交或粘贴到公开渠道。

### 3. 构建、首次初始化与启动

```bash
cd /srv/steam-name-matcher
docker compose config --quiet
docker compose pull
docker compose up -d worker
docker compose logs -f --tail=100 worker
```

镜像由 GitHub Actions 在 **GitHub Release 发布时**自动构建并发布到 GHCR：

- `ghcr.io/lrssrq/steam-name-matcher-backend`
- `ghcr.io/lrssrq/steam-name-matcher-web`

每次 Release 给两个镜像各更新一个固定版本标签（Release 的 `tag_name`）并移动
`latest`；不再为每个提交追加 `sha-...` 临时标签。`IMAGE_TAG` 默认 `latest`；
也可在 `.env` 固定版本，例如 `IMAGE_TAG=v1.0.0-rc.22`。首次发布后如服务器
`docker compose pull` 报 GHCR
未授权：仓库为公开仓库时，把对应 package 可见性改为 Public；或使用具有
`read:packages` 的 GitHub PAT 执行 `docker login ghcr.io`。修改本地代码时仍可
`docker compose build --pull` 在服务器本地构建同名镜像。

首次启动会校验数据库格式并用 GetAppList 建立完整基础目录；日志中出现
`Catalog base is search-ready` 即可开放搜索，不需要等待 PICS 补全。另开终端检查：

```bash
cd /srv/steam-name-matcher
docker compose ps
docker compose exec -T worker python -c "import db; print(db.readiness())"
# 预期：(True, 'ready')
```

看到 `(True, 'ready')` 后启动其余服务：

```bash
docker compose up -d api web
docker compose ps
curl -fsS http://127.0.0.1:3000/api/session
```

`/api/session` 应包含 `"configured": true`、`"verified": false`。worker 初始化期间
`/ready` 返回 503 `not_ready` 是保护行为，不是故障。若 `WEB_PORT` 不是默认的
`3000`，上面本机检查端口要相应替换。数据库只接受当前格式的新空卷；如果日志报
`Unsupported catalog database format`，不要修改或覆盖旧文件，先确认旧卷已经备份，
再为当前格式使用新卷。不要用 `docker compose down -v` 清空未确认的生产卷。

基础目录就绪后 PICS 补全在后台继续。查看进度与保护状态：

```bash
docker compose exec -T worker python -m pics_status
```

即使状态显示 PICS 仍在补全、冷却中或 Steam 暂时不可连接，只要
`Search ready YES`，网页和 API 就应继续提供完整基础目录的搜索。

`PICS_LOG_DIR` 默认是 worker 已可写的 `/data/logs`（位于 `catalog-data` 数据卷）；
worker 会自动创建目录并写入 `/data/logs/pics-diagnostics.jsonl`（按 20 MiB 轮转，
保留 `.1`/`.2`），不需要在宿主机 `mkdir`、`chown` 或额外绑定目录。容器 stdout/stderr
日志仍由 Compose 的 `json-file` 驱动按 `20m × 5` 轮转。诊断日志在数据卷内，删除
数据卷会一并删除；需要留档时随数据库备份或另行复制该文件。

### 4. 配置 Nginx 与 HTTPS

首次签发证书可先停 Nginx 以释放 80 端口，然后使用 standalone 模式；把示例域名
替换为你的真实域名：

```bash
sudo systemctl stop nginx
sudo certbot certonly --standalone -d matcher.example.com \
  --agree-tos --email admin@example.com
```

复制并编辑反向代理示例：

```bash
cd /srv/steam-name-matcher
sudo cp deploy/nginx/steam-name-matcher.conf \
  /etc/nginx/sites-available/steam-name-matcher.conf
sudo nano /etc/nginx/sites-available/steam-name-matcher.conf
```

把文件中两处 `matcher.example.com` 替换为实际域名，把 `ssl_certificate` /
`ssl_certificate_key` 指向 Certbot 生成的真实路径；若 `WEB_PORT` 不是 `3000`，同步
修改 `upstream steam_name_matcher_web` 的端口。确认配置覆盖
`X-Real-IP $remote_addr`、不把 5000 端口暴露到公网后启用：

```bash
sudo ln -sfn /etc/nginx/sites-available/steam-name-matcher.conf \
  /etc/nginx/sites-enabled/steam-name-matcher.conf
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
```

证书续期由 Certbot 的 timer 负责，可用
`systemctl list-timers | grep certbot` 确认；续期后 Nginx 需要重新加载。

### 5. 上线验收

```bash
curl -fsS https://matcher.example.com/api/session
docker compose ps
docker compose logs --tail=100 worker
```

- `https://matcher.example.com` 能打开页面，`/api/session` 返回配置正常。
- 完成真实 Turnstile 后搜索 `Portal 2`，以及 `Portal 2 15r`（开启“去价格”）；结果
  应为精确命中并显示正确 App ID。测试 `Cyberpunk 2077` 不被去价。
- 用 `docker compose exec -T worker python -c "import db; print(db.readiness())"`
  确认 `(True, 'ready')`；`python -m pics_status` 应显示完整基础目录数，并分别显示
  PICS 补全的 Complete/Unavailable/Pending/Retry 和保护状态。后台 PICS 的
  `change_number` 与 `last_sync_*` 会在成功同步后更新。
- 验证失败时可查看 `docker compose logs --tail=200 worker` 和
  `docker compose logs --tail=100 web`；不要在首次初始化时反复重启或删除卷。

### 6. 在线备份

不要在 worker 写入时直接 `cp` 正在使用的 SQLite 文件。使用项目自带的 SQLite
backup API 命令（完整的原子发布与校验脚本见[运维手册](deploy/OPERATIONS.md)）：

```bash
cd /srv/steam-name-matcher
mkdir -p /srv/backups
BACKUP="steam_names-$(date +%F-%H%M%S).db"
docker compose exec -T worker mkdir -p /data/backups
docker compose exec -T worker python backup_sqlite.py \
  --source /data/steam_names.db \
  --output "/data/backups/$BACKUP"
docker compose cp "worker:/data/backups/$BACKUP" "/srv/backups/$BACKUP"
```

确认命令输出的完整性、应用数与本地化名称数报告正常，并把备份和报告复制到另一台
机器或对象存储。恢复前先 `docker compose stop worker`，保留失败卷，使用经过校验
的当前格式备份和全新卷/项目导入；不要覆盖运行中的数据库。

### 7. 升级版本

```bash
cd /srv/steam-name-matcher
# 先按上一节完成在线备份并确认备份可读
git pull --ff-only
docker compose pull
docker compose up -d
docker compose ps
docker compose logs -f --tail=100 worker
```

当前数据库格式标识保持不变，正常升级不需要删除卷。升级后确认
`docker compose exec -T worker python -c "import db; print(db.readiness())"` 返回
`(True, 'ready')`；如果新版本不兼容数据库格式，worker 会明确报错退出而不是修改
旧库。**rc.15 是新的 schema 5 格式，不兼容 rc.14 及更早数据卷，必须使用新的空卷**
（本版本不提供迁移工具）。保留旧镜像、旧卷和备份直到验收完成。

### 8. 配置项与常见边界

- 配置项及默认值见 [`.env.example`](.env.example)；`RATE_LIMIT_QUERIES` 是实际唯一
  查询数，应不小于 `SEARCH_BATCH_SIZE`。**不要提交 `.env` 或任何密钥。**
- 旧开发版数据库与当前格式不兼容；确认无需保留后再创建新卷，不要尝试手工修改
  `application_id`/`database_format`。
- 仅使用 WebSocket Steam CM（`steam-rv`）；匿名 TCP 不是回退方案。`https://`
  代理 URL 不支持，请使用 `http://` CONNECT 或 `socks5(h)://`。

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
