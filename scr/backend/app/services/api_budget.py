"""Per-itinerary HTTP limits. The service rate limiters still apply."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import logging
import time
from urllib3.util import Timeout

# Soft end-to-end target. Leave time for local scheduling and final validation.
REQUEST_SECONDS = 30
NETWORK_SECONDS = REQUEST_SECONDS - 3
GEMINI_SECONDS = 14



_limits = {'nominatim': 6, 'overpass': 4, 'osrm': 5, 'gemini': 5}
_food_reserve = {'nominatim': 2, 'overpass': 2}
_group_caps = {
    'nominatim': {'food': 4, 'sightseeing': 2, 'accommodation': 1, 'transport': 2},
    'overpass': {'food': 3, 'sightseeing': 1, 'accommodation': 1, 'transport': 1},
}
_current = ContextVar('itinerary_api_budget', default=None)
_group = ContextVar('itinerary_api_group', default='transport')


class RequestBudgetExhausted(Exception):
    pass


class ItineraryAPIBudget:
    def __init__(self):
        self.started = time.monotonic()
        self.attempted_routes = set()
        self.failures = Counter()
        self.calls = Counter()
        self.groups = Counter()
        self.skipped = set()
        self.food_pending = True
        self.rejected_places = {}
        self.locations_saved = 0
        self.locations_reused = set()

    def remaining(self, provider):
        limit = GEMINI_SECONDS if provider == 'gemini' else NETWORK_SECONDS
        return max(0., self.started + limit - time.monotonic())

    def available(self, provider):
        if self.remaining(provider) < .3 or self.failures[provider] >= 2:
            return False
        group = _group.get()
        limit = _limits[provider]
        cap = _group_caps.get(provider, {}).get(group, limit)
        if self.food_pending and group != 'food':
            limit -= max(0, _food_reserve.get(provider, 0) - self.groups[provider, 'food'])
        return self.calls[provider] < limit and self.groups[provider, group] < cap

    def claim(self, provider):
        group = _group.get()
        if not self.available(provider):
            self.skipped.add((provider, group))
            return False
        self.calls[provider] += 1
        self.groups[provider, group] += 1
        return True


def current_budget():
    return _current.get()


def request_timeout(provider, connect, read):
    budget = current_budget()
    if not budget:
        return connect, read
    remaining = budget.remaining(provider)
    if remaining < .1:
        from requests import Timeout as RequestTimeout
        raise RequestTimeout()
    return Timeout(total=remaining, connect=min(connect, remaining), read=min(read, remaining))


def can_wait(provider, seconds, reserve=.3):
    budget = current_budget()
    return not budget or budget.remaining(provider) >= seconds + reserve


@contextmanager
def service_lock(lock, provider):
    budget = current_budget()
    acquired = lock.acquire(timeout=max(0., budget.remaining(provider) - .3)) if budget else lock.acquire()
    try:
        yield acquired
    finally:
        if acquired:
            lock.release()


def claim_api_call(provider):
    budget = current_budget()
    return budget is None or budget.claim(provider)


def api_call_available(provider):
    budget = current_budget()
    return budget is None or budget.available(provider)


@contextmanager
def api_group(group):
    token = _group.set(group)
    try:
        yield
    finally:
        _group.reset(token)


@contextmanager
def itinerary_api_budget():
    existing = current_budget()
    if existing is not None:
        yield existing
        return
    budget = ItineraryAPIBudget()
    token = _current.set(budget)
    group_token = _group.set('transport')
    try:
        yield budget
    finally:
        _group.reset(group_token)
        _current.reset(token)
        logging.getLogger(__name__).info(
            'itinerary elapsed_ms=%.1f calls=%s groups=%s limited=%s saved=%s reused=%s',
            (time.monotonic() - budget.started) * 1000, dict(budget.calls), dict(budget.groups), sorted(budget.skipped),
            budget.locations_saved, len(budget.locations_reused),
        )


def with_itinerary_api_budget(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with itinerary_api_budget():
            return function(*args, **kwargs)
    return wrapped


def retry_delay_seconds(response, maximum):
    import math
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime

    if response is None:
        return 0.0

    retry_after = response.headers.get("Retry-After")

    if not retry_after:
        return 0.0

    try:
        delay = float(retry_after)

    except (TypeError, ValueError):
        try:
            retry_date = parsedate_to_datetime(
                retry_after
            )

            if retry_date.tzinfo is None:
                retry_date = retry_date.replace(
                    tzinfo=timezone.utc
                )

            delay = (
                retry_date
                - datetime.now(timezone.utc)
            ).total_seconds()

        except (TypeError, ValueError, OverflowError):
            return 0.0

    if not math.isfinite(delay):
        return 0.0

    return min(max(0.0, delay), maximum)
