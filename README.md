# steam-namer-matcher

> 当前版本：**v1.0.0-rc.1**（新的数据库格式基线；不迁移旧开发版数据库）。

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
backend/         Flask 内部 API、SQLite 搜索/格式校验、匹配策略、单个同步 worker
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

- `api` 没有 `ports`，公开网络无法直连 Python；`api` 不改写数据库、不启动调度器。
- `worker` 是**唯一写入者**，负责初始化/补缺/改名核对/PICS 同步。FTS 仅在版本
  变化或完整性校验失败时重建。只有全部批次写入成功后才推进 `change_number`。
- `web` 等待 `api` 的 `/ready` 健康检查通过；worker 初始化、名称核对未完成时
  `/ready` 返回 503 `not_ready`。只重建/重启 web 不会启动新的同步进程。
- 数据库只接受带有当前独立格式标识、`schema_version=1` 的全新格式；
  不自动迁移旧开发版数据库，格式不符时 worker 报错退出并保持原文件不变。
  只有文件不存在、零字节文件，或没有其他 application_id/user_version 且无表的
  SQLite 文件才会被当作空库建表；其他已有文件一律拒绝且不修改。
  当前格式内置 `app_localized_names(app_id)` 等索引，候选本地化名称批量读取；
  完整改名核对通过 `reconcile_cursor` 续跑，不依赖“只补缺失 ID”。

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
价格格式、精确/模糊/同名歧义、数据库故障不触发去价、FTS/索引完整性、SQL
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

## 全新服务器部署（Docker Compose + Nginx + HTTPS）

下面以 **Ubuntu 24.04、独立域名 `matcher.example.com`、部署目录
`/srv/steam-namer-matcher`、以有 sudo 权限的普通用户执行**为例。服务器上不需要
安装 Python 或 Node.js，构建和运行都在 Docker 镜像内。

### 1. 准备域名、防火墙与 Turnstile

1. 把域名的 A/AAAA 记录指向服务器公网 IP，并确认解析生效：

   ```bash
   dig +short matcher.example.com
   ```

2. 云安全组或主机防火墙只放行 SSH、HTTP、HTTPS：

   ```bash
   # 如果系统使用 ufw（Ubuntu 通常默认安装）；否则直接在云安全组设置
   sudo ufw allow OpenSSH
   sudo ufw allow 80/tcp
   sudo ufw allow 443/tcp
   sudo ufw enable
   ```

   云厂商的安全组也要只放行 22/80/443；**不要把 3000 或 5000 开放给公网**。

3. 在 Cloudflare 控制台为正式主机名创建一个 Turnstile widget，记下 site key
   和 secret key。`www` 和根域名都要使用时，需要把两个 hostname 都加入 widget，
   并在 `.env` 的 `TURNSTILE_EXPECTED_HOSTNAME` 中用逗号分隔。
   第一次部署建议 DNS 只做解析（灰云）。如果开启橙云代理，Nginx 的
   `X-Real-IP` 会变成 Cloudflare 边缘节点地址；要按真实访客限流，必须在 Nginx
   配置 Cloudflare 可信网段的 `real_ip`，否则按来源限流会不准确。

### 2. 安装 Docker Engine、Compose v2、Nginx 和 Certbot

Ubuntu 24.04 可直接使用系统仓库的 Docker 包：

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl git nginx certbot \
  docker.io docker-compose-v2
