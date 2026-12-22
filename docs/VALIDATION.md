# 验证记录

验证日期：2026-12-21（Asia/Shanghai）。所有命令都在统一仓库的独立目录运行，
数据库测试使用临时目录或 `.work/` 下的只读快照副本；没有使用生产库或线上配置。

## 已执行并通过

| 检查 | 结果 |
|---|---|
| 后端 `pytest` | 130 passed（详见下方命令与覆盖） |
| 前端 `npm test`（Vitest + Testing Library） | 45 passed，7 个测试文件 |
| 前端 `npm run typecheck` | 通过 |
| 前端 `npm run lint` | 通过（0 error / 0 warning） |
| 前端 `npm run build` | 通过，Next.js 16.2.6 production/standalone 构建 |
| 本地真实进程 HTTP 冒烟 | 通过，见 `tests/e2e/local_http_smoke.py` 与 `.work/e2e/report.json` |
| 只读开发库快照基准 | 旧版/新版各 20 次计时；详见 [`benchmark-report.md`](benchmark-report.md) |
| 共享 OpenAPI/JSON Schema/样例 | 机器校验通过；真实 Flask 响应也通过共享 Schema |
| Compose/Nginx/Dockerfile/入口静态检查 | 通过（仅结构与源码约束，不等同于 Docker 引擎验收） |
| SQLite 在线备份脚本 | 通过：完整性、计数、不覆盖已有备份、拒绝覆盖后无残留 `.partial` |

执行的命令（PowerShell，仓库根目录）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest

Set-Location frontend
npm ci
npm test
npm run typecheck
npm run lint
npm run build
Set-Location ..

.\.venv\Scripts\python.exe tests\e2e\local_http_smoke.py
.\.venv\Scripts\python.exe tests\benchmarks\compare_search.py `
  --source-db 'C:\path\to\steam_names.db' --runs 20 `
  --output docs\benchmark-results.json
