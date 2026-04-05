from __future__ import annotations

from pathlib import Path

from src.factor_model.research import FACTORS, SimulationConfig, run_research, simulate_universe, build_factor_dataset


def test_build_factor_dataset_has_standardized_scores_and_forward_returns() -> None:
    universe = simulate_universe(SimulationConfig(seed=7, stock_count=12, month_count=24))
    dataset = build_factor_dataset(universe)

    assert not dataset.empty
    assert dataset["forward_return_1m"].notna().all()
    for factor in FACTORS:
        assert dataset[f"{factor}_score"].notna().all()


def test_run_research_writes_excel_report(tmp_path: Path) -> None:
    output_path = tmp_path / "factor_report.xlsx"

    results = run_research(output_path=output_path)

    assert output_path.exists()
    assert results["ic_summary"].shape[0] == len(FACTORS)
    assert set(results["factor_decay"]["horizon_months"]) == {1, 2, 3, 6}
