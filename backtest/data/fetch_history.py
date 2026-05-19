#!/usr/bin/env python3
"""
OANDA v20 historical candle fetcher.

One-time CLI to dump multi-year M30 candle data for the backtest. Writes
parquet files to ./candles/ next to this script.

Usage:
    python backtest/data/fetch_history.py
    python backtest/data/fetch_history.py --pairs EUR_USD GBP_USD --years 2
    python backtest/data/fetch_history.py --from 2024-01-01 --to 2026-01-01

Env required (in backtest/.env or any .env on the lookup chain):
    OANDA_API_TOKEN     practice or live token from the OANDA dashboard
    OANDA_ENV           "practice" (default) or "live"
"""

import argparse
import datetime
import logging
import os
import sys
import time
from pathlib import Path

import pandas as pd
import requests
from dotenv import load_dotenv

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

INSTRUMENTS = ["EUR_USD", "GBP_USD", "EUR_GBP"]
DEFAULT_GRANULARITY = "M30"
MAX_CANDLES_PER_REQ = 5000
REQUEST_SPACING_S = 0.25

CANDLES_DIR = Path(__file__).resolve().parent / "candles"

API_HOSTS = {
    "practice": "https://api-fxpractice.oanda.com",
    "live": "https://api-fxtrade.oanda.com",
}


def utc(dt: datetime.datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")


def fetch_instrument(session, host, instrument, granularity, start, end):
    rows = []
    cursor = start
    url = f"{host}/v3/instruments/{instrument}/candles"
    while cursor < end:
        params = {
            "granularity": granularity,
            "from": utc(cursor),
            "count": MAX_CANDLES_PER_REQ,
            "price": "M",
        }
        logger.info("  GET %s from=%s (have %d bars)", instrument, cursor.date(), len(rows))
        resp = session.get(url, params=params, timeout=30)
        if resp.status_code != 200:
            raise SystemExit(f"OANDA error {resp.status_code} on {instrument}: {resp.text[:300]}")
        candles = resp.json().get("candles", [])
        if not candles:
            break
        last_time = None
        for c in candles:
            ts = datetime.datetime.strptime(c["time"][:19], "%Y-%m-%dT%H:%M:%S")
            last_time = ts
            if ts >= end:
                break
            if not c.get("complete"):
                continue
            mid = c["mid"]
            rows.append({
                "timestamp": ts,
                "open": float(mid["o"]),
                "high": float(mid["h"]),
                "low": float(mid["l"]),
                "close": float(mid["c"]),
                "volume": int(c["volume"]),
            })
        if last_time is None or last_time <= cursor or last_time >= end:
            break
        cursor = last_time + datetime.timedelta(seconds=1)
        time.sleep(REQUEST_SPACING_S)
    return rows


def write_parquet(instrument, granularity, start, end, rows):
    if not rows:
        logger.warning("No data for %s, skipping write", instrument)
        return
    df = pd.DataFrame(rows).drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    filename = f"{instrument}_{granularity}_{start.strftime('%Y-%m-%d')}_to_{end.strftime('%Y-%m-%d')}.parquet"
    path = CANDLES_DIR / filename
    df.to_parquet(path, index=False)
    logger.info("  -> %s  (%d bars, %s to %s)",
                path.name, len(df), df["timestamp"].iloc[0], df["timestamp"].iloc[-1])


def parse_args():
    p = argparse.ArgumentParser(description="Fetch OANDA historical candles to parquet")
    p.add_argument("--pairs", nargs="+", default=INSTRUMENTS,
                   help="Instruments (default: EUR_USD GBP_USD EUR_GBP)")
    p.add_argument("--granularity", default=DEFAULT_GRANULARITY, help="Candle granularity (default: M30)")
    p.add_argument("--years", type=int, default=2, help="Years of history (default: 2)")
    p.add_argument("--from", dest="start", default=None, help="Start date YYYY-MM-DD (overrides --years)")
    p.add_argument("--to", dest="end", default=None, help="End date YYYY-MM-DD (default: today UTC)")
    args = p.parse_args()
    end = datetime.datetime.strptime(args.end, "%Y-%m-%d") if args.end else datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    start = (datetime.datetime.strptime(args.start, "%Y-%m-%d")
             if args.start else end - datetime.timedelta(days=365 * args.years))
    return args.pairs, args.granularity, start, end


def main():
    pairs, granularity, start, end = parse_args()

    here = Path(__file__).resolve().parent
    for candidate in [here.parent / ".env", here.parent.parent / ".env"]:
        if candidate.exists():
            load_dotenv(candidate)
    load_dotenv()

    token = os.getenv("OANDA_API_TOKEN")
    env = (os.getenv("OANDA_ENV") or "practice").lower()
    if not token:
        raise SystemExit("OANDA_API_TOKEN missing. Set it in backtest/.env (see .env.example).")
    if env not in API_HOSTS:
        raise SystemExit(f"OANDA_ENV must be 'practice' or 'live', got: {env}")
    host = API_HOSTS[env]

    CANDLES_DIR.mkdir(parents=True, exist_ok=True)
    logger.info("OANDA %s | %s %s | %s -> %s", env, pairs, granularity, start.date(), end.date())

    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {token}",
        "Accept-Datetime-Format": "RFC3339",
    })

    for instrument in pairs:
        logger.info("Fetching %s", instrument)
        rows = fetch_instrument(session, host, instrument, granularity, start, end)
        write_parquet(instrument, granularity, start, end, rows)

    logger.info("Done.")


if __name__ == "__main__":
    main()
