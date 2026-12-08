#!/usr/bin/env python3
"""Comprehensive end-to-end test suite for rtask on Caddy + xtemplate v0.15.2.

Exercises:
  1. Static assets (public access, SRI hashes in HTML, gzip precompression)
  2. Hybrid item layout (recursive breadcrumbs, Markdown description with XSS
     sanitization, child board toggle, Markdown comments CRUD with relative time)
  3. Recursive boards (multi-depth boards, drag/move between columns,
     within-column card reordering, search/filter, dual HTMX 4 / plain-HTML)
  4. Custom board templates (CRUD, custom columns, strict progression 422,
     From x To transition matrix & presets)
  5. Custom hierarchy templates (CRUD, depth mappings, activate, break-hierarchy
     overrides, child column migration, locked hierarchy 403)
  6. Multi-user dotauthz roles (anonymous 401, no-role 403, viewer read-only/403,
     member writes + own-comment edit/delete + 403 on others' comments & admin
     routes, admin full access)
  7. Live sync via dotbus + hx-sse (open SSE streams on /events and /items/{id}/events,
     trigger mutations, verify named SSE event delivery; 406 without text/event-stream)
  8. Server log hygiene: ZERO WARN or ERROR lines during happy-path flows.
"""

import concurrent.futures
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

ALICE = {"X-Remote-User": "alice", "X-Remote-Roles": "admin"}
BOB = {"X-Remote-User": "bob", "X-Remote-Roles": "member"}
DAVE = {"X-Remote-User": "dave", "X-Remote-Roles": "member"}
CAROL = {"X-Remote-User": "carol", "X-Remote-Roles": "viewer"}
NOROLE = {"X-Remote-User": "stranger", "X-Remote-Roles": ""}
HX = {"HX-Request": "true"}


def pick_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect())


