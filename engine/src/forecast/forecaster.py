"""Monthly forecasting for the agent's `forecast` tool. Code does the maths; the model only explains it.

All methods work on log(1 + value): growth compounds and the range stays above zero.
Candidates (per series, the one with the lowest backtest error wins):
  - ets:         exponential smoothing, damped trend (+ yearly seasonality from 24 complete months)
  - ets_recent:  same, but forced to weigh recent months (smoothing level >= 0.3); a free fit on short
                 series can give recent months zero weight and turn into one straight line
  - growth:      average monthly growth over the last 6 months, carried forward
  - last_value:  next month = last month (the baseline any method must beat)
Backtest: for each of the last 6 months, fit on the months before it and predict it one month ahead;
score = mean absolute % error (MAPE). With too little history to backtest, ets is used unscored.
The incomplete last month is dropped (it would look like a fall). Gaps are filled with 0.
ponytail: one series, monthly only; 6 test months make the winner noisy. Sparse per-SKU demand needs
Croston/TSB instead."""
import math
import re
import warnings

import numpy as np
import pandas as pd
from statsmodels.tsa.exponential_smoothing.ets import ETSModel

MIN_MONTHS, SEASONAL_MONTHS, TEST_MONTHS, GROWTH_MONTHS = 6, 24, 6, 6
Z80 = 1.2816  # normal quantile for an 80% interval
_PERIOD = re.compile(r"^(\d{4})-(\d{2})$")


class ForecastError(ValueError):
    pass


def _month_add(period: str, n: int) -> str:
    y, m = map(int, _PERIOD.match(period).groups())
    k = y * 12 + (m - 1) + n
    return f"{k // 12:04d}-{k % 12 + 1:02d}"


LABELS = {
    "ets": "exponential smoothing (damped trend)",
    "ets_recent": "exponential smoothing weighted to recent months",
    "growth": f"recent growth (average of the last {GROWTH_MONTHS} months)",
    "last_value": "last month's value carried forward",
}


def _ets(z: np.ndarray, h: int, recent: bool):
    seasonal = len(z) >= SEASONAL_MONTHS
    model = ETSModel(pd.Series(z),  # Series: statsmodels' prediction frame needs an index
                     error="add", trend="add", damped_trend=True,
                     seasonal="add" if seasonal else None, seasonal_periods=12 if seasonal else None,
                     bounds={"smoothing_level": (0.3, 0.999)} if recent else None)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # convergence chatter on short series
        fit = model.fit(disp=False)
        f = fit.get_prediction(start=len(z), end=len(z) + h - 1).summary_frame(alpha=0.2)
    return f["mean"].to_numpy(), f["pi_lower"].to_numpy(), f["pi_upper"].to_numpy()


def _random_walk(z: np.ndarray, h: int, step: float, sigma: float):
    k = np.arange(1, h + 1)
    mean = z[-1] + step * k
    return mean, mean - Z80 * sigma * np.sqrt(k), mean + Z80 * sigma * np.sqrt(k)


def _growth(z: np.ndarray, h: int):
    d = np.diff(z[-GROWTH_MONTHS - 1:])
    return _random_walk(z, h, float(d.mean()), float(d.std(ddof=1)) if len(d) > 1 else 0.0)


def _last_value(z: np.ndarray, h: int):
    d = np.diff(z)
    return _random_walk(z, h, 0.0, float(d.std(ddof=1)) if len(d) > 1 else 0.0)


METHODS = {
    "ets": lambda z, h: _ets(z, h, recent=False),
    "ets_recent": lambda z, h: _ets(z, h, recent=True),
    "growth": _growth,
    "last_value": _last_value,
}


def _backtest(y: np.ndarray) -> dict[str, float]:
    """MAPE % of one-month-ahead forecasts over the last TEST_MONTHS months, per method."""
    tests = range(max(MIN_MONTHS, len(y) - TEST_MONTHS), len(y))
    scores = {}
    for name, fn in METHODS.items():
        errs = []
        try:
            for i in tests:
                if y[i] > 0:
                    pred = float(np.expm1(fn(np.log1p(y[:i]), 1)[0][0]))
                    errs.append(abs(pred - y[i]) / y[i])
        except Exception:  # a fit that fails is simply not a candidate
            continue
        if len(errs) >= 2:
            scores[name] = round(float(np.mean(errs)) * 100, 1)
    return scores


