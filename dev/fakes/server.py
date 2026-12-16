#!/usr/bin/env python3
"""CLI entrypoint to run local SimpleFIN and Plaid boundary fake servers."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from dev.fakes import plaid, simplefin


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run local SimpleFIN & Plaid HTTP boundary fakes."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--simplefin-port", type=int, default=9181)
    parser.add_argument("--plaid-port", type=int, default=9182)
    parser.add_argument("--state-dir", type=Path, required=True)
    args = parser.parse_args()

    args.state_dir.mkdir(parents=True, exist_ok=True)
    sfin_srv = simplefin.make_server(
        args.host, args.simplefin_port, args.state_dir / "simplefin.json"
    )
    plaid_srv = plaid.make_server(
        args.host, args.plaid_port, args.state_dir / "plaid.json"
    )

    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: object) -> None:
        stop_event.set()
        threading.Thread(target=sfin_srv.shutdown, daemon=True).start()
        threading.Thread(target=plaid_srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    t1 = threading.Thread(target=sfin_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=plaid_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()

    print(
        f"Boundary fakes ready: SimpleFIN=http://{args.host}:{args.simplefin_port} "
        f"Plaid=http://{args.host}:{args.plaid_port}",
        flush=True,
    )

    try:
        while not stop_event.is_set():
            stop_event.wait(0.5)
    finally:
        sfin_srv.server_close()
        plaid_srv.server_close()


if __name__ == "__main__":
    sys.exit(main())