class RtaskServer:
    def __init__(self, tmpdir, port):
        self.tmpdir = tmpdir
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.db_path = os.path.join(tmpdir, "rtask.sqlite")
        self.log_path = os.path.join(tmpdir, "server.log")
        write_dsn = (
            f"file:{self.db_path}"
            "?_txlock=immediate&_pragma=busy_timeout(5000)&_pragma=journal_mode(WAL)&_pragma=foreign_keys(ON)"
        )
        read_dsn = (
            f"file:{self.db_path}"
            "?_pragma=busy_timeout(5000)&_pragma=query_only(ON)"
        )
        templates_dir = os.path.join(ROOT, "templates")
        caddyfile = f"""{{
\tadmin off
\tpersist_config off
}}

http://127.0.0.1:{port} {{
\txtemplate {{
\t\tcontroller os {{
\t\t\tpath "{templates_dir}"
\t\t}}
\t\tprecompress gzip

\t\tplugin sql DB {{
\t\t\tdriver sqlite3
\t\t\tconnstr "{write_dsn}"
\t\t\tmax_open_conns 1
\t\t}}

\t\tplugin sql RDB {{
\t\t\tdriver sqlite3
\t\t\tconnstr "{read_dsn}"
\t\t}}

\t\tplugin bus Bus {{
\t\t\tbuffer 32
\t\t}}

\t\tplugin authz Authz {{
\t\t\tuser_header X-Remote-User
\t\t\troles_header X-Remote-Roles
\t\t\ttrusted_proxies 127.0.0.1 ::1
\t\t\tdriver sqlite3
\t\t\tconnstr "{read_dsn}"
\t\t}}
\t}}
}}
"""
        self.cfg_path = os.path.join(tmpdir, "Caddyfile")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(caddyfile)
        self.log_f = open(self.log_path, "w", encoding="utf-8")
        caddy_bin = os.path.join(ROOT, ".bin", "caddy")
        if not os.path.isfile(caddy_bin):
            caddy_bin = shutil.which("caddy") or "caddy"
        env = {**os.environ, "XDG_DATA_HOME": tmpdir, "XDG_CONFIG_HOME": tmpdir}
        self.proc = subprocess.Popen(
            [caddy_bin, "run", "--config", self.cfg_path],
            cwd=ROOT,
            env=env,
            stdout=self.log_f,
            stderr=subprocess.STDOUT,
        )
        self._wait_ready()

    def _wait_ready(self):
        for _ in range(80):
            if self.proc.poll() is not None:
                self.log_f.flush()
                raise RuntimeError(f"caddy exited early:\n{open(self.log_path).read()}")
            try:
                urllib.request.urlopen(f"{self.base}/assets/app.css", timeout=1).read()
                return
            except Exception:
                time.sleep(0.08)
        raise TimeoutError("caddy did not become ready in time")

    def req(self, method, path, headers=None, form=None):
        h = dict(headers or {})
        body = None
        if form is not None:
            if isinstance(form, list):
                body = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
            else:
                body = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
            h.setdefault("Content-Type", "application/x-www-form-urlencoded")
        req = urllib.request.Request(self.base + path, data=body, headers=h, method=method)
        try:
            with OPENER.open(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.log_f.close()
        return open(self.log_path, "r", encoding="utf-8").read()


def extract_card_titles(html, column_id=None):
    if column_id is not None:
        chunks = html.split('<div class="kanban-col" ')
        col_chunk = None
        marker = f'data-column-id="{column_id}"'
        for ch in chunks[1:]:
            if ch.startswith(marker):
                col_chunk = ch
                break
        assert col_chunk is not None, f"column {column_id} not found in HTML"
        html = col_chunk
    return re.findall(r'<a class="card-title" href="/items/\d+">([^<]+)</a>', html)


def extract_item_id_by_title(html, title):
    m = re.search(rf'<a class="card-title" href="/items/(\d+)">{re.escape(title)}</a>', html)
    assert m, f"item titled {title!r} not found"
    return int(m.group(1))


def extract_column_ids(html):
    """Returns dict of {col_name: col_id} from kanban column headers."""
    pairs = re.findall(
        r'<div class="kanban-col" data-column-id="(\d+)">.*?<h3 class="col-title">([^<]+)</h3>',
        html,
        re.S,
    )
    return {name.strip(): int(cid) for cid, name in pairs}


def test_sse_stream(port, path, headers, trigger_fn, expected_kind):
    events = []
    connected = threading.Event()
    got_update = threading.Event()
    errors = []

    def reader():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            req_headers = dict(headers)
            req_headers["Accept"] = "text/event-stream"
            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()
            if resp.status != 200:
                errors.append(f"SSE {path} status={resp.status}")
                connected.set()
                return
            if "text/event-stream" not in (resp.getheader("Content-Type") or ""):
                errors.append(f"SSE {path} unexpected Content-Type={resp.getheader('Content-Type')}")
                connected.set()
                return
            connected.set()
            event_name = None
            while True:
                line = resp.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if text.startswith("event:"):
                    event_name = text.split(":", 1)[1].strip()
                elif text.startswith("data:"):
                    data = text.split(":", 1)[1].strip()
                    events.append((event_name, data))
                    if event_name == expected_kind:
                        got_update.set()
                        break
        except Exception as e:
            errors.append(str(e))
            connected.set()
        finally:
            conn.close()

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    assert connected.wait(3.0), f"SSE {path} did not flush 200 headers upfront; errors={errors}"
    assert not errors, f"SSE {path} error: {errors}"
    # Brief yield so the server enters .Bus.Subscribe after flushing 200 headers.
    time.sleep(0.05)
    trigger_fn()
    assert got_update.wait(3.0), f"SSE {path} did not receive {expected_kind!r} event; events={events}"
    t.join(timeout=2.0)
    matched = [d for ev, d in events if ev == expected_kind]
    assert matched, f"no {expected_kind!r} events recorded on {path}: {events}"


def run_suite():
    with tempfile.TemporaryDirectory() as tmp:
        port = pick_port()
        srv = RtaskServer(tmp, port)
        try:
            # 1. Static assets: public, gzip precompressed, SRI in HTML
            st, hdrs, _ = srv.req("GET", "/assets/htmx.min.js", {"Accept-Encoding": "gzip"})
            assert st == 200, f"expected 200 for public static asset, got {st}"
            assert hdrs.get("Content-Encoding") == "gzip", f"expected gzip precompression, got {hdrs}"
            st, _, _ = srv.req("GET", "/assets/app.css")
            assert st == 200

            # 2. Unauthenticated & no-role fail-closed checks
            for path in ("/", "/board", "/templates"):
                st, _, _ = srv.req("GET", path)
                assert st == 401, f"anon GET {path}: expected 401, got {st}"
            st, _, _ = srv.req("POST", "/items", form={"title": "Anon"})
            assert st == 401, f"anon POST /items: expected 401, got {st}"
            st, _, _ = srv.req("GET", "/events", {"Accept": "text/event-stream"})
            assert st == 401, f"anon SSE /events: expected 401, got {st}"
            st, _, _ = srv.req("GET", "/", NOROLE)
            assert st == 403, f"no-role GET /: expected 403, got {st}"

            # SSE without text/event-stream returns 406
            st, _, _ = srv.req("GET", "/events", ALICE)
            assert st == 406, f"SSE without Accept text/event-stream: expected 406, got {st}"

            # 3. Root page as admin + SRI & hx-sse check
            st, _, body = srv.req("GET", "/", ALICE)
            assert st == 200
            assert 'integrity="sha' in body and "/assets/htmx.min.js?hash=" in body
            assert "/assets/hx-sse.min.js?hash=" in body
            assert 'hx-sse:connect="/events"' in body
            assert 'hx-trigger="board from:body delay:120ms"' in body
            assert "Standard Kanban" in body and "Product Delivery" in body
            root_cols = extract_column_ids(body)
            assert set(root_cols.keys()) == {"Backlog", "In Progress", "Review", "Done"}

            # 4. Dual HTMX 4 vs plain HTML item creation + within-column reorder
            # Plain HTML -> 303 redirect
            st, hdrs, _ = srv.req("POST", "/items", BOB, {"title": "Epic Alpha", "column_id": root_cols["Backlog"]})
            assert st == 303 and hdrs.get("Location") == "/", f"expected 303 /, got {st} {hdrs}"

            # HTMX 4 -> 200 morphable partial + <hx-partial> toast
            st, _, body = srv.req("POST", "/items", {**BOB, **HX}, {"title": "Epic Beta", "column_id": root_cols["Backlog"]})
            assert st == 200 and "Epic Beta" in body and '<hx-partial hx-target="#toasts"' in body
            st, _, body = srv.req("POST", "/items", {**BOB, **HX}, {"title": "Epic Gamma", "column_id": root_cols["Backlog"]})
            assert st == 200
            assert extract_card_titles(body, root_cols["Backlog"]) == ["Epic Alpha", "Epic Beta", "Epic Gamma"]

            alpha_id = extract_item_id_by_title(body, "Epic Alpha")
            gamma_id = extract_item_id_by_title(body, "Epic Gamma")

            # Reorder within same column: move Gamma to position 0 -> [Gamma, Alpha, Beta]
            st, _, body = srv.req(
                "POST",
                f"/items/{gamma_id}/move",
                {**BOB, **HX},
                {"column_id": root_cols["Backlog"], "position": "0"},
            )
            assert st == 200
            assert extract_card_titles(body, root_cols["Backlog"]) == ["Epic Gamma", "Epic Alpha", "Epic Beta"]

            # Move Gamma back to position 2 -> [Alpha, Beta, Gamma]
            st, _, body = srv.req(
                "POST",
                f"/items/{gamma_id}/move",
                {**BOB, **HX},
                {"column_id": root_cols["Backlog"], "position": "2"},
            )
            assert st == 200
            assert extract_card_titles(body, root_cols["Backlog"]) == ["Epic Alpha", "Epic Beta", "Epic Gamma"]

            # Move Beta across column to In Progress
            beta_id = extract_item_id_by_title(body, "Epic Beta")
            st, _, body = srv.req(
                "POST",
                f"/items/{beta_id}/move",
                {**BOB, **HX},
                {"column_id": root_cols["In Progress"], "position": "0"},
            )
            assert st == 200
            assert extract_card_titles(body, root_cols["In Progress"]) == ["Epic Beta"]
            assert extract_card_titles(body, root_cols["Backlog"]) == ["Epic Alpha", "Epic Gamma"]

            # 5. Board search & column filter
            st, _, body = srv.req("GET", "/board?q=Gamma", CAROL)
            assert st == 200 and extract_card_titles(body) == ["Epic Gamma"]
            st, _, body = srv.req("GET", f"/board?col={root_cols['In Progress']}", CAROL)
            assert st == 200 and extract_card_titles(body) == ["Epic Beta"]

            # 6. Hybrid item page: empty description, Markdown description + XSS sanitization,
            #    recursive children (Depth 1 Epic -> Depth 2 Story -> Depth 3 Task leaf)
            st, _, body = srv.req("GET", f"/items/{alpha_id}", BOB)
            assert st == 200
            assert "Add description" in body
            assert "Child board: <strong>Standard Kanban</strong>" in body
            epic_cols = extract_column_ids(body)

            # Edit description (Markdown + script injection stripped by sanitizeHtml)
            md = "## Spec\n\n- **Goal:** ship fast\n- `code`\n\n<script>alert('xss')</script>"
            st, _, body = srv.req("POST", f"/items/{alpha_id}/description", {**BOB, **HX}, {"description": md})
            assert st == 200
            assert "<strong>Goal:</strong>" in body and "<code>code</code>" in body
            assert "<script>" not in body and '<hx-partial hx-target="#toasts"' in body

            # Edit title (both HTMX and restore)
            st, _, body = srv.req("POST", f"/items/{alpha_id}", {**BOB, **HX}, {"title": "Epic Alpha Renamed"})
            assert st == 200 and "Epic Alpha Renamed" in body
            st, hdrs, _ = srv.req("POST", f"/items/{alpha_id}", BOB, {"title": "Epic Alpha"})
            assert st == 303 and hdrs.get("Location") == f"/items/{alpha_id}"

            # Create Depth 2 Story under Epic Alpha
            st, _, body = srv.req(
                "POST",
                "/items",
                {**BOB, **HX},
                {"parent_id": alpha_id, "column_id": epic_cols["In Progress"], "title": "Story One"},
            )
            assert st == 200
            story_id = extract_item_id_by_title(body, "Story One")

            # Open Story One -> inherits Simple Checklist child board (depth 2)
            st, _, body = srv.req("GET", f"/items/{story_id}", BOB)
            assert st == 200
            assert "Simple Checklist" in body
            assert f'href="/items/{alpha_id}">Epic Alpha</a>' in body
            story_cols = extract_column_ids(body)
            assert set(story_cols.keys()) == {"To Do", "Doing", "Done"}

            # Create Depth 3 Task (leaf by default) under Story One
            st, _, body = srv.req(
                "POST",
                "/items",
                {**BOB, **HX},
                {"parent_id": story_id, "column_id": story_cols["To Do"], "title": "Leaf Task"},
            )
            assert st == 200
            task_id = extract_item_id_by_title(body, "Leaf Task")

            # Verify Leaf Task breadcrumbs (Root / Epic Alpha / Story One / Leaf Task) & leaf toggle
            st, _, body = srv.req("GET", f"/items/{task_id}", BOB)
            assert st == 200
            assert f'href="/items/{alpha_id}">Epic Alpha</a>' in body
            assert f'href="/items/{story_id}">Story One</a>' in body
            assert "Enable child board" in body
            assert "Leaf item" in body

            # 7. Break-hierarchy override: enable child board on Leaf Task, add children,
            #    switch board template -> verify child column migration -> disable -> reset
            st, _, body = srv.req("POST", f"/items/{task_id}/board", {**BOB, **HX}, {"action": "enable", "board_template_id": "1"})
            assert st == 200 and "Standard Kanban" in body and '<hx-partial hx-target="#item-header"' in body
            task_cols = extract_column_ids(body)

            # Add two children: one in Backlog, one in Done
            st, _, body = srv.req("POST", "/items", {**BOB, **HX}, {"parent_id": task_id, "column_id": task_cols["Backlog"], "title": "Sub A"})
            assert st == 200
            st, _, body = srv.req("POST", "/items", {**BOB, **HX}, {"parent_id": task_id, "column_id": task_cols["Done"], "title": "Sub B"})
            assert st == 200

            # Switch Leaf Task's child board to Strict Workflow (id=2: Triage..Shipped(done=1))
            # Sub B (was Done, is_done=1) should migrate to Shipped (is_done=1);
            # Sub A (was Backlog) should migrate to Triage (first column)!
            st, _, body = srv.req("POST", f"/items/{task_id}/board", {**BOB, **HX}, {"action": "switch", "board_template_id": "2"})
            assert st == 200 and "Strict Workflow" in body
            strict_cols = extract_column_ids(body)
            assert extract_card_titles(body, strict_cols["Triage"]) == ["Sub A"]
            assert extract_card_titles(body, strict_cols["Shipped"]) == ["Sub B"]
            sub_a_id = extract_item_id_by_title(body, "Sub A")

            # 8. Strict progression enforcement (422 on disallowed jump, 200 on allowed move & reorder)
            # Disallowed: Triage -> Building (skipping Ready) => 422!
            st, _, body = srv.req(
                "POST",
                f"/items/{sub_a_id}/move",
                {**BOB, **HX},
                {"column_id": strict_cols["Building"], "position": "0"},
            )
            assert st == 422, f"expected 422 on strict disallowed move, got {st}: {body}"
            assert "Strict workflow" in body

            # Allowed: Triage -> Ready => 200!
            st, _, body = srv.req(
                "POST",
                f"/items/{sub_a_id}/move",
                {**BOB, **HX},
                {"column_id": strict_cols["Ready"], "position": "0"},
            )
            assert st == 200 and extract_card_titles(body, strict_cols["Ready"]) == ["Sub A"]

            # Within-column reorder still allowed under strict_progression=1
            st, _, body = srv.req("POST", "/items", {**BOB, **HX}, {"parent_id": task_id, "column_id": strict_cols["Ready"], "title": "Sub C"})
            assert st == 200
            sub_c_id = extract_item_id_by_title(body, "Sub C")
            st, _, body = srv.req(
                "POST",
                f"/items/{sub_c_id}/move",
                {**BOB, **HX},
                {"column_id": strict_cols["Ready"], "position": "0"},
            )
            assert st == 200 and extract_card_titles(body, strict_cols["Ready"]) == ["Sub C", "Sub A"]

            # Disable & Reset child board override on Leaf Task
            st, _, body = srv.req("POST", f"/items/{task_id}/board", {**BOB, **HX}, {"action": "disable"})
            assert st == 200 and "disabled override" in body
            st, _, body = srv.req("POST", f"/items/{task_id}/board", {**BOB, **HX}, {"action": "reset"})
            assert st == 200 and "disabled override" not in body and "Enable child board" in body

            # 9. Comments CRUD + Multi-user dotauthz (viewer, member own vs other, admin)
            # Viewer can read, gets 403 on all writes; /templates hides #sse-indicator
            assert srv.req("GET", f"/items/{alpha_id}", CAROL)[0] == 200
            st, _, tpl_body = srv.req("GET", "/templates", CAROL)
            assert st == 200 and 'id="sse-indicator"' not in tpl_body
            assert srv.req("POST", "/items", CAROL, {"title": "Nope"})[0] == 403
            assert srv.req("POST", f"/items/{alpha_id}/description", CAROL, {"description": "Nope"})[0] == 403
            assert srv.req("POST", f"/items/{alpha_id}/move", CAROL, {"column_id": root_cols["Done"]})[0] == 403
            assert srv.req("POST", f"/items/{alpha_id}/board", CAROL, {"action": "disable"})[0] == 403
            assert srv.req("POST", f"/items/{alpha_id}/comments", CAROL, {"body": "Nope"})[0] == 403
            assert srv.req("DELETE", f"/items/{alpha_id}", CAROL)[0] == 403
            assert srv.req("POST", "/templates/boards", CAROL, {"name": "Nope"})[0] == 403

            # Member Bob adds a Markdown comment
            st, _, body = srv.req(
                "POST",
                f"/items/{alpha_id}/comments",
                {**BOB, **HX},
                {"body": "Looks *great*! <img src=x onerror=alert(1)>"},
            )
            assert st == 200
            assert "<em>great</em>" in body and "onerror" not in body and "@bob" in body
            cm_match = re.search(r'id="comment-(\d+)"', body)
            assert cm_match, f"comment id not found in {body}"
            bob_comment_id = int(cm_match.group(1))
            # Verify .Authz.Can saw Bob's newly committed comment and rendered Edit/Delete buttons!
            assert f'hx-get="/comments/{bob_comment_id}/edit"' in body
            assert f'hx-delete="/comments/{bob_comment_id}"' in body

            # Member Dave CANNOT edit or delete Bob's comment -> 403!
            assert srv.req("GET", f"/comments/{bob_comment_id}/edit", DAVE)[0] == 403
            assert srv.req("POST", f"/comments/{bob_comment_id}", DAVE, {"body": "Hijack"})[0] == 403
            assert srv.req("DELETE", f"/comments/{bob_comment_id}", DAVE)[0] == 403
            assert srv.req("POST", f"/comments/{bob_comment_id}/delete", DAVE)[0] == 403

            # Member Bob CAN edit his own comment
            st, _, body = srv.req("GET", f"/comments/{bob_comment_id}/edit", {**BOB, **HX})
            assert st == 200 and "<textarea" in body
            st, _, body = srv.req("POST", f"/comments/{bob_comment_id}", {**BOB, **HX}, {"body": "Updated by **bob**"})
            assert st == 200 and "<strong>bob</strong>" in body

            # Admin Alice CAN edit and delete Bob's comment
            st, _, body = srv.req("POST", f"/comments/{bob_comment_id}", {**ALICE, **HX}, {"body": "Moderated by admin"})
            assert st == 200 and "Moderated by admin" in body
            st, _, body = srv.req("DELETE", f"/comments/{bob_comment_id}", {**ALICE, **HX})
            assert st == 200 and "Moderated by admin" not in body

            # Member Bob gets 403 on ALL admin template routes
            assert srv.req("POST", "/templates/boards", BOB, {"name": "Blocked"})[0] == 403
            assert srv.req("POST", "/templates/hierarchies", BOB, {"name": "Blocked"})[0] == 403
            assert srv.req("POST", "/templates/hierarchies/2/activate", BOB)[0] == 403
            assert srv.req("DELETE", "/templates/boards/3", BOB)[0] == 403

            # 10. Custom board templates & transition matrix (admin)
            st, _, body = srv.req(
                "POST",
                "/templates/boards",
                {**ALICE, **HX},
                {"name": "QA Board", "description": "Custom QA", "columns": "Open, Testing, Verified", "strict_progression": "1"},
            )
            assert st == 200 and "QA Board" in body
            qa_bt_id = None
            for card in body.split('id="board-template-')[1:]:
                cid = int(card.split('"', 1)[0])
                if "<h3>" in card and "QA Board" in card.split("</h3>", 1)[0]:
                    qa_bt_id = cid
                    break
            assert qa_bt_id is not None and qa_bt_id > 3, f"QA Board card not found: {qa_bt_id}"

            # Add custom column, edit column, delete column, apply preset & custom checkbox matrix
            st, _, body = srv.req(
                "POST",
                f"/templates/boards/{qa_bt_id}/columns",
                {**ALICE, **HX},
                {"name": "Closed", "position": "3", "color": "#10b981", "is_done": "1"},
            )
            assert st == 200 and "Closed" in body

            qa_card = body.split(f'id="board-template-{qa_bt_id}"', 1)[1].split("</article>", 1)[0]
            qa_col_ids = list(dict.fromkeys(re.findall(rf'/templates/boards/{qa_bt_id}/columns/(\d+)"', qa_card)))
            assert len(qa_col_ids) == 4, f"expected 4 QA columns, got {qa_col_ids}"

            # Edit the 4th column
            st, _, body = srv.req(
                "POST",
                f"/templates/boards/{qa_bt_id}/columns/{qa_col_ids[3]}",
                {**ALICE, **HX},
                {"name": "Archived", "position": "3", "color": "#059669", "is_done": "1"},
            )
            assert st == 200 and "Archived" in body

            # Edit board settings
            st, _, body = srv.req(
                "POST",
                f"/templates/boards/{qa_bt_id}",
                {**ALICE, **HX},
                {"name": "QA Board", "description": "Updated QA", "strict_progression": "1"},
            )
            assert st == 200 and "Updated QA" in body

            st, _, body = srv.req(
                "POST",
                f"/templates/boards/{qa_bt_id}/transitions",
                {**ALICE, **HX},
                {"preset": "forward"},
            )
            assert st == 200 and "forward-only" in body

            # Save custom checkbox matrix
            st, _, body = srv.req(
                "POST",
                f"/templates/boards/{qa_bt_id}/transitions",
                {**ALICE, **HX},
                [("transition", f"{qa_col_ids[0]}:{qa_col_ids[1]}"), ("transition", f"{qa_col_ids[1]}:{qa_col_ids[2]}")],
            )
            assert st == 200 and "Saved transition matrix" in body

            # Delete the 4th column
            st, _, body = srv.req(
                "POST",
                f"/templates/boards/{qa_bt_id}/columns/{qa_col_ids[3]}/delete",
                {**ALICE, **HX},
            )
            assert st == 200 and "Column removed" in body

            # 11. Custom hierarchy template & locked break-hierarchy (403)
            st, _, body = srv.req(
                "POST",
                "/templates/hierarchies",
                {**ALICE, **HX},
                {"name": "Locked Lab", "description": "No overrides", "root_board_template_id": str(qa_bt_id)},
            )
            assert st == 200 and "Locked Lab" in body
            locked_hid = None
            for card in body.split('id="hierarchy-')[1:]:
                hid = int(card.split('"', 1)[0])
                if "<h3>" in card and "Locked Lab" in card.split("</h3>", 1)[0]:
                    locked_hid = hid
                    break
            assert locked_hid is not None and locked_hid > 2, f"Locked Lab card not found: {locked_hid}"

            # Add depth 1 level with a DIFFERENT child board (Simple Checklist, id=3) to test nested migration!
            st, _, body = srv.req(
                "POST",
                f"/templates/hierarchies/{locked_hid}/levels",
                {**ALICE, **HX},
                {"depth": "1", "item_type_label": "Experiment", "board_template_id": "3"},
            )
            assert st == 200 and "Experiment" in body

            # Activate Locked Lab (allow_break_hierarchy=0) -> migrates BOTH root items (to QA Board)
            # AND nested depth-1 children like Story One (from Standard Kanban to Simple Checklist)!
            st, _, body = srv.req("POST", f"/templates/hierarchies/{locked_hid}/activate", {**ALICE, **HX})
            assert st == 200 and "Activated hierarchy" in body

            # Verify root board now shows QA Board and Epic Alpha is labeled "Experiment"
            st, _, body = srv.req("GET", "/", ALICE)
            assert st == 200 and "QA Board" in body and "Experiment" in body

            # Verify Epic Alpha's nested child Story One was migrated to Simple Checklist and NOT orphaned!
            st, _, body = srv.req("GET", f"/items/{alpha_id}", ALICE)
            assert st == 200 and "Simple Checklist" in body and "Story One" in body

            # Attempting to override board on Epic Alpha while locked returns 403!
            st, _, body = srv.req("POST", f"/items/{alpha_id}/board", {**ALICE, **HX}, {"action": "disable"})
            assert st == 403, f"expected 403 on locked hierarchy override, got {st}"
            st, _, _ = srv.req("POST", f"/items/{alpha_id}/board", ALICE, {"action": "disable"})
            assert st == 403

            # Switch back to Product Delivery (id=1) -> migrates Story One back to Standard Kanban too
            assert srv.req("POST", "/templates/hierarchies/1/activate", {**ALICE, **HX})[0] == 200
            st, _, body = srv.req("GET", f"/items/{alpha_id}", ALICE)
            assert st == 200 and "Standard Kanban" in body and "Story One" in body

            # 12. Live sync via dotbus + SSE (root & item streams)
            test_sse_stream(
                port,
                "/events",
                CAROL,
                lambda: srv.req("POST", "/items", {**BOB, **HX}, {"title": "SSE Live Card"}),
                expected_kind="board",
            )
            test_sse_stream(
                port,
                f"/items/{alpha_id}/events",
                CAROL,
                lambda: srv.req("POST", f"/items/{alpha_id}/comments", {**BOB, **HX}, {"body": "Live comment via SSE"}),
                expected_kind="comments",
            )
            test_sse_stream(
                port,
                f"/items/{alpha_id}/events",
                CAROL,
                lambda: srv.req("POST", f"/items/{alpha_id}/description", {**BOB, **HX}, {"description": "Live desc via SSE"}),
                expected_kind="description",
            )

            # 12b. Concurrent writes (serialized on DB max_open_conns=1) + concurrent reads (parallel on RDB)
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                write_futs = [
                    pool.submit(srv.req, "POST", "/items", {**BOB, **HX}, {"title": f"Concurrent {i}"})
                    for i in range(10)
                ]
                read_futs = [
                    pool.submit(srv.req, "GET", "/", CAROL)
                    for _ in range(10)
                ]
                for f in write_futs + read_futs:
                    st, _, _ = f.result()
                    assert st == 200, f"concurrent request failed with status {st}"
            st, _, body = srv.req("GET", "/", CAROL)
            assert st == 200
            for i in range(10):
                assert f"Concurrent {i}" in body, f"missing Concurrent {i} after parallel writes"

            # 13. Delete item (cascades cleanly)
            st, hdrs, _ = srv.req("DELETE", f"/items/{beta_id}", {**BOB, **HX})
            assert st == 200 and hdrs.get("Hx-Redirect", hdrs.get("HX-Redirect")) == "/"
            st, _, body = srv.req("GET", f"/items/{beta_id}", BOB)
            assert st == 404

            # Delete unused custom board template & inactive hierarchy
            st, _, _ = srv.req("DELETE", f"/templates/hierarchies/{locked_hid}", {**ALICE, **HX})
            assert st == 200
            st, _, _ = srv.req("DELETE", f"/templates/boards/{qa_bt_id}", {**ALICE, **HX})
            assert st == 200

        finally:
            logs = srv.stop()

        # 14. Assert ZERO WARN / ERROR lines in Caddy / xtemplate server logs
        benign_caddy_warns = {
            "admin endpoint disabled",
            "HTTP/2 skipped because it requires TLS",
            "HTTP/3 skipped because it requires TLS",
            "exiting; byeee!! 👋",
        }
        bad_lines = []
        for line in logs.splitlines():
            if "level=WARN" in line or "level=ERROR" in line:
                bad_lines.append(line)
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            lvl = str(rec.get("level", "")).lower()
            if lvl in ("warn", "error") and rec.get("msg") not in benign_caddy_warns:
                bad_lines.append(line)
        if bad_lines:
            print("UNEXPECTED WARN/ERROR LOG LINES:", file=sys.stderr)
            for l in bad_lines:
                print(" ", l, file=sys.stderr)
            sys.exit(1)

        print("ALL E2E TESTS PASSED (0 WARN / 0 ERROR lines in Caddy + xtemplate server logs)!")


if __name__ == "__main__":
    run_suite()
