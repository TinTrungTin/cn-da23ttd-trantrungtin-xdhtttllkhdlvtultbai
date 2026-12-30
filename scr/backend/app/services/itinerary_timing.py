"""Time planning for verified itinerary stops."""
import math
import re
from functools import partial

from .maps_service import coordinate_runs, straight_line_distance_km, valid_coordinates
from .optimizer import propose_schedule_route


MINUTES_PER_DAY = 1440


def to_minutes(value, default=480):
    match = re.fullmatch(r'(\d{1,2}):(\d{2})', str(value or '').strip())
    if not match:
        return default
    hour, minute = map(int, match.groups())
    return hour * 60 + minute if hour <= 23 and minute <= 59 else default


def to_time(minutes):
    minutes = max(0, min(int(minutes), 1439))
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


def estimate_transfer(first, second, transport, *, intercity=False):
    if not first or not second or not valid_coordinates(first) or not valid_coordinates(second):
        return None
    direct = straight_line_distance_km(
        (first['lat'], first['lng']), (second['lat'], second['lng']),
    )
    if direct is None:
        return None
    if intercity:
        speeds = {'walking': 4, 'bicycling': 14, 'motorbike': 35,
                  'driving': 52, 'taxi': 48, 'bus': 42, 'train': 45, 'flight': 600}
        speed = speeds.get(transport, 35)
        air = transport == 'flight'
        distance = direct if air else direct * 1.25
        duration = math.ceil(distance / speed * 60) + (120 if air and direct else 0)
    else:
        speed = {'walking': 4, 'bicycling': 12, 'bus': 18}.get(transport, 25)
        distance = direct * 1.25
        duration = math.ceil(distance / speed * 60)
    return {'distance_km': distance, 'duration_minutes': duration, 'source': 'straight_line_estimate'}


def intercity_routes(origin, destination, transport, round_trip, router):
    pairs = [(origin, destination)]
    if round_trip:
        pairs.append((destination, origin))
    if transport == 'driving' and all(valid_coordinates(point) for point in (origin, destination)):
        points = [origin, destination, origin] if round_trip else [origin, destination]
        result = router(points, 'driving', include_legs=True)
        legs = result.get('legs', []) if result else []
        if len(legs) == len(pairs):
            return [{
                **leg, 'duration_minutes': max(1, leg['duration_minutes']), 'source': 'osrm',
            } for leg in legs]
    return [estimate_transfer(first, last, transport, intercity=True) for first, last in pairs]


def _point(activity):
    return activity.get('_routing_point', activity)


def _leg_key(first, second):
    return first['_source_index'], second['_source_index']


def _batch_legs(entries, mode, router):
    if mode != 'driving' or router is None:
        return {}
    measured = {}
    for run in coordinate_runs([e for e in entries if not e.get('free_rest')], point=_point):
        result = router([_point(entry) for entry in run], mode, include_legs=True)
        legs = result.get('legs', []) if result else []
        if len(legs) == len(run) - 1:
            measured.update({_leg_key(first, second): {**leg, 'source': 'osrm'}
                             for first, second, leg in zip(run, run[1:], legs)})
    return measured


def _edge(first, second, mode, legs, *, buffered=False):
    same_coordinates = (
        valid_coordinates(_point(first)) and valid_coordinates(_point(second))
        and all(float(_point(first)[axis]) == float(_point(second)[axis]) for axis in ('lat', 'lng'))
    )
    if same_coordinates or (second.get('_same_place_rest') and first['location'] == second['location']):
        return None
    measured = legs.get(_leg_key(first, second)) if valid_coordinates(_point(first)) and valid_coordinates(_point(second)) else None
    leg = measured or estimate_transfer(_point(first), _point(second), mode) or {
        'distance_km': None,
        'duration_minutes': min(60, max(20, second.get('travel_minutes') or 25)),
        'source': 'draft_estimate',
    }
    buffer = min(15, max(5, math.ceil(leg['duration_minutes'] * .15))) if buffered else 0
    return {**leg, 'buffer_minutes': buffer}


def _transfer_minutes(leg):
    return leg['duration_minutes'] + leg['buffer_minutes'] if leg else 0


def _fit_hours(entry, start, deadline, duration, hours_fit):
    hours = entry.get('_opening_hours')
    if not hours:
        return start
    fits = hours_fit(hours, start, duration)
    if fits is True:
        return start
    if entry.get('_appointment'):
        return start if fits is None else None
    fallback = start if fits is None else None
    for shifted in range(start + 1, deadline - duration + 1):
        fits = hours_fit(hours, shifted, duration)
        if fits is True:
            return shifted
        if fits is None and fallback is None:
            fallback = shifted
    return fallback


