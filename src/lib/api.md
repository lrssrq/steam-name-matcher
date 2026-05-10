# Steam Name Matcher - API 参考

## GET /search

模糊搜索 Steam 游戏名称。

**参数**

| 参数 | 必填 | 默认 | 说明 |
|---|---|---|---|
| q | 是 | — | 关键词，中英文皆可 |
| lang | 否 | — | 限定语言，如 `schinese` |
| limit | 否 | 20 | 返回数量上限 |

**响应**

```json
GET /search?q=反恐&limit=3

{
  "count": 3,
  "results": [
    {
      "app_id": 730,
      "name": "Counter-Strike 2",
      "localized": {
        "sc_schinese": "反恐精英2",
        "tchinese": "絕對武力2"
      }
    }
  ]
}
```

**搜索行为**

| 查询 | 说明 |
|---|---|
| `反恐` | 命中本地化名称连续包含"反恐"的游戏 |
| `Counter` | 命中英文名包含"Counter"的游戏 |
| `国王` | 只返回连续包含"国王"的游戏，不会返回"王国保卫战" |
| `Kings` | 也能匹配 `King's Bounty`（撇号不影响） |

## GET /app/:app_id

获取单个游戏详情。

```json
GET /app/730

{
  "app_id": 730,
  "name": "Counter-Strike 2",
  "change_number": 25748305,
  "updated_at": "2025-01-15 12:00:00",
  "localized": {
    "sc_schinese": "反恐精英2",
    "tchinese": "絕對武力2"
  }
}
```

## GET /health

```json
{ "status": "ok" }
```

## 常用语言代码

| 代码 | 语言 |
|---|---|
| schinese | 简体中文 |
| tchinese | 繁体中文 |
| english | 英语 |
| japanese | 日语 |
| koreana | 韩语 |
