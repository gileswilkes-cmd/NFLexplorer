<!-- BEGIN:nextjs-agent-rules -->

# This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

# NFL Explorer — project rules

Spec: `NFLEXPLORER_SPEC.md` (phases, decisions). Data contract: `docs/DATA_SCHEMA.md`.

- **Start every session with `git pull`** — this repo is synced across machines via GitHub.
- Data is the free nflverse feeds (via `nfl-data-py` and the nflverse GitHub releases) plus The Odds API for spreads and totals. The only secret is `THE_ODDS_API_KEY`: `.env.local` locally (gitignored), a GitHub secret in CI, used at refresh time only. **No other API keys and no runtime secrets.**
- The Next.js client only reads pre-built JSON from `public/data/` (committed). Never ship or fetch raw play-by-play in the browser; aggregate in `ingest/build.py`.
- Any change to the JSON shapes must update `docs/DATA_SCHEMA.md` and, if breaking, bump `schema_version` in `ingest/build.py`.
- All paths must be cross-platform (Vercel builds on Linux): `pathlib` in Python, no Windows-specific paths in `next.config.ts` or scripts.
- NGS-derived metrics exist from 2016 only — 2015 gets `"ngs": null`, rendered as "n/a", never 0.
- Deliver fixes as runnable Node.js scripts, not manual copy-paste steps.
