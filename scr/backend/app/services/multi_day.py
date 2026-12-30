"""Bounded cross-day search over verified (index, draft, place) rows."""
import logging
import os
from collections import Counter
from copy import deepcopy
from itertools import islice
from time import perf_counter

from .itinerary_quality import assess_itinerary
from .optimizer import is_flexible, km, valid_coordinates
from .trip_routes import is_rest

MAX_MOVES = 192
MAX_RENDERS = 4
SECONDS = 1.5


def moves(days, movable):
    """Keep visit slots for swaps. Split a free visit block for relocation."""
    slots = [[i for i, row in enumerate(day) if row[2]['location'] in movable] for day in days]
    for gap in range(1, len(days)):
        for left in range(len(days) - gap):
            right = left + gap
            for i in slots[left]:
                for j in slots[right]:
                    for src, dst, u, v in ((left, right, i, j), (right, left, j, i)):
                        if len(slots[src]) <= len(slots[dst]):
                            continue
                        for offset in (0, 1):
                            trial = [day[:] for day in days]
                            _, raw, point = trial[src].pop(u)
                            target = trial[dst]
                            index = max(0, max(row[0] for row in target) + 1)
                            target.insert(v + offset, (index, dict(raw, time=target[v][1]['time']), point))
                            yield trial
                    trial = [day[:] for day in days]
                    for src, dst, u, v in ((left, right, i, j), (right, left, j, i)):
                        _, raw, point = days[src][u]
                        index, slot, _ = days[dst][v]
                        trial[dst][v] = index, dict(raw, time=slot['time']), point
                    yield trial


def rank(days):
    # Shortlist only. Final distances include the actual hotel and transfer legs.
    previous = None
    distance = 0
    loads = []
    for day in days:
        minutes = 0
        for _, raw, point in day:
            if point['category'] == 'sightseeing':
                minutes += int(raw.get('duration_minutes') or 60)
            if not valid_coordinates(point):
                if not is_rest(raw):
                    previous = None
                continue
            if previous:
                distance += km(previous, point)
            previous = point
        loads.append(minutes)
    return distance, max(loads) - min(loads)


def inventory(plan, movable):
    contents = Counter()
    for day in plan['days']:
        for item in day['activities']:
            visit = item['category'] == 'sightseeing'
            free = visit and item['location'] in movable
            locked = visit or item.get('fixed_time') or item.get('intercity_direction')
            contents[(item['category'], item['location'], item.get('location_id'),
                      item.get('lat'), item.get('lng'), item.get('activity'),
                      item.get('duration_minutes') if not item.get('is_overnight') else None,
                      None if free else day['day'],
                      item['time'] if locked and not free else None,
                      item.get('estimated_cost') is None)] += 1
    return contents


def quality(plan, trip):
    # assess_itinerary annotates its argument. Never publish trial metadata.
    copy = deepcopy(plan)
    issues = assess_itinerary({'itinerary': copy}, trip)
    return issues, set(copy['quality']['unverified'])


def score(plan):
    loads = [d['timing']['visit_minutes'] for d in plan['days']]
    return max(loads), plan['trip_route']['total']['distance_km']


def acceptable(base, trial, trip, movable, hours, baseline_unknown=None):
    if len(trial['days']) != trip.days or trial['intercity_timing'] != base['intercity_timing']:
        return False
    if any(trial['timing_validation'].values()) or inventory(base, movable) != inventory(trial, movable):
        return False
    old, new = (p['trip_route']['total'] for p in (base, trial))
    if not new['complete'] or new['osrm_legs'] != old['osrm_legs']:
        return False
    if new['osrm_legs'] and new['estimated_legs']:
        return False
    if not all(0 < new[k] < old[k] for k in ('distance_km', 'duration_minutes')):
        return False
    before, after = (p['budget_summary'] for p in (base, trial))
    if any(after[k] > before[k] for k in ('estimated_total', 'subtotal', 'exceeded', 'unknown_cost_count')):
        return False
    if (before['is_complete'] and not after['is_complete']
            or not set(after['incomplete_categories']) <= set(before['incomplete_categories'])
            or after.get('budget_gaps') != before.get('budget_gaps')):
        return False
    changed = False
    for first, second in zip(base['days'], trial['days']):
        if first['timing']['removed_activities'] != second['timing']['removed_activities']:
            return False
        def visits(day):
            return {a['location'] for a in day['activities'] if a['category'] == 'sightseeing'}
        if visits(first) and not visits(second):
            return False
        changed |= visits(first) != visits(second)
        if second['timing']['rest_minutes'] < first['timing']['rest_minutes']:
            return False
        for item in second['activities']:
            if item['location'] in hours and item.get('opening_hours_status') != 'fits':
                return False
    if not changed:
        return False
    issues, unknown = quality(trial, trip)
    return not issues and unknown <= (quality(base, trip)[1] if baseline_unknown is None else baseline_unknown)


def choose_plan(days, trip, warnings, render, prepare, fixed):
    notes = warnings[:]
    base = render(days, warnings)
    if os.getenv('MULTI_DAY_OPTIMIZATION', '0').lower() not in ('1', 'true', 'on'):
        return base
    try:
        deadline = perf_counter() + SECONDS
        total = base['trip_route']['total']
        if (len(days) != trip.days or trip.days < 2 or any(base['timing_validation'].values())
                or not total['complete'] or getattr(trip, 'sightseeing_services', None)
                or (total['osrm_legs'] and total['estimated_legs'])):
            return base
        issues, baseline_unknown = quality(base, trip)
        if issues:
            return base
        # Only our own optional fillers lack a Gemini fixed_time decision.
        # Never change the draft used by the baseline or relax an explicit lock.
        days = deepcopy(days)
        movable, hours = set(), set()
        for day, scheduled in zip(days, base['days']):
            present = {a['location'] for a in scheduled['activities'] if a['category'] == 'sightseeing'}
            for _, raw, point in day:
                if point['category'] != 'sightseeing':
                    continue
                if point['location'] not in present or not valid_coordinates(point):
                    return base
                if raw.get('_generated_visit'):
                    raw.setdefault('fixed_time', False)
                item = {**raw, **point, 'fixed_time': fixed(raw) or raw.get('fixed_time')}
                prepare(item, raw, point, trip)
                if item.get('_opening_hours'):
                    hours.add(point['location'])
                if (is_flexible(item) and point.get('coordinate_source') and raw.get('time')
                        and not any(raw.get(k) for k in ('_protected', 'protected', '_appointment',
                                                        'requested_time', 'fixed_day', 'booking_id'))):
                    movable.add(point['location'])
        candidates = islice(moves(days, movable), MAX_MOVES)
        best, best_notes = base, None
        for rows in sorted(candidates, key=rank)[:MAX_RENDERS]:
            if perf_counter() >= deadline:
                return base
            trial_notes = notes[:]
            trial = render(deepcopy(rows), trial_notes, True)
            if acceptable(base, trial, trip, movable, hours, baseline_unknown):
                if best_notes is None or score(trial) < score(best):
                    best, best_notes = trial, trial_notes
        if perf_counter() >= deadline:
            return base
        if best_notes is not None:
            warnings[:] = best_notes
        return best
    except Exception:
        logging.getLogger(__name__).exception('Cross-day search failed, keeping baseline')
        return base