sudo systemctl enable --now docker nginx
sudo usermod -aG docker "$USER"
```

`usermod` 之后退出 SSH 再重新登录，然后确认：

```bash
docker --version
docker compose version
```

其他发行版请按 Docker 官方文档安装 Docker Engine 和 Compose 插件（包名可能是
`docker-ce`、`docker-compose-plugin`）。

### 3. 获取代码（私有仓库）

Linux 服务器推荐给这个私有仓库添加只读 SSH deploy key，不要使用账号密码或把
token 写进 URL：

```bash
ssh-keygen -t ed25519 -C "steam-namer-matcher deploy"
cat ~/.ssh/id_ed25519.pub
```

把公钥添加到 GitHub 仓库的 **Settings → Deploy keys**（只读即可），然后：

```bash
sudo mkdir -p /srv/steam-namer-matcher
sudo chown "$USER":"$USER" /srv/steam-namer-matcher
git clone git@github.com:lrssrq/steam-namer-matcher.git /srv/steam-namer-matcher
cd /srv/steam-namer-matcher
```

如果改用 HTTPS clone，请使用 GitHub 的凭据流程或个人访问令牌认证。不要把
`.env`、token、私钥提交进仓库。全新部署只需检出 `main`；历史标签
`legacy-backend`、`legacy-frontend` 只用于追溯旧提交。

### 4. 配置环境变量

```bash
cd /srv/steam-namer-matcher
cp .env.example .env
chmod 600 .env
openssl rand -hex 32   # 作为 SESSION_SECRET
openssl rand -hex 32   # 作为 INTERNAL_API_TOKEN
nano .env
```

必须填好下面 5 个空白必填值（不要带引号）：

```dotenv
TURNSTILE_SITE_KEY=你的Turnstile站点密钥
TURNSTILE_SECRET_KEY=你的Turnstile服务端密钥
TURNSTILE_EXPECTED_HOSTNAME=matcher.example.com
SESSION_SECRET=第一条随机串
INTERNAL_API_TOKEN=第二条随机串
```

要点：

- `TURNSTILE_EXPECTED_HOSTNAME` 只填**裸主机名**，不能带 `https://`、端口或路径。
- `SESSION_SECRET`、`INTERNAL_API_TOKEN` 必须各自独立且不少于 32 个字符。
- 海外服务器默认 `USE_PROXY=false`；只有服务器访问 Steam 确实需要代理时，才设
  `USE_PROXY=true` 并配置 `HTTP_PROXY`。
- `DATABASE=/data/steam_names.db` 已由 Compose 固定为 API 与 worker 的共享卷路径，
  无需在 `.env` 改相对路径。
- worker 默认 `CHUNK_SIZE=200`、`PRODUCT_INFO_BATCH_SIZE=100`、
  `STEAM_TIMEOUT_SECONDS=30`：PICS 产品信息请求会按 100 个 App 拆分，避免一次
  请求 1000 个 App 超时；`CHUNK_SIZE` 只决定外层进度/提交粒度（内部仍会拆分），
  即使旧 `.env` 保留 `1000` 也能工作，但建议改为 `200` 以获得更细的续跑粒度。
- `PENDING_PRODUCT_PARK_AFTER=3`：无法解释的缺失 AppID 先重试，连续多次仍缺失
  时进入持久化补偿队列 `pending_products` 并允许游标继续；worker 每轮继续重试
  队列，并按 `next_attempt_at`、`last_attempt`、AppID 公平调度。阈值按每个 AppID
  独立计算；`PENDING_PRODUCT_RETRY_BASE_SECONDS=60` 为反复失败项提供指数退避，
  防止队首失败项饿死后续记录。Steam 明确返回的 `unknown_appids` 会直接按不可用
  记录，不阻塞同步；VDF 解析失败会作为可重试缺失进入同一补偿流程，不会写成
  “无名称”的不可用结果。强制全量刷新使用独立任务标识；新的强制任务不从旧的
  中断断点继续，同一任务重试才续跑。
- 首次启动会在获取完整应用列表之前先持久化 PICS `change_number` 基线；全量
  初始化完成后先追赶该基线之后的变更，再标记服务就绪，因此初始化期间新发布的
  游戏不会被后续增量跳过。中断后重试保留原基线。补偿队列在整批请求超时/连接
  失败时也会更新退避；游戏写入与对应补偿记录清理在同一个 SQLite 事务中提交或
  回滚，数据库写入失败不会提前删除补偿记录。
- 重启后的全量初始化会识别已连续失败并达到放行阈值的持久补偿项：仍尝试获取
  以便 Steam 恢复后自动补齐，若依旧缺失则保留队列但不阻塞已有有效目录就绪；
  未达阈值的异常仍严格阻塞。空目录无论补偿状态如何都不会就绪。初始化、名称
  核对和补偿重试的所有成功写入路径都会同步清理对应补偿记录。
- 已放行的补偿项在初始化、普通定期名称核对及增量同步中会被隔离为独立批次：
  数据缺失或该独立批次超时只更新退避、保留旧数据与待补偿记录，其余普通游戏
  仍正常写入和推进；Steam 强制全量刷新仍要求完整数据。未达到阈值以及普通
  游戏请求的缺失/超时继续严格失败，全局请求异常不会被吞掉。
- 强制全量刷新的严格策略会持久化为核对任务模式，并同时传入初始化补缺与名称
  核对两个阶段：尚未入库的已放行游戏也不能被跳过。若强制任务失败后普通核对
  先运行，它会按持久化的强制模式严格续跑，不能把未完成的强制任务标记为成功。
