"""Run actual generated sender scripts against loopback. Requires Node 22.12+."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "http_data_bridge"
NATIVE = runpy.run_path(str(COMPONENT / "senders.py"))["sender_examples"]
CONTRACTS = json.loads(Path(__file__).with_name("contracts.json").read_text(encoding="utf-8"))
PAYLOAD = CONTRACTS["payload"]
CASES = {"/" + item["name"]: item for item in CONTRACTS["replies"]}

GENERATE = """
import { senderCode } from "./custom_components/http_data_bridge/frontend/senders.js";
import fs from "node:fs";
const { url, payload, capture } = JSON.parse(fs.readFileSync(0, "utf8"));
const result = {};
for (const tab of ["powershell", "curl", "javascript", "php"]) {
  result[tab + "_example"] = senderCode({tab, capture}, url, payload).code;
}
process.stdout.write(JSON.stringify(result));
"""


class Handler(BaseHTTPRequestHandler):
    """Reply with canned status codes, keeping requests in memory."""

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["content-length"]))
        self.server.requests.append((self.path, body, self.headers.get_content_type()))
        case = CASES[self.path]
        if not case["status"]:
            self.close_connection = True
            return
        response = case["body"].encode()
        self.send_response(case["status"])
        self.send_header(
            "Content-Type", "text/html" if self.path == "/html" else "application/json"
        )
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, fmt, *args):
        """Keep logs concise."""


def examples(url: str, capture: bool) -> dict[str, str]:
    """Panel and native examples should match, including escaping and flags."""
    generated = subprocess.run(
        ["node", "--input-type=module", "-e", GENERATE],
        cwd=ROOT,
        check=True,
        input=json.dumps({"payload": PAYLOAD, "url": url, "capture": capture}).encode(),
        capture_output=True,
    )
    panel = json.loads(generated.stdout)
    assert panel == NATIVE(url, PAYLOAD, capture=capture)
    return panel


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--curl-only", action="store_true")
    args = parser.parse_args()
    bash = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else shutil.which("bash")
    commands = {"curl": ([bash], "sh")}
    if not args.curl_only:
        commands.update(
            {
                "powershell": (["pwsh", "-NoProfile", "-NonInteractive", "-File"], "ps1"),
                "javascript": (["node"], "js"),
                "php": (["php"], "php"),
            }
        )
    count = 0
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
        tempfile.TemporaryDirectory() as work,
    ):
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path, case in CASES.items():
                for capture in (False, True):
                    mode = "capture" if capture else "permanent"
                    snippets = examples(f"http://127.0.0.1:{server.server_port}{path}", capture)
                    for language, (command, suffix) in commands.items():
                        label = f"{language} {path} {mode}"
                        script = Path(work) / f"send.{suffix}"
                        script.write_bytes(snippets[f"{language}_example"].encode("utf-8"))
                        server.requests.clear()
                        proc = subprocess.run(
                            [*command, str(script)],
                            check=False,
                            capture_output=True,
                            timeout=40,
                            env={**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"},
                        )
                        assert server.requests == [(path, PAYLOAD.encode(), "application/json")], (
                            label,
                            server.requests,
                            proc.stderr,
                        )
                        assert (proc.returncode == 0) == case[mode], (
                            label,
                            proc.stdout,
                            proc.stderr,
                        )
                        assert case[mode] or proc.stderr.strip(), label
                        if path == "/unmatched" and not capture:
                            assert b"No mappings matched" in proc.stdout + proc.stderr
                        count += 1
        finally:
            server.shutdown()
            thread.join()
    print(f"{count} sender checks passed, including exact UTF-8 bytes and exit status")


if __name__ == "__main__":
    main()
