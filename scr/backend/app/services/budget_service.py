
from decimal import Decimal, ROUND_HALF_UP
from math import ceil, isfinite

from .destination_price_service import (
    destination_from_text,
    get_accommodation_price,
    get_attraction_price_for_activity,
    get_food_price,
    get_sightseeing_charges,
)
from .location_service import normalize_name

# Khung dự toán nội bộ, đơn vị VNĐ. Chưa có nguồn thị trường hoặc ngày
# xác minh; không được trình bày như giá dịch vụ trực tiếp.
PRICE_RANGES = {
    'economy': {
        'breakfast': 40000,
        'lunch': 90000,
        'dinner': 120000,
        'hotel': 450000,
        'snack': 40000,
        'reserve': 0.10
    },
    'standard': {
        'breakfast': 60000,
        'lunch': 150000,
        'dinner': 200000,
        'hotel': 850000,
        'snack': 60000,
        'reserve': 0.12
    },
    'premium': {
        'breakfast': 120000,
        'lunch': 300000,
        'dinner': 450000,
        'hotel': 2200000,
        'snack': 120000,
        'reserve': 0.15
    }
}

def _validate_level(level):
    if level not in PRICE_RANGES:
        raise ValueError('Muc chi tieu khong hop le')


def _validate_people(people):
    if (
        isinstance(people, bool)
        or not isinstance(people, int)
        or people < 1
    ):
        raise ValueError('So nguoi phai la so nguyen duong')


def _validate_nonnegative_amount(value, name):
    if isinstance(value, bool):
        raise ValueError(f'{name} khong hop le')

    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'{name} khong hop le')

    if not isfinite(amount) or amount < 0:
        raise ValueError(f'{name} phai la so huu han khong am')

    return amount


def _round_finite_cost(value):
    if not isfinite(value):
        return None
    return int(Decimal(str(value)).to_integral_value(rounding=ROUND_HALF_UP))


