from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy.stats import spearmanr

from src.common.config import BASE_DIR


OUTPUT_PATH = BASE_DIR / "data" / "processed" / "factor_report.xlsx"
FACTORS = ["value", "momentum", "quality", "low_vol"]


@dataclass(frozen=True)
class SimulationConfig:
    seed: int = 42
    stock_count: int = 50
    month_count: int = 48


def zscore(series: pd.Series) -> pd.Series:
    std = series.std(ddof=0)
    if pd.isna(std) or std == 0:
        return pd.Series(0.0, index=series.index)
    return (series - series.mean()) / std


def cumulative_return_window(series: pd.Series, horizon: int, offset: int = 0) -> pd.Series:
    values = series.to_numpy(dtype=float)
    result = np.full(len(values), np.nan)
    for idx in range(len(values)):
        start = idx + offset
        end = start + horizon
        if start < 0 or end > len(values):
            continue
        result[idx] = np.prod(1 + values[start:end]) - 1
    return pd.Series(result, index=series.index)


def trailing_cumulative_return_window(series: pd.Series, horizon: int) -> pd.Series:
    values = series.to_numpy(dtype=float)
    result = np.full(len(values), np.nan)
    for idx in range(len(values)):
        start = idx - horizon
        end = idx
        if start < 0:
            continue
        result[idx] = np.prod(1 + values[start:end]) - 1
    return pd.Series(result, index=series.index)


def simulate_universe(config: SimulationConfig = SimulationConfig()) -> pd.DataFrame:
    rng = np.random.default_rng(config.seed)
    dates = pd.date_range("2021-01-31", periods=config.month_count, freq="ME")
    tickers = [f"SP{idx:03d}" for idx in range(1, config.stock_count + 1)]
    sectors = np.array(
        [
            "Technology",
            "Healthcare",
            "Financials",
            "Consumer",
            "Industrials",
            "Energy",
            "Utilities",
            "Materials",
        ]
    )

    value_state = rng.normal(0, 1, config.stock_count)
    quality_state = rng.normal(0, 1, config.stock_count)
    volatility_state = np.abs(rng.normal(0.18, 0.04, config.stock_count))
    prices = rng.uniform(40, 180, config.stock_count)
    shares_outstanding = rng.integers(75_000_000, 400_000_000, config.stock_count)
    market_caps = prices * shares_outstanding
    sector_map = rng.choice(sectors, size=config.stock_count, replace=True)
    history: list[dict[str, float | str | pd.Timestamp]] = []
    monthly_returns: dict[str, list[float]] = {ticker: [] for ticker in tickers}

    for date in dates:
        value_state = 0.93 * value_state + rng.normal(0, 0.22, config.stock_count)
        quality_state = 0.90 * quality_state + rng.normal(0, 0.20, config.stock_count)
        volatility_state = np.clip(0.82 * volatility_state + rng.normal(0.03, 0.015, config.stock_count), 0.08, 0.65)

        market_return = rng.normal(0.006, 0.035)
        value_premium = rng.normal(0.003, 0.012)
        momentum_premium = rng.normal(0.004, 0.014)
        quality_premium = rng.normal(0.002, 0.010)
        low_vol_premium = rng.normal(0.002, 0.009)

        trailing_momentum = np.array(
            [
                np.prod([1 + ret for ret in monthly_returns[ticker][-11:]]) - 1
                if len(monthly_returns[ticker]) >= 11
                else rng.normal(0.02, 0.05)
                for ticker in tickers
            ]
        )
        trailing_volatility = np.array(
            [
                np.std(monthly_returns[ticker][-3:], ddof=0)
                if len(monthly_returns[ticker]) >= 3
                else volatility_state[idx]
                for idx, ticker in enumerate(tickers)
            ]
        )

        cross_value = (value_state - value_state.mean()) / (value_state.std() + 1e-12)
        cross_quality = (quality_state - quality_state.mean()) / (quality_state.std() + 1e-12)
        cross_momentum = (trailing_momentum - trailing_momentum.mean()) / (trailing_momentum.std() + 1e-12)
        cross_low_vol = (-(trailing_volatility) - (-(trailing_volatility)).mean()) / ((-(trailing_volatility)).std() + 1e-12)
        idiosyncratic = rng.normal(0, volatility_state * 0.45, config.stock_count)

        realized_returns = (
            market_return
            + 0.018 * cross_value * value_premium / 0.01
            + 0.016 * cross_momentum * momentum_premium / 0.01
            + 0.015 * cross_quality * quality_premium / 0.01
            + 0.013 * cross_low_vol * low_vol_premium / 0.01
            + idiosyncratic
        )
        realized_returns = np.clip(realized_returns, -0.35, 0.35)

        prices = np.clip(prices * (1 + realized_returns), 5, None)
        market_caps = prices * shares_outstanding
        book_to_market = np.clip(0.55 + 0.18 * value_state + rng.normal(0, 0.05, config.stock_count), 0.15, 1.60)
        roe = np.clip(0.10 + 0.05 * quality_state + rng.normal(0, 0.02, config.stock_count), -0.10, 0.35)
        debt_to_equity = np.clip(1.05 - 0.30 * quality_state + rng.normal(0, 0.10, config.stock_count), 0.10, 3.00)
        earnings_yield = np.clip(0.045 + 0.015 * value_state + rng.normal(0, 0.01, config.stock_count), 0.005, 0.18)

        for idx, ticker in enumerate(tickers):
            monthly_returns[ticker].append(float(realized_returns[idx]))
            history.append(
                {
                    "date": date,
                    "ticker": ticker,
                    "sector": sector_map[idx],
                    "price": float(prices[idx]),
                    "market_cap": float(market_caps[idx]),
                    "book_to_market": float(book_to_market[idx]),
                    "earnings_yield": float(earnings_yield[idx]),
                    "roe": float(roe[idx]),
                    "debt_to_equity": float(debt_to_equity[idx]),
                    "realized_return_1m": float(realized_returns[idx]),
                }
            )

    return pd.DataFrame(history)


