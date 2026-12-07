# rtask

A recursive kanban task and issue manager built purely with [`xtemplate`](https://github.com/infogulch/xtemplate) (`v0.15.0`), SQLite, and [HTMX 4](https://four.htmx.org) (`4.0.2`)—with zero custom Go code.

Every item is a hybrid issue page (breadcrumbs, editable Markdown description, chronological Markdown comments) and an optional kanban board for its children, recursively to any depth.

## Features

- **Hybrid recursive items:** Breadcrumb trail (`Root / … / This Item`), status badge, editable sanitized Markdown description (`markdown` + `sanitizeHtml`), optional child kanban board, and Markdown comments with relative timestamps (`humanize`).
- **Custom board templates:** Create, edit, and delete board templates with custom columns (name, order, color, done flag), a strict progression toggle (`422` on disallowed transitions), and a `From × To` transition matrix with quick presets.
- **Custom hierarchy templates:** Define depth-to-board mappings (item type label + default child board template per depth) and per-hierarchy `allow_break_hierarchy` policy.
- **Break-hierarchy overrides:** When allowed, enable/disable child boards or switch board templates per item (automatically migrating existing children to valid columns) and reset back to inherited defaults. Disallowed overrides return `403`.
- **Dual HTMX 4 / plain-HTML UX:** `HX-Request` mutations return `outerMorph`-ready partials plus `<hx-partial>` toast notifications; plain form submissions return `303` redirects. Includes drag-and-drop between columns and within-column card reordering, plus live search/filter.
- **Live multi-tab sync:** Server-Sent Events (`SSE /events`, `SSE /items/{id}/events`) backed by `dotbus`, publishing updates after commit.
- **Fail-closed multi-user AuthZ:** `dotauthz` with `admin > member > viewer` role hierarchy, row-level comment ownership (`author` or `admin`), and production Caddy + `caddy-security` GitHub OAuth2 config.

## Quick start (local dev)

### 1. Install `xtemplate` via `mise`

```shell
mise trust
mise install
```

### 2. Run `rtask`

```shell
mise exec -- xtemplate -f config.json
```

`rtask` listens on `127.0.0.1:8080` with live template reload (`watchfs`), SQLite (`./rtask.sqlite`), and `dotauthz` trusting loopback proxy headers (`X-Remote-User`, `X-Remote-Roles`).

### 3. Open in your browser (zero-friction dev identity)

Because `dotauthz` is fail-closed, unauthenticated requests receive `401 Unauthorized`. For local development without GitHub OAuth secrets, pick any of these options:

- **Option A — Dev Caddy proxy (recommended):**
  ```shell
  # Default: alice (admin) on http://localhost:8081
  caddy run --config deploy/Caddyfile.dev

  # Test as member or viewer:
  RTASK_DEV_USER=bob RTASK_DEV_ROLES=member caddy run --config deploy/Caddyfile.dev
  RTASK_DEV_USER=carol RTASK_DEV_ROLES=viewer caddy run --config deploy/Caddyfile.dev
  ```
- **Option B — Direct `curl` / browser header extension:**
  Send `X-Remote-User: alice` and `X-Remote-Roles: admin` to `http://127.0.0.1:8080`:
  ```shell
  curl -H "X-Remote-User: alice" -H "X-Remote-Roles: admin" http://127.0.0.1:8080/
  ```

## Production deployment (Caddy + `caddy-security`)

See [`deploy/Caddyfile`](deploy/Caddyfile) for a production configuration using Caddy with [`caddy-security`](https://github.com/greenpau/caddy-security) and GitHub OAuth2 (`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `JWT_SHARED_KEY`), stripping untrusted client headers and injecting `X-Remote-User` / `X-Remote-Roles` for `dotauthz`.

## Validation & testing

```shell
# 1. Offline static template, route, dot-chain, and authz coverage check
mise exec -- xtemplate check -f config.json

# 2. Full end-to-end test suite (features, authz, SSE live sync, log cleanliness)
python3 tests/e2e_test.py

# 3. LSP smoke test against rtask templates
python3 tests/lsp_smoke_test.py
```