def money_amount(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return _round_finite_cost(value) if value >= 0 else None
    except (OverflowError, ArithmeticError):
        return None


def select_budget_level(budget, people, days):
    """Xác định mức chi tiêu tham khảo của chuyến đi."""

    daily_budget = budget / max(1, people * days)

    if daily_budget < 1000000:
        return 'economy'

    if daily_budget < 2500000:
        return 'standard'

    return 'premium'


def estimate_food_cost(
    meal,
    people,
    level='standard',
    destination=None
):
    """Tính chi phí ăn uống cho toàn đoàn."""

    _validate_level(level)
    _validate_people(people)

    if meal not in ('breakfast', 'lunch', 'dinner', 'snack'):
        raise ValueError('Loai bua an khong hop le')

    quote = get_food_price(destination or '', meal, level)
    unit_price = (
        quote.get('amount')
        if quote is not None
        else PRICE_RANGES[level][meal]
    )
    if unit_price is None:
        return None
    return unit_price * people


def estimate_accommodation_cost(
    destination,
    people,
    nights,
    level='standard',
    room_count=None,
    room_capacity=None
):
    """Return a stay estimate and a traceable room/night calculation."""

    _validate_level(level)
    _validate_people(people)
    if (
        isinstance(nights, bool)
        or not isinstance(nights, int)
        or nights < 0
    ):
        raise ValueError('So dem phai la so nguyen khong am')

    quote = get_accommodation_price(destination or '', level)
    if room_capacity is not None:
        capacity = room_capacity
    elif quote:
        capacity = quote.get('capacity_per_room', 2)
    else:
        capacity = 2
    if (
        isinstance(capacity, bool)
        or not isinstance(capacity, int)
        or capacity < 1
    ):
        raise ValueError('Suc chua phong phai la so nguyen duong')

    if room_count is None:
        rooms = ceil(people / capacity)
    elif (
        isinstance(room_count, bool)
        or not isinstance(room_count, int)
        or room_count < 1
    ):
        raise ValueError('So phong phai la so nguyen duong')
    else:
        rooms = max(room_count, ceil(people / capacity))

    unit_price = (
        quote.get('amount')
        if quote
        else PRICE_RANGES[level]['hotel']
    )
    total = (
        rooms * nights * unit_price
        if unit_price is not None
        else None
    )
    details = {
        'category': 'accommodation',
        'destination': quote.get('destination') if quote else destination,
        'people': people,
        'rooms': rooms,
        'room_capacity': capacity,
        'nights': nights,
        'unit_price': unit_price,
        'unit': 'phòng/đêm',
        'total': total,
        'source': quote.get('source') if quote else None,
        'verified_on': quote.get('verified_on') if quote else None,
        'verification_status': (
            quote.get('verification_status')
            if quote else 'unverified_estimate'
        ),
        'uses_general_default': (
            quote.get('uses_general_default', True)
            if quote else True
        ),
        'note': quote.get('note') if quote else (
            'Đang dùng khung dự toán chung chưa xác minh.'
        )
    }
    return {'estimated_cost': total, 'cost_details': details}


def estimate_hotel_cost(
    people,
    nights,
    level='standard',
    destination=None,
    room_count=None,
    room_capacity=None
):
    """Estimate rooms times nights using the destination-specific rate."""
    return estimate_accommodation_cost(
        destination,
        people,
        nights,
        level,
        room_count=room_count,
        room_capacity=room_capacity
    )['estimated_cost']


TRANSPORT_RATES = {
    'driving': {
        'capacity': 4,
        'fuel_l_per_100_km': 8,
        'fuel_vnd_per_l': 25000,
        'toll_vnd_per_km_per_vehicle': 600,
        'parking_vnd_per_vehicle_per_day': 100000,
        'unit': 'VNĐ/toàn tuyến',
    },
    'motorbike': {
        'capacity': 2,
        'fuel_l_per_100_km': 2,
        'fuel_vnd_per_l': 25000,
        'toll_vnd_per_km_per_vehicle': 0,
        'parking_vnd_per_vehicle_per_day': 20000,
        'unit': 'VNĐ/toàn tuyến',
    },
    'taxi': {
        'capacity': 4,
        'fare_vnd_per_km_per_vehicle': 15000,
        'unit': 'VNĐ/toàn tuyến',
    },
    'bus': {
        'vnd_per_person_km': 1200,
        'minimum_vnd_per_person': 50000,
        'unit': 'VNĐ/người',
    },
    'train': {
        'vnd_per_person_km': 1500,
        'minimum_vnd_per_person': 80000,
        'unit': 'VNĐ/người',
    },
}


def estimate_transport_cost_details(
    distance_km,
    people,
    transport,
    days=1,
):
    """Tính chi phí vận chuyển và trả cả thành phần để kiểm tra nhất quán."""
    if (
        isinstance(people, bool)
        or not isinstance(people, int)
        or people < 1
    ):
        raise ValueError('So nguoi phai la so nguyen duong')
    if (
        isinstance(days, bool)
        or not isinstance(days, int)
        or days < 1
    ):
        raise ValueError('So ngay phai la so nguyen duong')
    if distance_km is None:
        return None
    try:
        distance = float(distance_km)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(distance) or distance < 0:
        return None

    if transport == 'walking':
        return {
            'estimated_cost': 0,
            'cost_details': {
                'category': 'transport',
                'mode': 'walking',
                'people': people,
                'distance_km': distance,
                'quantity': 1,
                'unit': 'VNĐ/toàn tuyến',
                'total': 0,
                'source': 'Direct walking cost',
                'verified_on': None,
                'verification_status': 'zero_cost',
                'note': 'Đi bộ không phát sinh chi phí vận chuyển trực tiếp.',
            },
        }

    rates = TRANSPORT_RATES.get(transport)
    if rates is None:
        return None

    components = {}
    quantity = None

    if transport in ('driving', 'motorbike'):
        quantity = ceil(people / rates['capacity'])
        rate_distance = Decimal(str(distance))
        fuel = (
            rate_distance
            * quantity
            * rates['fuel_l_per_100_km']
            / 100
            * rates['fuel_vnd_per_l']
        )
        toll = (
            rate_distance
            * quantity
            * rates['toll_vnd_per_km_per_vehicle']
        )
        parking = (
            quantity
            * rates['parking_vnd_per_vehicle_per_day']
            * days
        )
        components = {
            'fuel': _round_finite_cost(fuel),
            'toll': _round_finite_cost(toll),
            'parking': parking,
        }
        if components['fuel'] is None or components['toll'] is None:
            return None
        total = sum(components.values())
        details = {
            'category': 'transport',
            'mode': transport,
            'people': people,
            'vehicle_count': quantity,
            'distance_km': round(distance, 1),
            'days': days,
            'quantity': quantity,
            'unit': rates['unit'],
            'total': total,
            'source': 'OSRM/fallback distance + internal planning estimate',
            'verified_on': None,
            'verification_status': 'unverified_estimate',
            'uses_general_default': True,
            'components': components,
            'note': (
                'Khung dự toán nội bộ cho nhiên liệu, phí cầu đường và '
                'gửi xe; chưa được xác minh theo giá thị trường.'
            ),
        }
    elif transport == 'taxi':
        quantity = ceil(people / rates['capacity'])
        total = _round_finite_cost(
            Decimal(str(distance))
            * quantity
            * rates['fare_vnd_per_km_per_vehicle']
        )
        details = {
            'category': 'transport',
            'mode': 'taxi',
            'people': people,
            'vehicle_count': quantity,
            'distance_km': round(distance, 1),
            'quantity': quantity,
            'unit': rates['unit'],
            'total': total,
            'source': 'OSRM/fallback distance + internal taxi estimate',
            'verified_on': None,
            'verification_status': 'unverified_estimate',
            'uses_general_default': True,
            'components': {
                'fare': total,
            },
            'note': (
                'Khung dự toán taxi nội bộ theo quãng đường; chưa phải '
                'giá dịch vụ trực tiếp đã xác minh.'
            ),
        }
    else:
        unit_ticket = max(
            rates['minimum_vnd_per_person'],
            distance * rates['vnd_per_person_km']
        )
        total = _round_finite_cost(unit_ticket * people)
        details = {
            'category': 'transport',
            'mode': transport,
            'people': people,
            'distance_km': round(distance, 1),
            'quantity': people,
            'unit_price': _round_finite_cost(unit_ticket),
            'unit': rates['unit'],
            'total': total,
            'source': 'Fallback route distance + internal public transport estimate',
            'verified_on': None,
            'verification_status': 'unverified_estimate',
            'uses_general_default': True,
            'components': {
                'ticket': total,
            },
            'note': (
                'Khung dự toán vé theo người và quãng đường; chưa được '
                'xác minh theo giá vận tải hiện hành.'
            ),
        }

    return {
        'estimated_cost': total,
        'cost_details': details,
    }


def estimate_transport_cost(distance_km, people, transport):
    """Ước tính chi phí theo quãng đường và phương tiện."""
    details = estimate_transport_cost_details(
        distance_km,
        people,
        transport
    )
    return details['estimated_cost'] if details else None


def calculate_reserve(subtotal, level='standard'):
    """Tính khoản kinh phí dự phòng."""

    _validate_level(level)
    subtotal = _validate_nonnegative_amount(subtotal, 'Tong chi phi')
    return int((Decimal(str(subtotal)) * Decimal(str(PRICE_RANGES[level]['reserve']))).quantize(
        Decimal('1'), rounding=ROUND_HALF_UP
    ))


def estimate_final_transport(route, people, mode, days):
    """Price the recorded legs once, without requesting directions again."""
    by_kind = {'outbound': [], 'return': [], 'local': []}
    unknown = 0
    for leg in route.get('legs', []):
        distance = leg.get('distance_km')
        source = leg.get('source')
        kind = leg['kind']
        if (distance is None or source not in {'osrm', 'estimate'}
                or (source == 'osrm' and mode != 'driving')
                or (mode == 'train' and kind == 'local' and distance > 0)):
            unknown += 1
            continue
        by_kind[kind].append(leg)

    known = [leg for legs in by_kind.values() for leg in legs]
    distance = sum(leg['distance_km'] for leg in known)
    if mode == 'walking':
        # Missing footpaths do not alter the direct cost of walking locally.
        unknown = sum(not by_kind[kind] and any(leg['kind'] == kind for leg in route['legs'])
                      for kind in ('outbound', 'return'))
        quote = estimate_transport_cost_details(distance, people, mode, days) if known or not unknown else None
    elif known or not unknown:
        quote = estimate_transport_cost_details(distance, people, mode, days)
    else:
        quote = None

    if quote and mode in {'bus', 'train'}:
        # The minimum is for each intercity ride. Local bus legs use the
        # distance allowance, without charging another intercity minimum.
        rate = TRANSPORT_RATES[mode]
        ticket = sum(max(rate['minimum_vnd_per_person'], sum(leg['distance_km'] for leg in by_kind[kind])
                         * rate['vnd_per_person_km']) for kind in ('outbound', 'return') if by_kind[kind])
        ticket += sum(leg['distance_km'] for leg in by_kind['local']) * rate['vnd_per_person_km']
        total = _round_finite_cost(ticket * people)
        quote['estimated_cost'] = total
        quote['cost_details'].update(total=total, unit_price=_round_finite_cost(ticket), components={'ticket': total})
    elif quote and mode in {'driving', 'motorbike'} and distance == 0 and not unknown:
        quote['estimated_cost'] = 0
        quote['cost_details'].update(total=0, components={'fuel': 0, 'toll': 0, 'parking': 0})
    if quote:
        quote['cost_details']['distance_km'] = round(distance, 2)

    components = {
        kind: {source: round(sum(leg['distance_km'] for leg in legs if leg['source'] == source), 2)
               for source in ('osrm', 'estimate')}
        for kind, legs in by_kind.items()
    }
    return quote, unknown, components


def daily_budget_totals(days, level):
    categories = ('transport', 'accommodation', 'food', 'sightseeing', 'other')
    cumulative = 0
    previous_reserve = 0
    result = []
    for day in days:
        breakdown = dict.fromkeys(categories, 0)
        unknown = 0
        incomplete = set()
        for item in [*day.get('activities', []), *day.get('shared_costs', [])]:
            amount = money_amount(item.get('estimated_cost'))
            category = item.get('category') if item.get('category') in categories else 'other'
            if amount is None:
                unknown += max(1, (item.get('cost_details') or {}).get('unknown_charges', 0)) if category == 'sightseeing' else 1
                incomplete.add(category)
            else:
                breakdown[category] += amount
                if (item.get('cost_details') or {}).get('verification_status') == 'partial_estimate':
                    incomplete.add(category)
                    if category == 'sightseeing':
                        unknown += item['cost_details'].get('unknown_charges', 0)
        subtotal = sum(breakdown.values())
        cumulative += subtotal
        reserve = calculate_reserve(cumulative, level)
        allocated = reserve - previous_reserve
        result.append({'day': day['day'], 'breakdown': breakdown, 'subtotal': subtotal,
                       'reserve_amount': allocated, 'estimated_total': subtotal + allocated,
                       'unknown_cost_count': unknown, 'incomplete_categories': sorted(incomplete)})
        previous_reserve = reserve
    return result


def calculate_budget_status(total, budget):
    """So sánh kinh phí dự kiến với ngân sách."""

    total = _validate_nonnegative_amount(total, 'Tong kinh phi')
    budget = _validate_nonnegative_amount(budget, 'Ngan sach')

    return {
        'budget': budget,
        'estimated_total': total,
        'remaining': max(0, budget - total),
        'exceeded': max(0, total - budget),
        'within_budget': total <= budget
    }


def estimate_sightseeing_cost(
    activity, people, level='standard', destination=None
):
    """Ước tính tham khảo, không phải giá dịch vụ trực tiếp đã xác minh."""
    if not isinstance(activity, dict):
        return None

    _validate_level(level)
    _validate_people(people)

    quote = get_attraction_price_for_activity(
        destination_from_text(
            activity.get('location'),
            destination or activity.get('location')
        ),
        activity.get('location'),
        activity.get('activity'),
        level
    )
    return quote['amount'] * people if quote else None


def price_sightseeing_activity(activity, destination, people, level, day_number, billed, passes, selected_services):
    """Price admission and explicit services, sharing the ticket ledger across the trip."""
    quotes = get_sightseeing_charges(
        destination, activity['location'], activity['activity'], level,
        evidence=activity.get('_sightseeing_evidence'), selected_services=selected_services,
    )
    lines = []
    for quote in quotes:
        place = normalize_name(quote['attraction'])
        identity = (quote.get('destination'), place, quote['ticket_type'])
        package = quote.get('package')
        visit = None
        if package and package['group'] != 'overview':
            visit = activity.get('location_id') or normalize_name(activity['location'].split(',', 1)[0])
        ticket = (day_number, *identity, visit)
        status = quote['verification_status']
        trackable = status != 'unknown' or bool(quote.get('selected_services'))
        quantity = ceil(people / quote['capacity'])
        if trackable and ticket in billed:
            status, total = 'deduplicated', 0
        elif package:
            key = (quote.get('destination'), package['id'])
            group = package['group']
            active = passes.setdefault(key, [])
            valid = next((entry for entry in active if day_number < entry['start'] + package['days']
                          and entry['groups'].get(group, 0) < package['limit']), None)
            if valid is None:
                active.append({'start': day_number, 'groups': {group: 1}})
                total = quote['amount'] * quantity
            else:
                valid['groups'][group] = valid['groups'].get(group, 0) + 1
                status, total = 'deduplicated', 0
        else:
            total = quote['amount'] * quantity if quote['amount'] is not None else None
        if trackable:
            billed.add(ticket)
        lines.append({
            'fee_kind': quote['fee_kind'], 'ticket_type': quote['ticket_type'], 'quantity': quantity,
            'unit': quote.get('unit'), 'unit_price': quote['amount'], 'total': total,
            'verification_status': status, 'source': quote.get('source'), 'source_url': quote.get('source_url'),
            'verified_on': quote.get('verified_on'),
            'selected_services': quote.get('selected_services', []),
            'note': 'Đã tính trong vé của lượt tham quan hoặc vé gói.' if status == 'deduplicated' else quote.get('note'),
        })

    unknown = sum(line['total'] is None for line in lines)
    paid_or_free = [line['total'] for line in lines if line['total'] is not None and line['verification_status'] != 'deduplicated']
    total = sum(paid_or_free) if paid_or_free else None if unknown else 0
    first = lines[0]
    status = first['verification_status']
    if unknown:
        status = 'unknown' if total is None else 'partial_estimate'
    elif len(lines) > 1 and any(line['verification_status'] == 'unverified_estimate' for line in lines):
        status = 'unverified_estimate'
    note = first['note']
    if len(lines) > 1:
        note = 'Gồm vé và dịch vụ đã chọn.' if not unknown else 'Một hoặc nhiều phí dịch vụ đã chọn chưa có giá.'
    activity.update(estimated_cost=total, cost_details={
        **first, 'category': 'sightseeing', 'destination': destination, 'people': people,
        'total': total, 'verification_status': status, 'unknown_charges': unknown,
        'note': note, 'charges': lines,
        **({'unit': None, 'unit_price': None, 'quantity': None} if len(lines) > 1 else {}),
    })
    return any(line['verification_status'] == 'unverified_estimate' for line in lines)
