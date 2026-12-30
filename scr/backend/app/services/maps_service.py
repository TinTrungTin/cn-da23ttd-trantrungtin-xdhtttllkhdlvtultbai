import os
import math
import requests
import time
from itertools import groupby
from threading import Lock
from urllib.parse import urlsplit
from .api_budget import can_wait, claim_api_call, current_budget, request_timeout, retry_delay_seconds, service_lock


OSRM_URL = os.getenv(
    'OSRM_URL',
    'https://router.project-osrm.org'
).rstrip('/')

route_cache_lock = Lock()
osrm_request_lock = Lock()
osrm_next_request = 0.0
osrm_cooldown_until = 0.0
route_cache = {}
ROUTE_CACHE_TTL_SECONDS = 6 * 60 * 60
osrm_request_count = 0


def _valid_distance(value):
    if isinstance(value, bool):
        return None
    try:
        distance = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(distance) or distance < 0:
        return None
    return distance


def straight_line_distance_km(origin, destination):
    """Fallback using validated coordinates, clearly marked as an estimate."""
    if not (
        isinstance(origin, (list, tuple))
        and isinstance(destination, (list, tuple))
        and len(origin) == 2
        and len(destination) == 2
    ):
        return None
    try:
        lat1, lng1 = (float(origin[0]), float(origin[1]))
        lat2, lng2 = (float(destination[0]), float(destination[1]))
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(
        math.isfinite(value)
        for value in (lat1, lng1, lat2, lng2)
    ):
        return None
    if not (
        -90 <= lat1 <= 90
        and -90 <= lat2 <= 90
        and -180 <= lng1 <= 180
        and -180 <= lng2 <= 180
    ):
        return None

    radius_km = 6371
    lat1_rad = math.radians(lat1)
    lat2_rad = math.radians(lat2)
    delta_lat = math.radians(lat2 - lat1)
    delta_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1_rad)
        * math.cos(lat2_rad)
        * math.sin(delta_lng / 2) ** 2
    )
    return radius_km * 2 * math.asin(
        math.sqrt(max(0, min(1, a)))
    )


def valid_coordinates(activity):
    try:
        if isinstance(activity['lat'], bool) or isinstance(activity['lng'], bool):
            return False
        lat = float(activity['lat'])
        lng = float(activity['lng'])

        return (
            math.isfinite(lat)
            and math.isfinite(lng)
            and -90 <= lat <= 90
            and -180 <= lng <= 180
        )

    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def coordinate_runs(activities, *, point=lambda activity: activity):
    """Yield runs that can be routed without passing an unmapped stop."""
    for known, group in groupby(activities, key=lambda item: valid_coordinates(point(item))):
        if known:
            run = list(group)
            if len(run) >= 2:
                yield run


def _route_result(result, include_legs):
    summary = {key: result[key] for key in ('distance_km', 'duration_minutes')}
    if include_legs:
        summary['legs'] = [dict(leg) for leg in result.get('legs', ())]
    return summary


def geometry_matches(geometry, first, last):
    # OSRM snaps stops to a routable road. Reject distant or reversed snaps.
    if not isinstance(geometry, (tuple, list)) or len(geometry) < 2:
        return False
    if not all(isinstance(p, (tuple, list)) and len(p) == 2
               and valid_coordinates({'lat': p[0], 'lng': p[1]}) for p in geometry):
        return False
    ends = [(float(a['lat']), float(a['lng'])) for a in (first, last)]
    tolerance = min(.5, max(.03, straight_line_distance_km(*ends) * .25))
    return all(straight_line_distance_km(point, end) <= tolerance
               for point, end in zip((geometry[0], geometry[-1]), ends))


def _leg_geometry(leg):
    points = []
    for step in leg.get('steps') or []:
        coordinates = (step.get('geometry') or {}).get('coordinates') or []
        if not coordinates or (points and straight_line_distance_km(points[-1], coordinates[0][::-1]) > .03):
            return ()
        for lng, lat in coordinates:
            if not valid_coordinates({'lat': lat, 'lng': lng}):
                return ()
            point = (float(lat), float(lng))
            if not points or points[-1] != point:
                points.append(point)
    return tuple(points) if len(points) >= 2 else ()


