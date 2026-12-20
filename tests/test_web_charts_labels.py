"""The dollar equity chart drops a hi/lo label that would overlap the
first/last label on the same line."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from allpath_trade.web.charts import equity_svg


def _pts(values):
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    return [(t0 + timedelta(days=i), Decimal(str(v))) for i, v in enumerate(values)]


def test_a_high_just_before_the_end_is_not_drawn_over_the_last_label():
    vals = [100 + i * 0.1 for i in range(60)] + [130, 125]
    svg = equity_svg(_pts(vals))
    assert "$130.00" not in svg and "$125.00" in svg


def test_a_high_in_the_middle_is_still_labelled():
    vals = [100] * 30 + [130] + [100] * 30 + [101]
    assert "$130.00" in equity_svg(_pts(vals))


def test_a_low_just_after_the_start_is_not_drawn_over_the_first_label():
    vals = [100, 70] + [100 + i * 0.1 for i in range(60)]
    svg = equity_svg(_pts(vals))
    assert "$70.00" not in svg and "$100.00" in svg