- 核对统一使用持久化枚举 `ReconcileMode`（`routine` / `force`）；任务恢复和完成
  记录只接受合法且一致的任务状态，状态异常会记录错误并从头重新核对。任务创建、
  严格模式升级、任务完成以及同步编号与成功状态都通过 `db.set_states()` 在同一
  SQLite 事务中提交，断电不会留下半成品状态。
- 首次完整初始化成功时会在同一事务中写入 `standard` / `routine` 的完整完成状态，
  不会立刻重复拉取一遍全量名称；如果存在未完成核对任务则不会覆盖它。核对游标
  必须是 SQLite 支持范围内的非负整数，非法游标会记录错误并从零重新核对。
- 其余限制默认值见 [`.env.example`](.env.example)；`RATE_LIMIT_QUERIES` 是
  “实际唯一查询数”，不是行数，应不小于 `SEARCH_BATCH_SIZE`。**不要提交 `.env`。**

### 5. 分阶段启动：先 worker，再 api / web

先确认 Compose 能正确展开变量，并构建两个镜像：

```bash
docker compose config --quiet
docker compose build --pull
```

只启动唯一的写入者 `worker`：

```bash
docker compose up -d worker
docker compose logs -f --tail=100 worker
```

按 `Ctrl+C` 只会退出日志跟随，不会停止 worker。首次初始化要拉取完整 Steam 应用
目录，可能需要较长时间；日志出现 `Catalog initialization progress`，最后出现
`Worker bootstrap complete`。在另一个终端确认：

```bash
docker compose ps
docker compose exec -T worker python -c "import db; print(db.readiness())"
```

期望输出 `(True, 'ready')`。如果 Steam 网络暂时失败，worker 会记录错误并自动
重试；`init_progress` 保存在共享卷中，重启后会续跑。不要删除卷，也不要手工把
`service_ready` 改成 1。

确认 worker 健康后再启动 Flask 内部 API 和 Next.js 网页：

```bash
docker compose up -d api web
docker compose ps
curl -sS http://127.0.0.1:3000/api/session
```

`/api/session` 应返回 `"configured": true`、`"verified": false`，并包含 Turnstile
`siteKey` 与限制值。`web` 会等待 `api` 的 `/ready` 健康检查通过；worker 没完成
初始化时，`api /ready` 返回 503 `not_ready`，web 不会对外开放，这是预期行为。

Compose 的三个服务分工：

| 服务 | 启动命令 | 说明 |
|---|---|---|
| `worker` | `python -u worker.py` | 唯一写入者：格式校验、初始化、补缺、改名核对、定时 PICS 同步 |
| `api` | `sh start.sh` | Flask 内部 API，只有 Compose 网络的 `expose: 5000`，没有发布端口 |
| `web` | 独立 Node 镜像 | Next.js standalone，唯一发布到 `127.0.0.1:${WEB_PORT}` 的服务 |

### 6. 配置 Nginx、HTTPS 与续期

将示例中的 `matcher.example.com` 换成正式域名后申请证书，再启用反代：

```bash
DOMAIN=matcher.example.com
cd /srv/steam-namer-matcher

sudo systemctl stop nginx
sudo certbot certonly --standalone -d "$DOMAIN"
sudo systemctl start nginx

sudo cp deploy/nginx/steam-namer-matcher.conf \
  /etc/nginx/conf.d/steam-namer-matcher.conf
sudo sed -i "s/matcher\.example\.com/${DOMAIN}/g" \
  /etc/nginx/conf.d/steam-namer-matcher.conf

sudo nginx -t
sudo systemctl reload nginx
```

示例文件应放在 `/etc/nginx/conf.d/`（处于 Nginx 的 `http {}` 上下文），文件自带
`limit_req_zone` / `limit_conn_zone`，并：

- 将 HTTP 跳到 HTTPS；
- 显式覆盖 `X-Real-IP $remote_addr` 供应用限流使用，不透传客户端伪造头；
- 只反代到 `127.0.0.1:3000` 的 Next.js，不暴露 Python 5000；
- 使用兼容 Ubuntu 24.04 自带 Nginx 1.24 的 `listen 443 ssl http2` 写法。

配置 Certbot 续期后自动重载 Nginx：

```bash
printf '%s\n' '#!/bin/sh' 'systemctl reload nginx' | \
  sudo tee /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh >/dev/null
sudo chmod +x /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
sudo certbot renew --dry-run
```

如果 `WEB_PORT` 不是默认的 3000，还要同步修改示例配置里的 upstream 地址。

### 7. 上线验收

**未验证的公开请求必须被拒绝：**

