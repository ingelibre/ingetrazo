# SPDX-License-Identifier: GPL-3.0-or-later
"""The MCP server reads and writes its stdio as UTF-8, whatever the
locale says. On Windows the pipes default to cp1252, and a «Küche» sent
by the client arrived as «KÃ¼che»."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ingetrazo_mcp.py"


def test_non_ascii_from_the_client_arrives_unchanged():
    # Force the Windows situation on every platform: a non-UTF-8 locale
    # encoding for the pipes.
    env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "Küche_Straße", "arguments": {}}}
    out = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=str(ROOT), env=env,
        input=(json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"),
        capture_output=True, timeout=60)
    reply = json.loads(out.stdout.decode("utf-8").splitlines()[0])
    # An unknown tool's error names it, so the name shows what arrived.
    text = reply["result"]["content"][0]["text"]
    assert text == "Unknown tool: Küche_Straße", text


def test_run_python_keeps_the_accents_both_ways(tmp_path):
    # Carlos Rios, 27-11, Windows: the texts of run_python with «º í ç ×»
    # arrived mis-decoded (UTF-8 read as cp1252) and had to be fixed with
    # an encode/decode afterwards. A fake bridge records the code it gets
    # and prints it back; neither way may change a character.
    import socket
    import threading

    code = 'print("Nº 3 — pilar 20×40, laje de cobertura, ação, Küche")'
    received = []
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    server.settimeout(30)
    port = server.getsockname()[1]

    def serve():
        try:
            while True:
                conn, _ = server.accept()
                with conn, conn.makefile("rb") as stream:
                    req = json.loads(stream.readline())
                    if req["tool"] == "list_documents":
                        result = {"documents": [{"instance_id": "i",
                                                 "document_id": "i:d"}]}
                    else:
                        received.append(req["args"]["code"])
                        result = {"stdout": req["args"]["code"][7:-2],
                                  "changed": False}
                    conn.sendall((json.dumps({"id": req["id"], "ok": True,
                                              "result": result}) + "\n")
                                 .encode())
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0",
               INGETRAZO_AI_PORT=str(port),
               INGETRAZO_AI_REGISTRY=str(tmp_path / "registry"))
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "run_python",
                      "arguments": {"document_id": "i:d", "code": code}}}
    try:
        out = subprocess.run(
            [sys.executable, str(SCRIPT)], cwd=str(ROOT), env=env,
            input=(json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"),
            capture_output=True, timeout=60)
    finally:
        server.close()
    assert received == [code]
    reply = json.loads(out.stdout.decode("utf-8").splitlines()[0])
    text = reply["result"]["content"][0]["text"]
    assert text.splitlines()[0] == ("Nº 3 — pilar 20×40, laje de cobertura, "
                                    "ação, Küche"), text
