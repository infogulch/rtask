#!/usr/bin/env python3
"""Smoke test for `xtemplate lsp` against the real rtask workspace."""

import json
import os
import queue
import subprocess
import sys
import threading
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class LSPClient:
    def __init__(self, args):
        self.proc = subprocess.Popen(
            args,
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.next_id = 1
        self.responses = {}
        self.diagnostics = {}
        self._cond = threading.Condition()
        self._closed = False
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self):
        try:
            while True:
                headers = {}
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        return
                    if line == b"\r\n":
                        break
                    k, v = line.decode("ascii").split(":", 1)
                    headers[k.strip().lower()] = v.strip()
                length = int(headers.get("content-length", 0))
                if length <= 0:
                    return
                body = self.proc.stdout.read(length)
                msg = json.loads(body.decode("utf-8"))
                with self._cond:
                    if "id" in msg and "method" not in msg:
                        self.responses[msg["id"]] = msg
                    elif msg.get("method") == "textDocument/publishDiagnostics":
                        uri = msg["params"]["uri"]
                        self.diagnostics[uri] = msg["params"]["diagnostics"]
                    self._cond.notify_all()
        finally:
            with self._cond:
                self._closed = True
                self._cond.notify_all()

    def send(self, msg):
        raw = json.dumps(msg).encode("utf-8")
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        self.proc.stdin.write(header + raw)
        self.proc.stdin.flush()

    def request(self, method, params, timeout=5.0):
        req_id = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        deadline = time.time() + timeout
        with self._cond:
            while req_id not in self.responses and not self._closed:
                rem = deadline - time.time()
                if rem <= 0:
                    raise TimeoutError(f"Timed out waiting for {method}")
                self._cond.wait(rem)
            if req_id not in self.responses:
                raise RuntimeError(f"LSP closed before responding to {method}")
            return self.responses.pop(req_id)

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def wait_diagnostics(self, uri, predicate, timeout=3.0):
        deadline = time.time() + timeout
        with self._cond:
            while True:
                if uri in self.diagnostics and predicate(self.diagnostics[uri]):
                    return list(self.diagnostics[uri])
                rem = deadline - time.time()
                if rem <= 0 or self._closed:
                    return self.diagnostics.get(uri)
                self._cond.wait(rem)

    def close(self):
        try:
            self.request("shutdown", None, timeout=2.0)
            self.notify("exit", None)
        except Exception:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        return self.proc.stderr.read().decode("utf-8", "replace")


def find_pos(text, needle):
    idx = text.index(needle)
    line = text.count("\n", 0, idx)
    col = idx - (text.rfind("\n", 0, idx) + 1)
    return line, col


