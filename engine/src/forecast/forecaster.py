"""Monthly forecasting for the agent's `forecast` tool. Code does the maths; the model only explains it.

Several methods are tried, and the one with the lowest error on past months wins:
  - last_value:  next month = last month
  - typical:     the middle value of the last 6 months (one odd month does not move it)
  - growth:      average monthly change over the last 6 months, carried forward
  - last_year:   the same month of last year, times the growth since then (from 13 months)
  - ets:         exponential smoothing, damped trend (+ yearly seasonality from 24 complete months)
  - ets_recent:  same, but forced to weigh recent months (smoothing level >= 0.3); a free fit on short
                 series can give recent months zero weight and turn into one straight line
Backtest: from each of up to 12 past months, predict the 3 months after it from the months before only. The usual error is
the average miss as a share of the average month, so months of 0 count too.
Range: how far those past predictions were off, not what the method believes of itself (that held in 6 of 10 cases, not 8).
Scale: log for amounts above zero (growth compounds). With a 0, a negative number or percentages: as they are.
The incomplete last month is dropped (it would look like a fall).
ponytail: one series, monthly only. Sparse per-SKU demand needs Croston/TSB instead."""
import math
import re
import warnings

import numpy as np
import pandas as pd
from scipy.stats import t as student
from statsmodels.tsa.exponential_smoothing.ets import ETSModel

from common import cancel

MIN_MONTHS, SEASONAL_MONTHS, TEST_MONTHS, TEST_AHEAD, RECENT = 6, 24, 12, 3, 6
MAX_AHEAD = 24
FIRST_TEST = 4  # months that the first test may learn from
EDGE = 0.1  # how much better than "same as last month" a method must be
GROW = 0.2  # the range widens at least this fast (as months ahead to this power; a random walk has 0.5)
KINDS = ("total", "average", "percent")
_PERIOD = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


class ForecastError(ValueError):
    pass


def _month_add(period: str, n: int) -> str:
    y, m = map(int, _PERIOD.match(period).groups())
    k = y * 12 + (m - 1) + n
    return f"{k // 12:04d}-{k % 12 + 1:02d}"


LABELS = {
    "last_value": "last month's value carried forward",
    "typical": f"a typical month (the middle of the last {RECENT})",
    "growth": f"recent growth (average of the last {RECENT} months)",
    "last_year": "the same months of last year, with the growth since then",
    "ets": "exponential smoothing (damped trend)",
    "ets_recent": "exponential smoothing weighted to recent months",
}


def _ets(z: np.ndarray, h: int, recent: bool = False):
    if len(z) < MIN_MONTHS:
        raise ValueError("too short")
    seasonal = len(z) >= SEASONAL_MONTHS
    model = ETSModel(pd.Series(z), error="add", trend="add", damped_trend=True,
                     seasonal="add" if seasonal else None, seasonal_periods=12 if seasonal else None,
                     bounds={"smoothing_level": (0.3, 0.999)} if recent else None)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # convergence chatter on short series
        return np.asarray(model.fit(disp=False).forecast(h))