def build_factor_dataset(universe: pd.DataFrame) -> pd.DataFrame:
    df = universe.sort_values(["ticker", "date"]).copy()

    df["momentum_raw"] = (
        df.groupby("ticker")["realized_return_1m"]
        .transform(lambda s: trailing_cumulative_return_window(s, horizon=11))
    )
    df["volatility_3m"] = (
        df.groupby("ticker")["realized_return_1m"]
        .transform(lambda s: s.rolling(3, min_periods=3).std(ddof=0))
        .groupby(df["ticker"])
        .shift(1)
    )

    df["forward_return_1m"] = df.groupby("ticker")["realized_return_1m"].shift(-1)
    for horizon in [2, 3, 6]:
        df[f"forward_return_{horizon}m"] = (
            df.groupby("ticker")["realized_return_1m"]
            .transform(lambda s, h=horizon: cumulative_return_window(s, horizon=h, offset=1))
        )

    df = df.dropna(subset=["momentum_raw", "volatility_3m", "forward_return_1m"]).copy()

    df["value_raw"] = 0.6 * df["book_to_market"] + 0.4 * df["earnings_yield"]
    df["quality_raw"] = 0.7 * df["roe"] - 0.3 * df["debt_to_equity"]
    df["low_vol_raw"] = -df["volatility_3m"]

    for factor in FACTORS:
        df[f"{factor}_score"] = df.groupby("date")[f"{factor}_raw"].transform(zscore)

    df["market_return"] = df.groupby("date")["forward_return_1m"].transform("mean")
    return df