```

### 后端自动化覆盖

- `tests/test_matching.py`：完整名称/本地化名精确命中、价格数字保留（`Portal 2`、
  `Cyberpunk 2077`、`The 100`）、纯数字/`15r`/多种货币标记、关闭去价、同名歧义
  稳定排序、模糊结果始终待复查、去价精确胜过原文模糊、无候选、候选上限、数据库
  故障抛出且不触达去价分支。
- `tests/test_db.py`：旧库原地幂等迁移、`name_key` 回填、`app_id` 索引创建并被
  `EXPLAIN QUERY PLAN` 使用、候选本地化名称 3 条业务 SELECT（加 FTS5 内部 config
  读取）而非 N+1、FTS 完整性/计数重建条件、重复写入不重复本地化行；就绪检查
  要求 `apps` 与 `apps_fts` 都实际非空，空目录和空 FTS 分别报告
  `catalog_empty` / `fts_empty`。
- `tests/test_api.py`：Bearer token 必填、缺配置 503、`/ready` 初始化前 503、
  数据库故障 503 `database_error` 与空结果分离、旧 `results/count` 别名和统一
  元数据、批次去重后调用次数/唯一查询数、输入限制、内部 app 详情。
- `tests/test_sync.py`：初始化失败后续跑且不重复写入；旧检查点之前缺口补全；
  PICS 部分批次写入成功后失败时 `change_number` 保持原值，重试相同窗口成功且
  改名落库；请求失败/成功但无变化/恢复后的明确区分；全量改名核对游标续跑、
  不重复拉取已完成批次、保留 change number、成功后按间隔跳过；新增覆盖：
  gevent `Timeout(BaseException)` 会重试而不是杀死 worker；产品信息按
  `PRODUCT_INFO_BATCH_SIZE` 拆批；空产品响应/仅明确不可用应用的初始化不会
  就绪，恢复响应后可续跑；空返回或部分返回未解释缺失时 `change_number` 不推进，
  重试只请求缺失 ID；明确不可用（返回空名称）不阻塞游标并记录
  `last_sync_unavailable_ids` 与计数；`force_full_update` /
  `force_full_app_update` 触发全量刷新和名称核对，成功后才推进编号；持续缺失
  的 ID 在阈值后进入 `pending_products` 队列，由 `retry_pending_products()` 排空；
  强制刷新任务断点隔离、按 AppID 独立停靠阈值、损坏 VDF 可重试/入队以及补偿
  队列的公平退避调度。
- `tests/test_sync_review.py`：第三轮验收提供的 4 个离线边界用例：强制刷新不复用
  旧中断游标、补偿队列尾项最终获得处理、损坏 VDF 不得静默标为不可用、停靠阈值
  按 AppID 独立判断。
- `tests/test_sync_recovery.py`：第四轮验收提供的 3 个离线边界用例：初始化前先
  保存变更基线并在就绪前追赶初始化期间的新应用；补偿队列遇到整批超时也会更新
  退避而不饿死尾项；游戏写入失败时原有补偿记录不会被提前删除（同一事务回滚）。
- `tests/test_sync_restart.py`：第五轮验收提供的 4 个跨进程/持久恢复用例：已达
  放行阈值的补偿项在重启初始化时仍缺失也不阻塞非空目录就绪；中断后基线保留；
  删除补偿记录失败时游戏写入整体回滚；初始化已恢复的补偿项会及时离开队列。
- `tests/test_parked_boundaries.py`：第六轮验收提供的 4 个边界用例：已放行
  AppID 的独立请求超时不阻塞健康目录启动、定期名称核对保留已放行异常项旧值并
  更新其余游戏、所有 AppID 均已放行但数据库为空时仍不得就绪、未达阈值严格拦截。
- `tests/test_force_boundaries.py`：第七轮验收提供的 5 个强制刷新边界用例：
  已放行但尚未入库的新 AppID 在强制刷新补缺阶段不得跳过、普通核对恢复未完成
  强制任务时必须保持严格而不能提前推进编号、强制恢复完整成功后才推进并清理
  补偿、普通请求超时保持编号、混合增量中健康项更新而已放行项延迟。
- `tests/test_force_upgrade.py`：第八轮验收提供的 3 个升级/断电边界用例：旧版
  无模式的强制完成记录必须重新严格核对；任务模式落盘前中断不会留下混合模式
  状态；旧版未完成强制任务在没有模式字段时仍严格恢复。
- `tests/test_worker.py`：在独立子进程启动真实 `worker.main()`（只替换联网的
  scheduler 调用），验证 worker 自身的日志/入口不会出现未定义名称、bootstrap
  与一个同步循环能完成，并检查 `service_ready=1`；另验证空目录即使
  bootstrap 流程返回也会被 worker 拒绝标记就绪。覆盖了部署时发现的
  `worker.py` 缺少 `logger` 定义问题。
- `tests/test_steam_utils.py`：单次 PICS 产品信息请求按配置拆批、超时参数透传、
  外部 persistent client 不被错误断开，以及“响应中明确返回但无可用名称”与
  “响应完全遗漏的 ID”被区分；应用列表分页校验响应结构、游标严格递增和重复页；
  原始 PICS 请求保留 `unknown_appids`；强制更新标志被保留到 scheduler。
- `tests/test_contract.py`：5 个共享样例通过对应 JSON Schema；OpenAPI 公共/内部
  路由与认证声明；真实 Flask 单行/批量响应通过共享 Schema。
- `tests/test_deploy_config.py`：仅 3 个服务；只有 web 发布 loopback 端口；api 无
  `ports`；共享卷和显式 `DATABASE=/data/steam_names.db`；worker/api 入口分离；
  web 依赖 API 健康；只读/非 root 镜像；Nginx 覆盖 `X-Real-IP` 且不直连 Python；
  `.env.example` 敏感必填为空；备份脚本实测。

### 前端自动化覆盖

- `tests/matcher-state.test.ts`：LCS 行 id 对齐（顶部插行保留两行同名各自的 id）、
  两行同名分别手选不同游戏、插行后 BBCode App ID 仍各自对应、改选后链接/计数
  更新、已手选/精确/待复查/未匹配/请求失败 的状态和颜色 tone、待复查/未匹配/
  已手选/失败计数、黄色结果进入复制而红色不进入、手动 id 无效时回退自动首选。
- `tests/batch.test.ts`：批次校验/规范化/限制、相同 `(query, stripPrices)` 去重、
  按原始行 id 分发、重复组共享单行失败、缺失结果单独报错、结果形状校验。
- `tests/session.test.ts`：HMAC cookie 格式/nonce/过期/篡改/超长 TTL/错误密钥。
- `tests/rate-limit.test.ts`：按来源、按成本消费，超限不扣部分配额，窗口重置，
  单请求超过总上限直接拒绝。
- `tests/server-config.test.ts`：缺必填值/短密钥/带 scheme 的 hostname fail closed；
  显式 hostname 列表、代理头和范围校验。
- `tests/api-routes.test.ts`：无会话/过期会话 403 且不调用后端；新域名下有效会话
  批量成功；去重后调用 Python 一次并还原所有 id；真实查询成本 429 + `Retry-After`；
  配置缺失 503 且不调用后端；数据库错误映射；内部凭据错误不泄露；旧单行路径；
  Turnstile hostname 必须命中显式配置才签发 `HttpOnly; Secure; SameSite=strict`
  cookie（`NODE_ENV=production`）。
- `tests/game-matcher.test.tsx`（真实 React 组件 + jsdom/user-event）：输入四行
  → 自动首选和 BBCode 初始值 → 两行 Hades 分别选 `1101`/`1100`，中途把第二行
  改回 `1100` 验证链接与计数；在顶部插入 `Portal` 后保留完成结果和手选，再搜索
  时 `searchBatch` 第二次调用只包含新增的 `Portal`；BBCode 新行只查询一次并保持
  手动选择。第二个流程在同一组件上注入 429：已完成“精确”和手选结果、BBCode
  保留，新行仅两行失败；恢复后重试 `New Game A` 只发送该一行，`New Game B` 仍
  失败，最后再重试它并核对四条链接顺序与手选保持。

### 本地真实进程 HTTP 冒烟

`tests/e2e/local_http_smoke.py` 创建临时 SQLite 样本库，启动真实 Flask 进程和
Next.js production server，经由 `http://127.0.0.1:<port>/api/*` 验证：

