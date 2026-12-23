# 验证记录

验证日期：2026-12-23（Asia/Shanghai）。版本：`1.0.0-rc.14` 完整目录名称回退。
所有命令在统一仓库运行，数据库测试使用临时目录；没有使用生产库或线上配置。

## 已执行并通过

| 检查 | 结果 |
|---|---|
| 后端 `pytest` | 189 passed |
| 后端与测试 `pyflakes` | 通过（无未使用导入/未定义名称） |
| 前端 `npm test`（Vitest + Testing Library） | 46 passed，7 个测试文件 |
| 前端 `npm run typecheck` | 通过 |
| 前端 `npm run lint` | 通过（0 error / 0 warning） |
| 前端 `npm run build` | 通过，Next.js 16.2.6 production/standalone 构建 |
| 本地真实进程 HTTP 冒烟 | 10/10 通过 |
| 共享 OpenAPI/JSON Schema/样例 | 机器校验通过；真实 Flask 响应通过共享 Schema |
| Compose/Nginx/Dockerfile/入口静态检查 | 通过（仅结构与源码约束，不等同于 Docker 引擎验收） |
| SQLite 在线备份脚本 | 通过：完整性、计数、并发发布不覆盖、失败后无本任务临时文件残留 |
| 项目改名校验 | Compose 项目、镜像、前端包、Nginx 示例、数据库格式标识与部署文档统一为 `steam-name-matcher` |
| WebSocket 传输自动化 | 32 项通过：分片合并/上限、Ping/Pong、远端关闭前完整消息保留与重连队列清空、关闭全流程超时与调用方超时透传、节点发现/强制刷新与整轮截止时间、节点排序/缓存/冷却/主机与 443 端口分散、节点切换、登录状态校验与超时透传、SOCKS 实际签名与 DNS 策略、HTTP 代理默认端口 80、HTTPS 代理拒绝、Session 环境隔离与自定义 CA、调度器重建 |
| 真实 Steam WebSocket 只读冒烟 | 通过：自动 CM 发现与匿名登录、当前/增量变更、10/100/1000 AppID 批次、多语言名称、断线重连 |

执行的命令（PowerShell，仓库根目录）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m pyflakes backend tests

Set-Location frontend
npm test
npm run typecheck
npm run lint
npm run build
Set-Location ..

