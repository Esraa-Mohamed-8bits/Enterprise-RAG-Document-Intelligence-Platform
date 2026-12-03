"""Uncertainty for small evaluation sets: bootstrap intervals and paired tests."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

N_RESAMPLES = 10_000
SEED = 20261203


@dataclass(frozen=True, slots=True)
class Estimate:
    mean: float
    low: float
    high: float
    n: int


@dataclass(frozen=True, slots=True)
class PairedComparison:
    mean_diff: float  # b - a
    low: float
    high: float
    p_value: float  # two-sided paired sign-flip permutation test
    n: int


def bootstrap_ci(values: Sequence[float], *, alpha: float = 0.05, seed: int = SEED) -> Estimate:
    data = np.asarray(values, dtype=float)
    if data.size == 0:
        raise ValueError("no values")
    rng = np.random.default_rng(seed)
    means = data[rng.integers(0, data.size, size=(N_RESAMPLES, data.size))].mean(axis=1)
    low, high = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return Estimate(float(data.mean()), float(low), float(high), int(data.size))


def paired_comparison(
    a: Sequence[float], b: Sequence[float], *, alpha: float = 0.05, seed: int = SEED
) -> PairedComparison:
    """Compare two configurations on the *same* questions (b - a)."""
    x, y = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if x.shape != y.shape or x.size == 0:
        raise ValueError("paired samples must be non-empty and the same length")
    diffs = y - x
    rng = np.random.default_rng(seed)
    boot = diffs[rng.integers(0, diffs.size, size=(N_RESAMPLES, diffs.size))].mean(axis=1)
    low, high = np.quantile(boot, [alpha / 2, 1 - alpha / 2])
    observed = abs(diffs.mean())
    signs = rng.choice([-1.0, 1.0], size=(N_RESAMPLES, diffs.size))
    permuted = np.abs((signs * diffs).mean(axis=1))
    p_value = (np.sum(permuted >= observed - 1e-12) + 1) / (N_RESAMPLES + 1)
    return PairedComparison(
        float(diffs.mean()), float(low), float(high), float(p_value), int(diffs.size)
    )