def forecast(periods: list[str], values: list[float], horizon: int, last_complete: str | None = None) -> dict:
    """periods: 'YYYY-MM' strings (any order); values: numbers; horizon: months ahead (1-12).
    last_complete: last month with complete data; later periods are dropped."""
    if not 1 <= horizon <= 12:
        raise ForecastError("horizon must be 1-12 months")
    if len(periods) != len(values):
        raise ForecastError("periods and values differ in length")
    series: dict[str, float] = {}
    for p, v in zip(periods, values):
        p = str(p)[:7]
        if not _PERIOD.match(p):
            raise ForecastError(f"period '{p}' is not YYYY-MM; select DATE_FORMAT(date_col, '%Y-%m') AS period")
        if v is None or not isinstance(v, (int, float)) or math.isnan(v):
            raise ForecastError(f"value for {p} is not a number")
        series[p] = series.get(p, 0) + float(v)
    notes = []
    dropped = [p for p in series if last_complete and p > last_complete]
    for p in dropped:
        del series[p]
    if dropped:
        notes.append(f"dropped incomplete month(s) {', '.join(sorted(dropped))}")
    if not series:
        raise ForecastError("no complete months to forecast from")
    first, last = min(series), max(series)
    if last_complete and last_complete > last:  # months after the last row had no data: zeros, not missing
        notes.append(f"no rows after {last}; months up to {last_complete} counted as 0")
        last = last_complete
    months = [first]
    while months[-1] < last:
        months.append(_month_add(months[-1], 1))
    gaps = [m for m in months if m not in series]
    if gaps:
        notes.append(f"{len(gaps)} month(s) with no data counted as 0")
    y = np.array([series.get(m, 0.0) for m in months])
    if len(y) < MIN_MONTHS:
        raise ForecastError(f"only {len(y)} complete months; need at least {MIN_MONTHS} to forecast")
    if (y < 0).any():
        raise ForecastError("values must be zero or positive (counts, revenue, units)")

    seasonal = len(y) >= SEASONAL_MONTHS
    if not seasonal:
        notes.append(f"{len(y)} months of history: under {SEASONAL_MONTHS}, so no seasonality is modelled")
    scores = _backtest(y)
    best = min(scores, key=scores.get) if scores else "ets"
    if not scores:
        notes.append("too little history to backtest, so the method was not compared")
    mean, lo, hi = (np.maximum(np.expm1(a), 0) for a in METHODS[best](np.log1p(y), horizon))
    method = LABELS[best] + (" + yearly seasonality" if seasonal and best.startswith("ets") else "")
    tested = min(TEST_MONTHS, len(y) - MIN_MONTHS)

    return {
        "method": method,
        "history_months": len(y),
        "history": [{"period": m, "value": round(float(v), 2)} for m, v in zip(months, y)],
        "forecast": [{"period": _month_add(last, i + 1), "value": round(float(m), 2),
                      "lo": round(float(a), 2), "hi": round(float(b), 2)}
                     for i, (m, a, b) in enumerate(zip(mean, lo, hi))],
        "range": "80% prediction interval",
        "backtest_mape_pct": scores.get(best),
        "backtest": (f"each of the last {tested} months predicted one month ahead from the months before it; "
                     "lowest average error wins") if scores else None,
        "method_scores": {LABELS[k]: v for k, v in sorted(scores.items(), key=lambda kv: kv[1])},
        "notes": notes,
    }


if __name__ == "__main__":
    ps = [_month_add("2024-01", i) for i in range(30)]
    trend = [100 * 1.03 ** i * (1.2 if i % 12 == 10 else 1) for i in range(30)]
    out = forecast(ps, trend, 3)
    assert [f["period"] for f in out["forecast"]] == ["2026-07", "2026-08", "2026-09"]
    assert all(f["lo"] <= f["value"] <= f["hi"] for f in out["forecast"])
    assert out["backtest_mape_pct"] == min(out["method_scores"].values()) and len(out["method_scores"]) >= 3
    assert out["forecast"][0]["value"] > trend[-1] * 0.9  # follows the trend up
    # incomplete last month dropped, short history -> no seasonality, gap filled
    short = forecast(ps[:10] + ["2024-12"], trend[:10] + [5.0], 2, last_complete="2024-10")
    assert short["history_months"] == 10 and "seasonality" not in short["method"]
    flat = forecast(ps[:18], [100.0, 101.0] * 9, 1)  # no trend: a trend method must not run away
    assert 90 < flat["forecast"][0]["value"] < 112, flat["forecast"]
    assert any("incomplete" in n for n in short["notes"])
    gap = forecast([p for p in ps[:12] if p != "2024-05"], [v for p, v in zip(ps[:12], trend) if p != "2024-05"], 1)
    assert any("counted as 0" in n for n in gap["notes"])
    for bad in [(ps[:4], trend[:4], 1), (ps[:8], trend[:8], 13), (["Jan"] * 8, trend[:8], 1)]:
        try:
            forecast(*bad)
        except ForecastError:
            continue
        raise AssertionError(f"should reject {bad[0][:2]}")
    stale = forecast(ps[:10], trend[:10], 1, last_complete="2024-12")  # data stops 2024-10
    assert stale["history"][-1] == {"period": "2024-12", "value": 0.0} and stale["forecast"][0]["period"] == "2025-01"
    print("forecast self-check OK", out["method"], out["method_scores"])