.\.venv\Scripts\python.exe tests\e2e\local_http_smoke.py
```

### 当前数据库基线

- 空数据库首次初始化会创建完整表结构，并写入
  `database_format=steam-name-matcher-catalog-v1`、`schema_version=1`、
  `fts_version=1` 与 SQLite `application_id=0x534e4d31`。
- 重复 `init_db()` 幂等；不会新增字段、回填旧字段或迁移旧数据库。
- 任何缺少独立标识、`application_id` 不符、schema 不是当前版本或表不完整的已有
  数据库都会抛 `DatabaseFormatError`，原文件不被修改；`readiness()` 返回
  `(False, "unsupported_format")`；真实 worker 进程记录错误并以退出码 2 停止。
- 旧格式文件只能保留/备份；当前版本不会打开、迁移或删除它。

### 后端自动化覆盖

- `tests/test_matching.py`：完整名称/本地化名精确命中、价格数字保留、各种价格
  标记、关闭去价、同名歧义、模糊待复查、精确优先、候选上限、数据库故障不被吞。
- `tests/test_db.py`：首次初始化完整结构、独立格式标识、`application_id`、
  `schema_version=1`、`fts_version=1`、索引与 `EXPLAIN QUERY PLAN`、候选本地化
  名称批量读取而非 N+1、FTS 完整性/计数重建、重复写入、空目录/空 FTS 不就绪；
  旧数据库与缺少独立标识的数据库被拒绝且原数据不变；`set_states()` 多键事务失败
  时全部回滚；带其他 `application_id`/`user_version` 的无表 SQLite 文件也被拒绝
  且字节不变，真正零字节空文件可初始化。
- `tests/test_sync.py`：初始化和中断续跑、缺口核查、PICS 分块写入/失败不推进
  编号、明确不可用与未解释缺失区分、按 AppID 独立停靠阈值、补偿队列、
  `ReconcileMode` 常规/强制核对、强制刷新两阶段严格完整性、损坏 VDF 重试/入队、
  补偿队列公平退避、基线记录与初始化期间增量追赶；非法游标（非整数/负数/越界）
  记录错误并从游标 0 重新核对；验证 PICS 返回 `no_name`/`unknown_appid` 时使用
  `GetAppList` 名称回退落库，同时保留 PICS 提供的本地化名。
- `tests/test_sync_review.py`、`test_sync_recovery.py`、`test_sync_restart.py`、
  `test_parked_boundaries.py`、`test_force_boundaries.py`、`test_reconcile_state.py`：
  当前版本离线边界用例，覆盖强制任务断点隔离、重启恢复、已放行异常项隔离、
  损坏输入、状态切换/失败续跑、事务回滚与非法任务状态重验。历史升级兼容用例已
  删除或改写为当前格式/当前任务的崩溃一致性测试。
- `tests/test_rc_baseline.py`：首次完整初始化只获取每个 AppID 一次、不会立即重复
  全量名称核对（完成状态写入 standard/routine 三分量）；无表外部 SQLite 文件头
  不被覆盖；非法运行中游标可恢复；零字节空文件建库并可重复打开。
- `tests/test_rc2_database_lock.py`：真实 SQLite 独占锁期间 `init_db()` 保留
  `OperationalError` 及 `SQLITE_BUSY/LOCKED` 错误码（释放后可正常打开），外部
  数据库文件仍被拒绝且字节不变。
- `tests/test_backup_concurrent_publish.py`：并发备份在检查与发布之间出现其他写入
  者时，后完成的任务必须抛 `FileExistsError`，不得覆盖已发布备份；在线备份测试
  同时确认不残留本任务的唯一临时文件。
- `tests/test_steam_client.py`：WebSocket 二进制分片完整合并且上限触发断连清理；
  Ping 应答 Pong、Pong 更新心跳状态；无对端关闭应答时断开仍限时完成；CM 节点按
  负载选择、缓存、失败冷却、主机与 443 端口分散和切换；每轮节点数上限；
  `socks5`/`socks5h` 本地或远端 DNS 策略；HTTPS 代理 URL 明确拒绝；禁用代理时
  Session 不继承 `ALL_PROXY`，启用代理时遵循配置并保留自定义 CA；scheduler 在已
  连接但未登录时重建客户端；节点发现与强制刷新受整轮截止时间限制；disconnect、
  connect、登录和 discovery 不吞掉调用方的 `gevent.Timeout`；省略端口的 HTTP
  代理与 requests 一致使用 80；真实 wsproto 消息后紧跟关闭帧时完整消息仍可读取，
  重建连接时才清空旧队列与未完成分片。
- `tests/test_rc4_edges.py`：PySocks 1.7.1 真实 `create_connection` 签名兼容性
  （`socks5`/`socks5h`）；`ALL_PROXY` 环境隔离；关闭过程中发送锁被占用或关闭帧
  发送阻塞时仍在配置超时内强制断开。
- `tests/test_worker.py`：独立子进程启动真实 `worker.main()`，验证入口/日志、
  bootstrap、首次初始化周期与 `service_ready`；空目录拒绝就绪；格式不符时 worker
  以退出码 2 停止且不创建/修改任何表或数据。
- `tests/test_steam_utils.py`：PICS 产品信息分批、超时参数、明确不可用与完全遗漏
  的区分；应用列表分页校验响应结构、严格递增游标和重复页；原始 PICS 保留
  `unknown_appids`；强制更新标志传递；WebAPI 末页省略或返回 `null`
  `have_more_results` 视为 `false`，非布尔值仍被拒绝；续页空数组与跨页/页内
  非递增 AppID 被拒绝；分页游标必须等于当前页最后一个 AppID，防止跳过数据；
  HTTP 与网络异常仅保留状态码或异常类型，日志及 traceback 中不包含 API Key URL；
  `GetAppList` 的 `name` 字段被保留到 `AppList.entries`，非字符串名称被拒绝。
- `tests/test_api.py`：Bearer token、未配置/未就绪/数据库错误与空结果分离、批次
  去重和限流、内部 app 详情；单行响应只使用统一 `SearchOutcome` 字段，不回传旧
  `results/count` 别名。
- `tests/test_contract.py`：共享样例通过 JSON Schema；OpenAPI 公共/内部路由认证；
  真实 Flask 单行/批量响应通过共享 Schema。
- `tests/test_deploy_config.py`：仅三个服务、只有 web 发布 loopback 端口、api 无
  `ports`、共享卷和 `DATABASE`、worker/api 入口分离、web 等待 API 健康、只读/非
  root 镜像、Nginx 覆盖 `X-Real-IP` 且不直连 Python、`.env.example` 敏感必填为空、
  备份脚本实测、冗余启动入口已清除。

### 前端自动化覆盖

- `tests/matcher-state.test.ts`：稳定行 id 对齐、插行/重复名手选、BBCode 对应、
  状态计数、黄色参与复制/红色不参与、手选失效回退。
- `tests/batch.test.ts`：批次校验/规范化/限制、同条件去重、按原始行 id 分发、
  重复组共享失败、缺失结果报错、响应形状校验。
- `tests/session.test.ts`、`rate-limit.test.ts`、`server-config.test.ts`：HMAC
  会话与过期/篡改、按来源/成本的限流与重置、配置缺失 fail closed 与 hostname。
- `tests/api-routes.test.ts`：无/过期会话 403 且不调用后端；批处理去重还原；
  429 + `Retry-After`；配置缺失/数据库错误映射；单行代理只返回统一字段；
  Turnstile hostname 命中后才签发安全 cookie。
- `tests/game-matcher.test.tsx`：真实 React 组件输入/自动首选/BBCode 初始值、
  重复名分别手选、插入行保留完成结果、429 下保留已选/已完成并只重试失败行；
  30 条结果限制在可键盘聚焦的固定高度滚动窗口内，并显示状态触发说明。

### 本地真实进程 HTTP 冒烟

`tests/e2e/local_http_smoke.py` 创建当前格式的临时样本库，启动真实 Flask 进程和
Next.js production server，验证：

- `/ready` 就绪；Python `/search` 无 Bearer → 401，有 Bearer → 200，
  `query_used=Portal 2`、`price=15r`；单行响应含 `candidates`，不再有旧别名；
- `/api/session`、签名测试 cookie、无会话公开批量 403；
- 有效会话批量 4 行（2 行重复）去重为 3 个查询，按原始 id 返回，Hades 歧义候选、
  关闭去价的原文语义、配额扣 3 余 2；
- 单行公开 `GET /api/search` 正常返回 App ID 620；
- 超过配额返回 429 和 `Retry-After`。

报告在 `.work/e2e/report.json`（忽略目录）。**该冒烟使用测试密钥签发会话，不验证
真实 Cloudflare Turnstile token/siteverify。**

## 本机无法执行、需在目标环境补验的验收项

1. **Docker 引擎相关**：本机没有 Docker CLI/守护进程，未实际执行真实 Compose
   解析/插值、镜像构建、容器启动/重建、首初始化/当前格式卷重启、容器网络和端口
   隔离。已对 Compose/Dockerfile/入口做静态校验，需按运维手册在真实 Docker
   Engine 上补跑并观察 worker 日志和 `/ready`；`Dockerfile` 使用
   `node:22-alpine`，实际解析的 Node 版本需在构建时确认 ≥22.22.2。
2. **真实 Steam 网络与长时间运行**：已在本地代理网络完成 WebSocket 只读冒烟
   （CM 获取/匿名登录、变更号与增量、10/100/1000 AppID 产品批次、多语言名称、
   断线重连）；真实未知 AppID、网络超时、补偿队列积压、强制刷新、重启恢复、
   长时间内存/连接稳定性，以及目标 Docker 环境的全新空卷完整初始化与增量同步
   仍需在目标环境观察。`GetAppList` 的完整分页需要有效的 `STEAM_API_KEY`，本地
   未使用生产密钥验证该分页。
3. **真实 Cloudflare Turnstile**：没有使用生产/测试 Cloudflare key 或公网域名
   调用 siteverify；控制台 widget、真实浏览器挑战和 hostname 匹配需演练环境验证。
4. **数据与部署操作**：没有访问或删除任何服务器数据库、Docker 卷或线上配置，没有
   执行正式部署。旧开发版数据库不兼容当前格式，挂载后会被拒绝且保持原文件不变；
   确认不保留后由运维人员自行创建新卷。

## 关键可靠性保证（当前基线）

- 所有 PICS 产品批次、初始化/核对/补偿写入都在完整成功后提交状态；失败不推进
  `change_number`，可从旧编号/游标重试。
- 初始化前先保存 PICS 基线，完成后先追赶初始化期间新增，再标记就绪；空目录禁止
  就绪。
- 长期缺失但达到放行阈值的 AppID 进入持久化补偿队列，不阻塞健康目录；退避/公平
  调度避免队首饿死；初始化、定期核对、增量同步和补偿重试统一使用
  `ReconcileMode` 与已放行批次隔离策略。
- 强制全量刷新在补缺初始化与名称核对两个阶段都严格，任务模式和游标事务化持久化；
  非法任务状态会被记录并从游标 0 重新核对，完成后才推进同步编号。
- 游戏行与对应补偿记录清理同一事务；状态多键更新用 `db.set_states()` 单事务。
- 当前发布不再承担任何历史数据库/任务状态/旧 API 别名兼容义务。