def main():
    client = LSPClient(["mise", "exec", "--", "xtemplate", "lsp"])
    results = {}
    try:
        # 1. Initialize (auto-discover config.json from rootUri)
        init = client.request("initialize", {
            "processId": os.getpid(),
            "rootUri": "file://" + ROOT,
            "capabilities": {},
        })
        assert "result" in init, f"initialize failed: {init}"
        results["serverInfo"] = init["result"].get("serverInfo")
        results["capabilities"] = sorted(init["result"]["capabilities"].keys())
        client.notify("initialized", {})

        # 2. Open valid rtask template files and confirm 0 diagnostics emitted
        files = [
            "templates/index.html",
            "templates/.helpers.html",
            "templates/items/{id}.html",
            "templates/items/.routes.html",
            "templates/templates.html",
        ]
        for rel in files:
            abs_p = os.path.join(ROOT, rel)
            uri = "file://" + abs_p
            text = open(abs_p, "r", encoding="utf-8").read()
            client.notify("textDocument/didOpen", {
                "textDocument": {"uri": uri, "languageId": "gotmpl", "version": 1, "text": text}
            })
        time.sleep(0.35)
        for rel in files:
            uri = "file://" + os.path.join(ROOT, rel)
            diags = client.diagnostics.get(uri, [])
            results[f"diag:{rel}"] = len(diags)
            assert len(diags) == 0, f"unexpected diagnostics in {rel}: {diags}"

        # 3. Hover on plugin methods and built-in funcs
        helpers_path = os.path.join(ROOT, "templates/.helpers.html")
        helpers_uri = "file://" + helpers_path
        helpers_text = open(helpers_path, "r", encoding="utf-8").read()

        for needle, label in [
            (".DB.QueryRows", "hover:.DB.QueryRows"),
            (".Authz.Can", "hover:.Authz.Can"),
            (".Bus.Publish", "hover:.Bus.Publish"),
            ("markdown", "hover:markdown"),
            ("sanitizeHtml", "hover:sanitizeHtml"),
            ("humanize", "hover:humanize"),
        ]:
            line, col = find_pos(helpers_text, needle)
            resp = client.request("textDocument/hover", {
                "textDocument": {"uri": helpers_uri},
                "position": {"line": line, "character": col + len(needle) - 2},
            })
            val = (resp.get("result") or {}).get("contents", {}).get("value", "")
            results[label] = val.splitlines()[1] if len(val.splitlines()) > 1 else val[:60]
            assert val, f"empty hover for {needle}: {resp}"

        # 4. Go-to-definition on {{template "kanban-board" .}}
        idx_path = os.path.join(ROOT, "templates/index.html")
        idx_uri = "file://" + idx_path
        idx_text = open(idx_path, "r", encoding="utf-8").read()
        line, col = find_pos(idx_text, '"kanban-board"')
        defn = client.request("textDocument/definition", {
            "textDocument": {"uri": idx_uri},
            "position": {"line": line, "character": col + 3},
        })
        def_res = defn.get("result")
        results["definition:kanban-board"] = def_res
        assert def_res, f"definition failed for kanban-board: {defn}"

        # 5. Find references for kanban-board
        refs = client.request("textDocument/references", {
            "textDocument": {"uri": idx_uri},
            "position": {"line": line, "character": col + 3},
            "context": {"includeDeclaration": True},
        })
        ref_list = refs.get("result") or []
        results["references:kanban-board"] = len(ref_list)
        assert len(ref_list) >= 3, f"expected >=3 references for kanban-board, got {ref_list}"

        # 6. Document symbols on items/.routes.html
        routes_uri = "file://" + os.path.join(ROOT, "templates/items/.routes.html")
        syms = client.request("textDocument/documentSymbol", {
            "textDocument": {"uri": routes_uri},
        })
        sym_list = syms.get("result") or []
        results["documentSymbol:items/.routes.html"] = len(sym_list)
        assert len(sym_list) >= 15, f"expected >=15 symbols in items/.routes.html, got {len(sym_list)}"

        # 7. Live diagnostics on unsaved bad edit
        bad_text = idx_text + '\n{{.DB.NoSuchMethod}}\n{{template "does-not-exist" .}}\n'
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": idx_uri, "version": 2},
            "contentChanges": [{"text": bad_text}],
        })
        bad_diags = client.wait_diagnostics(idx_uri, lambda d: len(d) >= 2)
        results["live_diag_errors"] = [d["message"] for d in (bad_diags or [])]
        assert bad_diags and len(bad_diags) >= 2, f"expected >=2 live diagnostics, got {bad_diags}"

        # 8. Completions on `.DB.` and root `.`
        comp_text = idx_text + "\n{{.DB.}}\n"
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": idx_uri, "version": 3},
            "contentChanges": [{"text": comp_text}],
        })
        line, col = find_pos(comp_text, "{{.DB.}}")
        comp = client.request("textDocument/completion", {
            "textDocument": {"uri": idx_uri},
            "position": {"line": line, "character": col + 6},
        })
        items = comp.get("result") or []
        if isinstance(items, dict):
            items = items.get("items", [])
        labels = [it["label"] for it in items]
        results["completion:.DB."] = labels
        assert "QueryRows" in labels and "Exec" in labels, f"missing SQL completions: {labels}"

        comp_root = idx_text + "\n{{.}}\n"
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": idx_uri, "version": 4},
            "contentChanges": [{"text": comp_root}],
        })
        line, col = find_pos(comp_root, "{{.}}")
        comp2 = client.request("textDocument/completion", {
            "textDocument": {"uri": idx_uri},
            "position": {"line": line, "character": col + 3},
        })
        items2 = comp2.get("result") or []
        if isinstance(items2, dict):
            items2 = items2.get("items", [])
        labels2 = [it["label"] for it in items2]
        results["completion:."] = labels2
        for expected in ("DB", "Bus", "Authz", "Req", "Resp", "Vars", "X"):
            assert expected in labels2, f"missing root completion {expected}: {labels2}"

        # 9. Template target completion inside `{{template "`
        comp_tpl = idx_text + '\n{{template "" .}}\n'
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": idx_uri, "version": 5},
            "contentChanges": [{"text": comp_tpl}],
        })
        line, col = find_pos(comp_tpl, '{{template "" .}}')
        comp3 = client.request("textDocument/completion", {
            "textDocument": {"uri": idx_uri},
            "position": {"line": line, "character": col + 12},
        })
        items3 = comp3.get("result") or []
        if isinstance(items3, dict):
            items3 = items3.get("items", [])
        labels3 = [it["label"] for it in items3]
        results["completion:template_count"] = len(labels3)
        assert "kanban-board" in labels3, f"missing kanban-board in template completions: {labels3[:15]}"

        # 10. Restore valid buffer and confirm diagnostics clear
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": idx_uri, "version": 6},
            "contentChanges": [{"text": idx_text}],
        })
        cleared = client.wait_diagnostics(idx_uri, lambda d: len(d) == 0)
        results["diag_cleared"] = len(cleared) if cleared is not None else "none"
        assert cleared == [], f"expected diagnostics to clear, got {cleared}"

        print("LSP SMOKE TEST PASSED:")
        print(json.dumps(results, indent=2))
    finally:
        stderr = client.close()
        if stderr.strip():
            print("LSP STDERR:", stderr.strip(), file=sys.stderr)


if __name__ == "__main__":
    main()