def _rest(start, duration, hotel=None, inbound=None):
    place = hotel or {}
    pause = {
        'time': to_time(start), 'end_time': to_time(start + duration),
        'location': place.get('location') or 'Nghỉ ngơi tự do', 'activity': 'Nghỉ ngơi',
        'free_rest': hotel is None,
        'category': 'other', 'role': 'other', 'fixed_time': True,
        'lat': place.get('lat'), 'lng': place.get('lng'),
        'coordinate_source': place.get('coordinate_source'),
        'coordinate_source_url': place.get('coordinate_source_url'),
        'duration_minutes': duration, 'travel_minutes': 0, 'travel_source': 'none',
        'estimated_cost': 0, 'ends_next_day': False, 'location_id': place.get('location_id'),
        'address': place.get('address'), 'region': place.get('region'),
        'cost_details': None, '_source_index': -3, '_rest': True,
    }
    if inbound:
        pause.update(_route_in=inbound, travel_minutes=inbound['duration_minutes'],
                     travel_buffer_minutes=inbound['buffer_minutes'], travel_source=inbound['source'])
    return pause


def active_hotel(hotel, item):
    if item.get('_checkout'):
        return None
    if item.get('_late_checkin'):
        return item if valid_coordinates(item) and item.get('coordinate_source') else None
    return hotel


