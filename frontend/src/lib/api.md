# API 参考已统一

接口、字段、错误和样例现在只维护在仓库根的
[`shared/openapi.yaml`](../../../shared/openapi.yaml)、
[`shared/schemas/`](../../../shared/schemas/) 与
[`shared/examples/`](../../../shared/examples/)。

本前端只暴露以下公开路由（全部 `Cache-Control: no-store`）：

| 路由 | 作用 |
|---|---|
| `GET /api/session` | 公开运行时限制、Turnstile site key、当前会话是否有效（不含密钥） |
| `POST /api/verify` | 服务端向 Cloudflare siteverify 校验 token 和显式配置的 hostname，签发短期 HMAC cookie |
| `POST /api/search/batch` | 验证会话 → 校验去重 → 按唯一条件数限流 → 内部 `/search/batch` → 按原始行 id 分发 |
| `GET /api/search?q=...&strip_prices=...` | 保留的单行路径；同样要求会话并按 1 次实际查询计费 |

`/api/*` 不再使用固定云端 URL 或 Vercel 域名判断，也不再由 `next.config`
rewrite 到后端。`BACKEND_URL`、`INTERNAL_API_TOKEN`、Turnstile 双密钥、
`TURNSTILE_EXPECTED_HOSTNAME`、`SESSION_SECRET` 任一缺失/无效时搜索路由 fail
closed（503 `not_configured`）。
