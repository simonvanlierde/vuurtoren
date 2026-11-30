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


# Outside reference: the AOW ages set in law, by birth date. From 1956-06-01 the SVB's table
# "Geboortedata en vastgestelde AOW-leeftijden", read from
# https://www.svb.nl/nl/aow/aow-leeftijd/uw-aow-leeftijd on 2026-11-30 (page: "Laatste
# check: 1 oktober 2026"). Before that the Belastingdienst's table "Wanneer bereikt u de
# AOW-leeftijd?", which has since gone offline, read from the Internet Archive on
# 2026-11-30: the 2018-03-11 capture for births before 1953 and the 2020-02-28 capture
# (after the 2019 slowdown) for 1953 to 1956.
# https://web.archive.org/web/20180311163329/https://www.belastingdienst.nl/wps/wcm/connect/bldcontentnl/belastingdienst/prive/werk_en_inkomen/pensioen_en_andere_uitkeringen/wanneer_bereikt_u_de_aow_leeftijd/wanneer_bereikt_u_de_aow_leeftijd
# https://web.archive.org/web/20200228222047/https://www.belastingdienst.nl/wps/wcm/connect/bldcontentnl/belastingdienst/prive/werk_en_inkomen/pensioen_en_andere_uitkeringen/wanneer_bereikt_u_de_aow_leeftijd/wanneer_bereikt_u_de_aow_leeftijd
# Ages the SVB lists as expected (born on or after 1966-10-01) follow a CBS forecast, not
# the law, and are not checked here.
@pytest.mark.parametrize(
    ("birth", "law_months"),
    [
        (date(1947, 12, 31), 780),
        (date(1948, 1, 1), 781),
        (date(1948, 11, 30), 781),
        (date(1948, 12, 1), 782),
        (date(1949, 10, 31), 782),
        (date(1949, 11, 1), 783),
        (date(1950, 9, 30), 783),
        (date(1950, 10, 1), 786),
        (date(1951, 6, 30), 786),
        (date(1951, 7, 1), 789),
        (date(1952, 3, 31), 789),
        (date(1952, 4, 1), 792),
        (date(1952, 12, 31), 792),
        (date(1953, 1, 1), 796),
        (date(1955, 8, 31), 796),
        (date(1955, 9, 1), 799),
        (date(1956, 5, 31), 799),
        (date(1956, 6, 1), 802),
        (date(1957, 2, 28), 802),
        (date(1957, 3, 1), 804),
        (date(1960, 12, 31), 804),
        (date(1961, 1, 1), 807),
        (date(1965, 9, 30), 807),
        (date(1965, 10, 1), 807),
        (date(1966, 9, 30), 807),
    ],
    ids=lambda v: v.isoformat() if isinstance(v, date) else str(v),
)
def test_aow_age_matches_the_law(birth: date, law_months: int) -> None:
    """Made-up birth dates at each statutory cohort's edges, against the published ages."""
    assert aow_age_months(birth) == law_months