def _advance(entries, day_number, carry, mode, legs, hours_fit, *, buffered=False, anchor=None, hotel=None):
    edge = partial(_edge, mode=mode, buffered=buffered)
    if hotel:
        hotel = {**hotel, '_source_index': 'booked_hotel'}
    scheduled = []
    removed = []
    previous = anchor
    previous_end = carry
    last_route_end = carry
    used_legs = []
    rest_scheduled = False
    departing = next((entry for entry in entries if entry.get('intercity_direction') == 'return'), None)
    return_at = to_minutes(departing['time']) if departing else None
    overnight = entries[-1] if entries and entries[-1].get('is_overnight') else None

    for index, entry in enumerate(entries):
        planned = to_minutes(entry['time'])
        duration = entry['duration_minutes']
        window_start, window_end = entry.get('_window', (0, 1320))
        direction = entry.get('intercity_direction')
        if entry.get('free_rest'):
            # A pause consumes time but leaves the routing origin unchanged.
            start = max(previous_end, planned)
            upcoming = next((e for e in entries[index + 1:] if not e.get('free_rest')), None)
            next_start = (1439 - overnight['duration_minutes'] if overnight and upcoming is overnight
                          else to_minutes(upcoming['time']) if upcoming else window_end)
            if hotel and entry.get('_hotel_rest') and previous:
                inbound = edge(previous, hotel, legs=legs)
                there = _transfer_minutes(inbound)
                arrival = max(start, previous_end + there)
                latest = window_end
                if upcoming:
                    latest = min(latest, next_start - _transfer_minutes(edge(hotel, upcoming, legs=legs)))
                # An explicit return to the booked hotel can use the standard
                # draft transfer allowance when the preceding meal is unmapped.
                if (there <= 15 or not valid_coordinates(previous)) and arrival + duration <= latest:
                    pause = _rest(arrival, duration, hotel, inbound)
                    pause.update(category='accommodation', role='accommodation', _source_index=entry['_source_index'])
                    if inbound:
                        used_legs.append(inbound)
                    scheduled.append(pause)
                    previous, previous_end = hotel, arrival + duration
                    rest_scheduled = True
                    continue
            if upcoming and previous:
                transfer = _transfer_minutes(edge(previous, upcoming, legs=legs))
                window_end = min(window_end, next_start - transfer)
            duration = min(duration, window_end - start)
            if duration >= 15 and not (scheduled and scheduled[-1].get('_rest')):
                scheduled.append(_rest(start, duration))
                previous_end = start + duration
                rest_scheduled = True
            continue
        if overnight and entry is not overnight and not direction:
            reserve = _transfer_minutes(edge(entry, overnight, legs=legs))
            window_end = min(window_end, 1439 - overnight['duration_minutes'] - reserve)
        if return_at is not None and not direction:
            final_transfer = _transfer_minutes(edge(entry, departing, legs=legs))
            window_end = min(window_end, return_at - final_transfer)
        leg = edge(previous, entry, legs=legs) if previous else None
        travel = _transfer_minutes(leg)
        earliest = max(previous_end + travel, window_start)
        start = max(planned, earliest)

        if entry.get('is_overnight'):
            start = max(earliest, min(planned, window_end - duration))
        if (entry.get('_checkout') or entry.get('_meal')) and start + duration > window_end:
            start = max(earliest, window_end - duration)

        if direction:
            deadline = float('inf')
            feasible = start < MINUTES_PER_DAY
            if direction == 'return' and start > planned:
                feasible = False
        else:
            deadline = window_end
            feasible = start < MINUTES_PER_DAY and start + duration <= deadline
            if entry.get('_appointment') and start != planned:
                feasible = False
        reason = 'fixed_time_conflict' if direction or entry.get('_appointment') else 'insufficient_time'
        if feasible and not direction:
            # Protect the next meal, booking, accommodation transition or
            # departure before adding a discretionary visit.
            if not entry.get('_protected'):
                upcoming = next((item for item in entries[index + 1:] if item.get('_protected')), None)
                if upcoming is not None:
                    next_leg = _transfer_minutes(edge(entry, upcoming, legs=legs))
                    next_last_start = (
                        to_minutes(upcoming['time'])
                        if upcoming.get('_appointment') or upcoming.get('intercity_direction') == 'return'
                        else upcoming.get('_window', (0, 1320))[1] - upcoming['duration_minutes']
                    )
                    deadline = min(deadline, next_last_start - next_leg)
            provisional_start = start
            start = _fit_hours(entry, start, deadline, duration, hours_fit)
            if start is None:
                reason = 'opening_hours'
            if start is None and entry.get('_keep_meal_slot') and entry.get('_opening_hours'):
                provisional = {**entry, 'location': 'Chưa xác định địa điểm', 'location_id': None,
                               'address': None, 'region': None, 'lat': None, 'lng': None,
                               'coordinate_source': None, 'coordinate_source_url': None,
                               '_opening_hours': None, '_meal_venue_closed': True}
                provisional.pop('opening_hours_source', None)
                provisional.pop('opening_hours_source_url', None)
                fallback_leg = edge(previous, provisional, legs={}) if previous else None
                fallback_travel = _transfer_minutes(fallback_leg)
                fallback_start = max(provisional_start, previous_end + fallback_travel)
                if departing:
                    fallback_deadline = min(deadline, return_at - _transfer_minutes(edge(provisional, departing, legs={})))
                else:
                    fallback_deadline = deadline
                if fallback_start + duration <= fallback_deadline:
                    entry, leg, travel, start = provisional, fallback_leg, fallback_travel, fallback_start
            feasible = start is not None and start + duration <= deadline

        if not feasible:
            removed.append({**entry, '_unscheduled_reason': reason})
            continue

        available_gap = start - travel - previous_end
        if (
            previous and not rest_scheduled and not direction and previous.get('_meal') == 'lunch'
            and not entry.get('is_overnight') and entry.get('dining_type') != 'cafe'
            and available_gap >= 20 and 720 <= previous_end <= 1020
        ):
            pause = _rest(previous_end, min(30, available_gap))
            if hotel and valid_coordinates(previous) and valid_coordinates(entry):
                inbound = edge(previous, hotel, legs=legs)
                outbound = edge(hotel, entry, legs=legs)
                there, onward = _transfer_minutes(inbound), _transfer_minutes(outbound)
                # Limit the detour and preserve the next appointment and its buffer.
                if there <= 15 and there + onward <= travel + 15 and previous_end + there + 30 + onward <= start:
                    pause = _rest(previous_end + there, 30, hotel, inbound)
                    if inbound:
                        used_legs.append(inbound)
                    leg = outbound
            scheduled.append(pause)
            rest_scheduled = True

        end = start + duration
        item = {
            **entry, 'time': to_time(start), 'end_time': to_time(end % 1440),
            'end_day': day_number + end // MINUTES_PER_DAY,
            'ends_next_day': end >= MINUTES_PER_DAY, 'travel_minutes': leg['duration_minutes'] if leg else 0,
            'travel_buffer_minutes': leg['buffer_minutes'] if leg else 0,
            'travel_source': leg['source'] if leg else 'none',
        }
        scheduled.append(item)
        if leg:
            used_legs.append(leg)
            item['_route_in'] = leg
        previous = entry
        hotel = active_hotel(hotel, entry)
        previous_end = last_route_end = end

        arrival_rest = entry.get('arrival_rest_minutes', 0)
        if arrival_rest:
            previous_end += arrival_rest
            if end + arrival_rest <= MINUTES_PER_DAY:
                scheduled.append(_rest(end, arrival_rest))
                rest_scheduled = True

    return scheduled, removed, used_legs, max(0, max(previous_end, last_route_end) - MINUTES_PER_DAY)


