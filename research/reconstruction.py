"""Mathematical reconstruction & information-leakage analysis on Naruto datasets."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

from app.scoring import SCORING_ROLES
from research.datasets import LoadedNarutoDataset


def _mae(preds: list[float], actuals: list[float]) -> float:
    return sum(abs(p - a) for p, a in zip(preds, actuals)) / max(1, len(actuals))


def _rmse(preds: list[float], actuals: list[float]) -> float:
    return math.sqrt(sum((p - a) ** 2 for p, a in zip(preds, actuals)) / max(1, len(actuals)))


def _fit_band(fit_val: int) -> int:
    if fit_val <= 1:
        return 0
    if fit_val <= 3:
        return 1
    return 2


def run_reconstruction_analysis(dataset: LoadedNarutoDataset) -> dict[str, Any]:
    """Quantify how accurately hidden Power, Fit, and Role Scores can be reconstructed."""
    chars = list(dataset.characters.values())
    n = len(chars)

    # 1. Power predictability from Rarity alone (majority-class accuracy & MAE)
    power_by_rarity: dict[str, Counter[int]] = defaultdict(Counter)
    for c in chars:
        power_by_rarity[c.rarity][c.power] += 1

    power_exact_hits = 0
    power_preds: list[float] = []
    power_actuals: list[float] = []
    for c in chars:
        counts = power_by_rarity[c.rarity]
        mode_p = max(counts.keys(), key=lambda k: (counts[k], k))
        mean_p = sum(p * cnt for p, cnt in counts.items()) / sum(counts.values())
        if mode_p == c.power:
            power_exact_hits += 1
        power_preds.append(mean_p)
        power_actuals.append(float(c.power))

    # 2. Score reconstruction error across disclosure signals
    signals = ("rarity_only", "power_only", "fit_only", "fit_band_only", "rarity_and_fit_band")
    score_errors: dict[str, dict[str, float]] = {}

    for sig in signals:
        preds: list[float] = []
        actuals: list[float] = []
        for role in SCORING_ROLES:
            groups: dict[Any, list[int]] = defaultdict(list)
            for c in chars:
                if sig == "rarity_only":
                    key: Any = c.rarity
                elif sig == "power_only":
                    key = c.power
                elif sig == "fit_only":
                    key = c.fit[role]
                elif sig == "fit_band_only":
                    key = _fit_band(c.fit[role])
                else:
                    key = (c.rarity, _fit_band(c.fit[role]))
                groups[key].append(c.scores[role])
            group_means = {k: sum(v) / len(v) for k, v in groups.items()}
            for c in chars:
                if sig == "rarity_only":
                    key = c.rarity
                elif sig == "power_only":
                    key = c.power
                elif sig == "fit_only":
                    key = c.fit[role]
                elif sig == "fit_band_only":
                    key = _fit_band(c.fit[role])
                else:
                    key = (c.rarity, _fit_band(c.fit[role]))
                preds.append(group_means[key])
                actuals.append(float(c.scores[role]))
        score_errors[sig] = {
            "mae": round(_mae(preds, actuals), 3),
            "rmse": round(_rmse(preds, actuals), 3),
        }

    # 3. Identity-lookup ceiling: if character_id / name is known in a closed catalogue
    # (e.g. via /list or memorization), 100% of public fields (rarity) and 100% of
    # memorized stats are recoverable; unique (name) count vs total characters:
    unique_names = len({c.name for c in chars})

    return {
        "dataset": dataset.dataset_name,
        "character_count": n,
        "unique_names": unique_names,
        "power_from_rarity": {
            "mode_accuracy": round(power_exact_hits / max(1, n), 4),
            "mae": round(_mae(power_preds, power_actuals), 3),
            "rmse": round(_rmse(power_preds, power_actuals), 3),
            "conditional_counts": {r: dict(sorted(cnt.items())) for r, cnt in sorted(power_by_rarity.items())},
        },
        "role_score_reconstruction_error": score_errors,
    }
