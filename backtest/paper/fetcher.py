"""
Incremental candle fetcher — pulls the most-recent COMPLETED M30 bars from
OANDA REST and appends them to the local parquet store. Idempotent: existing
bars are deduplicated by timestamp.
"""

from __future__ import annotations

import datetime
import logging
import os
from pathlib import Path
from typing import List, Optional

import pandas as pd
import requests
from dotenv import load_dotenv


logger = logging.getLogger(__name__)

CANDLES_DIR = Path(__file__).resolve().parent.parent / "data" / "candles"

API_HOSTS = {
    "practice": "https://api-fxpractice.oanda.com",
    "live": "https://api-fxtrade.oanda.com",
}


def _load_env():
    here = Path(__file__).resolve().parent
    for candidate in [here.parent / ".env", here.parent.parent / ".env"]:
        if candidate.exists():
            load_dotenv(candidate)
    load_dotenv()


def _oanda_session():
    _load_env()
    token = os.getenv("OANDA_API_TOKEN")
    env = (os.getenv("OANDA_ENV") or "practice").lower()
    if not token:
        raise RuntimeError("OANDA_API_TOKEN missing — see backtest/.env.example")
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Accept-Datetime-Format": "RFC3339"})
    return s, API_HOSTS[env]


def find_parquet_for_pair(pair: str, granularity: str = "M30") -> Optional[Path]:
    matches = sorted(CANDLES_DIR.glob(f"{pair}_{granularity}_*.parquet"))
    return matches[-1] if matches else None


def latest_candle_time(pair: str, granularity: str = "M30") -> Optional[datetime.datetime]:
    p = find_parquet_for_pair(pair, granularity)
    if p is None:
        return None
    df = pd.read_parquet(p)
    if df.empty:
        return None
    return pd.Timestamp(df["timestamp"].iloc[-1]).to_pydatetime()


def fetch_new_candles(pair: str, granularity: str = "M30", count: int = 200) -> List[dict]:
    """Fetch the most-recent `count` completed candles from OANDA. Caller filters
    duplicates against existing parquet."""
    session, host = _oanda_session()
    url = f"{host}/v3/instruments/{pair}/candles"
    params = {"granularity": granularity, "count": count, "price": "M"}
    resp = session.get(url, params=params, timeout=30)
    if resp.status_code != 200:
        raise RuntimeError(f"OANDA error {resp.status_code} on {pair}: {resp.text[:300]}")
    out = []
    for c in resp.json().get("candles", []):
        if not c.get("complete"):
            continue
        mid = c["mid"]
        out.append({
            "timestamp": datetime.datetime.strptime(c["time"][:19], "%Y-%m-%dT%H:%M:%S"),
            "open": float(mid["o"]),
            "high": float(mid["h"]),
            "low": float(mid["l"]),
            "close": float(mid["c"]),
            "volume": int(c["volume"]),
        })
    return out


def append_to_parquet(pair: str, new_bars: List[dict], granularity: str = "M30") -> int:
    """Append new bars to the local parquet, dedup by timestamp. Returns count appended."""
    if not new_bars:
        return 0
    # Ensure candles dir exists — on Railway / fresh containers it won't.
    CANDLES_DIR.mkdir(parents=True, exist_ok=True)
    new_df = pd.DataFrame(new_bars)
    existing_path = find_parquet_for_pair(pair, granularity)
    if existing_path is None:
        # No existing parquet — create fresh one.
        first_ts = new_df["timestamp"].min().date()
        last_ts = new_df["timestamp"].max().date()
        out = CANDLES_DIR / f"{pair}_{granularity}_{first_ts}_to_{last_ts}.parquet"
        new_df.to_parquet(out, index=False)
        return len(new_df)

    existing = pd.read_parquet(existing_path)
    before = len(existing)
    merged = pd.concat([existing, new_df], ignore_index=True)
    merged = merged.drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    appended = len(merged) - before
    if appended > 0:
        # Rename file to reflect new last date so it stays discoverable.
        first_ts = pd.Timestamp(merged["timestamp"].iloc[0]).date()
        last_ts = pd.Timestamp(merged["timestamp"].iloc[-1]).date()
        new_path = CANDLES_DIR / f"{pair}_{granularity}_{first_ts}_to_{last_ts}.parquet"
        merged.to_parquet(new_path, index=False)
        # Remove the old file if it has a different name.
        if new_path != existing_path:
            try: existing_path.unlink()
            except OSError: pass
    return appended


def refresh_pair(pair: str, granularity: str = "M30") -> int:
    """Fetch + append in one call. Returns number of new bars added."""
    bars = fetch_new_candles(pair, granularity, count=200)
    return append_to_parquet(pair, bars, granularity)