def _scheduled_ids(items):
    return {item['_source_index'] for item in items if not item.get('_rest')}


def _fixed_times(items):
    return {item['_source_index']: item['time'] for item in items
            if item.get('_protected') and not item.get('_rest') and not item.get('is_overnight')}


def _known_hours_preserved(original, candidate, hours_fit):
    by_index = {item['_source_index']: item for item in original if not item.get('_rest')}
    for item in candidate:
        hours = item.get('_opening_hours')
        if not hours or item.get('_rest'):
            continue
        original_item = by_index[item['_source_index']]
        if item['time'] != original_item['time'] and hours_fit(
            hours, to_minutes(item['time']), item['duration_minutes'],
        ) is not True:
            return False
    return True


def _leg_totals(legs):
    if not legs:
        return None
    complete = all(leg['distance_km'] is not None for leg in legs)
    known_distance = round(sum(leg['distance_km'] for leg in legs if leg['distance_km'] is not None), 1)
    basis = ('osrm' if all(leg['source'] == 'osrm' for leg in legs)
             else 'estimate' if complete else 'partial')
    return {
        'distance_km': known_distance if complete else None,
        'known_distance_km': known_distance,
        'duration_minutes': sum(leg['duration_minutes'] for leg in legs),
        'buffer_minutes': sum(leg['buffer_minutes'] for leg in legs),
        'source': basis,
    }


def _recover_same_day(original, settled, advance, legs):
    """Try a missed visit in gaps while preserving all already feasible stops."""
    order = original
    for missed in settled[1][:8]:
        if missed.get('_protected') or not missed.get('_opening_hours'):
            continue
        kept = _scheduled_ids(settled[0])
        fixed = _fixed_times(settled[0])
        remaining = [item for item in order if item['_source_index'] != missed['_source_index']]
        slots = {360, 1320 - missed['duration_minutes']}
        slots.update(to_minutes(item['end_time']) for item in settled[0] if not item['ends_next_day'])
        for start in sorted(slots):
            shifted = {**missed, 'time': to_time(start)}
            trial_order = sorted([*remaining, shifted], key=lambda item: (
                1441 if item.get('is_overnight') else
                -1 if item.get('intercity_direction') == 'outbound' else
                1440 if item.get('intercity_direction') == 'return' else to_minutes(item['time'])
            ))
            trial = advance(trial_order, legs=legs)
            if (kept | {missed['_source_index']}).issubset(_scheduled_ids(trial[0])) and fixed == _fixed_times(trial[0]):
                order, settled = trial_order, trial
                break
    return settled


