# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目

Steam 游戏名称匹配器前端 — 粘贴游戏名（每行一个），搜索后端 API，输出 bbcode `[url]https://store.steampowered.com/app/{appid}[/url]`。

- Next.js 16 App Router + TypeScript
- Tailwind CSS v4（CSS-first 配置，通过 `@theme inline` 在 `globals.css` 中定义）
- Steam 风格暗色主题

## 命令

```bash
npm run dev          # 开发服务器 localhost:3000
npm run build        # 生产构建
npm run lint         # ESLint
```

## 架构

```
src/
  app/
    globals.css       # Tailwind + Steam 颜色主题
    layout.tsx        # 根布局 (server)，metadata
    page.tsx          # 首页 (server shell → 渲染客户端 GameMatcher)
  components/
    game-matcher.tsx   # 核心组件 (client)：textarea、防抖、搜索生命周期
    game-result-card.tsx # 每行结果：loading/found/not-found/error + 多结果选择
    bbcode-output.tsx  # 只读 textarea + 复制到剪贴板
  lib/
    api.ts            # fetch 封装 (/api/search 经 rewrites 代理)
    constants.ts      # DEBOUNCE_MS=300, SEARCH_LIMIT=10, SEARCH_CONCURRENCY=5
    utils.ts          # parseLines, formatBbcode, computeBbcode, processWithConcurrency
  types/
    game.ts           # GameResult, SearchResponse, LineSearchStatus
```

## API 代理

`next.config.ts` 使用 rewrites 将 `/api/*` 代理到 `BACKEND_URL/*`。`BACKEND_URL` 环境变量在 `.env.local`（dev）和 Vercel 项目设置（prod）中配置。无需客户端环境变量。

## 后端 API

- `GET /search?q=&lang=&limit=` → `{ count, results: [{ app_id, name, localized }] }`
- 连续子串匹配（非分词/前缀）
- 详见 `src/lib/api.md`

## 颜色系统

| Token | Hex |
|---|---|
| bg | `#1b2838` |
| surface | `#2a475e` |
| surface-hover | `#316282` |
| accent | `#66c0f4` |
| text | `#c7d5e0` |
| text-muted | `#8f98a0` |
| success | `#a4d007` |
| error | `#c44545` |
