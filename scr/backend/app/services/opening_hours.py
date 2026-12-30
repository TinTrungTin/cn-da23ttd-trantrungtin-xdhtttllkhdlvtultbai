"""Evaluate recurring venue hours in Vietnam local wall-clock time."""
import re
from datetime import date, timedelta
from functools import lru_cache


VIETNAM_TIMEZONE = 'Asia/Ho_Chi_Minh'
DAY = 1440
WEEKDAYS = ('Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su')
SELECTOR = '(?:' + '|'.join(WEEKDAYS) + ')'
SPAN = r'\d{2}:\d{2}\s*-\s*\d{2}:\d{2}'
RULE = re.compile(
    rf'(?:(?P<days>{SELECTOR}(?:-{SELECTOR})?(?:,\s*{SELECTOR}(?:-{SELECTOR})?)*)\s+)?'
    rf'(?P<times>{SPAN}(?:,\s*{SPAN})*|24/7|off|closed)'
)


def local_trip_date(trip, day):
    start = getattr(trip, 'departure_date', None)
    if not start:
        return None
    return date.fromisoformat(str(start)) + timedelta(days=day - 1)


def _clock(text, max_hour):
    hour, minute = map(int, text.strip().split(':'))
    if minute > 59 or hour > max_hour or (hour == 48 and minute):
        raise ValueError('Invalid opening hours clock')
    return hour * 60 + minute


@lru_cache(maxsize=1024)
def _weekly_rules(text):
    if not text:
        return None
    schedules = [[] for _ in WEEKDAYS]
    parts = re.split(rf'(;|,\s*(?={SELECTOR}(?:-{SELECTOR})?\s+(?:\d{{2}}:|off|closed|24/7)))', text)
    for separator, rule in zip([';', *parts[1::2]], parts[::2]):
        match = RULE.fullmatch(rule.strip())
        if not match:
            return None
        days = set()
        for selector in (match['days'] or '').split(','):
            if not selector:
                continue
            first, _, last = selector.strip().partition('-')
            start, end = WEEKDAYS.index(first), WEEKDAYS.index(last or first)
            days.update((start + step) % 7 for step in range((end - start) % 7 + 1))
        times = match['times']
        spans = []
        if times == '24/7':
            spans = [(0, DAY)]
        elif times not in ('off', 'closed'):
            try:
                for interval in times.split(','):
                    start, end = interval.split('-')
                    opens, closes = _clock(start, 23), _clock(end, 48)
                    if opens == closes:
                        return None
                    spans.append((opens, closes + DAY if closes < opens else closes))
            except ValueError:
                return None
        for day in days or range(7):
            if separator.startswith(',') and spans:
                schedules[day].extend(spans)
            else:
                schedules[day] = spans.copy()
    return tuple(tuple(spans) for spans in schedules)


def _fits_on_day(schedules, weekday, start, duration):
    end = start + duration
    ranges = sorted(
        (offset * DAY + opens, offset * DAY + closes)
        for offset in range(-2, (end - 1) // DAY + 1)
        for opens, closes in schedules[(weekday + offset) % 7]
    )
    covered_until = start
    for opens, closes in ranges:
        if opens > covered_until:
            break
        covered_until = max(covered_until, closes)
        if covered_until >= end:
            return True
    return False


def hours_fit(opening_hours, start, duration, *, local_date=None):
    """True if the entire visit fits, False if closed, or None if uncertain."""
    schedules = _weekly_rules(str(opening_hours or '').strip())
    if schedules is None or start < 0 or duration <= 0:
        return None
    if local_date is not None:
        return _fits_on_day(schedules, local_date.weekday(), start, duration)
    outcomes = {_fits_on_day(schedules, day, start, duration) for day in range(7)}
    return outcomes.pop() if len(outcomes) == 1 else None
