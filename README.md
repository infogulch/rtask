# rtask

A recursive kanban task and issue manager built purely with [`xtemplate`](https://github.com/infogulch/xtemplate) (`v0.15.1` Caddy module), SQLite, and [HTMX 4](https://four.htmx.org) (`4.0.2` + `hx-sse`)—with zero custom Go code.

Every item is a hybrid issue page (breadcrumbs, editable Markdown description, chronological Markdown comments) and an optional kanban board for its children, recursively to any depth.

## Features

- **Hybrid recursive items:** Breadcrumb trail (`Root / … / This Item`), status badge, editable sanitized Markdown description (`markdown` + `sanitizeHtml`), optional child kanban board, and Markdown comments with relative timestamps (`humanize`).
- **Custom board templates:** Create, edit, and delete board templates with custom columns (name, order, color, done flag), a strict progression toggle (`422` on disallowed transitions), and a `From × To` transition matrix with quick presets.
- **Custom hierarchy templates:** Define depth-to-board mappings (item type label + default child board template per depth) and per-hierarchy `allow_break_hierarchy` policy.
- **Break-hierarchy overrides:** When allowed, enable/disable child boards or switch board templates per item (automatically migrating existing children to valid columns) and reset back to inherited defaults. Disallowed overrides return `403`.
- **Dual HTMX 4 / plain-HTML UX:** `HX-Request` mutations return `outerMorph`-ready partials plus `<hx-partial>` toast notifications; plain form submissions return `303` redirects. Includes drag-and-drop between columns and within-column card reordering, plus live search/filter.
- **Live multi-tab sync:** Server-Sent Events (`SSE /events`, `SSE /items/{id}/events`) backed by `dotbus` and HTMX 4's `hx-sse` extension—no custom SSE JavaScript.
- **Fail-closed multi-user AuthZ:** `dotauthz` with `admin > member > viewer` role hierarchy, row-level comment ownership (`author` or `admin`), and production Caddy + `caddy-security` GitHub OAuth2 config.

## Quick start (local dev)

### 1. Install tools & build Caddy with `xtemplate` via `mise`

```shell
mise trust
mise install
```

`mise install` installs Go, `xcaddy`, and `xtemplate` (`v0.15.1`), then automatically runs `build-caddy` to compile `.bin/caddy` with `github.com/infogulch/xtemplate/caddy/standard@v0.15.1` and adds `.bin` to `PATH`.

### 2. Run `rtask`

```shell
mise run dev
# or directly (when mise is activated):
caddy run
```

Open `http://127.0.0.1:8080`. The default [`Caddyfile`](Caddyfile) runs `xtemplate` embedded in Caddy with live template reload (`watchfs`), SQLite (`./rtask.sqlite`), and a zero-friction dev identity (`alice` / `admin`).

Impersonate a different user or role:

```shell
RTASK_DEV_USER=bob RTASK_DEV_ROLES=member caddy run
RTASK_DEV_USER=carol RTASK_DEV_ROLES=viewer caddy run
```

## Production deployment (Caddy + `caddy-security` + `xtemplate`)

See [`deploy/Caddyfile`](deploy/Caddyfile) for a single-process production Caddy configuration combining `xtemplate` with [`caddy-security`](https://github.com/greenpau/caddy-security) and GitHub OAuth2 (`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `JWT_SHARED_KEY`), stripping untrusted client headers before `authorize` and `xtemplate`.

## Validation & testing

```shell
# Run everything (offline static check + full E2E suite against Caddy + xtemplate)
mise run test

# Or individually:
mise run check     # xtemplate check -f config.json
mise run test-e2e  # python3 tests/e2e_test.py
```
