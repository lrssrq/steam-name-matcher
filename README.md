# Steam Name Matcher

Paste game names (one per line), search against a Steam app database, and get bbcode `[url]` links for Steam store pages.

## Usage

1. Paste game names into the textarea — one name per line
2. Results appear as the search completes, with the first match auto-selected
3. If multiple matches exist, click the badge to pick a different one
4. Copy the bbcode output and paste it anywhere that supports Steam store links

## Development

```bash
npm install
npm run dev        # http://localhost:3000
```

Set `BACKEND_URL` in `.env.local` to point to the search API backend.

## Deploy

Deploy to Vercel, then add `BACKEND_URL` as an environment variable in the Vercel project dashboard.

```bash
npx vercel --prod
```

## API

The backend provides fuzzy game name search (contiguous substring matching). See `src/lib/api.md` for the full API reference.
