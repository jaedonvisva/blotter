"""Run the real kraken tool, through Blotter's reader, against a stand-in Kraken on this machine.

    .venv/bin/python scripts/live_reader_check.py

Nothing reaches Kraken: the tool gets a temporary home folder, a made-up key passed on its command line (no stored
key is read or changed) and a local address. Certificate checking is off for that address only, because the
stand-in's certificate is made on the spot. It checks that the
tool's output is what Blotter expects to parse. The stand-in's replies follow Kraken's REST documentation, so it says
nothing about what a real account returns."""
from __future__ import annotations

import base64
import json
import os
import shlex
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from trade_agent_view.watch import connect as setup
from trade_agent_view.watch.hook import handle
from trade_agent_view.watch.live import LiveAccount, kraken_reader

KRAKEN = str(Path(__file__).resolve().parents[1] / ".tools" / "kraken")
NOW = time.time()
def order(status, kind, price, filled, closed=True, pair="XBTUSD"):
    """A whole order as the REST API documents it: the tool refuses replies with fields missing."""
    row = {"refid": None, "userref": 0, "status": status, "opentm": NOW - 60, "starttm": 0, "expiretm": 0,
           "vol": "0.00010000", "vol_exec": filled, "cost": "0", "fee": "0", "price": "0", "stopprice": "0",
           "limitprice": "0", "misc": "", "oflags": "fciq", "reason": None,
           "descr": {"pair": pair, "type": "buy", "ordertype": kind, "price": price, "price2": "0",
                     "leverage": "none", "order": "buy", "close": ""}}
    return {**row, "closetm": NOW - 50} if closed else row


def fill(order_id, pair, price, amount):
    return {"ordertxid": order_id, "postxid": "", "ordertype": "market", "cost": "4.80", "margin": "0", "misc": "",
            "trade_id": 1, "maker": False, "pair": pair, "time": NOW - 50, "type": "buy", "price": price,
            "vol": amount, "fee": "0.02"}


REPLIES = {
    "Balance": {"ZCAD": "15.1800", "XXBT": "0.0001000000", "XBT.F": "0.0000200000", "XETH": "0.0050000000"},
    "OpenOrders": {"open": {"OOPEN1": order("open", "limit", "20000.0", "0", closed=False)}},
    "ClosedOrders": {"closed": {"ODONE1": order("closed", "market", "0", "0.00010000"),
                                "ODONE2": order("closed", "market", "0", "0.00500000", pair="ETHCAD")}, "count": 2},
    "TradesHistory": {"trades": {"TFILL1": fill("ODONE1", "XXBTZUSD", "48000.0", "0.00010000"),
                                 "TFILL2": fill("ODONE2", "XETHZCAD", "2100.0", "0.00500000")}, "count": 2},
}
asked: list[str] = []


class Stand(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        name = self.path.rsplit("/", 1)[-1].split("?")[0]
        asked.append(self.path)
        body = json.dumps({"error": [], "result": REPLIES[name]} if name in REPLIES
                          else {"error": ["EGeneral:Unknown method"]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


home = Path(tempfile.mkdtemp(prefix="tav-live-check-"))
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                "-keyout", str(home / "tls.key"), "-out", str(home / "tls.crt")], check=True, capture_output=True)
server = ThreadingHTTPServer(("127.0.0.1", 0), Stand)
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain(home / "tls.crt", home / "tls.key")
server.socket = tls.wrap_socket(server.socket, server_side=True)
threading.Thread(target=server.serve_forever, daemon=True).start()

(home / "secret").write_text(base64.b64encode(b"not-a-real-secret" * 4).decode())
tool = home / "kraken"  # every call goes to the stand-in with the made-up key, whatever else is configured
tool.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(a) for a in (
    KRAKEN, "--api-url", f"https://127.0.0.1:{server.server_port}", "--danger-allow-any-url-host",
    "--danger-accept-invalid-certs", "--api-key", "not-a-real-key", "--api-secret-file", str(home / "secret"))) + ' "$@"\n')
tool.chmod(0o700)
os.environ.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))

account = LiveAccount(kraken_reader(str(tool)), lambda: datetime.now(timezone.utc))
account.refresh()
state = account.state()
print("requests:", asked)
print(json.dumps(state, indent=1))
assert {c: v["total"] for c, v in state["balances"].items()} == {"CAD": "15.18", "BTC": "0.00012", "ETH": "0.005"}
assert [o["order_id"] for o in state["open_orders"]] == ["OOPEN1"]
assert sorted((t["coin"], t["quote"]) for t in state["trades"]) == [("BTC", "USD"), ("ETH", "CAD")]
assert all(p.split("/")[-1].split("?")[0] in REPLIES for p in asked)
print("OK: the tool's output parsed")

# The whole path: tav connect --live, tav watch, and a report that the account does not show.
project = home / "bot"
project.mkdir()
(home / "kraken-mcp").symlink_to(Path(KRAKEN).with_name("kraken-mcp"))  # market data is public and needs no key
env = {**os.environ, "TAV_HOME": str(home / "tav"), "TAV_KRAKEN_DIR": str(home)}
tav = str(Path(sys.executable).parent / "tav")
subprocess.run([tav, "connect", str(project), "--live", "--currency", "CAD"], env=env, check=True, capture_output=True)
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
log = (home / "watch.log").open("w")
watcher = subprocess.Popen([tav, "watch", str(project), "--port", str(port)], env=env, stdout=log,
                           stderr=subprocess.STDOUT)
try:
    for _ in range(60):
        time.sleep(1)
        try:
            if httpx.get(f"http://127.0.0.1:{port}/api/status", timeout=2).json()["last_poll"]:
                break
        except (httpx.HTTPError, KeyError, ValueError):
            pass
    else:
        raise SystemExit("tav watch did not come up: " + (home / "watch.log").read_text()[-800:])
    handle({"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "mcp__blotter__report_position",
            "tool_use_id": "r", "tool_input": {"holdings": [{"coin": "BTC", "amount": 0.00012, "open_buy": 0.0001},
                                                            {"coin": "ETH", "amount": 2}]}},
           setup.load(project, home / "tav").dir / "spool.jsonl", datetime.now(timezone.utc))
    time.sleep(32)  # past the next reading of the account
    said = (home / "watch.log").read_text()
    page = httpx.get(f"http://127.0.0.1:{port}/").text
    assert "Agent reported something its account does not show" in said or "false_claim" in said, said[-800:]
    assert "Real account, read-only" in page and "C$" in page
    assert "2 ETH held" in said, said[-800:]
    print("OK: tav watch flagged a false report against the stand-in account")
finally:
    watcher.terminate()
    watcher.wait(20)
    server.shutdown()
