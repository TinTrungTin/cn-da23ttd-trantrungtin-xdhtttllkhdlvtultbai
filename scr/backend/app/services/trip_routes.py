"""Build the map and its coverage totals from the finalized itinerary."""
from .location_service import destination_aliases, normalize_name
from .itinerary_timing import estimate_transfer
from .maps_service import valid_coordinates, geometry_matches, _valid_distance


MODES = {'driving', 'walking', 'bicycling', 'motorbike', 'taxi', 'bus', 'train', 'flight'}


def is_rest(activity):
    text = normalize_name(activity.get('activity'))
    return (activity.get('_rest') or activity.get('is_rest') or text in {'nghi ngoi', 'nghi trua'}
            or text.startswith('nghi ngoi tai '))


def _coordinates(point):
    return (float(point['lat']), float(point['lng'])) if valid_coordinates(point) else (None, None)


def _same_stop(first, second):
    return (first['day'] == second['day'] and first['kind'] == second['kind']
            and first['lat'] is not None and _coordinates(first) == _coordinates(second)
            and normalize_name(first['location']) == normalize_name(second['location']))


def _totals(legs):
    known = [leg for leg in legs if leg['source'] != 'unknown']
    complete = len(known) == len(legs)
    distance = round(sum(leg['distance_km'] for leg in known), 2) if known or not legs else None
    duration = sum(leg['duration_minutes'] for leg in known) if known or not legs else None
    return {
        'complete': complete, 'distance_km': distance if complete else None,
        'duration_minutes': duration if complete else None, 'known_distance_km': distance,
        'known_duration_minutes': duration, 'unknown_legs': len(legs) - len(known),
        'osrm_legs': sum(leg['source'] == 'osrm' for leg in known),
        'estimated_legs': sum(leg['source'] == 'estimate' for leg in known),
    }


def _make_leg(day, kind, first, last, data=None):
    data = data or {}
    distance, duration = data.get('distance_km'), data.get('duration_minutes')
    source = data.get('source')
    if _valid_distance(distance) is None or _valid_distance(duration) is None:
        distance = duration = None
    else:
        distance, duration = float(distance), float(duration)
        if duration.is_integer():
            duration = int(duration)
    if (distance is None or duration is None or source not in {'osrm', 'straight_line_estimate'}
            or not valid_coordinates(first) or not valid_coordinates(last)
            or (source == 'osrm' and data.get('geometry') and not geometry_matches(data['geometry'], first, last))):
        distance = duration = None
        source = 'unknown'
    elif source == 'straight_line_estimate':
        source = 'estimate'
    return {
        'day': day, 'kind': kind, 'from': first['id'] if first else None, 'to': last['id'] if last else None,
        'source': source, 'distance_km': distance, 'duration_minutes': duration,
        **({'geometry': data['geometry']} if source == 'osrm' and data.get('geometry') else {}),
    }


