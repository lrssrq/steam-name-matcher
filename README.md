# Steam Name Matcher

## 安装

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 初始化

```bash
# 全量拉取 Steam App 名称并建立索引（耗时长，只需一次）
python init_db.py
```

## 开发

```bash
python app.py  # Flask + Scheduler 一体运行，http://localhost:5000
```

测试：

```bash
curl "http://localhost:5000/search?q=反恐"
curl "http://localhost:5000/search?q=Counter-Strike&lang=english"
curl "http://localhost:5000/app/730"
```

## 生产部署

Scheduler 和 API 分离为两个进程。

### PM2

```bash
pm2 start "gunicorn -w 2 -b 0.0.0.0:5000 app:app" --name steam-api
pm2 start ".venv/bin/python scheduler_daemon.py" --name steam-scheduler
pm2 save
pm2 startup
```

### Railway

1. Fork 项目到 GitHub
2. Railway 面板 → New Project → Deploy from GitHub → 选择仓库
3. 添加 Volume：路径 `/data`，大小 1 GB
4. 添加环境变量：

```
DATABASE=/data/steam_names.db
USE_PROXY=false
```

5. 首次部署后，用 Railway SSH 执行初始化：

```bash
python init_db.py
```

数据库在 Volume 里持久化，后续 `git push` 自动部署不会丢失数据。

### CLI

```bash
gunicorn -w 2 -b 0.0.0.0:5000 app:app &
python scheduler_daemon.py &
```

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DATABASE` | `steam_names.db` | SQLite 文件路径 |
| `STEAM_API_KEY` | — | Steam Web API Key |
| `HTTP_PROXY` | `http://127.0.0.1:10808` | 代理地址 |
| `USE_PROXY` | `true` | `false` 关闭代理 |

VPS 海外部署设 `USE_PROXY=false`。

## API

```
GET /search?q=<keyword>&lang=<lang>&limit=<n>
GET /app/<app_id>
GET /health
```
