"""AOW age.

Fixed through 2032; past that it tracks life expectancy and is fixed only five
years ahead, so the projection treats it as an assumption rather than a constant.
"""

from calendar import monthrange
from datetime import date

# The statutory cohorts, as (first birth date, AOW age in months); born before the first
# row, 65 years. Each row is everyone reaching AOW age in one year, 2013 through 2032.
# From 1956-06-01: https://www.svb.nl/nl/aow/aow-leeftijd/uw-aow-leeftijd and
# https://www.rijksoverheid.nl/actueel/nieuws/2026/11/13/aow-leeftijd-stijgt-niet-in-2032,
# verified 2026-11-28. Before that, the Belastingdienst's table, now offline, read from
# the Internet Archive on 2026-11-30 (the 2018-03-11 capture for births before 1953, the
# 2020-02-28 capture, after the 2019 slowdown, for 1953 to 1956):
# https://web.archive.org/web/20200228222047/https://www.belastingdienst.nl/wps/wcm/connect/bldcontentnl/belastingdienst/prive/werk_en_inkomen/pensioen_en_andere_uitkeringen/wanneer_bereikt_u_de_aow_leeftijd/wanneer_bereikt_u_de_aow_leeftijd
_AGE_BEFORE_THE_COHORTS = 780
_COHORTS = (
    (date(1948, 1, 1), 781),
    (date(1948, 12, 1), 782),
    (date(1949, 11, 1), 783),
    (date(1950, 10, 1), 786),
    (date(1951, 7, 1), 789),
    (date(1952, 4, 1), 792),
    (date(1953, 1, 1), 796),
    (date(1955, 9, 1), 799),
    (date(1956, 6, 1), 802),
    (date(1957, 3, 1), 804),
    (date(1961, 1, 1), 807),
)
_FIRST_UNSCHEDULED_COHORT = date(1965, 10, 1)
_LAST_SCHEDULED_YEAR = 2032
_LAST_SCHEDULED_AGE = 807


def _add_months(d: date, months: int) -> date:
    total = d.month - 1 + months
    year = d.year + total // 12
    month = total % 12 + 1
    day = min(d.day, monthrange(year, month)[1])
    return date(year, month, day)


def _scheduled_age(reach_year: int, growth_months_per_decade: int) -> int:
    decades = (reach_year - _LAST_SCHEDULED_YEAR) // 10
    return _LAST_SCHEDULED_AGE + decades * growth_months_per_decade


def aow_age_months(birth_date: date, *, growth_months_per_decade: int = 3) -> int:
    """AOW age in months from the statutory cohort or the plan's growth assumption."""
    if growth_months_per_decade < 0:
        msg = f"growth_months_per_decade must be non-negative, got {growth_months_per_decade}"
        raise ValueError(msg)
    if birth_date < _FIRST_UNSCHEDULED_COHORT:
        return max(
            (months for first, months in _COHORTS if birth_date >= first),
            default=_AGE_BEFORE_THE_COHORTS,
        )

    # Future growth depends on the year the person reaches the estimated age.
    age = _LAST_SCHEDULED_AGE
    for _ in range(8):
        reach_year = _add_months(birth_date, age).year
        nxt = _scheduled_age(reach_year, growth_months_per_decade)
        if nxt == age:
            return age
        age = nxt
    msg = (
        f"AOW age did not converge for birth_date={birth_date} with "
        f"growth_months_per_decade={growth_months_per_decade}"
    )
    raise RuntimeError(msg)


def aow_date(birth_date: date, *, growth_months_per_decade: int = 3) -> date:
    """The date AOW starts: `birth_date` plus the resolved AOW age in months."""
    return _add_months(
        birth_date, aow_age_months(birth_date, growth_months_per_decade=growth_months_per_decade)
    )


def aow_year_share(state_pension_date: date | None, year: int) -> float:
    """The part of `year` a person spends at AOW age, in whole months.

    The month AOW age is reached counts in full: the Belastingdienst charges someone who
    reaches it in January the AOW-age first-bracket rate for the whole year. None (no
    known person) is 0.0, the below-AOW schedule.
    """
    if state_pension_date is None or state_pension_date.year > year:
        return 0.0
    if state_pension_date.year < year:
        return 1.0
    return (13 - state_pension_date.month) / 12
