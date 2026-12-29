from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
from typing import Any
import urllib.parse
import urllib.request

FMP_EOD_URL = "https://financialmodelingprep.com/stable/historical-price-eod/full"


@dataclass(frozen=True)
class FMPLoaderConfig:
    api_key: str = ""
    timeout_seconds: float = 15.0
    cache_dir: Path | None = None
    cache_ttl_seconds: int = 3600
    lookback_days: int = 45
    gap_down_threshold_pct: float = -15.0

    @classmethod
    def from_env(cls, cache_dir: str | Path | None = None) -> "FMPLoaderConfig":
        key = (os.getenv("FMP_KEY") or os.getenv("FMP_API_KEY") or "").strip()
        env_cache = cache_dir or os.getenv("FMP_CACHE_DIR")
        return cls(
            api_key=key,
            cache_dir=Path(env_cache) if env_cache else None,
        )


def _normalize_cutoff(as_of_date: str) -> str:
    raw = (as_of_date or "").strip()
    if not raw:
        raise ValueError("as_of_date is required for point-in-time FMP loading")
    return raw[:10]


def _classify_candle_posture(
    open_px: float, high_px: float, low_px: float, close_px: float
) -> tuple[float, str]:
    span = high_px - low_px
    if span <= 0.0:
        return 0.5, "Neutral"
    pos = (close_px - low_px) / span
    if pos <= 0.25:
        return round(pos, 4), "Closed at Lows"
    if pos >= 0.75 and close_px >= open_px:
        return round(pos, 4), "Recovered"
    return round(pos, 4), "Neutral"


def _compute_atr_pct(bars: list[dict[str, Any]], period: int = 14) -> float | None:
    if len(bars) < 2:
        return None
    trs: list[float] = []
    start = max(1, len(bars) - period)
    for idx in range(start, len(bars)):
        prev_close = float(bars[idx - 1].get("close") or bars[idx - 1].get("adjClose") or 0.0)
        high_px = float(bars[idx].get("high") or 0.0)
        low_px = float(bars[idx].get("low") or 0.0)
        close_px = float(bars[idx].get("close") or bars[idx].get("adjClose") or 0.0)
        if prev_close <= 0.0 or close_px <= 0.0:
            continue
        tr = max(high_px - low_px, abs(high_px - prev_close), abs(low_px - prev_close))
        trs.append((tr / close_px) * 100.0)
    if not trs:
        return None
    return round(sum(trs) / len(trs), 2)


class FMPLoader:
    def __init__(self, config: FMPLoaderConfig | None = None) -> None:
        self.config = config or FMPLoaderConfig.from_env()

    def _cache_path(self, symbol: str, from_date: str, to_date: str) -> Path | None:
        if self.config.cache_dir is None:
            return None
        digest = hashlib.sha256(f"{symbol}:{from_date}:{to_date}".encode("utf-8")).hexdigest()[:16]
        return self.config.cache_dir / f"{symbol}_{to_date}_{digest}.json"

    def _read_cache(self, path: Path | None) -> Any | None:
        if path is None or not path.is_file():
            return None
        age = datetime.now().timestamp() - path.stat().st_mtime
        if age > self.config.cache_ttl_seconds:
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_cache(self, path: Path | None, payload: Any) -> None:
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def fetch_historical_eod(self, symbol: str, as_of_date: str) -> list[dict[str, Any]]:
        ticker = (symbol or "").strip().upper()
        if not ticker:
            raise ValueError("symbol is required")
        cutoff = _normalize_cutoff(as_of_date)
        if not self.config.api_key:
            raise RuntimeError("Missing FMP_KEY (or FMP_API_KEY) in environment")

        cutoff_dt: date = datetime.strptime(cutoff, "%Y-%m-%d").date()
        from_date = (cutoff_dt - timedelta(days=max(self.config.lookback_days, 20) * 2)).isoformat()

        cache_path = self._cache_path(ticker, from_date, cutoff)
        payload = self._read_cache(cache_path)
        if payload is None:
            query = urllib.parse.urlencode(
                {
                    "symbol": ticker,
                    "from": from_date,
                    "to": cutoff,
                    "apikey": self.config.api_key,
                }
            )
            url = f"{FMP_EOD_URL}?{query}"
            with urllib.request.urlopen(url, timeout=self.config.timeout_seconds) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            self._write_cache(cache_path, payload)

        rows = payload.get("historical", payload) if isinstance(payload, dict) else payload
        bars = [
            row
            for row in (rows or [])
            if isinstance(row, dict) and str(row.get("date", ""))[:10] <= cutoff
        ]
        bars.sort(key=lambda row: str(row.get("date", "")))
        return bars

    def build_market_snapshot(self, symbol: str, as_of_date: str) -> dict[str, Any]:
        ticker = (symbol or "").strip().upper()
        cutoff = _normalize_cutoff(as_of_date)
        missing_fields = ["short_interest_pct", "borrow_fee"]

        try:
            bars = self.fetch_historical_eod(ticker, cutoff)
        except Exception as exc:
            return {
                "ticker": ticker,
                "as_of_date": cutoff,
                "source": "fmp",
                "error": str(exc),
                "missing_fields": ["ohlcv", "gap_pct", "eod_candle_posture", *missing_fields],
            }

        if len(bars) < 2:
            return {
                "ticker": ticker,
                "as_of_date": cutoff,
                "source": "fmp",
                "error": "insufficient_bars",
                "missing_fields": ["prev_close", "gap_pct", "eod_candle_posture", *missing_fields],
            }

        prev_bar, last_bar = bars[-2], bars[-1]
        prev_close = float(prev_bar.get("close") or prev_bar.get("adjClose") or 0.0)
        open_px = float(last_bar.get("open") or 0.0)
        high_px = float(last_bar.get("high") or 0.0)
        low_px = float(last_bar.get("low") or 0.0)
        close_px = float(last_bar.get("close") or last_bar.get("adjClose") or 0.0)
        volume = float(last_bar.get("volume") or 0.0)

        gap_pct = ((open_px - prev_close) / prev_close * 100.0) if prev_close > 0.0 else 0.0
        range_pos, posture = _classify_candle_posture(open_px, high_px, low_px, close_px)
        atr_pct_14d = _compute_atr_pct(bars, period=14)
        if atr_pct_14d is None:
            missing_fields.append("atr_pct_14d")

        recent_vols = [float(b.get("volume") or 0.0) for b in bars[-20:]]
        avg_dollar_vol_20d = (sum(recent_vols) / len(recent_vols)) * close_px if recent_vols else 0.0

        return {
            "ticker": ticker,
            "as_of_date": cutoff,
            "price_as_of_date": str(last_bar.get("date", ""))[:10],
            "source": "fmp",
            "prev_close": prev_close,
            "open": open_px,
            "high": high_px,
            "low": low_px,
            "close": close_px,
            "volume": volume,
            "avg_dollar_volume_20d": round(avg_dollar_vol_20d, 2),
            "gap_pct": round(gap_pct, 2),
            "overnight_gap_detected": gap_pct <= self.config.gap_down_threshold_pct,
            "range_pos_pct": range_pos,
            "eod_candle_posture": posture,
            "atr_pct_14d": atr_pct_14d,
            "missing_fields": missing_fields,
        }
    def load_many(self, symbols: list[str], as_of_date: str) -> list[dict[str, Any]]:
        deduped = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))
        return [self.build_market_snapshot(symbol, as_of_date) for symbol in deduped]
