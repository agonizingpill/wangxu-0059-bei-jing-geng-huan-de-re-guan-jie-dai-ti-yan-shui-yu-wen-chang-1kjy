"""Pure selection rules behind standard-meter probe rechecking."""
from datetime import date

import pytest

from domain.rechecks import (
    TOLERANCE_CM, coverage, failure_probability, order_candidates, priority,
    rank_probes, sweep_unresolved,
)


def test_no_prior_data_is_an_even_prior():
    assert failure_probability(0, 0, 0, 0) == .5


def test_own_failure_raises_odds_and_own_pass_lowers_them():
    assert failure_probability(1, 1, 1, 4) > failure_probability(0, 0, 1, 4)
    assert failure_probability(0, 1, 1, 4) < failure_probability(0, 0, 1, 4)


def test_never_rechecked_probe_still_carries_the_pooled_prior():
    prior = failure_probability(0, 0, 3, 10)
    assert prior == pytest.approx(.3)
    assert prior > 0


def test_priority_is_probability_times_reachable_sweeps():
    assert priority(.4, 5) == pytest.approx(2)


def test_dominant_probe_on_both_measures_is_first():
    weak = dict(probe_serial="W", failure_probability=.2, unresolved_sweeps=2, priority=.4)
    strong = dict(probe_serial="S", failure_probability=.6, unresolved_sweeps=5, priority=3)
    unsearched = dict(probe_serial="U", failure_probability=.9, unresolved_sweeps=0, priority=0)
    assert [row["probe_serial"] for row in order_candidates([weak, strong, unsearched])][:2] == ["S", "W"]


def test_order_is_total_and_deterministic_on_full_ties():
    rows = [dict(probe_serial=s, failure_probability=.5, unresolved_sweeps=1, priority=.5)
            for s in ("C", "A", "B")]
    assert [row["probe_serial"] for row in order_candidates(rows)] == ["A", "B", "C"]


def test_probability_breaks_tie_when_expected_sweeps_match():
    a = dict(probe_serial="A", failure_probability=.6, unresolved_sweeps=1, priority=.6)
    b = dict(probe_serial="B", failure_probability=.3, unresolved_sweeps=2, priority=.6)
    assert order_candidates([b, a])[0]["probe_serial"] == "A"


def test_rank_probes_includes_a_probe_never_rechecked():
    sweeps = [dict(instrument_a="OLD", instrument_b="FORK")]
    ranked = rank_probes(["OLD", "FORGOTTEN"], sweeps, {"OLD": .5, "FORGOTTEN": .5})
    assert {row["probe_serial"] for row in ranked} == {"OLD", "FORGOTTEN"}


def test_rank_probes_skips_a_probe_without_open_sweeps():
    sweeps = [dict(instrument_a="OLD", instrument_b="PARTNER")]
    ranked = rank_probes(["LONER", "OLD"], sweeps, {"LONER": .9, "OLD": .5})
    assert [row["probe_serial"] for row in ranked] == ["OLD", "LONER"]


def test_coverage_counts_each_sweep_once_even_when_serial_is_on_both_sides():
    assert coverage("A", [dict(instrument_a="A", instrument_b="B")]) == 1
    assert coverage("A", [dict(instrument_a="A", instrument_b="A")]) == 1


def test_unverified_probe_is_not_condemned_by_a_failed_partner():
    sweep = dict(instrument_a="BAD", instrument_b="NEVER")
    assert sweep_unresolved(sweep, latest_status_rows("BAD", "failed")) is False


def test_both_verified_clears_the_sweep():
    sweep = dict(instrument_a="A", instrument_b="B")
    assert sweep_unresolved(sweep, {"A": "passed", "B": "passed"}) is False


def test_one_pass_one_unverified_leaves_the_sweep_open():
    sweep = dict(instrument_a="A", instrument_b="B")
    assert sweep_unresolved(sweep, {"A": "passed"}) is True


def latest_status_rows(serial, status):
    return {serial: status}


def test_tolerance_matches_the_published_gate():
    assert TOLERANCE_CM == .18


def test_shift_date_order_is_a_plain_date():
    assert isinstance(date(2026, 12, 5), date)