- `/ready` 就绪，Python `/search` 无 Bearer → 401，有 Bearer → 200 并返回
  `query_used=Portal 2`、`price=15r`；
- `/api/session` 未验证状态；用同一测试 `SESSION_SECRET` 签发的短期 cookie 被识别；
- 无会话调用公开批量 → 403，且未触达 Python；
- 有效会话批量：4 行（2 行重复）去重为 3 个实际查询，结果按原始 id 返回，Hades
  同名歧义保留两个候选，关闭去价的 `Portal 2 15r` 保持 `query_used` 为原文且
  `price=null`，配额扣 3、余 2；
- 旧单行公开 `GET /api/search` 仍返回精确的 App ID 620；
- 继续请求超过配额得到 429 和 `Retry-After`。

报告输出在 `.work/e2e/report.json`（忽略目录；核心断言也在脚本中）。**该冒烟用
测试密钥签发会话，不验证真实 Cloudflare Turnstile token/siteverify**。

## 本机无法执行、需在目标环境补验的验收项

1. **Docker 引擎相关**：本机没有 `docker`/`docker compose`/`podman` 可执行文件，
   也没有已安装 Linux 发行版的 WSL。因此以下**没有**实际运行：真实
   `docker compose config` 解析与变量插值、两个镜像构建、Compose 启动/重建、
   worker 首次初始化/已有卷升级、容器间网络与宿主端口隔离、容器日志最近成功
   时间检查。已用 `tests/test_deploy_config.py` 对 Compose/Dockerfile/入口做结构
   静态校验，仍需按运维手册在真实 Docker Engine 上补跑；参见
   `deploy/OPERATIONS.md` 的演练与退出标准。
2. **真实 Cloudflare Turnstile**：没有使用生产/测试 Cloudflare key 或公网域名
   调用 siteverify；路由测试覆盖 hostname 不匹配 403、缺会话 403、显式 hostname
   通过后签发安全 cookie、配置缺失 fail closed，但控制台 widget 配置、真实
   浏览器挑战、测试/生产 key 域名匹配仍需演练环境验证。
3. **生产迁移/切换**：没有核实或访问生产库，没有暂停旧同步、创建生产备份、切换
   DNS/反代或变更旧站点。开发库（G 盘）只以只读方式做快照，不视为生产权威数据。

## 发现并修复的关键风险

- 旧前端在去价格开启时把 `Portal 2` 的最后一段 `2` 当价格删除（旧
  `stripPriceFromLine` 的“最后一个短数字 token”规则），导致搜索 `Portal`；
  新流程先做完整原名/本地化名精确匹配，再只尝试末尾一段价格。原型行为保存在
  `tests/benchmarks/compare_search.py` 的旧逻辑和基准 `evaluation` 中，新行为有
  明确回归测试。
- 旧后端把 SQLite `OperationalError` 吞掉返回空列表；新 API 返回 503
  `database_error`，匹配层不捕获所以不会进入去价分支。
- 旧 `scheduler.py` 在 chunk 异常后仍 `set_state("change_number", current)`；新
  `check_changelist` 只有所有 chunk 成功后才推进到该窗口响应的
  `current_change_number`，失败可从旧编号重试（可重复 upsert）。
- 旧 scheduler 只补缺失 ID 不修已有 ID 的改名；新 worker 在旧库迁移/升级时
  做一次可续跑全量核对，并以 `reconcile_required` / `reconcile_cursor` 持久化。
- 旧前端按索引存结果/手选，异步结果覆盖整批；新前端使用稳定行 id、按 id 的
  state/manual map、独立 query cache 和 epoch/AbortController 作废迟到响应。