def compute_exposure_report(dataset: pd.DataFrame) -> pd.DataFrame:
    latest_date = dataset["date"].max()
    latest = dataset.loc[dataset["date"] == latest_date].copy()
    summary_rows: list[dict[str, float | str]] = []

    for factor in FACTORS:
        score_column = f"{factor}_score"
        summary_rows.extend(
            [
                {"factor": factor, "metric": "mean", "value": float(latest[score_column].mean())},
                {"factor": factor, "metric": "std", "value": float(latest[score_column].std(ddof=0))},
                {"factor": factor, "metric": "min", "value": float(latest[score_column].min())},
                {"factor": factor, "metric": "max", "value": float(latest[score_column].max())},
            ]
        )
        winners = latest.nlargest(3, score_column)[["ticker", score_column]]
        losers = latest.nsmallest(3, score_column)[["ticker", score_column]]
        summary_rows.extend(
            [
                {"factor": factor, "metric": f"top_{idx + 1}", "value": row[score_column], "ticker": row["ticker"]}
                for idx, (_, row) in enumerate(winners.iterrows())
            ]
        )
        summary_rows.extend(
            [
                {"factor": factor, "metric": f"bottom_{idx + 1}", "value": row[score_column], "ticker": row["ticker"]}
                for idx, (_, row) in enumerate(losers.iterrows())
            ]
        )

    report = pd.DataFrame(summary_rows)
    report.insert(0, "as_of_date", latest_date)
    return report


def compute_ic_timeseries(dataset: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, float | str | pd.Timestamp]] = []
    for date, frame in dataset.groupby("date"):
        for factor in FACTORS:
            ic, _ = spearmanr(frame[f"{factor}_score"], frame["forward_return_1m"])
            rows.append({"date": date, "factor": factor, "ic": float(ic)})
    return pd.DataFrame(rows)


def compute_ic_summary(ic_timeseries: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for factor, frame in ic_timeseries.groupby("factor"):
        mean_ic = frame["ic"].mean()
        std_ic = frame["ic"].std(ddof=1)
        t_stat = mean_ic / (std_ic / np.sqrt(len(frame))) if std_ic and not np.isnan(std_ic) else np.nan
        rows.append(
            {
                "factor": factor,
                "mean_ic": float(mean_ic),
                "std_ic": float(std_ic),
                "ic_ir": float(mean_ic / std_ic) if std_ic and not np.isnan(std_ic) else np.nan,
                "t_stat": float(t_stat) if not np.isnan(t_stat) else np.nan,
                "hit_rate": float((frame["ic"] > 0).mean()),
            }
        )
    return pd.DataFrame(rows).sort_values("mean_ic", ascending=False)


def compute_factor_return_timeseries(dataset: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, float | str | pd.Timestamp]] = []
    for date, frame in dataset.groupby("date"):
        for factor in FACTORS:
            ranked = frame[[f"{factor}_score", "forward_return_1m"]].copy()
            ranked["bucket"] = pd.qcut(ranked[f"{factor}_score"], 5, labels=False, duplicates="drop")
            top_bucket = ranked["bucket"].max()
            bottom_bucket = ranked["bucket"].min()
            long_leg = ranked.loc[ranked["bucket"] == top_bucket, "forward_return_1m"].mean()
            short_leg = ranked.loc[ranked["bucket"] == bottom_bucket, "forward_return_1m"].mean()
            rows.append(
                {
                    "date": date,
                    "factor": factor,
                    "long_short_return": float(long_leg - short_leg),
                    "long_leg_return": float(long_leg),
                    "short_leg_return": float(short_leg),
                    "market_return": float(frame["market_return"].iloc[0]),
                }
            )
    return pd.DataFrame(rows)


