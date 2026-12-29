import importlib.util
import os
from pathlib import Path
import pytest

pytestmark = pytest.mark.integration

ANCHOR_DATE = "2026-11-19"
ANCHOR_TICKERS = ["GILD", "BCRX", "ARQT", "SABS"]
BENCHMARK_TICKERS = ["XBI", "SPY"]

import sys

def _load_fmp_loader():
    root = Path(__file__).resolve().parents[2]  # .../agents/biotech_catalyst
    candidates = [
        root / "biotech_catalyst" / "skills" / "quant_coordinator" / "scripts" / "fmp_loader.py",
        root / "skills" / "quant_coordinator" / "scripts" / "fmp_loader.py",
        root / "fmp_loader.py",
        root / "biotech_catalyst" / "fmp_loader.py",
        root / "skills" / "quant_coordinator" / "fmp_loader.py",
        root / "biotech_catalyst" / "skills" / "quant_coordinator" / "fmp_loader.py",
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        raise FileNotFoundError(f"fmp_loader.py not found in {[str(p) for p in candidates]}")

    module_name = "fmp_loader_int"
    spec = importlib.util.spec_from_file_location(module_name, str(target))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod

@pytest.fixture(scope="module")
def fmp_loader():
    api_key = (os.getenv("FMP_KEY") or os.getenv("FMP_API_KEY") or "").strip()
    if not api_key:
        pytest.skip("Missing FMP_KEY / FMP_API_KEY for live FMP integration test")

    mod = _load_fmp_loader()
    cache_dir = Path(os.getenv("FMP_CACHE_DIR", ".pytest_cache/fmp_integration"))
    cfg = mod.FMPLoaderConfig(api_key=api_key, cache_dir=cache_dir, cache_ttl_seconds=3600)
    return mod.FMPLoader(cfg)


def test_fmp_historical_eod_cutoff_and_schema(fmp_loader):
    bars = fmp_loader.fetch_historical_eod("GILD", ANCHOR_DATE)
    assert bars, "Expected non-empty historical EOD bars for GILD"

    last_bar = bars[-1]
    assert str(last_bar.get("date", ""))[:10] <= ANCHOR_DATE
    for field in ("open", "high", "low", "close", "volume"):
        assert field in last_bar, f"Missing {field} in FMP EOD bar: {last_bar}"
        assert float(last_bar[field]) >= 0.0


def test_fmp_anchor_snapshots_and_entitlements(fmp_loader):
    as_of_date = os.getenv("TEST_AS_OF_DATE", ANCHOR_DATE)
    snapshots = fmp_loader.load_many(ANCHOR_TICKERS, as_of_date)
    assert len(snapshots) == len(ANCHOR_TICKERS)

    by_ticker = {s["ticker"]: s for s in snapshots}
    report_lines = []
    ok_count = 0

    for ticker in ANCHOR_TICKERS:
        snap = by_ticker[ticker]
        err = snap.get("error")
        report_lines.append(
            f"{ticker}: err={err!r} price_as_of={snap.get('price_as_of_date')} "
            f"close={snap.get('close')} gap_pct={snap.get('gap_pct')} "
            f"posture={snap.get('eod_candle_posture')} atr_pct={snap.get('atr_pct_14d')} "
            f"missing={snap.get('missing_fields')}"
        )
        if not err:
            ok_count += 1
            assert snap["price_as_of_date"] <= as_of_date
            assert snap["close"] > 0.0
            assert snap["eod_candle_posture"] in {"Closed at Lows", "Recovered", "Neutral"}
            assert isinstance(snap["overnight_gap_detected"], bool)

    print("\n" + "\n".join(report_lines))
    assert ok_count >= 1, "No anchor tickers returned clean FMP snapshots:\n" + "\n".join(report_lines)


def test_fmp_benchmarks_for_rule2_pullback_check(fmp_loader):
    as_of_date = os.getenv("TEST_AS_OF_DATE", ANCHOR_DATE)
    snapshots = fmp_loader.load_many(BENCHMARK_TICKERS, as_of_date)
    errors = {s["ticker"]: s["error"] for s in snapshots if s.get("error")}
    assert not errors, f"Benchmark EOD fetch failed: {errors}"
    for snap in snapshots:
        assert snap["price_as_of_date"] <= as_of_date
        assert snap["close"] > 0.0