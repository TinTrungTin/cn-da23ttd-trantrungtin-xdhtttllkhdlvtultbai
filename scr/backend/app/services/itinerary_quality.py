"""Check a newly generated itinerary before exposing it as a successful result."""
import logging
import re

from .budget_service import daily_budget_totals
from .trip_routes import build_trip_routes

from .geocoding_service import is_generic_location
from .itinerary_timing import to_minutes
from .location_service import destination_aliases, normalize_name
from .maps_service import valid_coordinates


UNAVAILABLE_MESSAGE = (
    'Hệ thống chưa thể tạo lịch trình phù hợp do dữ liệu địa điểm hoặc dịch vụ lập kế hoạch '
    'chưa khả dụng. Vui lòng thử lại.'
)


def _destination_activity(item):
    if item.get('category') not in {'sightseeing', 'food'} or item.get('is_rest'):
        return False
    name = item.get('location')
    return bool(name and normalize_name(name) and not is_generic_location(name)
                and item.get('opening_hours_status') != 'closed')


def assess_itinerary(result, trip):
    """Return rejection reasons. Missing measurements alone do not invalidate a trip."""
    plan = result.get('itinerary') or {}
    days = plan.get('days') or []
    if not isinstance(days, list) or len(days) != trip.days or any(
        not isinstance(d, dict) or d.get('day') != n for n, d in enumerate(days, 1)
    ):
        return ['days']
    warnings = result.setdefault('warnings', [])
    audit = plan.get('timing_validation') or {}
    issues = {key for key in ('overlaps', 'insufficient_transfers', 'outside_opening_hours', 'duplicate_visits')
              if audit.get(key)}
    repairs = []
    uncertain = set()
    if audit.get('outside_trip'):
        uncertain.add('outside_trip')
        warnings.append('Giờ đến vượt số ngày đã chọn. Cần điều chỉnh giờ đi hoặc thời lượng chuyến.')
    if audit.get('missing_meals'):
        uncertain.add('meals')
    route = plan.get('trip_route') or {}
    stops = route.get('stops') or []
    ids = {s.get('id') for s in stops}
    if len(ids) != len(stops) or any(
        leg.get(key) is not None and leg[key] not in ids
        for leg in route.get('legs', []) for key in ('from', 'to')
    ):
        issues.add('route')
    measured = set()
    useful_days = 0
    billed_nights = set()
    unmapped_visit = False
    previous_end = 0
    nights = 0
    for n, day in enumerate(days, 1):
        items = day.get('activities')
        if not isinstance(items, list) or any(not isinstance(a, dict) for a in items):
            return ['activities']
        if any(_destination_activity(a) for a in items):
            useful_days += 1
        if not items:
            if not any((leg.get('departure_day') or n) < n <= (leg.get('arrival_day') or 0)
                       for leg in (plan.get('intercity_timing') or {}).values()):
                issues.add('empty_day')
            warnings.append(f'Ngày {n}: chưa xếp được hoạt động trong thời gian khả dụng.')
        for index, item in enumerate(items):
            if not str(item.get('activity') or '').strip():
                if _destination_activity(item):
                    item['activity'] = 'Tham quan' if item['category'] == 'sightseeing' else 'Ăn uống'
                    repairs.append({'day': n, 'index': index, 'field': 'activity'})
                else:
                    issues.add('content')
            if item.get('category') == 'sightseeing' and re.fullmatch(
                    r'(khu tham quan|dia diem du lich(?: dia phuong)?|diem tham quan)(?: \d+)?',
                    normalize_name(item.get('location') or '')):
                issues.add('placeholder')
            if valid_coordinates(item):
                if float(item['lat']) == float(item['lng']) == 0:
                    issues.add('coordinates')
                if not item.get('coordinate_source'):
                    uncertain.add('coordinate_source')
            elif any(item.get(k) is not None for k in ('lat', 'lng')):
                issues.add('coordinates')
            elif item.get('category') in {'food', 'sightseeing', 'accommodation'}:
                uncertain.add('coordinates')
            if valid_coordinates(item) and not item.get('free_rest'):
                measured.add((n, float(item['lat']), float(item['lng'])))
            elif _destination_activity(item):
                unmapped_visit = True
            start = to_minutes(item.get('time'), -1)
            end = to_minutes(item.get('end_time'), -1)
            if start < 0 or (item.get('end_time') and (end < 0 or (
                    end < start and not item.get('ends_next_day') and (item.get('end_day') or n) <= n))):
                issues.add('time')
            if start >= 0:
                start += (n - 1) * 1440
                if start < previous_end:
                    issues.add('overlaps')
                duration = item.get('duration_minutes')
                if duration is None:
                    duration = (to_minutes(item.get('end_time'), start % 1440) - start) % 1440
                if not isinstance(duration, (float, int)) or duration < 0:
                    return ['duration']
                previous_end = start + duration
            if item.get('is_overnight'):
                nights += 1
                if index != len(items) - 1 or n == trip.days:
                    issues.add('overnight')
            details = item.get('cost_details') or {}
            if item.get('category') == 'accommodation' and item.get('estimated_cost'):
                for night in range(n, n + (details.get('nights') or 0)):
                    if night in billed_nights:
                        issues.add('duplicate_cost')
                    billed_nights.add(night)
            if (details.get('basis') == 'included_in_lodging_stay'
                    or details.get('verification_status') == 'included_in_route_estimate'):
                if item.get('estimated_cost'):
                    issues.add('duplicate_cost')
    # A single named stop among days of placeholders is not a multi-day trip.
    transit_nights = set()
    timing = plan.get('intercity_timing') or {}
    for leg in timing.values():
        if leg.get('arrival_day') and leg.get('departure_day'):
            transit_nights.update(range(leg['departure_day'], leg['arrival_day']))
    # An evening arrival or early departure may leave only one full day
    # for visits on a three-day trip. Do not require filler on travel days.
    local_days = set(range(1, trip.days + 1)) - transit_nights
    outbound, inbound = timing.get('outbound', {}), timing.get('return', {})
    if to_minutes(outbound.get('arrival_time'), 0) >= 18 * 60:
        local_days.discard(outbound.get('arrival_day'))
    if to_minutes(inbound.get('departure_time'), 1440) <= 9 * 60:
        local_days.discard(inbound.get('departure_day'))
    if useful_days < max(1, (len(local_days) + 1) // 2):
        issues.add('no_destination_content')
    summary = plan.get('budget_summary') or {}
    if summary.get('daily_breakdown') and summary.get('budget_level'):
        daily = daily_budget_totals(days, summary['budget_level'])
        if (daily != summary['daily_breakdown']
                or any(sum(d['breakdown'][key] for d in daily) != summary.get('breakdown', {}).get(key)
                       for key in daily[0]['breakdown'])
                or sum(d['estimated_total'] for d in daily) != summary.get('estimated_total')
                or sum(d['reserve_amount'] for d in daily) != summary.get('reserve_amount')
                or summary.get('budget') != trip.budget):
            issues.add('budget_total')
        if summary.get('unknown_cost_count') or any(d['unknown_cost_count'] for d in daily):
            uncertain.add('cost')
            if summary.get('is_complete'):
                issues.add('budget_unknown')
    if summary.get('daily_breakdown') and sum(d['subtotal'] for d in summary['daily_breakdown']) != summary.get('subtotal'):
        issues.add('budget_total')
    if route:
        expected = build_trip_routes(dict(plan, departure=trip.departure, destination=trip.destination,
                                          transport=trip.transport))
        def sequence(payload):
            return [(s['day'], s.get('location'), s.get('lat'), s.get('lng'), s.get('time'))
                    for s in payload['stops']]
        def connections(payload):
            return [(leg.get('day'), leg.get('kind'), leg.get('from'), leg.get('to'))
                    for leg in payload.get('legs', []) if leg.get('from') and leg.get('to')]

        if sequence(route) != sequence(expected) or connections(route) != connections(expected):
            issues.add('route')
        elif repairs:
            for stop, source in zip(stops, expected['stops']):
                stop['activity'] = source.get('activity')
        if route.get('total', {}).get('unknown_legs'):
            uncertain.add('route')
        mapped = {(s.get('day'), float(s['lat']), float(s['lng'])) for s in stops if valid_coordinates(s)}
        if not measured.issubset(mapped):
            issues.add('route')
    if not destination_aliases(trip.departure).intersection(destination_aliases(trip.destination)):
        missing = [label for key, label in [('outbound', 'đi'), ('return', 'về')]
                   if not all(timing.get(key, {}).get(field) for field in ('departure_time', 'arrival_time'))]
        if missing:
            uncertain.add('intercity')
            if timing and any(getattr(trip, field, None) and label in missing
                   for label, field in [('đi', 'departure_time'), ('về', 'return_time')]):
                issues.add('requested_transfer')
            warnings.append(f"Chưa đủ giờ liên tỉnh chiều {' và '.join(missing)}. "
                            'Cần xác nhận trước khi sử dụng lịch tại điểm đến.')
    if audit.get('missing_checkin') or audit.get('missing_checkout') or nights < trip.days - 1 - len(transit_nights):
        uncertain.add('lodging')
        warnings.append('Chưa xếp đủ nhận phòng, nghỉ qua đêm hoặc trả phòng. Cần xác nhận với nơi lưu trú.')
    if audit.get('missing_meals') and not any(day.get('timing', {}).get('missing_meals') for day in days):
        warnings.append('Một số bữa ăn chưa có khung giờ phù hợp.')
    if unmapped_visit:
        uncertain.add('coordinates')
        warnings.append('Một số địa điểm chưa có tọa độ. Cần xác nhận vị trí và thời gian di chuyển.')
    plan['quality'] = {'critical': sorted(issues), 'repairs': repairs, 'unverified': sorted(uncertain)}
    logging.getLogger(__name__).info(
        'itinerary quality mode=%s useful_days=%d nights=%d missing_meals=%s issues=%s',
        result.get('mode'), useful_days, nights, audit.get('missing_meals'), sorted(issues))
    return sorted(issues)