def compute_factor_return_summary(factor_returns: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for factor, frame in factor_returns.groupby("factor"):
        y = frame["long_short_return"]
        x = sm.add_constant(frame["market_return"])
        model = sm.OLS(y, x).fit()
        alpha = float(model.params["const"])
        beta = float(model.params["market_return"])
        alpha_t = float(model.tvalues["const"])
        rows.append(
            {
                "factor": factor,
                "mean_long_short_return": float(y.mean()),
                "volatility": float(y.std(ddof=1)),
                "annualized_sharpe": float((y.mean() / y.std(ddof=1)) * np.sqrt(12)) if y.std(ddof=1) else np.nan,
                "alpha_monthly": alpha,
                "alpha_annualized": float((1 + alpha) ** 12 - 1),
                "alpha_t_stat": alpha_t,
                "market_beta": beta,
            }
        )
    return pd.DataFrame(rows).sort_values("alpha_monthly", ascending=False)


def compute_factor_decay(dataset: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for factor in FACTORS:
        for horizon in [1, 2, 3, 6]:
            ic_values = []
            for _, frame in dataset.groupby("date"):
                subset = frame[[f"{factor}_score", f"forward_return_{horizon}m"]].dropna()
                if subset.empty:
                    continue
                ic, _ = spearmanr(subset[f"{factor}_score"], subset[f"forward_return_{horizon}m"])
                ic_values.append(ic)
            rows.append(
                {
                    "factor": factor,
                    "horizon_months": horizon,
                    "mean_ic": float(np.nanmean(ic_values)),
                    "decay_ratio_vs_1m": np.nan,
                }
            )

    decay = pd.DataFrame(rows)
    base = decay.loc[decay["horizon_months"] == 1, ["factor", "mean_ic"]].rename(columns={"mean_ic": "base_ic"})
    decay = decay.merge(base, on="factor", how="left")
    decay["decay_ratio_vs_1m"] = decay["mean_ic"] / decay["base_ic"]
    return decay.drop(columns="base_ic")


def write_report(
    dataset: pd.DataFrame,
    exposure_report: pd.DataFrame,
    ic_summary: pd.DataFrame,
    ic_timeseries: pd.DataFrame,
    factor_return_summary: pd.DataFrame,
    factor_return_timeseries: pd.DataFrame,
    factor_decay: pd.DataFrame,
    output_path: Path = OUTPUT_PATH,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    latest_snapshot = dataset.loc[dataset["date"] == dataset["date"].max()].copy()
    display_columns = [
        "date",
        "ticker",
        "sector",
        "price",
        "market_cap",
        "book_to_market",
        "roe",
        "debt_to_equity",
        "momentum_raw",
        "volatility_3m",
        "value_score",
        "momentum_score",
        "quality_score",
        "low_vol_score",
    ]

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        exposure_report.to_excel(writer, sheet_name="factor_exposures", index=False)
        ic_summary.to_excel(writer, sheet_name="ic_summary", index=False)
        ic_timeseries.to_excel(writer, sheet_name="ic_timeseries", index=False)
        factor_return_summary.to_excel(writer, sheet_name="factor_returns", index=False)
        factor_return_timeseries.to_excel(writer, sheet_name="factor_return_ts", index=False)
        factor_decay.to_excel(writer, sheet_name="factor_decay", index=False)
        latest_snapshot[display_columns].to_excel(writer, sheet_name="latest_universe", index=False)

    return output_path


def run_research(output_path: Path = OUTPUT_PATH) -> dict[str, pd.DataFrame | Path]:
    universe = simulate_universe()
    dataset = build_factor_dataset(universe)
    exposure_report = compute_exposure_report(dataset)
    ic_timeseries = compute_ic_timeseries(dataset)
    ic_summary = compute_ic_summary(ic_timeseries)
    factor_return_timeseries = compute_factor_return_timeseries(dataset)
    factor_return_summary = compute_factor_return_summary(factor_return_timeseries)
    factor_decay = compute_factor_decay(dataset)
    report_path = write_report(
        dataset=dataset,
        exposure_report=exposure_report,
        ic_summary=ic_summary,
        ic_timeseries=ic_timeseries,
        factor_return_summary=factor_return_summary,
        factor_return_timeseries=factor_return_timeseries,
        factor_decay=factor_decay,
        output_path=output_path,
    )
    return {
        "dataset": dataset,
        "exposure_report": exposure_report,
        "ic_summary": ic_summary,
        "ic_timeseries": ic_timeseries,
        "factor_return_summary": factor_return_summary,
        "factor_return_timeseries": factor_return_timeseries,
        "factor_decay": factor_decay,
        "report_path": report_path,
    }


def main() -> None:
    results = run_research()
    print(f"Factor research report saved to {results['report_path']}")


if __name__ == "__main__":
    main()