def route_summary(activities, transport='driving', *, include_legs=False, cache_only=False):
    # Máy chủ OSRM công cộng đang sử dụng
    # dữ liệu định tuyến dành cho ô tô.
    if transport != 'driving':
        return None

    if len(activities) < 2:
        return None

    if not all(
        valid_coordinates(a) for a in activities
    ):
        return None

    coordinates = ';'.join(
        f"{float(a['lng'])},{float(a['lat'])}"
        for a in activities
    )

    url = (
        f"{OSRM_URL}/route/v1/driving/"
        f"{coordinates}"
    )
    cache_key = (
        transport,
        tuple(
            (
                round(float(activity['lat']), 6),
                round(float(activity['lng']), 6),
            )
            for activity in activities
        ),
    )
    now = time.monotonic()
    with route_cache_lock:
        entry = route_cache.get(cache_key)
        if entry:
            value, expires_at = entry
            if expires_at > now:
                return _route_result(value, include_legs)
            route_cache.pop(cache_key, None)

        # Only reuse directed, measured segments. Never infer the return direction.
        keys = [(transport, pair) for pair in zip(cache_key[1], cache_key[1][1:])]
        cached = [route_cache.get(key) for key in keys]
        if all(item and item[1] > now and len(item[0].get('legs', ())) == 1 for item in cached):
            legs = [item[0]['legs'][0] for item in cached]
            return _route_result({'legs': legs, 'distance_km': round(sum(l['distance_km'] for l in legs), 1),
                                  'duration_minutes': sum(l['duration_minutes'] for l in legs)}, include_legs)

    global osrm_request_count, osrm_next_request, osrm_cooldown_until
    if cache_only:
        return None
    budget = current_budget()
    if budget and cache_key in budget.attempted_routes:
        return None
    with service_lock(osrm_request_lock, 'osrm') as acquired:
        if not acquired:
            return None
        now = time.monotonic()
        with route_cache_lock:
            entry = route_cache.get(cache_key)
            if entry and entry[1] > now:
                return _route_result(entry[0], include_legs)
        if not can_wait('osrm', max(0., osrm_next_request - now)):
            return None
        if now < osrm_cooldown_until or not claim_api_call('osrm'):
            return None
        if urlsplit(OSRM_URL).hostname in {'router.project-osrm.org', 'routing.openstreetmap.de'}:
            delay = osrm_next_request - now
            if delay > 0:
                time.sleep(delay)
            osrm_next_request = time.monotonic() + 1.0
        if budget:
            budget.attempted_routes.add(cache_key)
        osrm_request_count += 1
    try:
        response = requests.get(
            url,
            params={
                'overview': 'false',
                'steps': 'true',
                'geometries': 'geojson',
                'alternatives': 'false'
            },
            headers={'User-Agent': 'AITravelPlannerStudentProject/1.0'},
            timeout=request_timeout('osrm', 3, 6)
        )

        if response.status_code in (429, 503):
            delay = retry_delay_seconds(response, float('inf'))
            if delay:
                with osrm_request_lock:
                    osrm_cooldown_until = max(osrm_cooldown_until, time.monotonic() + delay)
        response.raise_for_status()
        if budget:
            budget.failures['osrm'] = 0
        data = response.json()

        if data.get('code') != 'Ok':
            return None

        route = data['routes'][0]

        if _valid_distance(route['distance']) is None or _valid_distance(route['duration']) is None:
            return None
        result = {
            'distance_km': round(
                route['distance'] / 1000, 1
            ),
            'duration_minutes': round(
                route['duration'] / 60
            )
        }
        distance = _valid_distance(result['distance_km'])
        if distance is None or _valid_distance(result['duration_minutes']) is None:
            return None
        legs = route.get('legs')
        if legs is not None and (not isinstance(legs, list) or len(legs) != len(activities) - 1):
            return None
        if legs:
            parsed = []
            for index, leg in enumerate(legs):
                if not isinstance(leg, dict):
                    return None
                meters = _valid_distance(leg.get('distance'))
                seconds = _valid_distance(leg.get('duration'))
                if meters is None or seconds is None:
                    return None
                geometry = _leg_geometry(leg)
                if leg.get('steps') and not geometry_matches(geometry, activities[index], activities[index + 1]):
                    return None
                parsed.append({
                    'distance_km': meters / 1000, 'duration_minutes': math.ceil(seconds / 60),
                    **({'geometry': geometry} if geometry else {}),
                })
            if len(parsed) == len(legs):
                result['legs'] = tuple(parsed)

        with route_cache_lock:
            if len(keys) > 1:
                for key, leg in zip(keys, result.get('legs', ())):
                    if leg.get('geometry'):
                        route_cache[key] = ({'legs': (leg,), 'distance_km': round(leg['distance_km'], 1),
                                             'duration_minutes': leg['duration_minutes']},
                                            time.monotonic() + ROUTE_CACHE_TTL_SECONDS)
            route_cache[cache_key] = (
                result,
                time.monotonic() + ROUTE_CACHE_TTL_SECONDS,
            )
        return _route_result(result, include_legs)

    except requests.RequestException:
        if budget:
            budget.failures['osrm'] += 1
        return None
    except (
        KeyError,
        IndexError,
        AttributeError,
        ValueError,
        TypeError
    ):
        return None


def get_osrm_request_stats(reset=False):
    global osrm_request_count

    count = osrm_request_count
    if reset:
        osrm_request_count = 0
    return {'osrm': count}
