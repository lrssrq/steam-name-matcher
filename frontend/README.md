# Frontend — Next.js UI 与公开搜索代理

完整配置、部署和匹配语义见[仓库根 README](../README.md) 与
[`shared/README.md`](../shared/README.md)。

需要 Node.js **22.22.2+（22.x）**、**24.15.0+（24.x）** 或 **26+**（由锁定测试
依赖的 `engines.node` 决定；Next.js 自身最低为 20.9）。`Dockerfile` 使用
`node:22-alpine`，构建前请确认实际解析到的 22.x 版本不低于 22.22.2。

```bash
npm ci
npm test          # Vitest + Testing Library，含真实组件交互
npm run typecheck
npm run lint
npm run build     # output: standalone（Docker 镜像使用）
npm run start     # 需先 build
```

## 关键模块

- `src/components/game-matcher.tsx`：逐行状态与稳定的行 id（LCS 对齐插行/删行），
  批量调度、候选缓存、手选/确认/恢复自动、验证过期与限流后的失败项重试。
- `src/lib/batch.ts`：批次校验/规范化、相同 `(query, stripPrices)` 去重、结果按
  原始行 id 分发。
- `src/lib/matcher-state.ts`：候选与手选分离解析、BBCode 生成、黄色/红色/已手选
  状态和待复查/未匹配计数。
- `src/lib/server/config.ts`：公开搜索所需的显式配置；缺失即 fail closed。
- `src/lib/session.ts`：短期 HMAC 会话 cookie（nonce、过期时间、恒定时间比较）。
- `src/lib/rate-limit.ts`：按来源的固定窗口限流，成本是实际唯一查询数。
- `src/app/api/search/batch/route.ts`：会话 → 校验 → 去重 → 计费/限流 →
  内部 `/search/batch`（Bearer token）→ 分发；内部错误不伪装为未匹配。
- `src/app/api/verify/route.ts`：Cloudflare siteverify + 显式 hostname 检查 +
  签发会话 cookie；不固定的域名判断、不信任浏览器 host。
- `src/app/api/session/route.ts`：只返回公开配置、限制和验证状态，不含密钥。

## 配置

本地复制根 `.env.example` 的 web 段到 `frontend/.env.local`，或参见
`frontend/.env.example`。必须设置 `BACKEND_URL`、`INTERNAL_API_TOKEN`、
`TURNSTILE_SITE_KEY`、`TURNSTILE_SECRET_KEY`、`TURNSTILE_EXPECTED_HOSTNAME`、
`SESSION_SECRET`。`TURNSTILE_EXPECTED_HOSTNAME` 是裸主机名（可逗号分隔）；
hostname 必须命中显式配置，验证失败时不会签发会话。

`TRUST_PROXY=true` 只在请求确实经过可信代理且代理会覆盖 `X-Real-IP` 时启用；
Compose + 示例 Nginx 已这样做。反代直接指向 Next.js 的 loopback 端口，绝不能
暴露 Python 的 5000。
