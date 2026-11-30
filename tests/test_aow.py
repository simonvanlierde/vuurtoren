"""AOW state-pension age tests.

Covers the enacted schedule, resolution to a fixed point, and the assumed
post-schedule growth rate.
"""

from datetime import date

import pytest

from vuurtoren.tax.nl.aow import aow_age_months, aow_date


def test_someone_reaching_it_in_2026_gets_67() -> None:
    """Someone born in 1959 reaches AOW age at exactly 67 years, 0 months."""
    assert aow_age_months(date(1959, 1, 1)) == 804


def test_someone_reaching_it_in_2028_gets_67_years_3_months() -> None:
    """Someone born in 1961 reaches AOW age at 67 years, 3 months, per the enacted schedule."""
    assert aow_age_months(date(1961, 1, 1)) == 807


@pytest.mark.parametrize(
    ("birth", "expected"),
    [
        (date(1960, 9, 30), date(2027, 9, 30)),
        (date(1960, 10, 1), date(2027, 10, 1)),
        (date(1960, 12, 31), date(2027, 12, 31)),
        (date(1961, 1, 1), date(2028, 4, 1)),
    ],
)
def test_the_2028_aow_increase_starts_with_births_in_1961(birth: date, expected: date) -> None:
    """People born in late 1960 still reach AOW on their 67th birthday."""
    assert aow_date(birth) == expected


def test_the_schedule_holds_through_2032() -> None:
    """The enacted schedule keeps AOW age at 67y3m for everyone reaching it through 2032."""
    assert aow_age_months(date(1965, 9, 30)) == 807


def test_beyond_the_schedule_it_grows_at_the_assumed_rate() -> None:
    """Past the enacted schedule, AOW age grows by the assumed rate per decade."""
    # born 1990 -> reaches 67y3m in 2057, two whole decades past 2032 -> +6 months, and
    # 67y9m still lands in 2057, so it settles there
    assert aow_age_months(date(1990, 1, 1)) == 813


def test_zero_growth_freezes_the_schedule() -> None:
    """A zero growth-per-decade assumption freezes AOW age at the last enacted value."""
    assert aow_age_months(date(1990, 1, 1), growth_months_per_decade=0) == 807


def test_faster_growth_pushes_the_age_up() -> None:
    """A higher growth-per-decade assumption raises the projected AOW age above the default."""
    assert aow_age_months(date(1990, 1, 1), growth_months_per_decade=6) > 813


def test_aow_date_is_the_birthday_plus_the_age() -> None:
    """The AOW date is the birthday advanced by the resolved AOW age."""
    d = aow_date(date(1990, 3, 15), growth_months_per_decade=0)
    assert d == date(2057, 6, 15)


def test_resolution_is_stable() -> None:
    """The answer must not depend on how many times you ask."""
    b = date(1990, 1, 1)
    assert aow_age_months(b) == aow_age_months(b)


def test_negative_growth_months_per_decade_raises() -> None:
    """A negative growth-per-decade assumption is rejected as invalid."""
    with pytest.raises(ValueError, match="growth_months_per_decade must be non-negative"):
        aow_age_months(date(1990, 1, 1), growth_months_per_decade=-3)


def test_aow_date_clamps_day_to_month_length() -> None:
    """When the birthday's day doesn't exist in the target month, the AOW date clamps to it."""
    # Born on the 31st, AOW in a 30-day month (April) -> clamped to 30th
    d = aow_date(date(1990, 1, 31), growth_months_per_decade=0)
    assert d == date(2057, 4, 30)


def test_the_extrapolation_counts_whole_decades_past_the_schedule() -> None:
    """Growth adds its first three months in 2042, a decade after the 2032 schedule."""
    assert aow_date(date(1974, 1, 1)) == date(2041, 4, 1)
    assert aow_date(date(1975, 1, 1)) == date(2042, 7, 1)


def test_a_birth_year_before_the_schedule_takes_its_first_age() -> None:
    """Someone already past AOW age before 2025 gets the schedule's first entry, not an error."""
    assert aow_age_months(date(1950, 1, 1)) == 804


# Outside reference: the SVB's table "Geboortedata en vastgestelde AOW-leeftijden" (born
# before 1 October 1965, set in law) and "Geboortedata en verwachte AOW-leeftijd" (born
# 1 October 1965 to 31 December 2000, CBS life-expectancy estimate), read from
# https://www.svb.nl/nl/aow/aow-leeftijd/uw-aow-leeftijd on 2026-11-30 (page: "Laatste
# check: 1 oktober 2026"). Rows used, as (birth from, to, age):
#   1956-06-01..1957-02-28  66y10m   1957-03-01..1960-12-31  67y
#   1961-01-01..1965-09-30  67y3m    1965-10-01..1966-09-30  67y3m
#   1966-10-01..1970-06-30  67y6m    1989-01-01..1991-09-30  69y3m
#   1999-04-01..2000-12-31  70y
_BELOW_THE_TABLE = (
    "The engine returns 67y0m for everyone born before 1961-01-01; the SVB table has 66y10m "
    "for 1956-06-01..1957-02-28. Only people aged 69 or more in 2026 are affected."
)
_BEYOND_THE_SCHEDULE = (
    "The SVB's expected age for cohorts born on or after 1966-10-01 follows the CBS "
    "life-expectancy estimate to 2070; the engine instead adds the plan's "
    "`growth_months_per_decade` (default 3) to 67y3m. A different assumption, not a bug: "
    "the SVB marks these ages as expected, not set."
)


def _row(birth: date, svb_months: int, xfail: str | None = None) -> object:
    marks = [pytest.mark.xfail(reason=xfail, strict=True)] if xfail else []
    return pytest.param(birth, svb_months, id=birth.isoformat(), marks=marks)


@pytest.mark.parametrize(
    ("birth", "svb_months"),
    [
        _row(date(1956, 6, 1), 802, _BELOW_THE_TABLE),
        _row(date(1957, 2, 28), 802, _BELOW_THE_TABLE),
        _row(date(1957, 3, 1), 804),
        _row(date(1960, 12, 31), 804),
        _row(date(1961, 1, 1), 807),
        _row(date(1965, 9, 30), 807),
        _row(date(1965, 10, 1), 807),
        _row(date(1966, 9, 30), 807),
        _row(date(1966, 10, 1), 810, _BEYOND_THE_SCHEDULE),
        _row(date(1990, 1, 1), 831, _BEYOND_THE_SCHEDULE),
        _row(date(2000, 12, 31), 840, _BEYOND_THE_SCHEDULE),
    ],
)
def test_aow_age_matches_the_svb_table(birth: date, svb_months: int) -> None:
    """Made-up birth dates at the SVB table's row edges, against the SVB's own ages."""
    assert aow_age_months(birth) == svb_months
