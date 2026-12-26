import random

from eval import stats


def test_wilson_matches_known_values():
    lo, hi = stats.wilson(5, 10)
    assert round(lo, 3) == 0.237 and round(hi, 3) == 0.763
    lo, hi = stats.wilson(0, 10)
    assert abs(lo) < 1e-12 and round(hi, 3) == 0.278


def test_paired_difference_of_identical_systems_is_zero_and_not_significant():
    a = [1.0, 0.0, 1.0, 1.0, 0.0] * 6
    result = stats.paired(a, list(a), random.Random(0))
    assert result["difference"] == 0 and result["p_value"] == 1.0


def test_bootstrap_interval_contains_the_mean():
    xs = [1.0] * 25 + [0.0] * 5
    lo, hi = stats.bootstrap_ci(xs, random.Random(0))
    assert lo < stats.mean(xs) < hi


def test_mcnemar_exact():
    assert stats.mcnemar_exact(0, 0) == 1.0
    assert round(stats.mcnemar_exact(10, 0), 4) == 0.002  # 2 / 2**10
    assert stats.mcnemar_exact(3, 3) == 1.0