def _last_year(z: np.ndarray, h: int):
    if len(z) < 13:
        raise ValueError("too short")
    n = min(len(z) - 12, 6)  # the last months against the same ones a year before
    return np.array([z[len(z) - 12 + i % 12] for i in range(h)]) + float(np.mean(z[-n:] - z[-n - 12:len(z) - 12])) * np.array([1 + i // 12 for i in range(h)])


METHODS = {  # the simplest first: it wins a tie
    "last_value": lambda z, h: np.full(h, z[-1]),
    "typical": lambda z, h: np.full(h, np.median(z[-RECENT:])),
    "growth": lambda z, h: z[-1] + float(np.diff(z[-RECENT - 1:]).mean()) * np.arange(1, h + 1),
    "last_year": _last_year,
    "ets": _ets,
    "ets_recent": lambda z, h: _ets(z, h, recent=True),
}


def _backtest(z: np.ndarray, back) -> dict[str, dict]:
    """Per method, from predictions of months that are known: "error" (usual miss in % of the average month), "against"
    (its error by that of last_value on the same months) and "off" (the misses on the working scale, with months ahead)."""
    n, y, out = len(z), back(z), {}
    naive: dict[int, np.ndarray] = {}
    for name, fn in METHODS.items():
        off, miss, base, seen = [], 0.0, 0.0, []
        for i in range(max(min(FIRST_TEST, n - TEST_AHEAD), n - TEST_MONTHS), n):
            cancel.check()
            h = min(TEST_AHEAD, n - i)
            try:
                p = fn(z[:i], h)
            except (ValueError, np.linalg.LinAlgError):  # too few months for this method
                continue
            if not np.isfinite(p).all():
                continue
            far = np.abs(back(p) - y[i:i + h])
            naive.setdefault(i, far)  # last_value is the first method
            off += [(k + 1, float(p[k] - z[i + k])) for k in range(h)]
            miss, base, seen = miss + far.sum(), base + naive[i].sum(), seen + list(np.abs(y[i:i + h]))
        if len(seen) >= 6 and sum(seen):
            out[name] = {"error": round(100 * float(miss / sum(seen)), 1), "against": float(miss / base) if base else 1.0, "off": off}
    return out


def _spread(off: list[tuple[int, float]], h: int) -> np.ndarray:
    """Half the width of the 80% range, 1 to h months ahead. It widens with the distance as the misses did, from none to
    that of a random walk."""
    by = {k: [e for a, e in off if a == k] for k in range(1, TEST_AHEAD + 1)}
    rms = {k: math.sqrt(sum(e * e for e in v) / len(v)) for k, v in by.items() if v}
    near, far = rms[1], rms[max(rms)]
    grow = min(max(math.log(far / near) / math.log(max(rms)), GROW), 0.5) if near > 0 and far > 0 and max(rms) > 1 else 0.5
    mid = math.sqrt(sum(e * e for _, e in off) / len(off))
    return student.ppf(0.9, max(len(by[1]) - 1, 1)) * max(near, mid / 2 ** grow) * np.arange(1, h + 1) ** grow


def forecast(periods: list[str], values: list[float], horizon: int, last_complete: str | None = None, kind: str = "total") -> dict:
    """periods: 'YYYY-MM' strings (any order); values: numbers; horizon: months ahead. last_complete: last month with complete
    data; later periods are dropped. kind: "total" (sums and counts: a month without rows is 0), "average" (such a month is
    unknown) or "percent" (an average that stays within 0 to 100)."""
    if kind not in KINDS:
        raise ForecastError(f"kind must be one of {', '.join(KINDS)}")
    if not 1 <= horizon <= MAX_AHEAD:
        raise ForecastError(f"horizon must be 1-{MAX_AHEAD} months")
    if len(periods) != len(values):
        raise ForecastError("periods and values differ in length")
    series: dict[str, float] = {}
    for p, v in zip(periods, values):
        p = str(p)[:7]
        if not _PERIOD.match(p):
            raise ForecastError(f"period '{p}' is not a month as YYYY-MM. Return one row per month; only months can be forecast")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            if kind != "total" and v is None:
                continue
            raise ForecastError(f"value for {p} is not a number")
        if p in series and kind != "total":
            raise ForecastError(f"several rows for {p}: return one row per month, averages cannot be added up")
        series[p] = series.get(p, 0) + float(v)
    notes = []
    dropped = sorted(p for p in series if last_complete and p > last_complete)
    for p in dropped:
        del series[p]
    if dropped:
        notes.append(f"{', '.join(dropped)} is still running, so its numbers so far are left out" if len(dropped) == 1 else f"{len(dropped)} months after {last_complete} are left out: they are not finished")
    if not series:
        raise ForecastError("no complete months to forecast from")
    first, last = min(series), max(series)
    if last_complete and last < last_complete:  # no sales, or no data yet? Counting them as 0 would predict 0
        notes.append(f"the data ends in {last}, so the forecast starts right after it. If {last} was not complete, it is too low")
    months = [first]
    while months[-1] < last:
        months.append(_month_add(months[-1], 1))
    if len(series) < MIN_MONTHS or len(months) < MIN_MONTHS:
        raise ForecastError(f"only {len(series)} complete months with data; need at least {MIN_MONTHS} to forecast")
    gaps = [m for m in months if m not in series]
    if gaps:
        named = ", ".join(gaps) if len(gaps) < 4 else f"{len(gaps)} months"
        notes.append(f"no data for {named}: counted as 0" if kind == "total" else f"no data for {named}: filled in from the months around")
    if horizon > len(months):
        raise ForecastError(f"only {len(months)} months of history: forecast at most {len(months)} months ahead")
    y = np.array([series.get(m, 0.0 if kind == "total" else np.nan) for m in months])
    if gaps and kind != "total":
        known = ~np.isnan(y)
        y = np.interp(np.arange(len(y)), np.flatnonzero(known), y[known])
    if not y.any():
        raise ForecastError("every month is 0: there is nothing to forecast from")
    if kind == "percent" and not (0 <= y.min() and y.max() <= 100):
        raise ForecastError("percentages must be within 0 to 100; use kind average for this measure")

    low, high = -np.inf if y.min() < 0 else 0.0, 100.0 if kind == "percent" else np.inf
    log = y.min() > 0 and kind != "percent"

    def back(z):
        return np.clip(np.exp(np.minimum(z, 700)) if log else z, low, high)

    z = np.log(y) if log else y
    if len(y) < SEASONAL_MONTHS:
        notes.append(f"{len(y)} months of history: under {SEASONAL_MONTHS}, so a yearly pattern is hard to see")
    tried = _backtest(z, back)
    if not tried:
        raise ForecastError("the latest months are all 0: there is nothing to forecast from")
    best = min(tried, key=lambda m: tried[m]["against"] - (EDGE if m == "last_value" else 0))
    mean = METHODS[best](z, horizon)
    half = _spread(tried[best]["off"], horizon)
    mean, lo, hi = back(mean), back(mean - half), back(mean + half)
    error = tried[best]["error"]
    grade = "good" if error <= 15 else "rough" if error <= 35 else "poor"
    return {
        "method": LABELS[best] + (" + yearly seasonality" if len(y) >= SEASONAL_MONTHS and best.startswith("ets") else ""),
        "history_months": len(y),
        "history": [{"period": m, "value": round(float(v), 2)} for m, v in zip(months, y)],
        "forecast": [{"period": _month_add(last, i + 1), "value": round(float(m), 2),
                      "lo": round(float(a), 2), "hi": round(float(b), 2)}
                     for i, (m, a, b) in enumerate(zip(mean, lo, hi))],
        "range": "80% prediction interval",
        "backtest_mape_pct": error,
        "grade": grade,
        "backtest": f"past months predicted 1 to {TEST_AHEAD} months ahead from the months before them",
        "method_scores": {LABELS[k]: v["error"] for k, v in sorted(tried.items(), key=lambda kv: kv[1]["error"])},
        "notes": notes,
    }


if __name__ == "__main__":  # self-check: python -m forecast.forecaster
    ps = [_month_add("2023-01", i) for i in range(36)]
    up = [100 * 1.03 ** i for i in range(36)]
    out = forecast(ps, up, 3)
    assert out["forecast"][0]["value"] > up[-1] and out["grade"] == "good"
    assert all(f["lo"] <= f["value"] <= f["hi"] for f in out["forecast"])
    print("forecast self-check OK", out["method"], out["method_scores"])