def build_trip_routes(itinerary, *, expected_days=None, expected_directions=None, price_targets=None):
    """Use measured legs when present and reconstruct legacy trips without HTTP calls."""
    days = itinerary.get('days') or []
    timing = itinerary.get('intercity_timing') or {}
    departure, destination = itinerary.get('departure'), itinerary.get('destination')
    different_places = departure and destination and not (
        destination_aliases(departure) & destination_aliases(destination)
    )
    cost_details = [(activity.get('cost_details') or {}) for day in days for activity in day.get('activities', [])
                    if activity.get('category') == 'transport']
    transport = itinerary.get('transport')
    if transport not in MODES:
        transport = next((details['mode'] for details in cost_details if details.get('mode') in MODES), None)

    stops, legs = [], []

    def add_stop(day, point, location, kind, activity=None, time=None, arrival_day=None):
        lat, lng = _coordinates(point)
        stop = {'id': len(stops) + 1, 'day': day, 'location': location, 'kind': kind,
                'lat': lat, 'lng': lng, 'time': time or (activity or {}).get('time'),
                'activity': (activity or {}).get('activity'), 'estimated_cost': (activity or {}).get('estimated_cost')}
        if activity and activity.get('end_time') and not activity.get('intercity_direction'):
            stop['end_time'] = activity['end_time']
        if arrival_day and arrival_day != day:
            stop['arrival_day'] = arrival_day
        if activity and activity.get('is_overnight'):
            stop['is_overnight'] = True
            if activity.get('lodging_unresolved'):
                stop['lodging_unresolved'] = True
        if stops and not stop.get('is_overnight') and _same_stop(stops[-1], stop):
            return stops[-1]
        stops.append(stop)
        if activity is not None and price_targets is not None:
            price_targets[stop['id']] = activity
        return stop

    def local_leg(day, first, last, measured=None):
        if not first or first is last:
            return
        data = None
        if last and first['lat'] is not None and last['lat'] is not None:
            if _coordinates(first) == _coordinates(last):
                return
            if measured and (measured.get('source') != 'osrm' or transport == 'driving'):
                data = measured
            elif transport:
                data = estimate_transfer(first, last, transport)
        legs.append(_make_leg(day, 'local', first, last, data))

    legacy_arrivals = {activity['intercity_direction']: activity for day in days for activity in day.get('activities', [])
                       if activity.get('intercity_direction') in {'outbound', 'return'} and valid_coordinates(activity)}
    last_day = days[-1]['day'] if days else 1
    previous = None
    represented = set()
    for day in days:
        number = day['day']
        first_in_day = True
        for activity in day.get('activities', []):
            direction = activity.get('intercity_direction')
            name = normalize_name(activity.get('location'))
            if (activity.get('free_rest') or name == 'nghi ngoi tu do'
                    or (is_rest(activity) and not name and not valid_coordinates(activity))):
                continue
            if is_rest(activity) and previous and not first_in_day and (
                (previous['lat'] is not None and _coordinates(previous) == _coordinates(activity))
                or normalize_name(previous['location']) == normalize_name(activity.get('location'))
            ):
                continue
            if direction in {'outbound', 'return'}:
                outbound = direction == 'outbound'
                detail = timing.get(direction) or {}
                start_name, end_name = (departure, destination) if outbound else (destination, departure)
                reverse = 'return' if outbound else 'outbound'
                start = add_stop(number, detail.get('origin_point') or legacy_arrivals.get(reverse, {}),
                                 detail.get('origin') or start_name, 'departure' if outbound else 'destination',
                                 time=detail.get('departure_time') or activity.get('time'))
                local_leg(number, previous, start, activity.get('_route_in'))
                end = add_stop(number, detail.get('destination_point') or activity,
                               detail.get('destination') or end_name, 'destination' if outbound else 'return',
                               activity, detail.get('arrival_time') or activity.get('end_time'),
                               detail.get('arrival_day') or activity.get('end_day'))
                data = {**detail, 'duration_minutes': detail.get('travel_minutes')}
                if transport and (not detail or (data.get('source') == 'osrm' and transport != 'driving')):
                    data = estimate_transfer(start, end, transport, intercity=True)
                legs.append(_make_leg(number, direction, start, end, data))
                represented.add(direction)
                previous = end
            else:
                role = activity.get('role')
                kind = role if role in {'departure', 'destination', 'return'} else activity.get('category')
                if activity.get('is_overnight'):
                    kind = 'accommodation'
                current = add_stop(number, activity, activity.get('location'), kind, activity)
                # Older trips can have named start/end markers without leg data.
                # The links next to those markers cannot be classified as local travel.
                if different_places and previous and (role == 'return' or previous['kind'] == 'departure') and not timing:
                    kind = 'return' if role == 'return' else 'outbound'
                    legs.append(_make_leg(number, kind, previous, current))
                    represented.add(kind)
                else:
                    local_leg(number, previous, current, activity.get('_route_in'))
                previous = current
            first_in_day = False
        if first_in_day and not day.get('activities'):
            legs.append(_make_leg(number, 'local', previous, None))
            previous = None

    if expected_days and len(days) < expected_days:
        legs.extend(_make_leg(number, 'local', None, None) for number in range(len(days) + 1, expected_days + 1))
    if expected_directions is None:
        one_way = any(details.get('leg_kind') == 'one_way' for details in cost_details)
        expected_directions = ('outbound',) if one_way else ('outbound', 'return') if different_places else tuple(timing)
    for direction in expected_directions:
        if direction not in represented:
            legs.append(_make_leg(1 if direction == 'outbound' else last_day, direction, None, None))

    return {
        'stops': stops, 'legs': legs, 'total': _totals(legs),
        'local': _totals([leg for leg in legs if leg['kind'] == 'local']),
        'outbound': _totals([leg for leg in legs if leg['kind'] == 'outbound']),
        'return': _totals([leg for leg in legs if leg['kind'] == 'return']),
        'days': {day['day']: _totals([leg for leg in legs if leg['day'] == day['day']]) for day in days},
        'daily_local': {day['day']: _totals([leg for leg in legs if leg['day'] == day['day'] and leg['kind'] == 'local'])
                        for day in days},
    }
