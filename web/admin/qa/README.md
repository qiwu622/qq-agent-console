# Browser regression tests

The original visual design is by Gemini 3.8 Flash. Codex maintains the frontend and regression coverage with the user's authorization, preserving the day/night visual direction.

Run against a local development or preview server. These tests use synthetic QQ data and intercepted same-origin backend responses; they never contact a real model provider or send QQ messages.

Requirements: Node, project dependencies, Playwright with Chromium available. Set `PLAYWRIGHT_MODULE` to an existing Playwright package path if it is supplied by your environment; otherwise install Playwright in your test environment.

```
node qa/panel-regression.cjs
```

- `PANEL_URL`: test URL, defaults to `http://127.0.0.1:5178`.
- `QA_FILTER`: optional regular expression selecting tests.
- `qa/results/`: generated JSON results and desktop/mobile screenshots; exclude from Git.

The frontend build is independently verified with `npm run build`. Passing browser contract tests does not prove production backend integration.

The suite also covers viewport-owned scrolling, fixed headers, short mobile modals, keyboard navigation, task filters and browser history, non-green offline status, model capability validation before saving, versioned profile restoration, and expired QR images. Screenshots and JSON results are saved under `qa/results/`. The runner rejects non-local URLs to prevent accidental production mutations.

The `iteration-*` cases cover task/receipt refresh, preserving data after temporary errors, live acknowledgement updates, pausing in hidden tabs, avoiding overlapping slow requests, and keeping unsaved profile drafts. Refresh checks also assert that background updates do not make mutation requests.