def schedule_day(entries, day_number, carry, mode, router, hours_fit, *,
                 compare_driving=False, buffered=False, anchor=None, recover_closed=False, hotel=None):
    outbound = [item for item in entries if item.get('intercity_direction') == 'outbound']
    inbound = [item for item in entries if item.get('intercity_direction') == 'return']
    def local_start(item):
        if item.get('is_overnight'):
            return MINUTES_PER_DAY
        planned = to_minutes(item['time'])
        if buffered and not item.get('_appointment'):
            return max(planned, item.get('_window', (0, 1320))[0])
        return planned

    local = sorted((item for item in entries if not item.get('intercity_direction')), key=local_start)
    original = outbound + local + inbound
    legs = _batch_legs(([anchor] if anchor else []) + original, mode, router)
    advance = partial(_advance, day_number=day_number, carry=carry, mode=mode, hours_fit=hours_fit,
                      buffered=buffered, anchor=anchor, hotel=hotel)
    settled = advance(original, legs=legs)
    original_summary = _leg_totals(settled[2])
    original_order = [item['location'] for item in settled[0] if not item.get('_rest')]
    applied = False
    compared = False

    by_index = {item['_source_index']: item for item in original}
    context = ([anchor] if anchor else []) + original
    proposal = propose_schedule_route([
        {**item, 'lat': _point(item).get('lat'), 'lng': _point(item).get('lng')} for item in context
    ])[1 if anchor else 0:]
    if original and original[-1].get('is_overnight') and not proposal[-1].get('is_overnight'):
        proposal = original
    if [x['_source_index'] for x in original] != [x['_source_index'] for x in proposal]:
        proposal = [
            {**by_index[item['_source_index']], 'time': slot['time']}
            for item, slot in zip(proposal, original)
        ]
        trial = advance(proposal, legs={})
        feasible = (
            not trial[1] and not settled[1]
            and _scheduled_ids(settled[0]) == _scheduled_ids(trial[0])
            and _fixed_times(settled[0]) == _fixed_times(trial[0])
            and _known_hours_preserved(settled[0], trial[0], hours_fit)
        )
        if feasible and (mode != 'driving' or not legs or compare_driving):
            proposal_legs = {}
            if mode == 'driving' and compare_driving and legs:
                compared = True
                proposal_legs = _batch_legs(([anchor] if anchor else []) + proposal, mode, router)
                if proposal_legs:
                    trial = advance(proposal, legs=proposal_legs)
            by_time = _leg_totals(trial[2])
            if (
                original_summary and by_time and not trial[1]
                and _fixed_times(settled[0]) == _fixed_times(trial[0])
                and _scheduled_ids(settled[0]) == _scheduled_ids(trial[0])
                and _known_hours_preserved(settled[0], trial[0], hours_fit)
                and by_time['source'] == original_summary['source'] != 'partial'
                and by_time['duration_minutes'] < original_summary['duration_minutes']
                and by_time['distance_km'] < original_summary['distance_km']
            ):
                settled = trial
                applied = True

    if recover_closed:
        settled = _recover_same_day(original, settled, advance, legs)
    scheduled, removed, used_legs, carry = settled
    checkout = next((item for item in removed if item.get('_checkout')), None)
    if checkout and not checkout.get('_appointment'):
        retry = [*outbound, {**checkout, 'time': '06:00'},
                 *(item for item in local if item['_source_index'] != checkout['_source_index']), *inbound]
        alternative = advance(retry, legs=legs)
        if not any(item.get('_checkout') for item in alternative[1]) and not any(
            item.get('intercity_direction') for item in alternative[1]
        ):
            scheduled, removed, used_legs, carry = alternative
            applied = False
    chosen = [item for item in scheduled if not item.get('_rest')]
    planned = {entry['_source_index']: to_minutes(entry['time']) for entry in entries}
    report = {
        'applied': applied, 'compared_with_osrm': compared,
        'adjusted_activities': sum(to_minutes(item['time']) != planned[item['_source_index']]
                                   for item in chosen if not item.get('is_overnight')),
        'removed_activities': [item['location'] for item in removed],
        'unscheduled_activities': [
            {'location': item['location'], 'reason': item['_unscheduled_reason'],
             **({'intercity_direction': item['intercity_direction']} if item.get('intercity_direction') else {})}
            for item in removed
        ],
        'local_travel': _leg_totals(used_legs), 'before_local_travel': original_summary,
        'rest_minutes': sum(item['duration_minutes'] for item in scheduled if item.get('_rest')),
        'before_order': original_order, 'after_order': [item['location'] for item in chosen],
    }
    return scheduled, carry, report


def audit_timing(days, route, trip_days):
    previous_end = 0
    result = {'overlaps': 0, 'insufficient_transfers': 0, 'outside_opening_hours': 0,
              'duration_outliers': 0, 'outside_trip': 0, 'duplicate_visits': 0}
    visits = set()
    for day in days:
        number = day['day']
        timing = day['timing']
        timing['visit_minutes'] = 0
        timing['opening_hours_verified'] = 0
        timing['opening_hours_unverified'] = 0
        timing['unknown_legs'] = sum(leg['day'] == number and leg['source'] == 'unknown' for leg in route['legs'])
        for activity in day['activities']:
            start = (number - 1) * MINUTES_PER_DAY + to_minutes(activity['time'])
            duration = activity['duration_minutes']
            end = start + duration
            result['overlaps'] += start < previous_end
            transfer = activity['travel_minutes'] + activity.get('travel_buffer_minutes', 0)
            result['insufficient_transfers'] += start < previous_end + transfer
            previous_end = max(previous_end, end)
            result['outside_trip'] += end > trip_days * MINUTES_PER_DAY
            status = activity.get('opening_hours_status')
            result['outside_opening_hours'] += status == 'closed'
            timing['opening_hours_verified'] += status == 'fits'
            timing['opening_hours_unverified'] += status == 'unverified'
            if activity.get('_duration_bounds'):
                minimum, maximum = activity['_duration_bounds']
                result['duration_outliers'] += not minimum <= duration <= maximum
            if activity['category'] == 'sightseeing':
                timing['visit_minutes'] += duration
                name = str(activity['location']).casefold()
                if name and name != 'chưa xác định địa điểm':
                    result['duplicate_visits'] += name in visits
                    visits.add(name)
    return result
