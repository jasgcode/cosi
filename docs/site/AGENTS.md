# Documentation site

Edit the original Markdown for content changes. Register new guides in `pages.mjs`. Use a single top-level heading and repository-relative links. Only listed files become pages.

Keep Astro, npm and site configuration here. Inspect `package-lock.json` only for dependency work. Skip `node_modules/`, `.astro/` and `dist/` when exploring.

Run `pixi run --locked just docs-check` from the repository root. Check changed examples. Use `just docs-dev` for live edits and `just docs` for the searchable preview inside Pixi. Guide or site changes pushed to main publish automatically. Get authorization before pushing.