```bash
DOMAIN=matcher.example.com   # 改成你的正式域名
curl -i -X POST "https://${DOMAIN}/api/search/batch" \
  -H 'Content-Type: application/json' \
  --data '{"items":[{"id":"a","query":"Portal 2","stripPrices":true}]}'
```

没有 Turnstile 会话时应返回 HTTP 403，错误码为 `verification_required`，而不是
可搜索的结果。

**浏览器走真实流程：**

1. 打开 `https://matcher.example.com`，输入 `Portal 2`、`Portal 2 15`、
   `Portal 2 15r`，勾选“去价格”并搜索；
2. 按提示完成真实 Turnstile；
3. 三行都应显示绿色“精确”，App ID 为 `620`，后两行应显示识别到的价格
   `15`、`15r`；
4. 输入 `Cyberpunk 2077` 应为绿色“精确”、App ID 为 `1091500`，且不被去价格；
5. 两行相同名称分别手选不同候选，在上方插入一行，确认 BBCode 的每个 App ID
   仍对应各自手选；黄色待复查行参与复制，未匹配行不生成链接；
6. 输入不存在的名称应显示红色“未匹配”而不是请求失败；
7. 等待约 30 秒让会话过期后再搜索，应重新出现 Turnstile；验证后已完成/已手选
   结果保留，只重试未完成项；
8. 如果临时调低限流值，429 时应提示等待秒数并保留已经选择的结果。

**端口隔离和日志：**

```bash
ss -ltnp | grep -E ':(80|443|3000|5000)\b'
# 应只看到 80/443 由 Nginx 监听，3000 绑定在 127.0.0.1；不能有公网 5000。

# 从自己的电脑执行：应连接失败或被拒绝
curl --max-time 5 http://服务器公网IP:5000/health
curl --max-time 5 http://服务器公网IP:3000/api/session

cd /srv/steam-namer-matcher
docker compose logs --tail=100 worker api web
```

### 8. 上线后的备份与升级

首次初始化稳定后配置每日在线备份。下面的命令在 worker 容器内用 SQLite backup
API 做一致性副本（对 WAL 安全），检查完整性和行数后再复制到宿主机：

```bash
cd /srv/steam-namer-matcher
BACKUP="steam_names-$(date +%F).db"
docker compose exec -T worker sh -c 'mkdir -p /data/backups'
docker compose exec -T worker python backup_sqlite.py \
  --source /data/steam_names.db \
  --output "/data/backups/$BACKUP"
mkdir -p ~/steam-backups
docker compose cp "worker:/data/backups/$BACKUP" ~/steam-backups/
docker compose exec -T worker rm "/data/backups/$BACKUP"
```

备份脚本会拒绝覆盖已有文件，并输出包含 `apps`、`localized_names` 和同步状态的
JSON 报告。用 cron/systemd timer 定时执行，并定期把 `~/steam-backups` 复制到
另一台机器或对象存储；不要只把备份留在 Docker 卷里。恢复、升级前核对和回滚
步骤见 [运维手册](deploy/OPERATIONS.md)。

**只更新网页**（同步 worker 继续运行，不要重建 worker）：

```bash
cd /srv/steam-namer-matcher
docker compose up -d --no-deps --build web
```

**更新到新版本**（仅适用于当前数据库格式的命名卷）：

```bash
cd /srv/steam-namer-matcher
# 先做上面的在线备份
git pull --ff-only
docker compose build --pull
docker compose up -d
docker compose ps
docker compose logs -f --tail=100 worker
```

worker 是唯一写入和同步进程，**不要扩容 `worker` 为多个副本**，也不要手工执行
`init_db.py`（维护前先停 worker）。数据只存在 Compose 的 `catalog-data` 命名卷
中；重建容器不会丢失数据，但 `docker compose down -v` 会删除卷，除非明确要清空
隔离演练环境，否则不要加 `-v`。

> 本发布是新的初始数据库格式，**不做旧开发版数据库迁移**。若挂载的是旧格式卷，
> worker 会明确报 `Unsupported or incompatible catalog database ...` 并以退出码 2
> 停止，原文件不会被修改或删除。确认旧数据无需保留后，为当前格式创建新卷重新
> 初始化；需要留档时先按运维手册做在线备份，再把旧文件移出当前服务挂载路径。

## 接口与文档

- 公开接口：`GET /api/session`、`POST /api/verify`、`POST /api/search/batch`、
  单行 `GET /api/search`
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
- 没有读取、修改或删除任何服务器数据库、Docker 卷或线上配置；没有执行部署。
