"""Command line entry point: `python -m tradebot <command>`."""
from __future__ import annotations

import argparse
import logging
import sys

from tradebot.config import load_config


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tradebot", description="BuyZone: sub-$10 stock scanner + buy-zone watcher")
    p.add_argument("--config", default=None, help="path to config.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="rank the sub-$10 universe on the last year of data and pick the top 10")
    s.add_argument("--offline", action="store_true", help="use synthetic data (no network)")
    s.add_argument("--max-tickers", type=int, default=None, help="cap universe size (debug)")
    s.add_argument("--no-fundamentals", action="store_true")
    s.add_argument("--no-validate", action="store_true", help="skip the walk-forward validation")
    s.add_argument("--no-notify", action="store_true")
    s.add_argument("--fresh", action="store_true", help="ignore current picks (no hysteresis)")

    e = sub.add_parser("eod", help="after the close: refresh levels for the next session, update paper ledger")
    e.add_argument("--offline", action="store_true")
    e.add_argument("--no-notify", action="store_true")

    w = sub.add_parser("watch", help="check live prices against today's buy zones and alert")
    w.add_argument("--once", action="store_true", help="single pass (for cron / GitHub Actions)")
    w.add_argument("--force", action="store_true", help="run even if the market is closed")
    w.add_argument("--interval", type=int, default=300, help="seconds between passes in loop mode")
    w.add_argument("--offline", action="store_true", help="use synthetic quotes (testing)")
    w.add_argument("--no-notify", action="store_true")

    b = sub.add_parser("backtest", help="walk-forward validation + per-pick signal backtests")
    b.add_argument("--offline", action="store_true")
    b.add_argument("--max-tickers", type=int, default=None)

    sub.add_parser("report", help="re-render dashboards from data/*.json (no network)")
    sub.add_parser("status", help="print the current watchlist and setups")
    sub.add_parser("notify-test", help="send a test notification to every configured channel")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    for noisy in ("yfinance", "peewee", "urllib3", "matplotlib", "curl_cffi"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cfg = load_config(args.config)

    if args.command == "scan":
        from tradebot.pipeline import run_scan
        return run_scan(cfg, offline=args.offline, max_tickers=args.max_tickers,
                        fundamentals=not args.no_fundamentals, validate=not args.no_validate,
                        notify=not args.no_notify, fresh=args.fresh)
    if args.command == "eod":
        from tradebot.pipeline import run_eod
        return run_eod(cfg, offline=args.offline, notify=not args.no_notify)
    if args.command == "watch":
        from tradebot.watcher import run_watch
        return run_watch(cfg, once=args.once, force=args.force, interval=args.interval,
                         offline=args.offline, notify=not args.no_notify)
    if args.command == "backtest":
        from tradebot.pipeline import run_backtest
        return run_backtest(cfg, offline=args.offline, max_tickers=args.max_tickers)
    if args.command == "report":
        from tradebot.pipeline import run_report
        return run_report(cfg)
    if args.command == "status":
        from tradebot.pipeline import print_status
        return print_status(cfg)
    if args.command == "notify-test":
        from tradebot.notify import send_test
        return send_test(cfg)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
