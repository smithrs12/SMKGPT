# common/research_tools.py
from __future__ import annotations
import numpy as np
from typing import Tuple, Iterator

def triple_barrier_labels(prices: np.ndarray, pt_mult=1.0, sl_mult=1.0, max_hold=30) -> np.ndarray:
    """
    prices: 1-D array of close prices
    Returns y in {+1, 0, -1} using take-profit / stop-loss / time barrier.
    """
    n = len(prices)
    y = np.zeros(n, dtype=int)
    for i in range(n - 1):
        p0 = prices[i]
        pt = p0 * (1 + pt_mult / 100.0)  # percent multipliers (e.g., 1.0 = +1%)
        sl = p0 * (1 - sl_mult / 100.0)
        j_end = min(n - 1, i + max_hold)
        label = 0
        for j in range(i + 1, j_end + 1):
            if prices[j] >= pt:
                label = 1
                break
            if prices[j] <= sl:
                label = -1
                break
        y[i] = label
    y[-1] = 0
    return y

def purged_kfold_indices(n_samples: int, n_splits: int = 5, purge: int = 0, embargo: int = 0) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
    """
    Simple purged K-Fold: contiguous splits with purge and embargo around test segments.
    Returns (train_idx, test_idx) per fold.
    """
    fold_sizes = [(n_samples * (i + 1)) // n_splits - (n_samples * i) // n_splits for i in range(n_splits)]
    indices = np.arange(n_samples)
    start = 0
    for fs in fold_sizes:
        stop = start + fs
        test = indices[start:stop]
        # purge from train
        left = max(0, start - purge)
        right = min(n_samples, stop + purge)
        train = np.concatenate([indices[:left], indices[right:]])
        # embargo
        e_left = max(0, start - embargo)
        e_right = min(n_samples, stop + embargo)
        test = indices[start:stop]
        train = np.concatenate([indices[:e_left], indices[e_right:]])
        yield train, test
        start = stop
