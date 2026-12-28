# Copyright 2026 INDEXA SRL
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date, timedelta

DUE_DAYS = {
    "ir17": 10,
    "606": 15,
    "607": 15,
    "608": 15,
    "609": 15,
    "it1": 20,
}

# Fixed non-movable statutory public holidays in the Dominican Republic.
_FIXED_HOLIDAYS = (
    (1, 1),  # New Year's Day
    (1, 21),  # Our Lady of Altagracia
    (2, 27),  # Independence Day
    (8, 16),  # Restoration Day
    (9, 24),  # Our Lady of Mercy
    (12, 25),  # Christmas Day
)

# Statutory holidays movable to Monday under Ley 139-97.
_MOVABLE_HOLIDAYS_LEY_139_97 = (
    (1, 6),  # Epiphany (Three Kings' Day)
    (1, 26),  # Duarte's Day
    (5, 1),  # Labor Day
    (11, 6),  # Constitution Day
)


def easter_sunday(year):
    """Return Gregorian Easter Sunday for ``year`` via Meeus/Jones/Butcher Computus."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    leap_offset = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * leap_offset) // 451
    month = (h + leap_offset - 7 * m + 114) // 31
    day = ((h + leap_offset - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _apply_ley_139_97_shift(holiday_date):
    """Shift Tue/Wed holidays to the preceding Monday and Thu/Fri holidays to the following Monday."""
    weekday = holiday_date.weekday()
    if weekday in (1, 2):
        return holiday_date - timedelta(days=weekday)
    if weekday in (3, 4):
        return holiday_date + timedelta(days=7 - weekday)
    return holiday_date


def do_public_holidays(year):
    """Return the set of observed Dominican Republic statutory non-working dates for ``year``."""
    holidays = {date(year, month, day) for month, day in _FIXED_HOLIDAYS}
    for month, day in _MOVABLE_HOLIDAYS_LEY_139_97:
        observed = _apply_ley_139_97_shift(date(year, month, day))
        holidays.add(observed)
    easter = easter_sunday(year)
    holidays.add(easter - timedelta(days=2))  # Good Friday (Viernes Santo)
    holidays.add(easter + timedelta(days=60))  # Corpus Christi
    return holidays


def next_do_business_day(target_date):
    """Return ``target_date`` if it is a Dominican business day, otherwise the next business day."""
    current = target_date
    holidays_by_year = {}
    while True:
        if current.weekday() < 5:
            year_holidays = holidays_by_year.get(current.year)
            if year_holidays is None:
                year_holidays = do_public_holidays(current.year)
                holidays_by_year[current.year] = year_holidays
            if current not in year_holidays:
                return current
        current += timedelta(days=1)


def compute_due_date(year, month, declaration_type):
    """Return the statutory DGII due date shifted to the next Dominican business day."""
    day = DUE_DAYS.get(declaration_type)
    if not year or not month or not day:
        return False
    month_int = int(month)
    next_year, next_month = (year + 1, 1) if month_int == 12 else (year, month_int + 1)
    return next_do_business_day(date(next_year, next_month, day))
