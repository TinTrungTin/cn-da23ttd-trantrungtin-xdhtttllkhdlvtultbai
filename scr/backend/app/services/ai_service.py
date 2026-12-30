
import os
import json
import logging
from hashlib import sha256
from threading import Lock
import math
import re
import unicodedata
import time
from functools import partial
import requests

from .geocoding_service import (
    clean_location,
    dining_result_matches_destination,
    dining_tags,
    dining_venue_type,
    has_dining_identity,
    geocode_city,
    find_nearby_restaurants,
    geocode_location,
    geocode_location_with_source,
    is_generic_location,
    result_matches_destination,
    search_overpass_locations,
)

from fastapi import HTTPException
from .api_budget import (
    api_call_available, api_group, claim_api_call, current_budget, retry_delay_seconds as _retry_delay_seconds,
    with_itinerary_api_budget, can_wait, request_timeout,
)
from .maps_service import route_summary, straight_line_distance_km, valid_coordinates
from .opening_hours import VIETNAM_TIMEZONE, hours_fit as _hours_fit, local_trip_date
from .itinerary_timing import active_hotel, audit_timing, estimate_transfer, intercity_routes, schedule_day, to_minutes, to_time
from .trip_routes import build_trip_routes, is_rest
from .budget_service import (
    PRICE_RANGES,
    select_budget_level,
    estimate_food_cost,
    estimate_accommodation_cost,
    estimate_transport_cost,
    estimate_transport_cost_details,
    estimate_final_transport,
    estimate_sightseeing_cost,
    price_sightseeing_activity,
    daily_budget_totals,
    calculate_reserve,
    calculate_budget_status
)
from .budget_optimizer import validate_ai_suggestions
from .destination_price_service import (
    destination_from_text,
    get_accommodation_price,
    get_attraction_price_for_activity,
    get_destination_prices,
    get_food_price,
)
from .location_service import (
    find_verified_location,
    find_verified_location_by_id,
    format_location_catalog,
    get_location_catalog,
    normalize_name,
    destination_aliases,
    dining_specialties,
    remember_verified_places,
    reference_places,
    reference_timing,
    resolve_location,
    street_address_key,
    suggest_verified_alternative,
)

GEMINI_MAX_RETRIES = 3
GEMINI_BACKOFF_SECONDS = 1
GEMINI_REQUEST_TIMEOUT = 120
GEMINI_ITINERARY_TIMEOUT = 13
_gemini_lock = Lock()
_gemini_resume = {}
_model_lists = {}


def _account(key):
    return sha256(key.encode()).digest()


def _cooldown(key, model, delay):
    if current_budget() and delay:
        with _gemini_lock:
            token = (_account(key), model)
            _gemini_resume[token] = max(_gemini_resume.get(token, 0), time.monotonic() + delay)



class GeminiModelUnavailable(Exception):
    pass


def _gemini_error_text(response):
    try:
        error = response.json().get('error', {})
    except (AttributeError, ValueError):
        return ''

    return ' '.join(
        str(error.get(field, ''))
        for field in ('status', 'message')
    ).casefold()


def _request_gemini_content(model, key, prompt):
    url = (
        'https://generativelanguage.googleapis.com/'
        f'v1beta/models/{model}:generateContent'
    )
    payload = {
        'contents': [
            {
                'parts': [
                    {'text': prompt}
                ]
            }
        ],
        'generationConfig': {
            'responseMimeType': 'application/json'
        }
    }

    on_itinerary = current_budget() is not None
    retries = min(1, GEMINI_MAX_RETRIES) if on_itinerary else GEMINI_MAX_RETRIES
    timeout = GEMINI_ITINERARY_TIMEOUT if on_itinerary else GEMINI_REQUEST_TIMEOUT
    if on_itinerary:
        with _gemini_lock:
            delay = _gemini_resume.get((_account(key), model), 0) - time.monotonic()
        if delay > 0:
            raise HTTPException(status_code=503, detail='Gemini đang tạm ngừng.',
                                headers={'Retry-After': str(math.ceil(delay))})
    for attempt in range(retries + 1):
        if not claim_api_call('gemini'):
            raise HTTPException(status_code=503, detail='Đã dùng hết lượt thử Gemini cho yêu cầu này.')
        try:
            response = requests.post(
                url,
                headers={
                    'x-goog-api-key': key,
                    'Content-Type': 'application/json'
                },
                json=payload,
                timeout=request_timeout('gemini', 3, timeout) if on_itinerary else timeout
            )
        except requests.Timeout:
            _cooldown(key, model, 5)
            if not on_itinerary and attempt < retries:
                time.sleep(
                    GEMINI_BACKOFF_SECONDS * (2 ** attempt)
                )
                continue
            raise HTTPException(
                status_code=504,
                detail='Gemini phản hồi quá lâu. Vui lòng thử lại sau.'
            )
        except requests.ConnectionError:
            if not on_itinerary and attempt < retries:
                time.sleep(
                    GEMINI_BACKOFF_SECONDS * (2 ** attempt)
                )
                continue
            raise HTTPException(
                status_code=503,
                detail='Dịch vụ lập lịch đang tạm thời không kết nối được.'
            )
        except requests.RequestException:
            raise HTTPException(
                status_code=502,
                detail='Không thể gửi yêu cầu tạo lịch trình lúc này.'
            )

        if response.status_code < 400:
            return response.json()

        error_text = _gemini_error_text(response)
        if response.status_code in (401, 403):
            if any(word in error_text for word in ('quota', 'rate', 'resource_exhausted')):
                raise HTTPException(
                    status_code=429,
                    detail='Dịch vụ AI đã hết hạn mức sử dụng. Vui lòng thử lại sau.'
                )
            raise HTTPException(
                status_code=502,
                detail='Dịch vụ AI chưa được cấp quyền truy cập. Vui lòng liên hệ quản trị viên.'
            )

        if response.status_code == 429:
            delay = _retry_delay_seconds(response, float('inf'))
            _cooldown(key, model, delay)
            if 0 < delay <= 4 and attempt < retries and can_wait('gemini', delay, 3):
                time.sleep(delay)
                continue
            raise HTTPException(
                status_code=429,
                detail='Dịch vụ AI đã hết hạn mức sử dụng. Vui lòng thử lại sau.',
                headers={'Retry-After': str(math.ceil(delay))} if delay else None,
            )

        if response.status_code == 404:
            with _gemini_lock:
                _model_lists.pop(_account(key), None)
            raise GeminiModelUnavailable()

        if response.status_code in (500, 502, 503, 504):
            delay = _retry_delay_seconds(response, float('inf'))
            _cooldown(key, model, delay)
            pause = max(delay, GEMINI_BACKOFF_SECONDS * (2 ** attempt))
            if attempt < retries and delay <= 4 and can_wait('gemini', pause, 3):
                time.sleep(pause)
                continue
            raise HTTPException(
                status_code=503,
                detail='Máy chủ AI đang quá tải. Vui lòng thử lại sau.',
                headers={'Retry-After': str(math.ceil(delay))} if delay else None,
            )

        raise HTTPException(
            status_code=502,
            detail='Dịch vụ AI không xử lý được yêu cầu. Vui lòng thử lại sau.'
        )


def _available_gemini_models(key):
    token = _account(key)
    if current_budget():
        with _gemini_lock:
            models, expiry = _model_lists.get(token, (None, 0))
            if _gemini_resume.get((token, 'models'), 0) > time.monotonic():
                return set()
            if expiry > time.monotonic():
                return models
    if not claim_api_call('gemini'):
        return set()
    try:
        response = requests.get(
            'https://generativelanguage.googleapis.com/v1beta/models',
            headers={'x-goog-api-key': key},
            params={'pageSize': 100},
            timeout=request_timeout('gemini', 3, 4) if current_budget() else 15
        )
        if response.status_code >= 400:
            _cooldown(key, 'models', _retry_delay_seconds(response, float('inf')))
            return set()
        models = response.json().get('models', [])
    except (requests.RequestException, ValueError, AttributeError):
        return set()

    names = frozenset(
        str(model.get('name') or '').removeprefix('models/')
        for model in models
        if (
            isinstance(model, dict)
            and 'generateContent' in (model.get('supportedGenerationMethods') or ())
        )
    )
    if names and current_budget():
        with _gemini_lock:
            _model_lists[token] = (names, time.monotonic() + 300)
    return names


def _fallback_gemini_models(primary_model, key):
    def model_rank(name):
        version = re.match(r'gemini-(\d+(?:\.\d+)*)-', name)
        version_parts = tuple(-int(part) for part in version.group(1).split('.')) if version else ()
        return 'preview' in name or 'exp' in name, not bool(version), version_parts, 'lite' not in name, name

    # Choose only text Flash models announced by this account. A list entry
    # can still fail at generation time, so try the next listed candidate on 404.
    available = _available_gemini_models(key)
    return sorted((name for name in available if name != primary_model
                   and re.fullmatch(r'gemini-(?:\d+(?:\.\d+)*-)?flash(?:-lite)?(?:-[a-z0-9.]+)*', name)
                   and not re.search(r'-(?:tts|image|audio|live|robotics|native|embedding|thinking)(?:-|$)', name)),
                  key=model_rank)


def _generate_gemini_content(model, key, prompt):
    model = model.removeprefix('models/')
    primary = model if model and model != 'auto' else ''
    last_error = None
    if primary:
        try:
            return _request_gemini_content(primary, key, prompt)
        except GeminiModelUnavailable:
            pass
        except HTTPException as error:
            if error.status_code != 503 or error.headers:
                raise
            last_error = error

    if not can_wait('gemini', 0, 2):
        raise HTTPException(status_code=503, detail='Không còn đủ thời gian gọi Gemini.')
    for candidate in _fallback_gemini_models(primary, key)[:2]:
        if not can_wait('gemini', 0, 2):
            break
        try:
            return _request_gemini_content(candidate, key, prompt)
        except GeminiModelUnavailable:
            continue
        except HTTPException as error:
            if error.status_code != 503 or error.headers:
                raise
            last_error = error
    if last_error:
        raise last_error
    raise HTTPException(status_code=503, detail='Chưa tìm được model Gemini khả dụng để tạo lịch trình.')


def safe_int(value, default=0, minimum=0, maximum=None):
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        result = default

    result = max(minimum, result)

    if maximum is not None:
        result = min(maximum, result)

    return result

COST_CATEGORIES = {
    'transport',
    'accommodation',
    'food',
    'sightseeing',
    'other'
}


def classify_cost(activity):
    category = str(
        activity.get('category') or ''
    ).strip().lower()

    if category in COST_CATEGORIES:
        return category

    description = (
        str(activity.get('activity') or '') + ' ' +
        str(activity.get('location') or '')
    ).lower()

    if any(word in description for word in [
        'nhận phòng', 'trả phòng', 'lưu trú',
        'khách sạn', 'homestay', 'resort'
    ]):
        return 'accommodation'

    if any(word in description for word in [
        'ăn sáng', 'ăn trưa', 'ăn tối',
        'ẩm thực', 'nhà hàng', 'cà phê',
        'quán ăn', 'bữa sáng', 'bữa trưa',
        'bữa tối'
    ]):
        return 'food'

    if any(word in description for word in [
        'di chuyển', 'khởi hành', 'máy bay',
        'xe khách', 'tàu hỏa', 'taxi',
        'grab', 'xe giường nằm', 'chuyến bay'
    ]):
        return 'transport'

    if any(word in description for word in [
        'tham quan', 'khám phá', 'bảo tàng',
        'chụp ảnh', 'dạo chơi', 'du lịch'
    ]):
        return 'sightseeing'

    return 'other'


def has_explicit_free_or_included_entry(activity):
    description = (
        str(activity.get('activity') or '') + ' ' +
        str(activity.get('location') or '')
    ).lower()
    if re.search(r'\b(?:khong|chua) (?:duoc )?(?:mien phi|bao gom)\b', normalize_name(description)):
        return False

    phrases = (
        'miễn phí',
        'không mất phí',
        'không thu phí',
        'không tính phí',
        'không cần mua vé',
        'vé đã bao gồm',
        'đã bao gồm vé',
        'đã tính vé',
        'chi phí vé đã tính',
        'đã bao gồm',
        'được bao gồm',
        'bao gồm trong giá',
        'free entry',
        'free admission',
        'free of charge',
        'no entrance fee',
        'no admission fee'
    )

    return any(phrase in description for phrase in phrases)


def meal_type_for_activity(activity):
    description = normalize_name(f"{activity.get('activity') or ''} {activity.get('location') or ''}")
    keywords = {
        'breakfast': ('an sang', 'bua sang', 'diem tam', 'breakfast'),
        'lunch': ('an trua', 'bua trua', 'lunch'),
        'dinner': ('an toi', 'bua toi', 'dinner'),
        'snack': ('an nhe', 'nuoc uong', 'snack'),
    }
    return next(
        (meal for meal, phrases in keywords.items() if any(
            re.search(rf'\b{phrase}\b', description) for phrase in phrases
        )),
        None,
    )


def _included_meals(activity):
    description = (
        str(activity.get('activity') or '') + ' ' +
        str(activity.get('location') or '')
    ).lower()
    if re.search(r'\b(?:khong|chua) (?:duoc )?bao gom\b', normalize_name(description)):
        return set()
    is_included = any(
        phrase in description
        for phrase in (
            'đã bao gồm',
            'được bao gồm',
            'bao gồm trong giá',
            'included',
            'complimentary'
        )
    )
    if not is_included:
        return set()

    meal_keywords = {
        'breakfast': ('bữa sáng', 'ăn sáng', 'breakfast'),
        'lunch': ('bữa trưa', 'ăn trưa', 'lunch'),
        'dinner': ('bữa tối', 'ăn tối', 'dinner')
    }
    return {
        meal
        for meal, keywords in meal_keywords.items()
        if any(keyword in description for keyword in keywords)
    }


def is_fixed_activity(activity):
    category = classify_cost(activity)

    # Chỉ xem xét tối ưu hoạt động tham quan.
    if category != 'sightseeing':
        return True

    description = (
        str(activity.get('activity') or '') + ' ' +
        str(activity.get('location') or '')
    ).lower()

    fixed_keywords = [
        'nhận phòng',
        'trả phòng',
        'khởi hành',
        'chuyến bay',
        'tàu hỏa',
        'xe khách',
        'sân bay',
        'nhà ga',
        'bến xe',
        'ăn sáng',
        'ăn trưa',
        'ăn tối',
        'nghỉ ngơi',
        'đặt trước',
        'lịch hẹn',
        'theo giờ',
        'biểu diễn'
    ]

    if any(
        word in description
        for word in fixed_keywords
    ):
        return True

    # Chỉ cho phép thay đổi nếu AI xác định
    # rõ đây là hoạt động linh hoạt.
    return activity.get('fixed_time') is not False

def clean_location_name(location):
    location = str(location or '').strip()

    # Loại bỏ cụm từ không cần thiết
    location = re.sub(
        r'\s*(hoặc tương đương|hoặc tương tự|dự kiến).*$',
        '',
        location,
        flags=re.IGNORECASE
    )

    # Chuẩn hóa khoảng trắng
    location = re.sub(r'\s+', ' ', location)

    return location.strip(' ,;')


def _positive_integer_field(activity, field_names):
    for field in field_names:
        value = activity.get(field)
        if isinstance(value, bool):
            continue
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if parsed > 0 and str(parsed) == str(value).strip():
            return parsed
    return None


def _accommodation_transition(activity, transition):
    description = (
        str(activity.get('activity') or '') + ' ' +
        str(activity.get('location') or '')
    ).casefold()
    keywords = (
        ('nhận phòng', 'check-in', 'check in')
        if transition == 'checkin'
        else ('trả phòng', 'check-out', 'check out')
    )
    return any(keyword in description for keyword in keywords)


def _lodging_tier(place):
    tags = place.get('dining_tags') or {}
    name = normalize_name(place.get('location') or place.get('name'))
    if safe_int(tags.get('stars')) >= 4 or re.search(r'\b(?:[45] sao|luxury|sang trong)\b', name):
        return 'premium'
    if tags.get('tourism') in {'hostel', 'guest_house', 'motel', 'homestay'} or re.search(
        r'\b(?:nha nghi|hostel|homestay|guest house|binh dan)\b', name,
    ):
        return 'economy'
    return None


def _prefer_verified_economy_stays(days, trip, warnings):
    booked = {normalize_name(place['location']): place for day in days for _, _, place in day
              if place['category'] == 'accommodation'}
    expensive = {name: place for name, place in booked.items() if _lodging_tier(place) == 'premium'}
    if not expensive or any(re.search(r'\b(?:cao cap|resort|[45] sao)\b', normalize_name(pref))
                            for pref in getattr(trip, 'preferences', [])):
        return
    catalogue = get_location_catalog(trip.destination, category='accommodation', limit=30)
    candidates = [place for place in catalogue if _lodging_tier(place) == 'economy' and valid_coordinates(place)
                  and normalize_name(place['name']) not in booked]
    for name, place in expensive.items():
        related = [(day, position, index, raw, current) for day in days for position, (index, raw, current) in enumerate(day)
                   if current['category'] == 'accommodation' and normalize_name(current['location']) == name]
        if any(_included_meals(raw) or has_explicit_free_or_included_entry(raw) for _, _, _, raw, _ in related):
            continue
        nearby = [(distance, candidate) for candidate in candidates
                  if (distance := _place_distance(place, candidate)) is not None and distance <= 3]
        if not nearby:
            continue
        _, candidate = min(nearby, key=lambda pair: pair[0])
        candidates.remove(candidate)
        for day, position, index, raw, current in related:
            description = ('Nhận phòng' if _accommodation_transition(raw, 'checkin') else
                           'Trả phòng' if _accommodation_transition(raw, 'checkout') else 'Lưu trú')
            new_raw = {**raw, 'location': candidate['name'], 'activity': description, 'estimated_cost': None}
            for key in ('room_capacity', 'capacity_per_room'):
                new_raw.pop(key, None)
            day[position] = (index, new_raw, {
                **current, 'location': candidate['name'], 'location_id': candidate['location_id'],
                'lat': candidate['lat'], 'lng': candidate['lng'], 'address': candidate.get('address'),
                'coordinate_source': candidate['source'], 'dining_tags': candidate.get('dining_tags') or {},
            })
        warnings.append(f'Ưu tiên {candidate["name"]} gần khu vực lưu trú cho lịch trình tiết kiệm. Cần xác nhận giá phòng và tình trạng còn phòng.')


def _plan_accommodation_stays(source_days, trip, *, finalized=False):
    groups = {}
    active_stays = {}
    for day_index, day in enumerate(source_days[:trip.days], 1):
        if not isinstance(day, dict):
            continue
        activities = day.get('activities', [])
        if not isinstance(activities, list):
            continue
        for activity_index, activity in enumerate(activities if finalized else activities[:8]):
            if not isinstance(activity, dict):
                continue
            if classify_cost(activity) != 'accommodation':
                continue
            location = clean_location_name(activity.get('location'))
            key = location.casefold() or f'unknown-{day_index}-{activity_index}'
            if finalized:
                lodging_key = normalize_name(location) or activity.get('location_id') or key
                key = active_stays.setdefault(lodging_key, (lodging_key, day_index, activity_index))
                if _accommodation_transition(activity, 'checkout'):
                    active_stays.pop(lodging_key, None)
            group = groups.setdefault(key, {
                'key': key,
                'location': location,
                'events': [],
                'explicit_nights': [],
                'rooms': [],
                'capacities': []
            })
            group['events'].append({
                'day': day_index,
                'index': activity.get('_source_index', activity_index) if finalized else activity_index,
                'activity': activity
            })
            nights = _positive_integer_field(
                activity,
                ('nights', 'stay_nights', 'number_of_nights')
            )
            text = str(activity.get('activity') or '').lower()
            if nights is None:
                match = re.search(r'(\d+)\s*(?:đêm|nights?)', text)
                if match:
                    nights = int(match.group(1))
            if nights is not None:
                group['explicit_nights'].append(nights)
            rooms = _positive_integer_field(
                activity,
                ('room_count', 'rooms', 'number_of_rooms')
            )
            if rooms is not None:
                group['rooms'].append(rooms)
            capacity = _positive_integer_field(
                activity,
                ('room_capacity', 'capacity_per_room')
            )
            if capacity is not None:
                group['capacities'].append(capacity)

    ordered_groups = sorted(
        groups.values(),
        key=lambda group: min(event['day'] for event in group['events'])
    )
    planned = {}
    remaining_nights = max(0, trip.days - 1)
    for group_index, group in enumerate(ordered_groups):
        events = group['events']
        checkin_days = [
            event['day']
            for event in events
            if _accommodation_transition(
                event['activity'],
                'checkin'
            )
        ]
        checkout_days = [
            event['day']
            for event in events
            if _accommodation_transition(
                event['activity'],
                'checkout'
            )
        ]
        start_day = min(checkin_days or [
            event['day'] for event in events
        ])
        next_group_days = [
            event['day']
            for next_group in ordered_groups[group_index + 1:]
            for event in next_group['events']
            if event['day'] >= start_day
        ]
        next_start = min(next_group_days) if next_group_days else None
        checkout = min(
            (day for day in checkout_days if day >= start_day),
            default=None
        )
        end_day = checkout or next_start or trip.days
        checkout_only = all(_accommodation_transition(event['activity'], 'checkout') for event in events)

        if finalized and checkout_only:
            nights = 0
        elif group['explicit_nights'] and finalized:
            nights = min(remaining_nights, max(0, end_day - start_day), max(group['explicit_nights']))
        elif group['explicit_nights']:
            nights = min(
                remaining_nights,
                max(group['explicit_nights'])
            )
        elif trip.days == 1:
            nights = 0
        else:
            nights = max(
                0,
                min(remaining_nights, end_day - start_day)
            )
            if not finalized and len(ordered_groups) == 1 and not checkin_days and not checkout_days:
                nights = remaining_nights

        remaining_nights -= nights

        billing_event = next(
            (
                event
                for event in events
                if _accommodation_transition(event['activity'], 'checkin')
            ),
            events[0]
        )
        planned[group['key']] = {
            'location': group['location'],
            'destination': destination_from_text(
                group['location'],
                trip.destination
            ),
            'nights': nights,
            'start_day': start_day,
            'rooms': max(group['rooms']) if group['rooms'] else None,
            'room_capacity': (
                max(group['capacities'])
                if group['capacities']
                else None
            ),
            'billing_event': (
                billing_event['day'],
                billing_event['index']
            ),
            'events': [
                (event['day'], event['index'])
                for event in events
            ]
        }
    return planned


def _apply_accommodation_estimates(
    days,
    lodging_plans,
    trip,
    budget_level,
    warnings,
    pricing_notes,
    *, finalized=False,
):
    for plan in lodging_plans.values():
        members = [
            activity
            for day in days
            for activity in day['activities']
            if (
                (day['day'], activity.get('_source_index'))
                in plan['events']
            )
        ]
        if not members:
            continue

        stay_level = next((item['_lodging_price_level'] for item in members if item.get('_lodging_price_level')), None)
        if not stay_level:
            stay_level = 'premium' if finalized and any(item.get('_lodging_tier') == 'premium' for item in members) else budget_level
        estimate = estimate_accommodation_cost(
            plan['destination'],
            trip.people,
            plan['nights'],
            stay_level,
            room_count=None if finalized else plan['rooms'],
            room_capacity=None if finalized else plan['room_capacity'],
        )
        reference_details = estimate['cost_details']
        if finalized:
            reference_details['room_capacity_assumed'] = True
        reference_total = estimate['estimated_cost']
        if reference_details.get('uses_general_default'):
            pricing_notes.add(reference_details.get('note'))

        explicit_free = any(
            any(
                phrase in (
                    str(activity.get('activity') or '') + ' ' +
                    str(activity.get('location') or '')
                ).casefold()
                for phrase in (
                    'lưu trú miễn phí',
                    'khách sạn miễn phí',
                    'miễn phí tiền phòng',
                    'free accommodation',
                    'complimentary stay'
                )
            )
            for activity in members
        )
        existing_costs = [
            activity['estimated_cost']
            for activity in members
            if isinstance(activity.get('estimated_cost'), (int, float))
            and not isinstance(activity.get('estimated_cost'), bool)
            and activity['estimated_cost'] > 0
        ]

        has_verified_quote = (
            reference_details.get('verification_status') == 'verified'
            and reference_details.get('source')
            and reference_details.get('verified_on')
        )
        if finalized and plan['nights'] == 0:
            selected_total = 0
            basis = 'no_overnight_charge'
        elif explicit_free:
            selected_total = 0
            basis = 'explicit_free'
        elif has_verified_quote and reference_total is not None:
            selected_total = reference_total
            basis = 'verified_destination_price'
        elif plan['nights'] > 0:
            selected_total = reference_total
            basis = 'destination_estimate'
        else:
            selected_total = None
            basis = 'unknown'

        if (
            existing_costs
            and plan['nights'] > 0
            and basis == 'destination_estimate'
            and reference_total is not None
            and max(existing_costs) != reference_total
        ):
            gemini_total = max(existing_costs)
            warnings.append(
                f'Lưu trú tại {plan["location"] or plan["destination"]}: '
                f'giá Gemini {gemini_total:,} VNĐ không được dùng thay '
                f'cho công thức phòng x đêm của khung dự toán '
                f'{reference_total:,} VNĐ.'
            )

        billing_source = plan['billing_event']
        billing_activity = next(
            (
                activity
                for day in days
                for activity in day['activities']
                if (
                    day['day'] == billing_source[0]
                    and activity.get('_source_index') == billing_source[1]
                )
            ),
            members[0]
        )

        for activity in members:
            if activity is billing_activity:
                activity['estimated_cost'] = selected_total
                details = dict(reference_details)
                details['total'] = selected_total
                details['basis'] = basis
                if selected_total == reference_total and plan['nights'] > 0 and reference_details.get('unit_price') is not None:
                    unit_price = reference_details['unit_price']
                    details['formula'] = (
                        f"{details['rooms']} phòng × {plan['nights']} đêm "
                        f"× {unit_price:,} VNĐ = {selected_total:,} VNĐ"
                    )
                if basis == 'gemini_estimate':
                    details['source'] = 'Gemini estimate'
                    details['verification_status'] = 'unverified_estimate'
                    details['note'] = (
                        'Giữ nguyên tổng Gemini cung cấp; đơn giá tham khảo '
                        'theo địa phương chỉ để đối chiếu, chưa xác minh.'
                    )
                elif basis == 'explicit_free':
                    details['source'] = 'Explicitly marked free'
                    details['verification_status'] = 'explicit_free'
                    details['note'] = (
                        'Tiền phòng được giữ 0 vì lịch trình ghi rõ miễn phí.'
                    )
                elif basis == 'no_overnight_charge':
                    details.update(unit_price=None, verification_status='zero_cost',
                                   note='Hoạt động này không phát sinh đêm lưu trú.')
                elif basis == 'unknown':
                    details['note'] = (
                        'Chưa xác định được số đêm hoặc căn cứ chi phí; '
                        'không tự thay bằng 0.'
                    )
                activity['cost_details'] = details
                continue

            old_cost = activity.get('estimated_cost')
            if old_cost not in (None, 0):
                warnings.append(
                    f'Lưu trú tại {plan["location"] or plan["destination"]} '
                    'xuất hiện nhiều lần; đã gộp thành một khoản cho toàn '
                    'thời gian ở để tránh tính trùng.'
                )
            activity['estimated_cost'] = 0
            activity['cost_details'] = {
                'category': 'accommodation',
                'destination': plan['destination'],
                'people': trip.people,
                'rooms': reference_details['rooms'],
                'room_capacity': reference_details['room_capacity'],
                'nights': plan['nights'],
                'total': 0,
                'basis': 'included_in_lodging_stay',
                'verification_status': 'deduplicated',
                'note': 'Chi phí nơi lưu trú đã được tính tại hoạt động nhận phòng.'
            }


def _overnight_description(description):
    explicit = re.search(r'\b(?:qua dem|nghi dem|ngu dem|overnight)\b', description)
    returning = re.match(
        r'^(?:luu tru|(?:tro )?ve (?:lai )?(?:khach san|noi luu tru|homestay|resort|nha nghi))\b',
        description,
    )
    return explicit, returning


def _nightly_places(verified_days, trip):
    """Use the billing planner's night intervals, never infer a night from dinner."""
    events = [{'activities': [
        {**raw, 'category': 'accommodation', 'location': place['location'], '_source_index': index}
        for index, raw, place in day if place['category'] == 'accommodation'
    ]} for day in verified_days]
    places = {}
    for stay in _plan_accommodation_stays(events, trip, finalized=True).values():
        day, index = stay['billing_event']
        place = next(p for i, _, p in verified_days[day - 1] if i == index and p['category'] == 'accommodation')
        for night in range(stay['start_day'], min(trip.days, stay['start_day'] + stay['nights'])):
            places[night] = place
    return places


def _finish_at_lodging(activities, place, day, warnings):
    # A return is a routing event, not a second booking. Reuse an existing
    # overnight entry and let the scheduler move it past any later visits.
    returns = []
    for item in activities:
        if item['category'] != 'accommodation' or item.get('_late_checkin') or item.get('_checkout'):
            continue
        description = normalize_name(item['activity'])
        explicit, returning = _overnight_description(description)
        if explicit or (returning and to_minutes(item['time']) >= 1080):
            returns.append(item)
    if returns:
        activities[:] = [item for item in activities if item not in returns]
        end = returns[-1]
    else:
        # Zero is the lower bound, not a departure time. The final leg
        # determines arrival. Reserve 15 minutes for settling in.
        end = {
            'category': 'other', '_source_index': -1000 - day, 'time': '00:00', 'duration_minutes': 15,
            'estimated_cost': 0, 'activity': 'Về nơi lưu trú nghỉ ngơi qua đêm',
            'cost_details': {'category': 'other', 'total': 0, 'basis': 'included_in_lodging_stay'},
        }
    for key in ('location', 'location_id', 'address', 'region', 'lat', 'lng',
                'coordinate_source', 'coordinate_source_url'):
        end[key] = place.get(key)
    if not valid_coordinates(place):
        warnings.append(f'Ngày {day}: chưa xác định được vị trí nơi lưu trú, cần xác nhận chặng về phòng.')
    if not end['location'] or normalize_name(end['location']) == 'chua xac dinh dia diem':
        end['lodging_unresolved'] = True
    end.update(role='accommodation', is_overnight=True, fixed_time=True, _protected=True,
               _appointment=False, _window=(0, 1439))
    activities.append(end)


def mark_overnight_stays(days, route):
    """Annotate existing final stops only, including trips saved before these flags existed."""
    checkin = None
    overnight = {}
    for number, day in enumerate(days, 1):
        items = day.get('activities') or []
        for item in items:
            if item.get('category') != 'accommodation' and not item.get('is_overnight'):
                continue
            description = normalize_name(item.get('activity'))
            if item.get('is_checkout') or _accommodation_transition(item, 'checkout'):
                checkin = None
                continue
            if _accommodation_transition(item, 'checkin'):
                checkin = (number, item)
                continue
            if (item is not items[-1] or number == len(days) or item.get('is_rest')
                    or re.search(r'\b(?:nghi trua|trong ngay|nghi tam|nghi ngan)\b', description)):
                continue

            # A short daytime visit can also be the last scheduled activity.
            explicit, returning = _overnight_description(description)
            if not (item.get('is_overnight') or explicit or (returning and to_minutes(item.get('time')) >= 1080)):
                continue
            details = item.get('cost_details') or {}
            # Some older plans bill the overnight event directly, without
            # a separate check-in. Do not claim a prior payment in that case.
            if checkin:
                first_day, booked = checkin
            elif explicit and details.get('basis') != 'included_in_lodging_stay':
                first_day, booked = number, item
            else:
                continue
            nights = safe_int((booked.get('cost_details') or {}).get('nights'))
            if number >= first_day + nights:
                continue
            if booked.get('location_id') and item.get('location_id'):
                same_place = booked['location_id'] == item['location_id']
            else:
                same_place = bool(item.get('location')) and (
                    normalize_name(booked.get('location')) == normalize_name(item['location'])
                )
            if not same_place:
                continue
            flags = {'is_overnight': True, 'charged_at_checkin': (
                details.get('basis') == 'included_in_lodging_stay'
                and item.get('estimated_cost') == 0 and safe_int(booked.get('estimated_cost')) > 0
            )}
            item.update(flags)
            overnight[(day.get('day', number), item.get('time'), item.get('location'))] = flags

    for stop in (route or {}).get('stops', []):
        if stop.get('kind') == 'accommodation':
            key = (stop.get('day'), stop.get('time'), stop.get('location'))
            if key in overnight:
                stop.update(overnight[key])


def activity_duration(activity):
    """Ước lượng thời lượng nếu AI không cung cấp."""
    description = (
        str(activity.get('activity') or '') + ' ' +
        str(activity.get('location') or '')
    ).lower()

    if any(word in description for word in [
        'xe khách', 'tàu hỏa', 'máy bay',
        'di chuyển liên tỉnh', 'khởi hành về'
    ]):
        return 60

    if any(word in description for word in [
        'ăn sáng', 'bữa sáng', 'cà phê'
    ]):
        return 45

    if any(word in description for word in [
        'ăn trưa', 'ăn tối', 'bữa trưa', 'bữa tối'
    ]):
        return 75

    if any(word in description for word in [
        'nhận phòng', 'trả phòng', 'gửi hành lý'
    ]):
        return 45

    return 90


def normalize_schedule(
    activities,
    warnings,
    day_number,
    earliest_start=0
):
    """
    Sắp xếp hoạt động theo thời gian.
    Điều chỉnh các hoạt động bị chồng chéo.
    """
    ordered = sorted(
        activities,
        key=lambda a: to_minutes(a.get('time'))
    )

    normalized = []
    previous_end = None
    earliest_start = max(0, int(earliest_start))

    for activity in ordered:
        item = activity.copy()

        proposed_start = to_minutes(item.get('time'))

        duration = safe_int(
            item.get('duration_minutes'),
            default=activity_duration(item),
            minimum=15,
            maximum=1440
        )

        travel = safe_int(
            item.get('travel_minutes'),
            default=30,
            minimum=0,
            maximum=1440
        )

        if previous_end is None:
            actual_start = max(proposed_start, earliest_start)
        else:
            actual_start = max(
                proposed_start,
                previous_end + travel
        )

        if actual_start != proposed_start:
            warnings.append(
                f'Ngày {day_number}: đã điều chỉnh giờ '
                f'tại {item.get("location", "địa điểm")} '
                f'để tránh chồng chéo.'
            )

        # Kiểm tra thời gian hoạt động trong ngày
        end_time = actual_start + duration

        # Giới hạn hoạt động tham quan thông thường đến 22:00
        description = (
            str(item.get('activity', '')) + ' ' +
            str(item.get('location', ''))
        ).lower()

        is_transport = any(
            keyword in description
            for keyword in [
                'xe khách', 'bến xe', 'tàu hỏa',
                'nhà ga', 'sân bay', 'chuyến bay',
                'di chuyển liên tỉnh', 'xe giường nằm'
            ]
        )

        # Hoạt động tham quan kết thúc trước 22:00
        # Cho phép chuyến di chuyển kéo dài sang ngày hôm sau
        limit = 2880 if is_transport else 1320

        if end_time > limit:
            warnings.append(
                f'Ngày {day_number}: hoạt động tại '
                f'{item.get("location", "địa điểm")} '
                f'kết thúc quá muộn, đã bỏ khỏi lịch trình.'
            )
            continue

        # Cảnh báo nếu chuyến di chuyển qua đêm
        if is_transport and end_time > 1440:
            warnings.append(
                f'Ngày {day_number}: chuyến di chuyển tại '
                f'{item.get("location", "địa điểm")} '
                f'kéo dài sang ngày hôm sau.'
            )

        item['time'] = to_time(actual_start)

        # Giữ lại thông tin thời gian hoạt động và di chuyển.
        item['duration_minutes'] = duration
        item['travel_minutes'] = travel
        item['end_time'] = to_time((actual_start + duration) % 1440)
        item['ends_next_day'] = (actual_start + duration) >= 1440
        normalized.append(item)

        previous_end = actual_start + duration

    return normalized, previous_end


@with_itinerary_api_budget
def generate(trip):
    key = os.getenv('GEMINI_API_KEY', '').strip()
    warnings = []

    if not key:
        raise HTTPException(
            status_code=503,
            detail='Dịch vụ AI chưa được cấu hình. Vui lòng liên hệ quản trị viên.'
        )
    budget_level = select_budget_level(
        trip.budget,
        trip.people,
        trip.days
    )

    hotel_quote = get_accommodation_price(
        trip.destination,
        budget_level
    )
    food_quotes = {
        meal: get_food_price(trip.destination, meal, budget_level)
        for meal in ('breakfast', 'lunch', 'dinner', 'snack')
    }
    prices = {
        meal: (
            food_quotes[meal]['amount']
            if food_quotes[meal] and food_quotes[meal]['amount'] is not None
            else PRICE_RANGES[budget_level][meal]
        )
        for meal in ('breakfast', 'lunch', 'dinner', 'snack')
    }
    prices['hotel'] = (
        hotel_quote['amount']
        if hotel_quote and hotel_quote['amount'] is not None
        else PRICE_RANGES[budget_level]['hotel']
    )
    prices['reserve'] = PRICE_RANGES[budget_level]['reserve']
    pricing_context = (
        'Giá lưu trú '
        + (
            'là khung riêng do người dùng cung cấp nhưng chưa xác minh'
            if hotel_quote and not hotel_quote['uses_general_default']
            else 'dùng khung chung nội bộ chưa xác minh'
        )
        + '; giá ăn uống dùng khung chung chưa xác minh. '
        'Nguồn và ngày xác minh không có.'
    )
    location_catalog = get_location_catalog(
        trip.destination,
        preferences=trip.preferences,
        limit=60,
    )
    dining_catalog = get_location_catalog(trip.destination, category='food', limit=20)
    listed_ids = {item['location_id'] for item in location_catalog}
    location_catalog_text = format_location_catalog(
        location_catalog + [place for place in dining_catalog if place['location_id'] not in listed_ids]
    )

    prompt = f"""
Bạn là trợ lý AI chuyên lập kế hoạch du lịch Việt Nam.

THÔNG TIN CHUYẾN ĐI:
- Nơi xuất phát: {trip.departure}
- Điểm đến: {trip.destination}
- Số ngày: {trip.days}
- Số người: {trip.people}
- Tổng ngân sách đoàn: {trip.budget} VNĐ
- Sở thích: {', '.join(trip.preferences)}
- Dịch vụ tham quan người dùng chọn: {', '.join(getattr(trip, 'sightseeing_services', ())) or 'Chưa chọn dịch vụ tùy chọn'}
- Phương tiện: {trip.transport}
- Ngày khởi hành (giờ Việt Nam): {getattr(trip, 'departure_date', None) or 'Chưa xác định'}
- Giờ bắt đầu chặng đi và chặng về: {getattr(trip, 'departure_time', None) or 'Linh hoạt'} / {getattr(trip, 'return_time', None) or 'Linh hoạt'}

DANH SÁCH ĐỊA ĐIỂM ĐÃ XÁC MINH:
{location_catalog_text or 'Không có dữ liệu catalog cho điểm đến.'}

Danh sách trên là dữ liệu ưu tiên, không phải danh sách bắt buộc.
Mỗi dòng có mã định danh (VL-...), loại, tên, địa chỉ và sở thích.

QUY TẮC BẮT BUỘC:

1. Lập đúng {trip.days} ngày du lịch.
2. Ngày tham quan trọn vẹn ưu tiên 3-5 điểm tham quan khác nhau nếu đủ thời gian,
   ngoài các bữa ăn và nghỉ. Ngày đến và ngày về phải dành thời gian cho chặng liên tỉnh.
3. Xếp tăng dần theo HH:MM, không chồng giờ. Giờ tiếp theo ≥ giờ trước + duration_minutes
   + travel_minutes đến điểm tiếp theo (phút, hoạt động đầu có thể di chuyển 0 phút).
4. Ghi hai chặng liên tỉnh riêng với journey_leg outbound và return, còn lại null.
   role là departure, destination, transit, sightseeing, accommodation hoặc food.
5. Thời lượng tham khảo (phút): sáng 30-60, trưa/tối 60-90, tham quan 60-120,
   nhận/trả phòng 30-60. Nhóm điểm gần nhau cùng buổi.

6. Ngày đầu tiên:
   - Xác định nơi xuất phát, điểm đến và phương tiện di chuyển.
   - Ước tính thời gian di chuyển liên tỉnh hợp lý.
   - Nếu hành trình dài và cần khởi hành từ ngày hôm trước,
     ghi rõ trong mô tả hoạt động đầu tiên:
     "Khởi hành từ ngày hôm trước, đến nơi vào buổi sáng".
   - Không đưa hoạt động tham quan vào lịch trình
     trước thời điểm thực tế đến nơi.
   - Dành thời gian gửi hành lý hoặc nhận phòng.
   - Sau chuyến đi dài, ưu tiên nghỉ ngơi trước khi tham quan.
   - Không tự khẳng định giờ xe, tàu hoặc chuyến bay
     nếu chưa có dữ liệu xác thực.

7. Ngày cuối cùng:
    - Với chuyến nhiều ngày, chỉ trừ đêm thực sự dành cho di chuyển qua đêm;
      bố trí nhận phòng, nơi nghỉ cho từng đêm còn lại và trả phòng.
    - Dành thời gian thu dọn hành lý và trả phòng.
    - Xác định thời gian cần thiết để đến bến xe,
      nhà ga hoặc sân bay.
    - Không sắp xếp hoạt động tham quan
      sau thời điểm dự kiến khởi hành về.
    - Nếu chuyến về kéo dài qua đêm,
      ghi rõ thời điểm đến nơi là ngày hôm sau.
    - Không tự khẳng định giờ khởi hành
      nếu chưa có dữ liệu xác thực.

8. Với di chuyển liên tỉnh:
    - Phân biệt rõ di chuyển liên tỉnh và nội thành.
    - Ước tính thời gian theo quãng đường
      và phương tiện người dùng đã chọn.
    - Không sử dụng thời gian di chuyển nội thành
      mặc định cho hành trình liên tỉnh.
    - Cho phép di chuyển qua đêm nếu hợp lý.
    - Phải thể hiện rõ ngày khởi hành,
      thời điểm đến nơi và thời gian nghỉ ngơi.
    - Nếu không có dữ liệu giao thông thực tế,
      ghi rõ thời gian chỉ là ước tính.
    - Không tạo lịch trình có các hoạt động
      trùng với thời gian đang di chuyển.


9. Phương tiện:
    - driving: ô tô.
    - motorbike: xe máy.
    - bus: xe khách.
    - train: tàu hỏa.
    - flight: máy bay.
    - taxi: taxi hoặc Grab.
    - bicycling: xe đạp.
    - walking: đi bộ.

10. Chỉ đề xuất địa điểm tham quan
    thuộc điểm đến, ngoại trừ các điểm
    khởi hành và trung chuyển cần thiết.


11. QUY TẮC ƯỚC TÍNH CHI PHÍ:

    - Đơn vị tiền tệ: VNĐ.
    - Mức chi tiêu: {budget_level}. {pricing_context}
    - Ăn sáng: {prices['breakfast']:,} VNĐ/người.
    - Ăn trưa: {prices['lunch']:,} VNĐ/người.
    - Ăn tối: {prices['dinner']:,} VNĐ/người.
    - Khách sạn: {prices['hotel']:,} VNĐ/phòng/đêm.
    - Nước uống và ăn nhẹ: {prices['snack']:,} VNĐ/người/ngày.
    - Dự phòng: {prices['reserve'] * 100:.0f}% tổng chi phí.

    NGUYÊN TẮC TÍNH GIÁ:

    - estimated_cost là tổng chi phí của toàn đoàn,
      không phải chi phí của một người.

    - Chi phí ăn uống phải nhân với số người.

    - Chi phí lưu trú phải tính theo số phòng
      và số đêm thực tế, giả định 2 người/phòng.

    - Không tính lại tiền phòng khi quay về
      khách sạn nghỉ ngơi hoặc trả phòng.

    - Ưu tiên khung giá theo địa phương được cung cấp ở trên;
      không tự tạo hệ số mùa hoặc ngày lễ.

    - Vé tham quan phải tính cho toàn bộ đoàn.

    - Tính đầy đủ chi phí di chuyển cả chiều đi,
      chiều về và di chuyển tại điểm đến.

    - Với ô tô cá nhân, tính nhiên liệu,
      phí cầu đường và gửi xe.

    - Với máy bay, tàu hỏa và xe khách,
      tính tiền vé cho tất cả hành khách.

    - Không bỏ qua chi phí bắt buộc.
    - Mỗi ngày cần có bữa sáng, bữa trưa và bữa tối hoặc nêu rõ
      bữa nào đã được bao gồm trong dịch vụ khác.
    - Nếu có ăn nhẹ, phân loại là food và chỉ ước tính khi có cơ sở.

    - Không tự giảm đơn giá chỉ để phù hợp ngân sách.

    - Nếu ngân sách hạn chế, ưu tiên khách sạn
      bình dân, quán ăn địa phương, địa điểm miễn phí
      và các hoạt động gần nhau.
    - Khi có nơi lưu trú bình dân phù hợp trong danh mục đã xác minh,
      ưu tiên nơi đó cho ngân sách tiết kiệm trước cơ sở hạng sang.
    - Chỉ ghi bữa ăn hoặc vé đã bao gồm khi nêu rõ dịch vụ nào chi trả.

    - Nếu ngân sách vẫn không đủ, giữ mức giá
      ước tính hợp lý để hệ thống cảnh báo.

    - Không khẳng định giá dự toán là giá chính thức.

    - Nếu không có cơ sở ước tính, trả về null.

    - Chỉ sử dụng 0 cho hoạt động miễn phí
      hoặc khoản chi phí đã được tính trước đó.

    - Không cộng khoản dự phòng vào từng hoạt động.
      Backend sẽ tính khoản dự phòng riêng.

12. Không bịa thông tin đã xác minh như:
    giờ mở cửa, giá vé chính thức,
    giờ xe chạy hoặc tọa độ chính xác.
    Tách vé vào cửa, phí bắt buộc và dịch vụ tùy chọn. Chỉ xếp dịch vụ
    tùy chọn thành hoạt động cam kết khi người dùng đã chọn dịch vụ đó.


13. location chỉ chứa một tên riêng có thật, dễ tìm trên OpenStreetMap. Ưu tiên đúng tên và mã VL
    trong danh mục. Nếu ngoài danh mục, location_id=null. Không bịa tên, mã hoặc dùng tên tỉnh thay cho
    cơ sở. Nếu chưa rõ ghi "Chưa xác định địa điểm". address và region chỉ ghi khi biết, còn lại null.
    Chặng đi ghi nơi xuất phát, kết thúc chuyến về ghi nơi về. lat và lng luôn null để backend xác minh.
    Dùng cùng tên nơi lưu trú khi nhận phòng, nghỉ và trả phòng.
14. Ưu tiên tính khả thi. category chỉ gồm transport, accommodation, food, sightseeing, other.
15. fixed_time=false chỉ cho tham quan linh hoạt, còn lại true kể cả bữa ăn, giờ hẹn và nghỉ.

16. TỐI ƯU TRẢI NGHIỆM DU LỊCH:
    - Mỗi địa điểm tham quan, nhà hàng, quán ăn, quán cà phê và khu vui chơi
      chỉ xuất hiện một lần trong toàn bộ chuyến đi, kể cả ở các ngày khác nhau.
      Dùng cùng tên có dấu/không dấu, cùng mã VL hoặc đổi cách viết địa chỉ
      vẫn là cùng một địa điểm. Hai chi nhánh khác nhau cần địa chỉ riêng.
    - Có thể dùng lại nơi lưu trú, nơi xuất phát, nơi trở về và điểm
      trung chuyển khi cần.
    - Mỗi bữa ghi rõ "Ăn sáng", "Ăn trưa", "Ăn tối" hoặc "Ăn nhẹ" trong activity.
      Với quán cà phê, ghi rõ hoạt động cà phê. Ưu tiên quán đúng loại và
      gần điểm tham quan liền trước hoặc liền sau. Khi thiếu quán đáng tin,
      ghi "Chưa xác định địa điểm" để backend tìm quanh tuyến.
      Với bữa chính, chỉ đề xuất quán phục vụ ăn uống và phù hợp khung giờ.
      Bữa sáng ưu tiên quán có món hoặc dịch vụ bữa sáng rõ ràng, không suy ra
      từ tên quán BBQ, quán nhậu, lẩu hoặc nướng.
      Chỉ dùng tên khách sạn hoặc khu lưu trú khi hoạt động là lưu trú.
      Nếu nhà hàng trong khách sạn có tên riêng, ghi tên nhà hàng cụ thể.
      Dùng mô tả bữa ăn chung khi chưa xác định quán. Chỉ ghi địa chỉ, thực đơn
      và mã VL khi có thông tin về quán cụ thể.
    - Ưu tiên các địa điểm gần nhau.
    - Dành thời gian nghỉ sau chuyến đi dài.
    - Không bỏ qua các bữa ăn chính.
    - Không sắp xếp lịch trình quá dày đặc.
    - Bố trí thời gian dự phòng khi di chuyển.
    - Ưu tiên hoạt động phù hợp với sở thích.

17. KIỂM SOÁT CHI PHÍ:
    - Tính chi phí cho toàn bộ đoàn.
    - Tính đầy đủ chi phí đi và về.
    - Không tính trùng chi phí khách sạn.
    - Không bỏ sót chi phí bắt buộc.
    - Không tự đặt chi phí bằng 0
      khi chưa xác định được giá.
    - Nếu không thể ước tính, trả về null.

18. Không để trống ngày nào. Thời gian và chi phí chưa xác minh chỉ là tham khảo.

19. GỢI Ý TỐI ƯU KINH PHÍ:
    - Trả thêm budget_suggestions trong JSON,
      tối đa 5 gợi ý định tính phù hợp với điểm đến,
      số người, số ngày, ngân sách, phương tiện,
      sở thích và các chi phí trong lịch trình vừa tạo.
    - Ưu tiên phương án tự nguyện khi vượt ngân sách.
    - Không bỏ bữa chính, đêm lưu trú bắt buộc,
      phương tiện đã chọn hoặc địa điểm chính.
    - Chỉ nêu lựa chọn phương tiện khác như một
      phương án để người dùng cân nhắc.
    - Không khẳng định địa điểm miễn phí,
      không tạo giá dịch vụ, số tiền tiết kiệm
      hoặc mức giá đã xác minh.
    - Chỉ trả category, description, reason;
      backend tự tính giá thay thế nếu có khung giá
      tham khảo phù hợp. Không thêm trường tiền tệ.
    - Nếu không có đề xuất phù hợp, trả mảng rỗng.

CHỈ TRẢ VỀ JSON HỢP LỆ.
KHÔNG MARKDOWN, KHÔNG GIẢI THÍCH.

CẤU TRÚC JSON:

{{
    "destination": "{trip.destination}",
    "budget_suggestions": [
        {{
            "category": "food",
            "description": "Ưu tiên quán ăn địa phương phù hợp ngân sách",
            "reason": "Giữ nguyên các bữa chính và cân nhắc lựa chọn phù hợp sở thích"
        }}
    ],
    "days": [
        {{
            "day": 1,
            "activities": [
                {{
                    "time": "08:00",
                    "duration_minutes": 90,
                    "travel_minutes": 0,
                    "journey_leg": null,
                    "location": "Tên địa điểm",
                    "location_id": "VL-123",
                    "role": "sightseeing",
                    "address": "Địa chỉ cụ thể",
                    "region": "Tỉnh hoặc thành phố",
                    "activity": "Mô tả hoạt động",
                    "estimated_cost": 100000,
                    "category": "sightseeing",
                    "fixed_time": false,
                    "lat": null,
                    "lng": null
                }}
            ]
        }}
    ]
}}

"""

    model = os.getenv('GEMINI_MODEL', '').strip() or 'auto'

    try:
        response_data = _generate_gemini_content(model, key, prompt)

        raw = (
            response_data['candidates'][0]
            ['content']['parts'][0]['text']
        )

        result = json.loads(raw)

        if (
            not isinstance(result, dict)
            or not isinstance(result.get('days'), list)
            or not result['days']
        ):
            raise ValueError('Thiếu danh sách ngày hợp lệ')

        if len(result['days']) != trip.days:
            raise ValueError(
                f'AI trả về {len(result["days"])} ngày, '
                f'trong khi yêu cầu là {trip.days} ngày.'
            )

        for day in result['days']:
            if (
                not isinstance(day, dict)
                or not isinstance(day.get('activities'), list)
                or not day['activities']
            ):
                raise ValueError(
                    'AI trả về ngày không có hoạt động hợp lệ.'
                )

        budget_suggestions, rejected_suggestions = (
            validate_ai_suggestions(
                result.get('budget_suggestions')
            )
        )
        if rejected_suggestions:
            warnings.append(
                f'Đã bỏ qua {rejected_suggestions} gợi ý tối ưu '
                'có cấu trúc hoặc giá trị không hợp lệ từ Gemini.'
            )

    except HTTPException as error:
        if error.status_code not in (429, 503, 504):
            raise
        warnings.append(
            f'Gemini tạm thời không khả dụng (HTTP {error.status_code}). '
            'Hệ thống lập lịch tham khảo từ danh mục địa điểm và dữ liệu hiện có.'
        )
        return fallback_itinerary(trip, warnings, location_catalog)

    except (KeyError, IndexError, ValueError, TypeError):
        raise HTTPException(
            status_code=502,
            detail='AI trả về dữ liệu lịch trình không hợp lệ. Vui lòng thử lại.'
        )

    return {
        'itinerary': finalize(result, trip, warnings, optimize_timing=True, catalogue=location_catalog),
        'mode': 'ai',
        'budget_suggestions': budget_suggestions,
        'warnings': warnings
    }


def fallback_itinerary(trip, warnings, catalogue=None):
    if catalogue is None:
        catalogue = get_location_catalog(trip.destination, preferences=trip.preferences, limit=60)
    days = [{'activities': []} for _ in range(trip.days)]
    return {'itinerary': finalize({'days': days}, trip, warnings, optimize_timing=True, catalogue=catalogue),
            'mode': 'demo', 'budget_suggestions': [], 'warnings': warnings}


def _transport_leg_kind(transport_activities):
    text = ' '.join(
        (
            str(activity.get('activity') or '') + ' ' +
            str(activity.get('location') or '')
        ).casefold()
        for activity in transport_activities
    )
    one_way_keywords = (
        'một chiều',
        'mot chieu',
        'one way',
        'one-way',
        'chỉ chiều đi',
        'chi chieu di',
    )
    round_trip_keywords = (
        'khứ hồi',
        'khu hoi',
        'quay về',
        'quay ve',
        'trở về',
        'tro ve',
        'về lại',
        've lai',
        'khởi hành về',
        'return trip',
        'round trip',
    )
    if any(keyword in text for keyword in one_way_keywords):
        return 'one_way'
    if any(keyword in text for keyword in round_trip_keywords):
        return 'round_trip'
    return None


def _transport_route_distance(trip, transport_activities, days):
    leg_kind = _transport_leg_kind(transport_activities)
    is_round_trip = leg_kind != 'one_way'

    local_routes = []
    incomplete_local_route = False
    for day in days:
        activities = day.get('activities', [])
        if len(activities) > 1:
            route = day.get('route_summary')
            if (
                isinstance(route, dict)
                and isinstance(route.get('distance_km'), (int, float))
                and route['distance_km'] >= 0
            ):
                local_routes.append(route['distance_km'])
            else:
                incomplete_local_route = True

    departure_coordinates = geocode_location(
        trip.departure,
        trip.destination,
        trip.departure
    )
    destination_coordinates = geocode_location(
        trip.destination,
        trip.destination,
        trip.departure
    )

    valid_coordinates = (
        departure_coordinates
        and destination_coordinates
        and len(departure_coordinates) == 2
        and len(destination_coordinates) == 2
        and all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            for value in (
                *departure_coordinates,
                *destination_coordinates
            )
        )
    )
    if not valid_coordinates:
        return {
            'distance_km': None,
            'basis': None,
            'leg_kind': leg_kind or 'round_trip',
            'incomplete_local_route': incomplete_local_route,
        }

    intercity_distance = None
    basis = None
    if trip.transport in ('driving', 'motorbike', 'taxi'):
        intercity_route = route_summary(
            [
                {'lat': departure_coordinates[0], 'lng': departure_coordinates[1]},
                {'lat': destination_coordinates[0], 'lng': destination_coordinates[1]},
            ],
            'driving'
        )
        if (
            isinstance(intercity_route, dict)
            and isinstance(intercity_route.get('distance_km'), (int, float))
            and intercity_route['distance_km'] >= 0
        ):
            intercity_distance = intercity_route['distance_km']
            basis = 'osrm'

    if intercity_distance is None:
        straight_line = straight_line_distance_km(
            departure_coordinates,
            destination_coordinates
        )
        if straight_line is not None:
            intercity_distance = round(
                straight_line * 1.25,
                1
            )
            basis = 'straight_line_fallback'

    if intercity_distance is None:
        return {
            'distance_km': None,
            'basis': None,
            'leg_kind': leg_kind or 'round_trip',
            'incomplete_local_route': incomplete_local_route,
        }

    if is_round_trip:
        intercity_distance *= 2

    local_distance = sum(local_routes)
    return {
        'distance_km': round(intercity_distance + local_distance, 1),
        'basis': basis,
        'leg_kind': leg_kind or 'round_trip',
        'incomplete_local_route': incomplete_local_route,
    }



def _verify_activity_place(activity, trip, warnings, dining_name_lookup, *, lodging_catalogue=None):
    name = clean_location_name(activity.get('location'))
    location_id = str(activity.get('location_id') or '').strip()
    address = str(activity.get('address') or '').strip()[:200]
    region = str(activity.get('region') or '').strip()[:120]
    category = classify_cost(activity)
    given_role = str(activity.get('role') or '').strip().lower()
    if category == 'other' and given_role in {'food', 'sightseeing'}:
        category = given_role
    if normalize_name(name) in {'', 'chua xac dinh dia diem'}:
        description = f" {normalize_name(activity.get('activity'))} "
        references = [place for place in reference_places(trip.destination, category)
                      if any(f' {normalize_name(alias)} ' in description
                             for alias in [place['name'], *place.get('aliases', [])])]
        if len(references) == 1:
            name = references[0]['name']
    role = 'food' if category == 'food' and not has_explicit_free_or_included_entry(activity) else given_role
    if role not in {'departure', 'destination', 'transit', 'sightseeing', 'accommodation', 'food'}:
        role = {'transport': 'transit', 'other': 'sightseeing'}.get(category, category)

    street = street_address_key(address)
    if category == 'accommodation' and lodging_catalogue is not None:
        names = _visit_names((name,), trip.destination)
        matches = [candidate for candidate in lodging_catalogue if valid_coordinates(candidate)
                   and (location_id and candidate.get('location_id') == location_id
                        or names.intersection(_visit_names((candidate['name'], *candidate.get('aliases', [])), trip.destination)))
                   and not _different_streets(street, street_address_key(candidate.get('address')))]
        if matches:
            return _catalogue_stop(matches[0], trip)
        pending = _catalogue_stop({'name': name, 'category': category}, trip)
        pending['address'] = address or None
        return pending
    verified = find_verified_location_by_id(location_id, trip.destination, category)
    if verified and _different_streets(street, street_address_key(verified.get('address'))):
        verified = None

    if verified:
        result = {
            'coordinates': (verified['latitude'], verified['longitude']),
            'name': verified['name'],
            'location_id': verified['location_id'],
            'address': verified.get('address'),
            'source': verified['source'],
            'source_url': verified.get('source_url'),
            'dining_tags': verified.get('dining_tags') or dining_tags(verified),
            'map_id': verified.get('map_id'),
            'checkin_from': verified.get('checkin_from'),
            'checkout_by': verified.get('checkout_by'),
        }
    else:
        if location_id:
            warnings.append(
                f'Mã địa điểm {location_id} không khớp dữ liệu đã xác minh '
                f'cho {trip.destination}; backend sẽ kiểm tra lại theo tên và địa chỉ.'
            )
        result = {'coordinates': (None, None), 'source': None}
        with api_group(category if category in {'food', 'sightseeing', 'accommodation'} else 'transport'):
            if category == 'food' and role == 'food':
                if _visit_names((name,), trip.destination):
                    result = dining_name_lookup(name, address, region) or result
            elif name and normalize_name(name) != 'chua xac dinh dia diem':
                result = geocode_location_with_source(
                    name, trip.destination, trip.departure, address, region, category, role,
                )

    lat, lng = result['coordinates']
    canonical_name = result.get('name') if category == 'food' or verified or result.get('source_url') else None
    place = {
        'location': canonical_name or name,
        'location_id': result.get('location_id'),
        'address': result.get('address') or (address if category != 'food' else None) or None,
        'region': region or None,
        'category': category,
        'role': role,
        'lat': lat,
        'lng': lng,
        'coordinate_source': result['source'],
        'coordinate_source_url': result.get('source_url'),
        'map_id': result.get('map_id'),
        'dining_tags': result.get('dining_tags') or {},
        'aliases': [name] if name else [],
        'observed_at': result.get('observed_at'),
        'checkin_from': result.get('checkin_from'),
        'checkout_by': result.get('checkout_by'),
        'source_verified': result.get('source_verified', False),
        'street': result.get('street_address') or street_address_key(result.get('address')) or street,
        'name_keys': _visit_names((name, result.get('name')), trip.destination),
        'repeatable': (
            role in {'departure', 'destination', 'transit', 'accommodation'}
            or (given_role == 'return' and category != 'food')
        ),
    }
    return place


def _visit_names(names, destination):
    keys = set()
    for name in names:
        key = normalize_name(clean_location(name, destination))
        if (
            key
            and not is_generic_location(key)
            and key not in {'quan an', 'quan an dia phuong', 'ca phe', 'coffee', 'cafe'}
            and not re.match(r'^(?:quan an|nha hang|quan ca phe|ca phe) (?:gan|tai)(?: |$)', key)
        ):
            keys.add(re.sub(r'^(?:quan |nha hang )', '', key))
    return keys


def _different_streets(first, second):
    if not first or not second or first == second:
        return False
    if first[0].isdigit() and second[0].isdigit():
        return True
    return re.sub(r'^\d+\w*\s+', '', first) != re.sub(r'^\d+\w*\s+', '', second)


def _place_distance(first, second):
    if not first or not second or not valid_coordinates(first) or not valid_coordinates(second):
        return None
    return straight_line_distance_km(
        (first['lat'], first['lng']), (second['lat'], second['lng']),
    )


def _same_visit(first, second):
    first_id, second_id = first['location_id'], second['location_id']
    if first_id and first_id == second_id:
        return True
    if first['map_id'] and first['map_id'] == second['map_id']:
        return True
    # Match the final timing audit before choosing optional visits. Separate
    # map features of a landmark may lie farther apart than the distance cutoff.
    if (first['category'] == second['category'] == 'sightseeing'
            and first.get('location') and first['location'].casefold() == str(second.get('location')).casefold()
            and not is_generic_location(first['location'])):
        return True
    if not first['name_keys'].intersection(second['name_keys']):
        return False
    if _different_streets(first['street'], second['street']):
        return False
    distance = _place_distance(first, second)
    if first['category'] == second['category'] == 'food':
        same_address = bool(first['street'] and first['street'] == second['street'])
        return distance is None or distance <= (0.075 if same_address else 0.035)
    return distance is None or distance <= 0.03


def _is_visit(place):
    return (
        place['category'] in {'food', 'sightseeing'}
        and not place['repeatable']
        and bool(place['name_keys'] or place['location_id'] or place['map_id'])
    )


def _cafe_name(name):
    return bool(re.search(r'\b(?:ca phe|cafe|coffee)\b', normalize_name(name)))


def _replacement_activity(activity, category):
    if category == 'food':
        meal = meal_type_for_activity(activity)
        if meal not in {'breakfast', 'lunch', 'dinner'} and _cafe_name(
            f"{activity.get('activity')} {activity.get('location')}"
        ):
            return 'Cà phê và ăn nhẹ'
        return {
            'breakfast': 'Ăn sáng',
            'lunch': 'Ăn trưa',
            'dinner': 'Ăn tối',
            'snack': 'Ăn nhẹ',
        }.get(meal, 'Ăn uống')
    return 'Tham quan'


def _sightseeing_kind(text):
    normalized = normalize_name(text)
    for kind, pattern in (
        ('museum', r'bao tang|museum'),
        ('amusement', r'khu vui choi|cong vien giai tri|theme park|vinwonders|zoo|aquarium'),
        ('historical', r'di tich|di san|hoang cung|lang tam|nha co|thanh co|historic'),
        ('beach', r'bai bien|tam bien|beach'),
        ('nature', r'sinh thai|vuon quoc gia|khu bao ton|nature reserve|national park'),
        ('religious', r'chua|thien vien|nha tho|tu vien|thanh duong|place of worship'),
        ('market', r'cho|mua sam|trung tam thuong mai|marketplace|mall'),
        ('park', r'cong vien|ho nuoc|vuon hoa|park|garden|lake'),
    ):
        if re.search(rf'\b(?:{pattern})\b', normalized):
            return kind
    return None


def _replacement_travel(previous, following, transport, use_osrm):
    distance = _place_distance(previous, following)
    if distance is None:
        return None
    if distance == 0:
        return 0
    if use_osrm and transport == 'driving':
        route = route_summary([previous, following], transport)
        if route and route.get('duration_minutes') is not None:
            return route['duration_minutes']
    return estimate_transfer(previous, following, transport)['duration_minutes']


def _travel_window(previous, following):
    _, previous_activity, _ = previous
    _, following_activity, _ = following
    previous_end = to_minutes(previous_activity.get('time')) + safe_int(
        previous_activity.get('duration_minutes'), default=activity_duration(previous_activity),
        minimum=15, maximum=1440,
    )
    return max(0, to_minutes(following_activity.get('time')) - previous_end)



def _is_dining_stop(activity, place):
    return (
        place['category'] == 'food'
        and not place['repeatable']
        and not has_explicit_free_or_included_entry(activity)
    )


def _has_verified_venue(place):
    return bool(
        place['coordinate_source'] and valid_coordinates(place) and _is_visit(place)
        and (place['category'] != 'food' or (
            dining_venue_type(place, verified_catalogue=bool(place['location_id'])) and has_dining_identity(place)
        ))
    )


_DISH_PATTERNS = {
    'phở': r'\b(?:phở|pho (?:bo|ga|tai|nam|dac biet))\b',
    'bún bò': r'\bbun bo\b', 'bún': r'\bbun\b', 'bún chả cá': r'\bbun cha ca\b',
    'bánh mì': r'\b(?:banh mi|sandwich)\b', 'bánh mì xíu mại': r'\bbanh mi xiu mai\b',
    'bánh căn': r'\bbanh can\b', 'bánh cuốn': r'\bbanh cuon\b', 'bánh khọt': r'\bbanh khot\b',
    'hủ tiếu': r'\bhu ti(?:e)?u\b', 'mì Quảng': r'\bm[iy] quang\b', 'cao lầu': r'\bcao lau\b',
    'xôi': r'\bxoi\b', 'cháo': r'\bchao\b', 'cơm': r'\b(?:com|rice)\b',
    'cơm hến': r'\bcom hen\b', 'cơm gà': r'\bcom ga\b', 'cơm cháy': r'\bcom chay\b',
    'nem nướng': r'\bnem nuong\b', 'lẩu': r'\b(?:lau|hot ?pot)\b',
    'lẩu gà lá é': r'\blau ga la e\b',
    'hải sản': r'\b(?:hai san|seafood)\b', 'thịt dê': r'\b(?:thit de|de nui)\b',
    'bánh xèo': r'\bbanh xeo\b', 'nướng': r'\b(?:nuong|b ?b ?q|barbecue|grill)\b',
    'bánh Huế': r'\bbanh (?:beo|nam|bot loc|ram it)\b',
}
_BREAKFAST_DISHES = {'phở', 'bún bò', 'bún', 'bún chả cá', 'bánh mì', 'bánh mì xíu mại', 'bánh căn', 'bánh cuốn',
                    'bánh khọt', 'hủ tiếu', 'mì Quảng', 'xôi', 'cháo'}


def _venue_dishes(candidate):
    tags = candidate.get('dining_tags') or candidate
    name = unicodedata.normalize('NFC', str(candidate.get('name') or candidate.get('location') or '')).casefold()
    cuisine = str(tags.get('cuisine') or '')
    label = normalize_name(f'{name} {cuisine}')
    dishes = {dish for dish, pattern in _DISH_PATTERNS.items() if dish != 'phở' and re.search(pattern, label)}
    if re.search(_DISH_PATTERNS['phở'], name) or 'pho' in {normalize_name(item) for item in cuisine.split(';')}:
        dishes.add('phở')
    # Cao lầu is a noodle dish, whereas cơm cháy is different from vegetarian rice.
    if 'cao lầu' in dishes and not re.search(r'\blau\b', re.sub(r'\bcao lau\b', '', label)):
        dishes.discard('lẩu')
    if 'cơm cháy' in dishes and not re.search(r'\bcơm cháy\b', f'{name} {cuisine.casefold()}'):
        dishes.discard('cơm cháy')
    if dishes.intersection({'bún bò', 'bún chả cá'}):
        dishes.discard('bún')
    if dishes.intersection({'cơm hến', 'cơm gà', 'cơm cháy'}):
        dishes.discard('cơm')
    return dishes


def _dining_preferences(candidate, description, opening=None, *, strict=False):
    """Score the evidence for the requested meal. None means unsuitable."""
    venue_type = dining_venue_type(candidate, verified_catalogue=bool(candidate.get('location_id')))
    if not venue_type or not has_dining_identity(candidate):
        return None
    tags = candidate.get('dining_tags') or candidate
    meal = meal_type_for_activity({'activity': description})
    cafe = _cafe_name(description)
    served = str(tags.get(meal) or '').lower()
    if served == 'no' or str(tags.get('food') or '').lower() == 'no':
        if not cafe or served == 'no':
            return None
    if (cafe and venue_type != 'cafe') or (not cafe and venue_type == 'cafe' and served != 'yes'):
        return None
    if served == 'yes':
        return 0

    food = normalize_name(f"{candidate.get('name') or candidate.get('location')} {tags.get('cuisine') or ''}")
    dishes = _venue_dishes(candidate)
    breakfast = dishes.intersection(_BREAKFAST_DISHES) or re.search(r'\b(?:diem tam|breakfast)\b', food)
    main_meal = re.search(
        r'\b(?:com|lau|nuong|hai san|quan an|nha hang|restaurant|vietnamese|barbecue|rice|seafood)\b', food,
    )
    if meal == 'breakfast':
        if dishes.intersection({'lẩu', 'nướng'}) or re.search(r'\b(?:barbeque|nhau|dzo|pub)\b', food):
            return None
        if breakfast:
            return 1
        # Opening hours alone establish availability, not breakfast service.
        return 3 if not strict and venue_type == 'food_catalogue' and not tags.get('amenity') else None
    if meal in {'lunch', 'dinner'}:
        choices = {'cơm', 'cơm hến', 'cơm gà', 'cơm cháy'} if meal == 'lunch' else {'lẩu', 'nướng', 'nem nướng', 'hải sản'}
        if dishes.intersection(choices):
            return 0
        if main_meal:
            return 1
        return 3 if breakfast else 2
    return 1


def _preferred_diet(trip):
    preferences = ' '.join(normalize_name(item) for item in getattr(trip, 'preferences', []))
    if re.search(r'\b(?:vegan|thuan chay)\b', preferences):
        return 'vegan'
    if re.search(r'\b(?:vegetarian|an chay|mon chay)\b', preferences):
        return 'vegetarian'
    return None


def _matches_diet(candidate, trip):
    diet = _preferred_diet(trip)
    if not diet:
        return True
    tags = candidate.get('dining_tags') or candidate
    status = str(tags.get(f'diet:{diet}') or '').lower()
    if status:
        return status in {'yes', 'only'}
    name = unicodedata.normalize('NFC', str(candidate.get('name') or candidate.get('location') or ''))
    # Bare ASCII "com chay" can be either vegetarian rice or crispy rice.
    name = re.sub(r'(?i)\b(?:cơm cháy|com chay)\b', '', name)
    label = normalize_name(f"{name} {tags.get('cuisine') or ''}")
    pattern = r'\b(?:vegan|thuan chay)\b' if diet == 'vegan' else r'\b(?:vegetarian|vegan|chay)\b'
    return bool(re.search(pattern, label))


def _venue_cuisine(candidate):
    tags = candidate.get('dining_tags') or candidate
    return _venue_dishes(candidate) or {
        value for item in str(tags.get('cuisine') or '').split(';')
        if (value := normalize_name(item)) and value not in {'vietnamese', 'asian', 'local', 'regional'}
    }


def _dining_opening(activity, candidate):
    tags = candidate.get('dining_tags') or candidate
    return _hours_fit(
        tags.get('opening_hours'), to_minutes(activity.get('time')),
        safe_int(activity.get('duration_minutes'), default=activity_duration(activity), minimum=15),
        local_date=activity.get('_trip_local_date'),
    )


def _dining_fits_slot(activity, place, trip, *, strict=False):
    if not _has_verified_venue(place) or not _matches_diet(place, trip):
        return False
    opening = _dining_opening(activity, place)
    return opening is not False and _dining_preferences(
        place, _replacement_activity(activity, 'food'), opening, strict=strict,
    ) is not None


def _meal_route_anchors(ordered, index, lodging=None):
    def closest(entries):
        return next((
            place for _, _, place in entries
            if place['category'] != 'food'
            and place['role'] not in {'departure', 'transit', 'return'}
            and place['coordinate_source'] and valid_coordinates(place)
        ), None)

    previous = closest(reversed(ordered[:index]))
    following = closest(ordered[index + 1:])
    if not previous and lodging and meal_type_for_activity(ordered[index][1]) == 'lunch':
        previous = lodging
    if meal_type_for_activity(ordered[index][1]) == 'breakfast' and lodging and (
        not previous or previous['category'] != 'transport'
    ):
        previous = lodging
    # After the last visit, consider meals along the way back to lodging.
    if not following and lodging and meal_type_for_activity(ordered[index][1]) in {'lunch', 'dinner'}:
        following = lodging
    return previous or (lodging if not following else None), following


def _dining_search_pools(days, trip, catalogue):
    """Share at most one nearby and one widened Overpass search per trip."""
    points = []
    for day in days:
        ordered = sorted(day, key=lambda item: to_minutes(item[1].get('time')))
        for index, (_, activity, place) in enumerate(ordered):
            if _is_dining_stop(activity, place):
                points.extend(point for point in _meal_route_anchors(ordered, index) if point)
                if _has_verified_venue(place):
                    points.append(place)
    if not points:
        points = [item for item in catalogue if valid_coordinates(item)]

    anchors = points[:1]
    for _ in range(2):
        if not anchors:
            break
        point = max(points, key=lambda candidate: min(_place_distance(candidate, a) for a in anchors))
        if min(_place_distance(point, a) for a in anchors) < 0.75:
            break
        anchors.append(point)
    if not anchors:
        lat, lng = find_verified_location(trip.destination, trip.destination)
        if not valid_coordinates({'lat': lat, 'lng': lng}):
            lat, lng = geocode_city(trip.destination)
        if valid_coordinates({'lat': lat, 'lng': lng}):
            anchors.append({'lat': lat, 'lng': lng})

    caches = {}

    def pools(*, cached_only=False):
        if not anchors:
            return
        first, *others = anchors
        for radius in (1300, 3200):
            if radius not in caches:
                if cached_only:
                    return
                caches[radius] = find_nearby_restaurants(
                    first['lat'], first['lng'], radius, venue_type='dining',
                    destination=trip.destination,
                    anchors=tuple((point['lat'], point['lng']) for point in others),
                )
            candidates = caches[radius]
            if candidates is None:
                return
            yield candidates

    return pools


def _replacement_options(candidates, current, previous, following, original, occupied,
                         trip, budget_level, allowance, description, from_map=False,
                         preferred_anchors=(), allow_meal_buffer=False, used_cuisines=(), strict=False):
    _, activity, place = current
    category = place['category']
    meal = meal_type_for_activity({'activity': description})
    start = to_minutes(activity.get('time'))
    duration = safe_int(
        activity.get('duration_minutes'), default=activity_duration(activity),
        minimum=15, maximum=1440,
    )
    if start + duration > 1320:
        return
    specialties = dining_specialties(trip.destination) if category == 'food' and strict else set()

    sight_kind = None
    if category == 'sightseeing':
        # The catalogue does not guarantee an equivalent ticket or reservation.
        details = normalize_name(activity.get('activity'))
        if re.search(r'\b(?:dat truoc|da dat|lich hen|bieu dien|di thuyen|cap treo|leo nui)\b', details):
            return
        sight_kind = _sightseeing_kind(f"{place['location']} {details}")

    for candidate in candidates:
        name = str(candidate.get('name') or '').strip()
        if not name:
            continue
        if from_map:
            if not dining_result_matches_destination(candidate, trip.destination):
                continue
        elif (
            candidate.get('category') != category
            or not result_matches_destination({'address': candidate.get('destination')}, trip.destination)
        ):
            continue

        opening = _dining_opening(activity, candidate)
        if opening is False:
            continue
        meal_preference = _dining_preferences(candidate, description, opening, strict=strict) if category == 'food' else 0
        if meal_preference is None or (category == 'food' and not _matches_diet(candidate, trip)):
            continue

        if category == 'sightseeing':
            if sight_kind and _sightseeing_kind(name) != sight_kind:
                continue
            cost = estimate_sightseeing_cost(
                {'location': name, 'activity': description}, trip.people, budget_level,
                destination=trip.destination,
            )
        else:
            cost = (
                estimate_food_cost(meal, trip.people, budget_level, destination=trip.destination)
                if meal else None
            )
        if cost is not None and cost > allowance:
            continue

        replacement = {
            **place,
            'location': name,
            'location_id': candidate.get('location_id'),
            'address': candidate.get('address'),
            'region': trip.destination,
            'lat': candidate.get('lat'),
            'lng': candidate.get('lng'),
            'coordinate_source': candidate.get('source'),
            'coordinate_source_url': candidate.get('coordinate_url') or candidate.get('source_url'),
            'map_id': candidate.get('map_id'),
            'street': candidate.get('street_address') or street_address_key(candidate.get('address')),
            'name_keys': _visit_names((name, *candidate.get('aliases', []), (candidate.get('dining_tags') or candidate).get('official_name')), trip.destination),
            'dining_tags': candidate.get('dining_tags') or dining_tags(candidate),
            'observed_at': candidate.get('observed_at'),
            'source_verified': from_map or candidate.get('source_verified', False),
        }
        if (
            not replacement['coordinate_source'] or not valid_coordinates(replacement)
            or not _is_visit(replacement)
            or any(_same_visit(replacement, other) for other in occupied)
        ):
            continue
        route = []
        for left, right, origin, target in (
            (previous, current, previous[2] if previous else None, replacement),
            (current, following, replacement, following[2] if following else None),
        ):
            minutes = _replacement_travel(origin, target, trip.transport, use_osrm=False)
            if minutes is not None:
                window = _travel_window(left, right)
                if allow_meal_buffer:
                    # The original draft sometimes has no usable leg or is
                    # already overlapping. Allow its small planned travel buffer.
                    window = max(window, min(20, safe_int(right[1].get('travel_minutes'), default=15)))
                route.append((origin, target, window, minutes))
            else:
                route.append(None)
        if not any(route):
            distance = _place_distance(original, replacement)
            if distance is not None and distance > (3.5 if category == 'food' else 3):
                continue
        else:
            distance = sum(leg[3] for leg in route if leg)
        if any(leg and leg[3] > leg[2] for leg in route):
            continue

        if category == 'food':
            nearby = [anchor for anchor in preferred_anchors if anchor]
            if not nearby:
                nearby = [entry[2] for entry in (previous, following) if entry and valid_coordinates(entry[2])]
            distances = [_place_distance(anchor, replacement) for anchor in nearby]
            if distances and min(distances) > 3.5:
                continue
            if distances:
                distance = sum(distances) - (_place_distance(*nearby) or 0) if len(nearby) == 2 else distances[0]

        if category == 'food':
            # Compare suitability and source detail against the route detour.
            # The allowance above is a regional estimate, not a menu quote.
            uncertainty = (0.25 if opening is None else 0) + (0.2 if not candidate.get('address') else 0)
            cuisine = _venue_cuisine(candidate)
            repeat_penalty = 0.8 if cuisine.intersection(used_cuisines) else 0
            local_bonus = 0.4 if cuisine.intersection(specialties) else 0
            rank = (
                cost is None,
                meal_preference * 0.8 + (distance or 0) + uncertainty + repeat_penalty - local_bonus,
                name.casefold(),
            )
        else:
            rank = (cost is None, opening is None, distance or 0, name.casefold())
        yield rank, replacement, route, cost, opening


def _find_replacement(current, previous, following, original, occupied, catalog,
                      trip, budget_level, allowance, description, *,
                      preferred_anchors=(), map_pools=None, confirm_route=True, used_cuisines=(), strict=False):
    def choose(candidates, from_map=False):
        options = _replacement_options(
            candidates, current, previous, following, original, occupied,
            trip, budget_level, allowance, description, from_map=from_map,
            preferred_anchors=preferred_anchors,
            allow_meal_buffer=not confirm_route, used_cuisines=used_cuisines, strict=strict,
        )
        for _, replacement, route, cost, opening in sorted(options, key=lambda item: item[0])[:3]:
            if not confirm_route or all(
                not leg or _replacement_travel(leg[0], leg[1], trip.transport, use_osrm=True) <= leg[2]
                for leg in route
            ):
                return replacement, cost, opening
        return None

    replacement = choose(catalog)
    if replacement:
        return replacement
    if map_pools:
        for candidates in map_pools():
            replacement = choose(candidates, from_map=True)
            if replacement:
                return replacement
    return None


def _reuse_verified_dining(seen_dining, day_number, current, previous, following,
                           trip, budget_level, allowance, description, preferred_anchors, *, strict=False):
    used_today = [place for day, place in seen_dining if day == day_number]
    # A same-day repeat remains a suggestion only, unless the available
    # opening hours explicitly cover this slot.
    start = to_minutes(current[1].get('time'))
    duration = safe_int(current[1].get('duration_minutes'), default=activity_duration(current[1]), minimum=15)
    candidates = []
    for _, place in seen_dining:
        candidate = {
            **place,
            **place.get('dining_tags', {}),
            'name': place['location'],
            'destination': trip.destination,
            'source': place['coordinate_source'],
            'source_url': place.get('coordinate_source_url'),
            'street_address': place['street'],
        }
        if (
            any(_same_visit(place, stop) for stop in used_today)
            and _hours_fit(candidate.get('opening_hours'), start, duration) is not True
        ):
            continue
        candidates.append(candidate)
    return _find_replacement(
        current, previous, following, None, (), candidates, trip, budget_level, allowance,
        description, preferred_anchors=preferred_anchors, confirm_route=False, strict=strict,
    )


def _assign_itinerary_venues(days, trip, budget_level, warnings, *, optimize_timing=False, strict_dining=False):
    occupied = [
        place for day in days for _, _, place in day
        if _has_verified_venue(place) or (place['category'] != 'food' and _is_visit(place))
    ]
    if strict_dining:
        occupied = [place for day in days for _, activity, place in day
                    if (_is_dining_stop(activity, place) and _dining_fits_slot(activity, place, trip, strict=True))
                    or (place['category'] != 'food' and _is_visit(place))]
    budget = trip.budget / (1 + PRICE_RANGES[budget_level]['reserve'])
    pending_cost = sum(safe_int(activity.get('estimated_cost')) for day in days for _, activity, _ in day)
    catalogues = {}
    seen = []
    seen_dining = [
        (day_number, place)
        for day_number, day in enumerate(days, 1)
        for _, activity, place in day
        if _is_dining_stop(activity, place) and _has_verified_venue(place)
    ]
    map_pools = None
    used_cuisines = set()
    lodging = None

    for day_number, day in enumerate(days, 1):
        ordered = sorted(day, key=lambda item: to_minutes(item[1].get('time')))
        original_previous = {
            item[0]: ordered[index - 1][0] if index else None
            for index, item in enumerate(ordered)
        }
        changed = set()
        kept = []
        for index, current in enumerate(ordered):
            source_index, activity, place = current
            if optimize_timing:
                activity['_trip_local_date'] = local_trip_date(trip, day_number)
            is_dining = _is_dining_stop(activity, place)
            needs_venue = is_dining and not _dining_fits_slot(activity, place, trip, strict=strict_dining)
            is_visit = _is_visit(place) and (place['category'] != 'food' or is_dining)
            duplicate = next((entry for entry in seen if _same_visit(place, entry[2])), None) if is_visit else None
            preferred_anchors = _meal_route_anchors(ordered, index, lodging if strict_dining else None) if is_dining else ()
            if strict_dining and is_dining and not needs_venue:
                distances = [_place_distance(anchor, place) for anchor in preferred_anchors if anchor]
                needs_venue = bool(distances and min(distances) > 3.5)
            diversify = (strict_dining and is_dining and not needs_venue and not duplicate
                         and bool(_venue_cuisine(place).intersection(used_cuisines)))
            needs_sight = (optimize_timing and place['category'] == 'sightseeing' and not valid_coordinates(place)
                           and not activity.get('fixed_time')
                           and _sightseeing_kind(f"{place['location']} {activity.get('activity', '')}") is not None)
            if not duplicate and not needs_venue and not needs_sight and not diversify:
                kept.append(current)
                if is_visit:
                    seen.append(current)
                if is_dining:
                    used_cuisines.update(_venue_cuisine(place))
                if is_dining and not optimize_timing and _dining_opening(activity, place) is None:
                    warnings.append(
                        f'Ngày {day_number}: Cần xác nhận giờ mở cửa của {place["location"]}.'
                    )
                continue

            old_cost = safe_int(activity.get('estimated_cost'))
            pending_cost -= old_cost
            place_name = place['location']
            category = place['category']
            if (
                duplicate and any(entry is duplicate for entry in kept)
                and to_minutes(duplicate[1].get('time')) == to_minutes(activity.get('time'))
                and normalize_name(duplicate[1].get('activity')) == normalize_name(activity.get('activity'))
            ):
                warnings.append(f'Ngày {day_number}: Đã bỏ mục lặp cùng giờ tại {place_name}.')
                continue

            if category not in catalogues:
                catalogues[category] = get_location_catalog(trip.destination, category=category, limit=60)
                # A timing-only pass must not silently book a new dining venue.
                if optimize_timing and (category != 'food' or strict_dining):
                    catalogues[category] = [*catalogues[category], *reference_places(trip.destination, category)]
            description = _replacement_activity(activity, category)
            previous = kept[-1] if kept else None
            following = ordered[index + 1] if index + 1 < len(ordered) else None
            allowance = max(old_cost, budget - pending_cost)
            meal = meal_type_for_activity({'activity': description})
            if needs_venue and meal:
                # This meal already needs a reference estimate even if its
                # venue remains unset. Other draft prices shouldn't block it.
                reference = estimate_food_cost(meal, trip.people, budget_level, destination=trip.destination)
                if reference is not None:
                    allowance = max(allowance, reference)

            def dining_pools():
                nonlocal map_pools
                with api_group('food'):
                    if map_pools is None:
                        map_pools = _dining_search_pools(days, trip, catalogues['food'])
                    yield from map_pools(cached_only=bool(activity.get('_local_meal_lookup') and trip.days == 1))

            use_map = is_dining and (
                not activity.get('_local_meal_lookup') or (strict_dining and (trip.days > 1 or map_pools is not None))
            ) and not diversify
            candidates = catalogues[category]
            if diversify:
                candidates = [candidate for candidate in candidates if (dishes := _venue_cuisine(candidate))
                              and dishes.isdisjoint(used_cuisines)]
            alternative = _find_replacement(
                current, previous, following, duplicate[2] if duplicate else None,
                occupied, candidates, trip, budget_level, allowance, description,
                preferred_anchors=preferred_anchors,
                map_pools=dining_pools if use_map else None,
                confirm_route=not needs_venue and not optimize_timing, used_cuisines=used_cuisines, strict=strict_dining,
            )
            if diversify and not alternative:
                kept.append(current)
                seen.append(current)
                pending_cost += old_cost
                if not optimize_timing and _dining_opening(activity, place) is None:
                    warnings.append(f'Ngày {day_number}: Cần xác nhận giờ mở cửa của {place["location"]}.')
                continue
            reused = False
            if is_dining and not alternative:
                alternative = _reuse_verified_dining(
                    seen_dining, day_number, current, previous, following,
                    trip, budget_level, allowance, description, preferred_anchors, strict=strict_dining,
                )
                reused = alternative is not None
            # Try one earlier flexible lunch before a distant afternoon visit.
            # No extra map search. The scheduler still checks both transfers.
            if (not alternative and needs_venue and strict_dining and optimize_timing
                    and meal == 'lunch' and following and following[2]['category'] == 'sightseeing'
                    and to_minutes(activity.get('time')) == 750 and not activity.get('fixed_time')
                    and not re.search(r'\b(?:dat truoc|da dat|lich hen)\b', normalize_name(activity.get('activity')))):
                earlier = (source_index, dict(activity, time='11:30'), place)
                alternative = _find_replacement(
                    earlier, previous, following, None, occupied, candidates, trip, budget_level,
                    allowance, description, preferred_anchors=preferred_anchors, confirm_route=False,
                    used_cuisines=used_cuisines, strict=True)
                if not alternative:
                    alternative = _reuse_verified_dining(
                        seen_dining, day_number, earlier, previous, following,
                        trip, budget_level, allowance, description, preferred_anchors, strict=True)
                    reused = alternative is not None
                if alternative:
                    activity = earlier[1]
            if alternative:
                replacement, cost, opening = alternative
                pending_cost += cost or 0
                new_activity = {
                    **activity, 'location': replacement['location'], 'activity': description,
                    'category': category, 'estimated_cost': None,
                }
                changed.add(source_index)
                current = (source_index, new_activity, replacement)
                kept.append(current)
                if not reused:
                    seen.append(current)
                    occupied.append(replacement)
                if is_dining:
                    seen_dining.append((day_number, replacement))
                    used_cuisines.update(_venue_cuisine(replacement))
                if reused:
                    reason = 'Chưa có quán khác phù hợp; dùng lại quán đã xác minh'
                elif duplicate:
                    reason = f'{place_name} đã xuất hiện trong chuyến đi. Đã đổi sang'
                elif is_dining:
                    reason = 'Đã xác định quán cho bữa ăn'
                else:
                    reason = f'Đã thay {place_name} bằng điểm cùng loại có tọa độ đối chiếu'
                warnings.append(
                    f'Ngày {day_number}: {reason} {replacement["location"]}.'
                    + (' Cần xác nhận giờ mở cửa.' if is_dining and opening is None else '')
                )
                continue

            if needs_sight and not duplicate:
                kept.append(current)
                pending_cost += old_cost
                continue
            reason = (
                f'{place_name} bị lặp và chưa tìm được quán thay thế phù hợp.'
                if duplicate else 'Chưa tìm được quán ăn phù hợp.'
            )
            if category != 'food':
                reason = f'{place_name} bị lặp. Đã bỏ lượt tham quan lặp vì thiếu điểm thay thế phù hợp.'
            warnings.append(f'Ngày {day_number}: {reason}' + (
                ' Giữ khung giờ ăn, chưa xác định quán.' if category == 'food' else ''
            ))
            if category == 'food':
                unspecified = 'Chưa xác định địa điểm'
                placeholder = {
                    **place, 'location': unspecified, 'location_id': None, 'address': None,
                    'region': None, 'lat': None, 'lng': None, 'coordinate_source': None,
                    'coordinate_source_url': None, 'dining_tags': {}, 'map_id': None,
                    'street': '', 'name_keys': set(), 'observed_at': None, 'source_verified': False,
                }
                changed.add(source_index)
                kept.append((source_index, {
                    **activity, 'location': unspecified, 'activity': description,
                    'category': category, 'estimated_cost': None if duplicate else activity.get('estimated_cost'),
                }, placeholder))
                if meal and (duplicate or not old_cost):
                    pending_cost += estimate_food_cost(
                        meal, trip.people, budget_level, destination=trip.destination,
                    ) or 0
                else:
                    pending_cost += old_cost

        # Recalculate only changed legs, using the final neighbors after
        # any further replacements or removals in the same day.
        for index, (source_index, activity, place) in enumerate(kept):
            if index == 0:
                if source_index in changed or original_previous[source_index] is not None:
                    activity['travel_minutes'] = 0
                continue
            previous_index, _, previous_place = kept[index - 1]
            if (
                source_index in changed or previous_index in changed
                or original_previous[source_index] != previous_index
            ):
                minutes = _replacement_travel(
                    previous_place, place, trip.transport, use_osrm=not optimize_timing,
                )
                activity['travel_minutes'] = minutes

        day[:] = sorted(kept, key=lambda entry: entry[0])
        if strict_dining:
            for _, activity, place in sorted(kept, key=lambda entry: to_minutes(entry[1].get('time'))):
                if place['category'] == 'accommodation':
                    if _accommodation_transition(activity, 'checkout'):
                        lodging = None
                    elif valid_coordinates(place):
                        lodging = place


def _intercity_direction(activity, trip):
    if classify_cost(activity) != 'transport':
        return None
    direction = str(activity.get('journey_leg') or '').strip().lower()
    if direction in {'outbound', 'return'}:
        return direction
    description = normalize_name(activity.get('activity'))
    if re.search(r'\b(?:tro ve|quay ve|khoi hanh ve|ve lai|chieu ve|return trip|ve den)\b', description):
        return 'return'
    role = str(activity.get('role') or '').lower()
    name = normalize_name(activity.get('location'))
    start = normalize_name(trip.departure)
    target = normalize_name(trip.destination)
    if start and target and re.search(rf'\b{re.escape(start)}\b', name) and re.search(rf'\b{re.escape(target)}\b', name):
        return 'return' if name.index(target) < name.index(start) else 'outbound'
    if start and re.search(rf'\bve {re.escape(start)}\b', description):
        return 'return'
    if role == 'departure' or re.search(r'\b(?:lien tinh|chieu di|khu hoi|outbound)\b', description):
        return 'outbound'
    return None


def _intercity_plan(days, trip, warnings, *, prefer_daytime_return=False):
    if not days or destination_aliases(trip.departure).intersection(destination_aliases(trip.destination)):
        return None
    matches = {}
    removals = []
    transport_entries = [
        raw for day in days for _, raw, _ in day if classify_cost(raw) == 'transport'
    ]
    for day_index, day in enumerate(days):
        for item in day:
            direction = _intercity_direction(item[1], trip)
            if direction:
                previous = matches.get(direction)
                if previous is None or (
                    item[1].get('journey_leg') == direction and previous[1].get('journey_leg') != direction
                ):
                    matches[direction] = item
                removals.append((day_index, item))
    if trip.transport in {'walking', 'bicycling'} and not matches:
        warnings.append(
            'Phương tiện hiện tại chỉ được dùng để lập khung giờ tại điểm đến. '
            'Chặng giữa hai địa phương chưa có phương án đủ dữ liệu.'
        )
        return None

    def endpoint(name):
        try:
            coordinates = geocode_location(name, trip.destination, trip.departure)
        except requests.RequestException:
            coordinates = None
        point = dict(zip(('lat', 'lng'), coordinates or (None, None)))
        return point if valid_coordinates(point) else {'lat': None, 'lng': None}

    with api_group('transport'):
        origin, target = endpoint(trip.departure), endpoint(trip.destination)
        round_trip = _transport_leg_kind(transport_entries) != 'one_way' or 'return' in matches
        legs = intercity_routes(origin, target, trip.transport, round_trip, route_summary)

    directions = ('outbound', 'return') if round_trip else ('outbound',)
    plan = {'legs': {}, 'round_trip': round_trip, 'unresolved': [], 'target': target}
    for direction, leg in zip(directions, legs):
        outbound = direction == 'outbound'
        draft = matches.get(direction)
        raw = draft[1] if draft else {}
        if leg is None:
            duration = safe_int(raw.get('duration_minutes'))
            if duration <= 0:
                warnings.append(
                    f'Chưa xác định được giờ khởi hành và giờ đến của chặng {"đi" if outbound else "về"}. '
                    'Lịch tại điểm đến là dự kiến, cần đối chiếu với thời gian di chuyển liên tỉnh.'
                )
                plan['unresolved'].append(direction)
                continue
            leg = {'duration_minutes': duration, 'distance_km': None, 'source': 'draft_estimate'}
        if leg['source'] != 'osrm':
            warnings.append(
                f'Chặng {"đi" if outbound else "về"} dùng thời gian ước tính. '
                'Cần kiểm tra tuyến đường và giờ khởi hành thực tế.'
            )

        start, end = (origin, target) if outbound else (target, origin)
        start_name, end_name = (
            (trip.departure, trip.destination) if outbound else (trip.destination, trip.departure)
        )
        transit = max(1, leg['duration_minutes'])
        breaks = min(90, max(0, (transit - 1) // 150) * 15) if trip.transport in {
            'driving', 'motorbike', 'taxi', 'bicycling',
        } else 0
        arrival_rest = 30 if outbound and transit >= 180 else 0
        details = {
            'direction': direction, 'origin': start_name, 'destination': end_name,
            'distance_km': round(leg['distance_km'], 1) if leg['distance_km'] is not None else None,
            'travel_minutes': transit, 'break_minutes': breaks,
            'arrival_rest_minutes': arrival_rest, 'source': leg['source'],
            'origin_point': start, 'destination_point': end,
            **({'geometry': leg['geometry']} if leg.get('geometry') else {}),
        }
        plan['legs'][direction] = details
        label = f'{start_name} → {end_name}'
        requested_time = getattr(trip, 'departure_time' if outbound else 'return_time', None)
        start_time = to_minutes(requested_time or raw.get('time'), 360 if outbound else 990)
        booked = re.search(r'\b(?:da dat|dat truoc|lich hen)\b', normalize_name(raw.get('activity')))
        if (prefer_daytime_return and not requested_time and not booked
                and not outbound and transit >= 240 and trip.transport in {'driving', 'motorbike', 'taxi', 'bus', 'train'}):
            start_time = min(start_time, max(420, 1230 - transit - breaks))
        activity = {
            **raw, 'time': to_time(start_time),
            'location': label, 'category': 'transport', 'role': 'destination' if outbound else 'return',
            'activity': 'Di chuyển liên tỉnh chiều đi' if outbound else 'Khởi hành về nơi xuất phát',
            'travel_minutes': 0, 'duration_minutes': transit + breaks,
            'intercity_direction': direction, 'arrival_rest_minutes': arrival_rest,
            'duration_source': leg['source'], '_routing_point': end if outbound else start,
            '_arrival_point': end, '_arrival_name': end_name,
        }
        routing_point = end if outbound else start
        place = {
            'location': label, 'location_id': None, 'address': None,
            'category': 'transport', 'role': activity['role'], 'region': None,
            'lat': routing_point.get('lat'), 'lng': routing_point.get('lng'), 'dining_tags': {},
            'coordinate_source': 'Điểm mốc hành trình' if valid_coordinates(end) else None,
            'repeatable': True, 'map_id': None, 'name_keys': set(), 'street': '',
        }
        days[0 if outbound else -1].append((-10 if outbound else -11, activity, place))

    for day_index, item in removals:
        # An unresolved journey is represented by a missing route leg. Do not
        # schedule the raw transport row as a second, local transfer.
        days[day_index].remove(item)

    return plan


def _ensure_checkout(verified_days, lodging_plans):
    if len(verified_days) < 2:
        return
    final_day = verified_days[-1]
    if any(place['category'] == 'accommodation' and _accommodation_transition(raw, 'checkout')
           for _, raw, place in final_day):
        return
    last_day = len(verified_days)
    lodging = None
    for plan in lodging_plans.values():
        if not plan['nights']:
            continue
        events = [(day, item) for day, index in plan['events'] for item in verified_days[day - 1]
                  if item[0] == index and item[2]['category'] == 'accommodation']
        if not events:
            continue
        start_day = plan['billing_event'][0]
        last_event_day, (_, raw, place) = events[-1]
        if (last_event_day == last_day or start_day + plan['nights'] >= last_day) and not _accommodation_transition(raw, 'checkout'):
            lodging = place
    if lodging:
        final_day.append((-12, {
            'time': '10:30', 'location': lodging['location'], 'category': 'accommodation',
            'activity': 'Thu dọn hành lý và trả phòng', 'duration_minutes': 45,
            'estimated_cost': 0, '_checkout_added': True,
        }, lodging.copy()))


def _catalogue_stop(candidate, trip):
    name = candidate['name']
    category = candidate['category']
    return {
        'location': name, 'location_id': candidate.get('location_id'),
        'category': category, 'role': category, 'address': candidate.get('address'), 'region': None,
        'lat': candidate.get('lat'), 'lng': candidate.get('lng'), 'coordinate_source': candidate.get('source'),
        'coordinate_source_url': candidate.get('source_url'),
        'dining_tags': candidate.get('dining_tags') or dining_tags(candidate),
        'aliases': candidate.get('aliases', []),
        'interests': {normalize_name(value) for value in str(candidate.get('preferences') or '').split(',') if value.strip()},
        'map_id': candidate.get('map_id'), 'street': street_address_key(candidate.get('address')),
        'name_keys': _visit_names((name, *candidate.get('aliases', [])), trip.destination),
        'repeatable': category == 'accommodation',
        'observed_at': candidate.get('observed_at'), 'source_verified': candidate.get('source_verified', False),
        'checkin_from': candidate.get('checkin_from'), 'checkout_by': candidate.get('checkout_by'),
    }


def _lodging_type(place):
    tags = place.get('dining_tags') or {}
    name = normalize_name(place.get('location'))
    for category, expression in (
        ('resort', r'\b(?:resort|khu nghi duong)\b'), ('homestay', r'\bhome ?stay\b'),
        ('guest_house', r'\b(?:nha nghi|guest house)\b'), ('hostel', r'\bhostel\b'),
        ('motel', r'\bmotel\b'),
    ):
        if category in {tags.get('tourism'), tags.get('leisure')} or re.search(expression, name):
            return category
    return 'hotel'


def _trip_lodging(verified_days, catalogue, trip, level, intercity, warnings):
    def lodging_event(place, transition, nights=None):
        return {
            'category': 'accommodation', 'location': place['location'],
            'time': '17:00' if transition == 'checkin' else '08:30',
            'activity': 'Nhận phòng và nghỉ ngơi' if transition == 'checkin' else 'Thu dọn hành lý và trả phòng',
            'duration_minutes': 45, **({'nights': nights} if nights else {'_checkout_added': True}),
        }

    stars_by_name = {
        name: item['dining_tags']['stars']
        for item in catalogue if (item.get('dining_tags') or {}).get('stars')
        for name in _visit_names((item['name'], *item.get('aliases', [])), trip.destination)
    }

    def apply_rating(place):
        stars = next((stars_by_name[name] for name in sorted(place['name_keys']) if name in stars_by_name), None)
        if stars:
            place['dining_tags'] = {**place['dining_tags'], 'stars': stars}
        return place

    outbound = next((raw for _, raw, _ in verified_days[0] if raw.get('intercity_direction') == 'outbound'), None)
    arrival_day = 1 + (to_minutes(outbound['time']) + outbound['duration_minutes']) // 1440 if outbound else 1
    nights = max(0, trip.days - arrival_day)
    anchors = [place for day in verified_days for _, _, place in day
               if place['category'] == 'sightseeing' and _has_verified_venue(place)]
    center = outbound.get('_arrival_point') if outbound else None
    if not valid_coordinates(center) and anchors:
        center = min(anchors, key=lambda candidate: sum(_place_distance(candidate, anchor) for anchor in anchors))
    distance = sum(leg['distance_km'] or 0 for leg in intercity['legs'].values()) if intercity else 0
    other_cost = estimate_transport_cost(distance, trip.people, trip.transport) if distance else 0
    meal_cost = sum(estimate_food_cost(meal, trip.people, level, destination=trip.destination) or 0
                    for meal in ('breakfast', 'lunch', 'dinner'))
    available_money = trip.budget / (1 + PRICE_RANGES[level]['reserve']) - (other_cost or 0) - meal_cost * trip.days
    preferences = ' '.join(normalize_name(pref) for pref in trip.preferences)
    requested = {kind for kind, keywords in (
        ('hotel', r'\b(?:khach san|hotel)\b'), ('homestay', r'\bhome ?stay\b'),
        ('guest_house', r'\b(?:nha nghi|guest house)\b'), ('resort', r'\b(?:resort|khu nghi duong)\b'),
    ) if re.search(keywords, preferences)}
    allow_premium = level == 'premium' or bool(re.search(r'\b(?:cao cap|[45] sao|luxury)\b', preferences))
    estimates = {tier: estimate_accommodation_cost(trip.destination, trip.people, nights, tier)['estimated_cost']
                 for tier in ('economy', 'standard', 'premium')}

    def viable(place):
        tags = place['dining_tags']
        tier = _lodging_tier(place) or 'standard'
        if not place['coordinate_source'] or not valid_coordinates(place) or not place['name_keys']:
            return False
        if normalize_name(place['location']) in {'hotel', 'hostel', 'motel', 'guest house', 'nha nghi'}:
            return False
        if tags.get('access') in {'private', 'no'} or tags.get('disused') == 'yes' or tags.get('abandoned') == 'yes':
            return False
        return tier != 'premium' or (allow_premium and estimates[tier] is not None and estimates[tier] <= available_money)

    def rank(place):
        tier = _lodging_tier(place) or 'standard'
        venue_type = _lodging_type(place)
        estimated = estimates[tier]
        nearby = anchors or ([center] if valid_coordinates(center) else [])
        distance = sum(_place_distance(place, anchor) for anchor in nearby) / len(nearby) if nearby else 0
        return (estimated is None or estimated > available_money, bool(requested and venue_type not in requested),
                venue_type == 'resort' and not requested and level != 'premium',
                tier != 'economy' and level == 'economy', place['location_id'] is None,
                distance, not place.get('address'), estimated or 0, place['location'].casefold())

    hotels = [apply_rating(_catalogue_stop(item, trip)) for item in catalogue
              if item['category'] == 'accommodation' and valid_coordinates(item)]
    eligible = [place for place in hotels if viable(place)]
    hotel = min(eligible, key=rank, default=None)
    if nights and (hotel is None or rank(hotel)[0] or rank(hotel)[1]):
        with api_group('accommodation'):
            if not valid_coordinates(center) and api_call_available('overpass'):
                center = dict(zip(('lat', 'lng'), geocode_city(trip.destination)))
            if valid_coordinates(center) and api_call_available('overpass'):
                scope = {'destination': trip.destination} if current_budget() else {}
                dynamic = search_overpass_locations('', center['lat'], center['lng'], 'accommodation', 4500,
                                                    discover=True, **scope)
                for item in dynamic:
                    mapped_city = resolve_location(item.get('mapped_city'))
                    if not item.get('map_id') or (mapped_city and mapped_city['kind'] == 'place'
                            and not result_matches_destination({'address': item['mapped_city']}, trip.destination)):
                        continue
                    place = apply_rating(_catalogue_stop(item, trip))
                    if viable(place):
                        eligible.append(place)
                hotel = min(eligible, key=rank, default=None)
            if hotel is None and api_call_available('nominatim'):
                known = next((item for item in catalogue if not valid_coordinates(item) and item.get('address')
                              and item.get('source_url') and safe_int((item.get('dining_tags') or {}).get('stars')) < 4), None)
                if known:
                    result = geocode_location_with_source(
                        known['name'], trip.destination, trip.departure, known['address'],
                        trip.destination, 'accommodation', 'accommodation',
                    )
                    lat, lng = result['coordinates']
                    place = apply_rating(_catalogue_stop({
                        **known, 'lat': lat, 'lng': lng, 'source': result['source'],
                        'source_url': result.get('source_url') or known['source_url'],
                        'address': result.get('address') or known['address'],
                    }, trip))
                    if viable(place):
                        eligible.append(place)
                        hotel = place
    for place in eligible:
        place['lodging_price_level'] = _lodging_tier(place) or 'standard'
    if hotel is None:
        hotel = _catalogue_stop({'name': 'Chưa xác định địa điểm', 'category': 'accommodation'}, trip)
        if nights:
            warnings.append(
                'Có cơ sở trong danh mục nhưng chưa tìm được lựa chọn phù hợp với ngân sách hoặc điều kiện lưu trú.'
                if hotels else 'Danh mục chưa có cơ sở lưu trú tại điểm đến và chưa xác minh được kết quả tìm kiếm động.'
            )
    elif nights and rank(hotel)[0]:
        warnings.append('Khung tiền phòng cho cơ sở được chọn có thể vượt phần ngân sách còn lại sau ăn uống và di chuyển.')

    active = None
    for day in verified_days:
        for position, (index, raw, place) in sorted(enumerate(day), key=lambda entry: to_minutes(entry[1][1].get('time'))):
            if place['category'] != 'accommodation' or any(
                phrase in normalize_name(raw.get('activity'))
                for phrase in ('luu tru mien phi', 'mien phi tien phong', 'free accommodation', 'complimentary stay')
            ):
                continue
            apply_rating(place)
            checkout = _accommodation_transition(raw, 'checkout')
            if active is None:
                named = next((candidate for candidate in eligible if candidate['name_keys'].intersection(place['name_keys'])), None)
                if named and rank(named)[:2] <= rank(hotel)[:2]:
                    active = named
                else:
                    active = hotel
            chosen = active
            if checkout and any(
                _accommodation_transition(other, 'checkin') and venue['name_keys'] != chosen['name_keys']
                and to_minutes(other.get('time')) > to_minutes(raw.get('time'))
                for _, other, venue in day if venue['category'] == 'accommodation'
            ):
                active = None
            if not viable(place) or place['location'] != chosen['location']:
                raw = {**raw, 'location': chosen['location'], 'estimated_cost': None}
                for key in ('room_capacity', 'capacity_per_room', 'room_count', 'rooms', 'number_of_rooms'):
                    raw.pop(key, None)
                if _accommodation_transition(raw, 'checkout'):
                    raw['activity'] = 'Thu dọn hành lý và trả phòng'
                elif _accommodation_transition(raw, 'checkin'):
                    raw['activity'] = 'Nhận phòng và nghỉ ngơi'
                else:
                    raw['activity'] = 'Lưu trú'
            day[position] = (index, raw, chosen.copy())

    existing = _plan_accommodation_stays([
        {'activities': [{**raw, 'location': place['location'], '_source_index': index}
                        for index, raw, place in day if place['category'] == 'accommodation']}
        for day in verified_days
    ], trip, finalized=True)
    covered = set()
    for stay_number, stay in enumerate(existing.values()):
        start = stay['start_day']
        end = start + stay['nights']
        if not stay['nights'] or start < arrival_day:
            continue
        covered.update(range(start, end))
        day, billing_index = stay['billing_event']
        _, raw, place = next(event for event in verified_days[day - 1] if event[0] == billing_index)
        if not _accommodation_transition(raw, 'checkin'):
            if not _accommodation_transition(raw, 'checkout'):
                raw.update(activity=f'Nhận phòng. {raw.get("activity") or "Nghỉ ngơi"}')
        if not any(_accommodation_transition(event, 'checkout') and venue['location'] == place['location']
                   for _, event, venue in verified_days[end - 1]):
            verified_days[end - 1].append((-100 - stay_number, lodging_event(place, 'checkout'), place.copy()))

    missing = [night for night in range(arrival_day, trip.days) if night not in covered]
    while missing:
        start = end = missing.pop(0)
        while missing and missing[0] == end + 1:
            end = missing.pop(0)
        verified_days[start - 1].append((-300 - start, lodging_event(hotel, 'checkin', end - start + 1), hotel.copy()))
        verified_days[end].append((-400 - start, lodging_event(hotel, 'checkout'), hotel.copy()))


def _preview_day(stops, day, carry, mode, trip=None, *, recover=False):
    entries = []
    for index, raw, place in stops:
        item = {**raw, 'location': place['location'], 'category': place['category'],
                'lat': place['lat'], 'lng': place['lng'], '_source_index': index,
                'fixed_time': is_fixed_activity(raw)}
        _timed_activity(item, raw, place, trip)
        entries.append(item)
    fit = partial(_hours_fit, local_date=local_trip_date(trip, day))
    return schedule_day(entries, day, carry, mode, None, fit, buffered=trip is not None,
                        recover_closed=recover)[:2]


def _recover_trip_visits(days, catalogue, trip, level):
    """Move a closed flexible visit to another day or use a comparable venue."""
    visits = [place for stops in days for _, _, place in stops if place['category'] == 'sightseeing']
    pool = [_catalogue_stop(place, trip)
            for place in (*catalogue, *reference_places(trip.destination, 'sightseeing'))
            if place['category'] == 'sightseeing' and place.get('source') and valid_coordinates(place)]
    carry = 0
    previews = []
    for day, stops in enumerate(days, 1):
        scheduled, next_carry = _preview_day(stops, day, carry, trip.transport, trip, recover=True)
        previews.append((carry, scheduled))
        carry = next_carry
    for day, stops in enumerate(days, 1):
        for index, raw, place in list(stops):
            carry, scheduled = previews[day - 1]
            if place['category'] != 'sightseeing' or any(item['_source_index'] == index for item in scheduled):
                continue
            item = {**raw, 'category': 'sightseeing', 'location': place['location']}
            _timed_activity(item, raw, place, trip)
            hours = item.get('_opening_hours')
            current_fit = partial(_hours_fit, hours, duration=item['duration_minutes'],
                                  local_date=local_trip_date(trip, day))
            if item['_protected'] or not hours or current_fit(to_minutes(raw.get('time'))) is not False:
                continue
            original = (index, raw, place)
            for target in sorted(range(1, len(days) + 1), key=lambda other: abs(other - day)):
                if target == day:
                    continue
                proposed = {**raw, 'time': '09:00', '_timing_change': 'moved_day', '_original_day': day}
                if _try_recovery_slot(days, previews, trip, target, proposed, place):
                    stops.remove(original)
                    break
            else:
                kind = _sightseeing_kind(f"{place['location']} {raw.get('activity', '')}")
                if not kind:
                    continue
                nearby = sorted(pool, key=lambda candidate: _place_distance(place, candidate))
                for candidate in nearby[:20]:
                    if (_sightseeing_kind(candidate['location']) != kind
                            or any(_same_visit(candidate, visited) for visited in visits)):
                        continue
                    quote = get_attraction_price_for_activity(trip.destination, candidate['location'], 'Tham quan', level)
                    if quote and quote.get('amount') and quote['amount'] > trip.budget / trip.people / trip.days / 5:
                        continue
                    proposed = {'time': raw['time'], 'category': 'sightseeing', 'activity': 'Tham quan',
                                '_timing_change': 'venue_replaced', '_original_venue': place['location']}
                    if _try_recovery_slot(days, previews, trip, day, proposed, candidate, remove=original):
                        visits.append(candidate)
                        break


def _try_recovery_slot(days, previews, trip, day, raw, place, *, remove=None):
    stops = days[day - 1]
    carry, scheduled = previews[day - 1]
    index = min((index for index, _, _ in stops), default=0) - 1
    kept = {item['_source_index'] for item in scheduled if not item.get('_rest')}
    before = {item['_source_index']: item['time'] for item in scheduled if item.get('_protected') and not item.get('_rest')}
    for time in dict.fromkeys((raw['time'], '08:00', '10:00', '13:30', '15:30', '17:00')):
        entry = (index, {**raw, 'time': time}, place)
        trial, _ = _preview_day([*(stop for stop in stops if stop != remove), entry],
                                day, carry, trip.transport, trip)
        chosen = next((item for item in trial if item['_source_index'] == index), None)
        protected = {item['_source_index']: item['time'] for item in trial if item.get('_protected') and not item.get('_rest')}
        if (chosen and _hours_fit(chosen.get('_opening_hours'), to_minutes(chosen['time']),
                                 chosen['duration_minutes'], local_date=local_trip_date(trip, day)) is True
                and kept.issubset(item['_source_index'] for item in trial) and before == protected):
            if remove:
                stops.remove(remove)
            stops.append(entry)
            previews[day - 1] = (carry, trial)
            return True
    return False


def _longest_day_gap(items):
    return max((
        to_minutes(following['time']) - to_minutes(previous['end_time']) - following['travel_minutes']
        for previous, following in zip(items, items[1:]) if not previous.get('ends_next_day')
    ), default=0)


_VISIT_INTERESTS = {
    'thien nhien': {'nature', 'beach', 'peak', 'cave_entrance', 'viewpoint', 'waterfall', 'garden', 'park'},
    'van hoa': {'historical', 'religious', 'place_of_worship', 'museum', 'gallery', 'marketplace', 'temple'},
    'lich su': {'historical', 'museum', 'monument', 'memorial', 'fort', 'ruins', 'castle', 'citadel', 'archaeological_site'},
    'am thuc': {'market', 'marketplace'},
    'mua sam': {'market', 'marketplace', 'mall'},
    'phieu luu': {'amusement', 'theme_park', 'peak', 'cave_entrance', 'waterfall'},
    'nghi duong': {'beach', 'beach_resort', 'garden', 'park'},
    'bien': {'beach', 'beach_resort'},
    'vui choi': {'zoo', 'aquarium', 'theme_park'},
}


def _complete_day_stops(verified_days, catalogue, trip, level, *, fallback, destination_point=None):
    references = reference_places(trip.destination, 'sightseeing')
    # Preference and mixed-category limits can hide verified local visits.
    extra = []
    if sum(item['category'] == 'sightseeing' for item in catalogue) < trip.days * 2:
        extra = get_location_catalog(trip.destination, category='sightseeing', limit=60)
    pool = [_catalogue_stop(item, trip) for item in (*catalogue, *extra, *references)
            if item['category'] == 'sightseeing' and item.get('source') and item.get('name')
            and (valid_coordinates(item) or (
                item.get('lat') is None and item.get('lng') is None
                and (item.get('location_id') or item.get('source_url')) and item.get('address')
            ))]
    used = [place for day in verified_days for _, _, place in day
            if place['category'] == 'sightseeing' and _has_verified_venue(place)]

    def unique_visits(items):
        result = []
        for place in items:
            if not any(_same_visit(place, other) for other in result):
                result.append(place)
        return result

    pool = unique_visits(pool)
    required = 1 if trip.days == 1 else trip.days * 2
    if (fallback or current_budget() is not None) and sum(
        valid_coordinates(place) for place in unique_visits(pool + used)
    ) < required:
        center = next((raw['_arrival_point'] for _, raw, _ in verified_days[0]
                       if raw.get('intercity_direction') == 'outbound'), destination_point)
        same_city = destination_aliases(trip.departure).intersection(destination_aliases(trip.destination))
        with api_group('sightseeing'):
            if not valid_coordinates(center):
                center = next((place for place in pool + used if valid_coordinates(place)), center)
            if same_city or center is not None:
                if not valid_coordinates(center):
                    center = dict(zip(('lat', 'lng'), geocode_city(trip.destination)))
                if valid_coordinates(center):
                    radius = 2500 if trip.transport == 'walking' else 6000
                    discovered = search_overpass_locations(
                        '', center['lat'], center['lng'], radius=radius, discover=True, destination=trip.destination,
                    )
                    pool.extend(_catalogue_stop(item, trip) for item in discovered
                                if item.get('category') == 'sightseeing'
                                and _visit_names((item['name'],), trip.destination))
    unique_pool = unique_visits(pool)
    preferences = {normalize_name(p) for p in (trip.preferences or ())}
    interests = {feature for preference in preferences for feature in _VISIT_INTERESTS.get(preference, ())}

    def visit_rank(place, anchors):
        distance = min((_place_distance(place, anchor) for anchor in anchors), default=0) if valid_coordinates(place) else math.inf
        matches = bool(preferences and (
            preferences.intersection(place.get('interests', ()))
            or (place.get('dining_tags') or {}).get('osm_feature_type') in interests
            or _sightseeing_kind(place['location']) in interests))
        return (not valid_coordinates(place), not matches, distance)

    full_days = {number for number, stops in enumerate(verified_days, 1)
                 if not any(raw.get('intercity_direction') for _, raw, _ in stops)}
    meal_slots = [('breakfast', '07:30', 'Ăn sáng'), ('lunch', '12:30', 'Ăn trưa'), ('dinner', '18:30', 'Ăn tối')]
    carry = 0
    for day, stops in enumerate(verified_days, 1):
        covered_meals = {meal_type_for_activity(raw) for _, raw, place in stops if place['category'] == 'food'}
        first_local = min((to_minutes(raw.get('time')) for _, raw, _ in stops
                           if not raw.get('intercity_direction')), default=0)
        # Allow travel and lodging to constrain the provisional meal windows.
        for number, (meal, time, label) in enumerate(meal_slots):
            if meal in covered_meals:
                continue
            if not fallback and day == 1 and meal == 'breakfast' and first_local > 510:
                continue
            place = _catalogue_stop({'name': 'Chưa xác định địa điểm', 'category': 'food'}, trip)
            raw = {'time': time, 'activity': label, 'category': 'food', '_local_meal_lookup': not fallback}
            entry = (-500 - number, raw, place)
            trial, _ = _preview_day([*stops, entry], day, carry, trip.transport, trip)
            if any(item['_source_index'] == entry[0] for item in trial):
                stops.append(entry)

        scheduled, next_carry = _preview_day(stops, day, carry, trip.transport, trip)
        travel_day = bool(carry or any(raw.get('intercity_direction') for _, raw, _ in stops))
        anchors = [item for item in scheduled if valid_coordinates(item)]
        original_visits = sum(item['category'] == 'sightseeing' for item in scheduled)
        target = (1 if trip.days > 1 else 2) if travel_day else 3
        unused = [place for place in unique_pool if not any(_same_visit(place, visited) for visited in used)]
        # A draft may reserve a visit without naming any real venue. Keep its
        # time slot, and only accept a sourced stop if the rest of the day fits.
        if not fallback:
            for pos, (index, raw, pending) in enumerate(stops):
                if (pending['category'] != 'sightseeing' or valid_coordinates(pending)
                        or normalize_name(pending.get('location')) not in {'', 'chua xac dinh dia diem'}
                        or normalize_name(raw.get('activity')) != 'tham quan'
                        or raw.get('fixed_time') or raw.get('address') or raw.get('location_id')
                        or raw.get('estimated_cost') is not None):
                    continue
                kept = {item['_source_index'] for item in scheduled if not item.get('_rest')}
                for candidate in sorted(unused, key=lambda place: visit_rank(place, anchors)):
                    if not valid_coordinates(candidate):
                        continue
                    entry = (index, {**raw, 'location': candidate['location']}, candidate)
                    trial, trial_carry = _preview_day(stops[:pos] + [entry] + stops[pos+1:], day, carry, trip.transport, trip)
                    if kept.union({index}).issubset(item['_source_index'] for item in trial):
                        stops[pos] = entry
                        used.append(candidate)
                        unused.remove(candidate)
                        scheduled, next_carry = trial, trial_carry
                        original_visits = sum(item['category'] == 'sightseeing' for item in scheduled)
                        break
        if fallback:
            full_days_after = sum(number > day for number in full_days)
            if travel_day and len(unused) <= full_days_after:
                target = 0
            elif not travel_day:
                if unique_pool and len(unique_pool) < len(full_days):
                    # Spread a short list across the full days instead of using it up at the start.
                    fraction = len(unique_pool) * (len(full_days) - full_days_after) / len(full_days)
                    still_due = math.floor(fraction + .5) - (len(unique_pool) - len(unused))
                    target = min(target, max(0, still_due))
                else:
                    target = min(target, math.ceil(len(unused) / (full_days_after + 1)))
        if original_visits < target:
            candidates = sorted(unused, key=lambda place: visit_rank(place, anchors))
            for place in candidates[:12]:
                quote = get_attraction_price_for_activity(trip.destination, place['location'], 'Tham quan', level)
                # Avoid adding optional paid stops when the per-person daily budget is already tight.
                if quote and quote.get('amount') and quote['amount'] > trip.budget / trip.people / trip.days / 5:
                    continue
                if any(_same_visit(place, visited) for visited in used):
                    continue
                kept = {item['_source_index'] for item in scheduled if not item.get('_rest')}
                options = []
                for minute in (540, 630, 835, 950, 990):
                    raw = {'time': to_time(minute), 'activity': 'Tham quan', 'category': 'sightseeing',
                           '_generated_visit': True}
                    entry = (-600 - original_visits, raw, place)
                    trial, trial_carry = _preview_day([*stops, entry], day, carry, trip.transport, trip)
                    if kept.union({entry[0]}).issubset(item['_source_index'] for item in trial):
                        options.append((_longest_day_gap(trial), entry, trial, trial_carry))
                if options:
                    _, entry, scheduled, next_carry = min(options, key=lambda item: item[0])
                    stops.append(entry)
                    used.append(place)
                    original_visits += 1
                if original_visits >= target:
                    break
        carry = next_carry


def _timed_activity(item, draft, place, trip=None):
    category = item['category']
    meal = meal_type_for_activity(item) if category == 'food' else None
    checkout = category == 'accommodation' and _accommodation_transition(item, 'checkout')
    checkin = category == 'accommodation' and _accommodation_transition(item, 'checkin')
    tags = place.get('dining_tags') or {}
    reference = reference_timing(place, trip.destination) if trip and category in {
        'accommodation', 'sightseeing', 'food',
    } else {}
    checkin_from = place.get('checkin_from') or reference.get('checkin_from')
    checkout_by = place.get('checkout_by') or reference.get('checkout_by')
    window = {
        'breakfast': (360, 630), 'lunch': (660, 900), 'dinner': (1020, 1290),
    }.get(meal, (0, 1320))
    if checkin:
        window = (to_minutes(checkin_from, 840), to_minutes(reference.get('checkin_by'), 1440))
    if checkout:
        window = (360, to_minutes(checkout_by, 720))
    direction = draft.get('intercity_direction')
    description = normalize_name(item.get('activity'))
    appointment = bool(re.search(r'\b(?:dat truoc|da dat|lich hen)\b', description)) or (
        category == 'sightseeing' and (
            draft.get('fixed_time') is True or bool(re.search(r'\b(?:bieu dien|theo gio)\b', description))
        )
    )
    item.update(
        _window=window, _meal=meal, _checkout=checkout, _late_checkin=checkin,
        _checkin_hours_known=bool(checkin_from) if checkin else False,
        _protected=category in {'transport', 'accommodation', 'food'} or appointment,
        _appointment=appointment,
    )
    if category == 'other' and is_rest(item):
        item['free_rest'] = True
        item['_hotel_rest'] = draft.get('_hotel_rest', False)
    if category in {'food', 'sightseeing'}:
        hours = tags.get('opening_hours')
        source = place.get('coordinate_source_url')
        if not source and place.get('map_id') and str(place.get('coordinate_source')).startswith('OpenStreetMap'):
            source = f"https://www.openstreetmap.org/{place['map_id']}"
        reference_hours = reference.get('opening_hours') or (reference.get('dining_tags') or {}).get('opening_hours')
        if reference_hours and reference.get('source_url') and (not hours or not place.get('location_id')):
            hours = reference_hours
            source = reference.get('opening_hours_source_url') or reference['source_url']
        if hours:
            item['_opening_hours'] = hours
            item['opening_hours_source'] = source or place.get('coordinate_source')
            if source:
                item['opening_hours_source_url'] = source
    if direction:
        item.update(
            intercity_direction=direction, _routing_point=draft['_routing_point'],
            _arrival_name=draft['_arrival_name'],
            lat=draft['_arrival_point'].get('lat'), lng=draft['_arrival_point'].get('lng'),
            coordinate_source='Điểm mốc hành trình' if valid_coordinates(draft['_arrival_point']) else None,
            duration_minutes=draft['duration_minutes'], duration_source=draft['duration_source'],
            arrival_rest_minutes=draft['arrival_rest_minutes'],
        )
        return

    duration_default, low, high = _timing_duration_bounds(item, meal, tags)
    evidence = reference.get('visit_duration_minutes') if category == 'sightseeing' else None
    if evidence and reference.get('visit_duration_source_url'):
        low, high = evidence
        duration_default = (low + high) // 2
        item['duration_source'] = 'reference'
        item['duration_source_url'] = reference['visit_duration_source_url']
    elif trip and category == 'sightseeing':
        preferences = {normalize_name(pref) for pref in getattr(trip, 'preferences', ())}
        kind = _sightseeing_kind(f"{item['location']} {item['activity']}")
        interest = {'nature': 'thien nhien', 'park': 'thien nhien', 'museum': 'van hoa',
                    'historical': 'van hoa', 'religious': 'van hoa', 'market': 'mua sam',
                    'amusement': 'phieu luu', 'beach': 'nghi duong'}.get(kind)
        if interest in preferences:
            duration_default = min(high, duration_default + 15)
        elif trip.days == 1:
            duration_default = max(low, duration_default - 10)
    item['_duration_bounds'] = (low, high)
    supplied = safe_int(draft.get('duration_minutes'))
    item['duration_minutes'] = max(low, min(high, supplied or duration_default))


def _timing_duration_bounds(item, meal, tags=None):
    meal_bounds = {'breakfast': (35, 30, 45), 'lunch': (55, 45, 60), 'dinner': (70, 60, 90)}
    if meal in meal_bounds:
        return meal_bounds[meal]
    if item['category'] == 'accommodation':
        return 45, 25, 75
    if item['category'] == 'sightseeing':
        feature = (tags or {}).get('osm_feature_type', '').replace('_', ' ')
        kind = _sightseeing_kind(f"{feature} {item['location']} {item['activity']}")
        return {
            'religious': (45, 30, 60), 'historical': (65, 45, 90),
            'museum': (90, 60, 120), 'market': (60, 45, 90), 'park': (60, 45, 90),
            'beach': (90, 60, 120), 'nature': (135, 90, 180), 'amusement': (180, 120, 240),
        }.get(kind, (60, 45, 90))
    if re.search(r'\b(?:nghi ngoi|thu don hanh ly|don hanh ly)\b', normalize_name(item['activity'])):
        return 30, 15, 60
    return activity_duration(item), 15, 120


def _clean_timing_fields(activity):
    for key in ('_window', '_meal', '_checkout', '_late_checkin', '_protected', '_appointment',
                '_opening_hours', '_routing_point', '_arrival_name', '_rest', '_route_in', '_lodging_tier',
                '_lodging_price_level', '_checkin_hours_known', '_duration_bounds'):
        activity.pop(key, None)


def _display_verified_name(activity, place, destination):
    if not (place and activity.get('coordinate_source') and valid_coordinates(activity)):
        return
    tags = place.get('dining_tags') or {}
    name = tags.get('name:vi') or tags.get('official_name:vi')
    if not name and activity['location'].isascii():
        reference = reference_timing({**place, 'aliases': []}, destination)
        candidate = reference.get('name', '')
        if candidate and not candidate.isascii() and normalize_name(candidate) == normalize_name(activity['location']):
            name = candidate
    if isinstance(name, str) and name.strip():
        activity['location'] = name.strip()


def _price_final_visits_and_meals(days, plans, trip, level, warnings, pricing_notes, covered_meals, *, evidence_pricing=False):
    breakfasts = {}
    for plan in plans.values():
        if not plan['nights']:
            continue
        members = [item for day in days for item in day['activities']
                   if (day['day'], item.get('_source_index')) in plan['events']]
        if any('breakfast' in _included_meals(item) for item in members):
            for day in range(plan['start_day'] + 1, plan['start_day'] + plan['nights'] + 1):
                covered_meals.setdefault(day, set()).add('breakfast')
                breakfasts.setdefault(day, []).extend(members)

    has_reference_ticket = False
    passes = {}
    billed = set()
    for day in days:
        number = day['day']
        snack_charged = False
        for item in day['activities']:
            category = item['category']
            if category not in {'food', 'sightseeing'}:
                continue
            destination = destination_from_text(item.get('location'), trip.destination)
            if category == 'sightseeing' and evidence_pricing:
                has_reference_ticket |= price_sightseeing_activity(
                    item, destination, trip.people, level, number, billed, passes,
                    getattr(trip, 'sightseeing_services', ()),
                )
                continue
            meal = meal_type_for_activity(item) if category == 'food' else None
            included = has_explicit_free_or_included_entry(item)
            unknown_venue = not valid_coordinates(item) and not item.get('location_id')
            if meal == 'breakfast' and number in breakfasts:
                included |= normalize_name(item.get('location')) == 'chua xac dinh dia diem' or any(
                    normalize_name(hotel['location']) == normalize_name(item['location'])
                    or (hotel.get('location_id') and hotel['location_id'] == item.get('location_id'))
                    for hotel in breakfasts[number]
                )
            if category == 'food' and meal and unknown_venue and not included:
                warnings.append(f'Ngày {number}: Chưa xác minh địa điểm cho bữa ăn, chi phí theo khung tham khảo.')

            if category == 'sightseeing':
                quote = get_attraction_price_for_activity(destination, item['location'], item['activity'], level)
                if quote and quote.get('verification_status') == 'verified':
                    included = False
                package = quote.get('package') if quote else None
                if package:
                    key, group = package['id'], package['group']
                    active = passes.setdefault(key, [])
                    usable = next((entry for entry in active if number < entry['start'] + package['days']
                                   and entry['used'].get(group, 0) < package['limit']), None)
                    included = usable is not None
                    if usable is None:
                        usable = {'start': number, 'used': {}}
                        active.append(usable)
                    usable['used'][group] = usable['used'].get(group, 0) + 1
                has_reference_ticket |= bool(quote and quote.get('verification_status') != 'verified' and not included)
            else:
                quote = get_food_price(destination, meal, level) if meal else None
                package = None
            daily_snack = meal == 'snack' and quote and quote.get('unit') == 'người/ngày'
            covered_snack = daily_snack and snack_charged and not included
            if covered_snack:
                included = True

            default = bool(quote and quote.get('uses_general_default'))
            if default and not included:
                pricing_notes.add(quote.get('note'))
            unit_price = quote['amount'] if quote and not included else None
            total = 0 if included else unit_price * trip.people if unit_price is not None else None
            if daily_snack and total not in (0, None):
                snack_charged = True
            item.update(estimated_cost=total, cost_details={
                'category': category, 'destination': destination, 'meal': meal, 'people': trip.people,
                'unit_price': unit_price, 'quantity': trip.people, 'total': total,
                'unit': quote.get('unit') if quote else None,
                'source': quote.get('source') if package else 'Explicitly marked free or included' if included else quote.get('source') if quote else None,
                'source_url': quote.get('source_url') if quote else None,
                'verified_on': quote.get('verified_on') if quote and (not included or package) else None,
                'verification_status': ('deduplicated' if covered_snack or (package and included) else 'explicit_free_or_included' if included else
                                        quote.get('verification_status') if quote else 'unknown'),
                'uses_general_default': default and not included,
                'note': ('Đã tính trong vé gói có hiệu lực ở ngày này và còn lượt cho nhóm điểm này.' if package and included else
                         'Đã tính trong khoản ăn nhẹ của ngày này.' if covered_snack else
                         'Đã bao gồm hoặc miễn phí theo thông tin lịch trình. Cần xác nhận với nơi cung cấp.'
                         if included else quote.get('note') if quote else
                         'Chưa có căn cứ xác định chi phí cho hoạt động này.'),
            })
    return has_reference_ticket


DINNER_WINDOW = (1020, 1290)


def _required_meals(day, intercity):
    legs = intercity['legs'] if intercity else {}
    outbound = legs.get('outbound', {})
    inbound = legs.get('return', {})
    start, end = 0, 1440
    if outbound.get('arrival_day', 0) >= day:
        start = to_minutes(outbound.get('arrival_time')) if outbound['arrival_day'] == day else 1440
    if inbound.get('departure_day', 0) == day:
        end = to_minutes(inbound.get('departure_time'))
    meals = {meal for meal, opens, closes, minimum in [
        ('breakfast', 360, 630, 30), ('lunch', 660, 900, 45), ('dinner', *DINNER_WINDOW, 60),
    ] if min(end, closes) - max(start, opens) >= minimum}
    if inbound.get('departure_day') == day and inbound.get('arrival_time'):
        arrival = to_minutes(inbound['arrival_time']) + 1440 * (inbound.get('arrival_day', day) - day)
        if min(arrival, DINNER_WINDOW[1]) > max(end, DINNER_WINDOW[0]):
            meals.add('dinner')
    return meals


def _plan_return_dinner(activity, leg, day, trip, level):
    """Keep the meal separate from the priced route and reuse one road break when possible."""
    opens, closes = DINNER_WINDOW
    duration = 60
    start = to_minutes(activity['time'])
    arrival = start + activity['duration_minutes']
    if max(start, opens) >= min(arrival, closes):
        return None

    meal_start = max(arrival, opens)
    on_road = meal_start + duration > closes
    if on_road:
        if trip.transport not in {'driving', 'motorbike', 'taxi', 'bicycling'}:
            return None
        stops = [start + 150 * i + 15 * (i - 1) for i in range(1, leg['break_minutes'] // 15 + 1)]
        reused = next((stop for stop in stops if opens <= stop <= closes - duration), None)
        # If no planned break falls in the meal window, choose a time outside
        # existing breaks so that the added hour is counted exactly once.
        meal_start = reused if reused is not None else max(opens, start + 15)
        if reused is None:
            for stop in stops:
                if meal_start < stop + 15 and meal_start + duration > stop:
                    meal_start = stop + 15
        extra = duration - (15 if reused is not None else 0)
        if (meal_start + duration > closes or meal_start >= arrival
                or (arrival + extra) // 1440 != arrival // 1440):
            return None
        leg['break_minutes'] += extra
        arrival += extra
        activity.update(duration_minutes=activity['duration_minutes'] + extra, end_time=to_time(arrival % 1440))

    destination = '' if on_road else trip.departure
    quote = get_food_price(destination, 'dinner', level)
    amount = estimate_food_cost('dinner', trip.people, level, destination=destination)
    label = 'Ăn tối dọc đường' if on_road else 'Ăn tối sau khi đến nơi'
    dinner = {
        'category': 'food', 'activity': label, 'location': 'Chưa xác định địa điểm',
        'time': to_time(meal_start), 'end_time': to_time(meal_start + duration),
        'duration_minutes': duration, 'estimated_cost': amount, 'return_dinner': True,
        'cost_details': {
            'category': 'food', 'meal': 'dinner', 'people': trip.people, 'total': amount,
            'source': quote.get('source') if quote else 'General internal estimate',
            'source_url': quote.get('source_url') if quote else None,
            'verification_status': quote.get('verification_status') if quote else 'unverified_estimate',
            'note': 'Giờ ăn dự kiến, chưa xác định quán.',
        },
    }
    leg['dinner'] = {'day': day, 'time': dinner['time'], 'end_time': dinner['end_time'],
                     'on_road': on_road, 'estimated_cost': amount}
    return dinner


def _apply_final_transport(days, route, trip, activities, warnings):
    quote, unknown, distances = estimate_final_transport(route, trip.people, trip.transport, trip.days)
    if unknown:
        warnings.append(f'Có {unknown} chặng chưa đủ dữ liệu để tính chi phí theo phương tiện đã chọn.')
    if not quote:
        warnings.append('Chưa xác định được chi phí theo phương tiện đã chọn cho các chặng hiện có.')
    if not days:
        return True
    details = dict(quote['cost_details']) if quote else {'category': 'transport', 'mode': trip.transport}
    details.update(route_distances=distances, unknown_legs=unknown,
                   verification_status=details.get('verification_status') if quote else 'unknown')
    if unknown:
        details['note'] = 'Dự toán di chuyển chỉ bao gồm các chặng đủ dữ liệu. Các chặng còn lại chưa xác định.'
        if quote:
            details['verification_status'] = 'partial_estimate'
    target = activities[0] if activities else {'category': 'transport'}
    target.update(estimated_cost=quote['estimated_cost'] if quote else None, cost_details=details)
    if not activities:
        days[0].setdefault('shared_costs', []).append(target)
    for activity in activities[1:]:
        direction = activity.get('intercity_direction')
        if direction and any(leg['kind'] == direction and leg['source'] == 'unknown' for leg in route['legs']):
            activity.update(estimated_cost=None, cost_details={
                'category': 'transport', 'total': None, 'verification_status': 'unknown',
                'note': 'Chưa xác định chi phí cho chặng này.',
            })
            continue
        activity.update(estimated_cost=0 if quote else None, cost_details={
            'category': 'transport', 'total': 0 if quote else None,
            'verification_status': 'included_in_route_estimate' if quote else 'unknown',
            'note': ('Đã gộp vào dự toán phần tuyến có dữ liệu.' if unknown else
                     'Đã gộp vào dự toán toàn tuyến.') if quote else 'Chưa xác định chi phí cho chặng này.',
        })
    return bool(unknown or not quote or route['total']['unknown_legs'])


def finalize(data, trip, warnings, *, optimize_timing=False, catalogue=None):
    carry_over_minutes = 0

    budget_level = select_budget_level(
        trip.budget,
        trip.people,
        trip.days
    )

    source_days = data.get('days', [])
    if not isinstance(source_days, list):
        source_days = []
    lodging_plans = _plan_accommodation_stays(source_days, trip)
    # Resolve the whole trip before making substitutions so a candidate
    # cannot take a stop that already appears on a later day.
    dining_names = {}
    local_dining = None

    def dining_name_lookup(name, address, region):
        nonlocal local_dining
        key = (normalize_name(name), normalize_name(address), normalize_name(region))
        if key in dining_names:
            return dining_names[key]
        if catalogue is None and len(dining_names) < 3:
            dining_names[key] = geocode_location_with_source(
                name, trip.destination, trip.departure, address, region, 'food', 'food',
            )
            return dining_names[key]

        if local_dining is None:
            local_dining = [*get_location_catalog(trip.destination, category='food', limit=60),
                            *reference_places(trip.destination, 'food')] if catalogue is not None else get_location_catalog(
                                trip.destination, category='food', limit=60)
        street = street_address_key(address)
        aliases = _visit_names((name,), trip.destination)
        matches = [
            item for item in local_dining
            if valid_coordinates(item) and aliases.intersection(_visit_names((item['name'], *item.get('aliases', [])), trip.destination))
            and (not street or street == street_address_key(item.get('address')))
        ]
        if matches and (len(matches) == 1 or len({item.get('map_id') or (item['lat'], item['lng']) for item in matches}) == 1):
            item = matches[0]
            return {
                'coordinates': (item['lat'], item['lng']), 'name': item['name'],
                'location_id': item.get('location_id'), 'address': item.get('address'), 'source': item['source'],
                'source_url': item.get('source_url'),
                'dining_tags': item.get('dining_tags') or dining_tags(item),
                'map_id': item.get('map_id'),
            }
        if catalogue is not None and len(dining_names) < 3 and not matches:
            dining_names[key] = geocode_location_with_source(
                name, trip.destination, trip.departure, address, region, 'food', 'food',
            )
            return dining_names[key]
        return None

    lodging_catalogue = None
    if optimize_timing and catalogue is not None and trip.days > 1:
        lodging_catalogue = [
            *get_location_catalog(trip.destination, category='accommodation', limit=60),
            *reference_places(trip.destination, 'accommodation'),
        ]
    verified_days = []
    for day in source_days[:trip.days]:
        activities = day.get('activities') if isinstance(day, dict) else None
        resolved_stops = []
        if isinstance(activities, list):
            for index, draft in enumerate(activities[:8]):
                if not isinstance(draft, dict):
                    continue
                activity = draft.copy()
                description = normalize_name(activity.get('activity'))
                explicit_night, returning = _overnight_description(description)
                if (optimize_timing and catalogue is not None and classify_cost(activity) == 'other'
                        and (explicit_night or (returning and to_minutes(activity.get('time')) >= 1080))):
                    activity['category'] = 'accommodation'
                if (optimize_timing and not explicit_night and re.match(r'^nghi (?:ngoi|trua|chan|doc duong|tai|o)\b', description)
                        and not re.search(r'\b(?:nhan phong|tra phong|check in|check out)\b', description)):
                    # A paid coffee break needs an identified cafe in the destination catalogue.
                    cafe = next((venue for venue in catalogue or ()
                                 if _cafe_name(description) and venue.get('category') == 'food'
                                 and venue.get('source') and valid_coordinates(venue)
                                 and venue.get('location_id') and venue['location_id'] == activity.get('location_id')
                                 and dining_venue_type(_catalogue_stop(venue, trip), verified_catalogue=True) == 'cafe'), None)
                    if cafe:
                        activity.update(category='food', activity='Nghỉ chân, dùng nước uống tại quán cà phê', location=cafe['name'])
                        resolved_stops.append((index, activity, _catalogue_stop(cafe, trip)))
                    else:
                        activity['_hotel_rest'] = bool(re.search(r'\b(?:khach san|nha nghi|resort|homestay)\b', description))
                        activity.update(category='other', activity='Nghỉ ngơi', estimated_cost=0,
                                        location='Nghỉ ngơi tự do', location_id=None)
                        rest_place = _catalogue_stop({'name': activity['location'], 'category': 'other'}, trip)
                        resolved_stops.append((index, activity, rest_place))
                    continue
                if optimize_timing and catalogue is not None and trip.days == 1 and classify_cost(activity) == 'accommodation':
                    description = normalize_name(activity.get('activity'))
                    if re.search(r'\b(?:nhan phong|tra phong|check in|check out|luu tru|qua dem)\b', description):
                        continue
                if lodging_catalogue is not None and classify_cost(activity) == 'other' and re.search(
                    r'\bnghi (?:ngoi )?(?:tai|o) (?:khach san|nha nghi|homestay|resort)\b',
                    normalize_name(activity.get('activity')),
                ):
                    activity['category'] = 'accommodation'
                place = _verify_activity_place(activity, trip, warnings, dining_name_lookup,
                                               lodging_catalogue=lodging_catalogue)
                if _is_dining_stop(activity, place) and _has_verified_venue(place):
                    original_names = _visit_names((activity.get('location'),), trip.destination)
                    verified_names = _visit_names((place['location'],), trip.destination)
                    activity['activity'] = _replacement_activity(activity, 'food')
                    if not original_names.intersection(verified_names):
                        activity['estimated_cost'] = None
                        activity['location'] = place['location']
                resolved_stops.append((index, activity, place))
        verified_days.append(resolved_stops)
    if optimize_timing and budget_level == 'economy' and catalogue is None:
        _prefer_verified_economy_stays(verified_days, trip, warnings)
    intercity = _intercity_plan(
        verified_days, trip, warnings, prefer_daytime_return=catalogue is not None,
    ) if optimize_timing else None
    if optimize_timing and catalogue is None:
        _ensure_checkout(verified_days, lodging_plans)
    # Missing travel time is not elapsed time. Only a scheduled overnight
    # journey can carry minutes into the following day.
    unresolved = intercity['unresolved'] if intercity else []
    if 'outbound' in unresolved:
        carry_over_minutes = to_minutes(getattr(trip, 'departure_time', None), 0)
    verified_counts = [len(day) for day in verified_days]
    if optimize_timing and catalogue is not None and verified_days:
        if lodging_catalogue is not None:
            _trip_lodging(verified_days, lodging_catalogue, trip, budget_level, intercity, warnings)
        _complete_day_stops(
            verified_days, catalogue, trip, budget_level,
            destination_point=intercity.get('target') if intercity else None,
            fallback=not any(day.get('activities') for day in source_days if isinstance(day, dict)),
        )
    _assign_itinerary_venues(
        verified_days, trip, budget_level, warnings, optimize_timing=optimize_timing,
        strict_dining=optimize_timing and catalogue is not None,
    )
    if optimize_timing and catalogue is not None:
        _recover_trip_visits(verified_days, catalogue, trip, budget_level)
    from .multi_day import choose_plan
    from copy import deepcopy

    def render(rows, notes, trial=False):
        return _render_verified(rows, trip, notes, optimize_timing, catalogue, source_days,
                                budget_level, lodging_plans, deepcopy(intercity), unresolved,
                                carry_over_minutes, verified_counts, trial)

    if optimize_timing and trip.days > 1:
        return choose_plan(verified_days, trip, warnings, render, _timed_activity, is_fixed_activity)
    return render(verified_days, warnings)


def _render_verified(verified_days, trip, warnings, optimize_timing, catalogue, source_days,
                     budget_level, lodging_plans, intercity, unresolved, carry_over_minutes,
                     verified_counts, trial):
    days = []
    sightseeing_estimate_present = False
    required_expense_missing = False
    incomplete_categories = set()
    budget_gaps = []
    meal_coverage_by_day = {}
    pricing_notes = set()
    route_anchor = None
    hotel = None
    router = partial(route_summary, cache_only=True) if trial else route_summary
    nightly_places = _nightly_places(verified_days, trip) if optimize_timing else {}
    compared_daily_route = False
    if current_budget():
        current_budget().food_pending = False

    destination_prices = get_destination_prices(trip.destination)
    if destination_prices.get('warning'):
        pricing_notes.add(destination_prices['warning'])
    if not getattr(trip, 'departure_date', None):
        pricing_notes.add(
            'Chưa có ngày khởi hành; không áp dụng điều chỉnh theo '
            'ngày thường, cuối tuần hoặc mùa du lịch. Giá có thể thay đổi '
            'theo thời điểm.'
        )

    if len(source_days) < trip.days:
        required_expense_missing = True
        budget_gaps.append({'message': f'Lịch trình mới có {len(source_days)}/{trip.days} ngày.'})
        warnings.append(
            f'Lịch trình chỉ có {len(source_days)} ngày trong khi '
            f'chuyến đi yêu cầu {trip.days} ngày.'
        )

    for day_index, day in enumerate(
        source_days[:trip.days], 1
    ):
        acts = []
        meal_coverage_by_day[day_index] = set()
        if not optimize_timing and (
            not isinstance(day, dict) or not isinstance(day.get('activities', []), list)
        ):
            continue

        for activity_index, a, place in verified_days[day_index - 1]:
            raw_cost = a.get('estimated_cost')

            if raw_cost is None or isinstance(raw_cost, bool):
                cost = None
            else:
                try:
                    parsed_cost = int(raw_cost)
                    cost = parsed_cost if parsed_cost >= 0 else None
                except (ValueError, TypeError, OverflowError):
                    cost = None

            category = place['category']

            description = str(
                a.get('activity') or ''
            ).lower()
            full_description = (
                description + ' ' +
                str(a.get('location') or '').lower()
            )
            explicit_free_or_included = (
                has_explicit_free_or_included_entry(a)
            )
            cost_details = None

            is_free_accommodation = (
                category == 'accommodation'
                and any(
                    phrase in full_description
                    for phrase in (
                        'lưu trú miễn phí',
                        'khách sạn miễn phí',
                        'miễn phí tiền phòng',
                        'free accommodation',
                        'complimentary stay'
                    )
                )
            )
            if (
                explicit_free_or_included
                and category != 'accommodation'
            ) or is_free_accommodation:
                cost = 0
            elif cost == 0 and category in {
                'transport',
                'accommodation',
                'other'
            }:
                cost = None

            if category == 'food' and not optimize_timing:
                meal = meal_type_for_activity(a)
                if meal in ('breakfast', 'lunch', 'dinner'):
                    meal_coverage_by_day[day_index].add(meal)

                food_destination = destination_from_text(
                    a.get('location'),
                    trip.destination
                )
                quote = (
                    get_food_price(
                        food_destination,
                        meal,
                        budget_level
                    )
                    if meal is not None
                    else None
                )
                if quote and quote.get('uses_general_default'):
                    pricing_notes.add(quote.get('note'))

                if meal is not None and not explicit_free_or_included:
                    reference_cost = estimate_food_cost(
                        meal,
                        trip.people,
                        budget_level,
                        destination=food_destination
                    )
                    used_reference = cost in (None, 0)
                    if used_reference:
                        cost = reference_cost
                    if cost is not None:
                        cost_details = {
                            'category': 'food',
                            'destination': food_destination,
                            'meal': meal,
                            'people': trip.people,
                            'unit_price': quote.get('amount') if quote else None,
                            'unit': quote.get('unit') if quote else None,
                            'quantity': trip.people,
                            'total': cost,
                            'source': (
                                quote.get('source')
                                if used_reference and quote
                                else 'Gemini estimate'
                            ),
                            'verified_on': (
                                quote.get('verified_on')
                                if used_reference and quote
                                else None
                            ),
                            'verification_status': (
                                quote.get('verification_status')
                                if used_reference and quote
                                else 'unverified_estimate'
                            ),
                            'uses_general_default': (
                                quote.get('uses_general_default', True)
                                if quote
                                else True
                            ),
                            'note': (
                                quote.get('note')
                                if used_reference and quote
                                else (
                                    'Tổng do Gemini dự toán; không phải '
                                    'giá dịch vụ đã xác minh.'
                                )
                            )
                        }
                elif explicit_free_or_included and meal is not None:
                    cost_details = {
                        'category': 'food',
                        'destination': food_destination,
                        'meal': meal,
                        'people': trip.people,
                        'quantity': trip.people,
                        'unit': 'VNĐ/người/bữa',
                        'total': 0,
                        'source': 'Explicitly marked free or included',
                        'verified_on': None,
                        'verification_status': 'explicit_free_or_included',
                        'uses_general_default': False,
                        'note': 'Đã được ghi rõ là miễn phí hoặc đã bao gồm.'
                    }

            if category == 'accommodation':
                included_meals = _included_meals(a)
                meal_coverage_by_day[day_index].update(included_meals)

            if category == 'sightseeing' and not optimize_timing:
                sight_destination = destination_from_text(
                    a.get('location'),
                    trip.destination
                )
                quote = None
                if not explicit_free_or_included:
                    quote = get_attraction_price_for_activity(
                        sight_destination,
                        a.get('location'),
                        a.get('activity'),
                        budget_level
                    )
                    reference_cost = estimate_sightseeing_cost(
                        a,
                        trip.people,
                        budget_level,
                        destination=sight_destination
                    )
                    if reference_cost is not None and (
                        cost is None or cost < reference_cost
                    ):
                        cost = reference_cost
                        sightseeing_estimate_present = True
                        if quote and quote.get('note'):
                            pricing_notes.add(quote['note'])

                if explicit_free_or_included:
                    cost = 0
                    cost_details = {
                        'category': 'sightseeing',
                        'destination': sight_destination,
                        'total': 0,
                        'source': 'Explicitly marked free or included',
                        'verified_on': None,
                        'verification_status': 'explicit_free_or_included',
                        'note': 'Chỉ áp dụng khi lịch trình ghi rõ hoạt động miễn phí/đã gồm.'
                    }
                elif cost is not None and cost_details is None:
                    cost_details = {
                        'category': 'sightseeing',
                        'destination': sight_destination,
                        'tickets': trip.people,
                        'unit_price': quote.get('amount') if quote else None,
                        'unit': quote.get('unit') if quote else 'VNĐ/vé',
                        'quantity': trip.people,
                        'total': cost,
                        'source': (
                            quote.get('source')
                            if (
                                quote
                                and quote.get('amount') is not None
                                and cost == quote['amount'] * trip.people
                            )
                            else 'Gemini estimate'
                        ),
                        'verified_on': (
                            quote.get('verified_on')
                            if quote and quote.get('amount') is not None
                            else None
                        ),
                        'verification_status': (
                            quote.get('verification_status')
                            if (
                                quote
                                and quote.get('amount') is not None
                                and cost == quote['amount'] * trip.people
                            )
                            else 'unverified_estimate'
                        ),
                        'note': (
                            quote.get('note')
                            if (
                                quote
                                and quote.get('amount') is not None
                                and cost == quote['amount'] * trip.people
                            )
                            else 'Giá vé chưa được xác minh; cần kiểm tra với đơn vị cung cấp.'
                        )
                    }

            if category == 'other' and cost is not None:
                cost_details = {
                    'category': 'other',
                    'total': cost,
                    'source': 'Gemini estimate',
                    'verified_on': None,
                    'verification_status': 'unverified_estimate',
                    'note': 'Khoản dự toán do Gemini đưa ra; chưa có chứng từ giá.'
                }

            location_name = place['location']
            location_id = place['location_id']
            lat, lng = place['lat'], place['lng']

            if (
                lat is None
                and lng is None
                and location_name != 'Chưa xác định địa điểm'
                and category in {'sightseeing', 'accommodation'}
            ):
                alternative = suggest_verified_alternative(
                    trip.destination,
                    category,
                    location_id,
                )
                if alternative:
                    warnings.append(
                        f"Chưa xác minh được {location_name}. "
                        f"Có thể xem xét {alternative['name']} "
                        f"({alternative['location_id']}) cùng loại; "
                        "cần kiểm tra lại chi phí và thời gian "
                        "trước khi thay thế."
                    )

            if a.get('_checkout_added'):
                cost = 0
                cost_details = {
                    'category': 'accommodation', 'total': 0,
                    'note': 'Thu dọn hành lý và trả phòng, đã gộp vào dự toán lưu trú.',
                }

            scheduled_item = {
                'time': str(a.get('time', '08:00'))[:5],
                'location': location_name[:120] or 'Chưa xác định địa điểm',
                'location_id': location_id,
                'address': place['address'],
                'region': place['region'],
                'role': place['role'],
                'activity': str(
                    a.get('activity', 'Tham quan')
                )[:300],
                'estimated_cost': cost,
                'category': category,
                'cost_details': cost_details,
                '_source_index': activity_index,
                'fixed_time': is_fixed_activity(a),
                'duration_minutes': safe_int(
                    a.get('duration_minutes'),
                    default=activity_duration(a),
                    minimum=15,
                    maximum=1440
                ),
                'travel_minutes': safe_int(
                    a.get('travel_minutes'),
                    default=30,
                    minimum=0,
                    maximum=1440
                ),
                'lat': lat,
                'lng': lng,
                'coordinate_source': place['coordinate_source'],
                'coordinate_source_url': place.get('coordinate_source_url'),
            }
            if optimize_timing:
                if category == 'sightseeing' and place.get('coordinate_source') and valid_coordinates(place):
                    scheduled_item['_sightseeing_evidence'] = place.get('dining_tags')
                if category == 'accommodation':
                    scheduled_item['_lodging_tier'] = _lodging_tier(place)
                    scheduled_item['_lodging_price_level'] = place.get('lodging_price_level')
                _timed_activity(scheduled_item, a, place, trip)
                if a.get('_timing_change'):
                    scheduled_item['timing_change'] = a['_timing_change']
                    if a.get('_original_day'):
                        scheduled_item['original_day'] = a['_original_day']
                    if a.get('_original_venue'):
                        scheduled_item['original_venue'] = a['_original_venue']
                if catalogue is not None and scheduled_item.get('_meal'):
                    scheduled_item['_keep_meal_slot'] = True
                if category == 'food' and _has_verified_venue(place):
                    scheduled_item['dining_type'] = dining_venue_type(place, verified_catalogue=bool(location_id))
            acts.append(scheduled_item)

        if optimize_timing:
            if day_index == trip.days and 'return' in unresolved and getattr(trip, 'return_time', None):
                for item in acts:
                    start, end = item['_window']
                    item['_window'] = start, min(end, to_minutes(trip.return_time))
            if day_index in nightly_places:
                _finish_at_lodging(acts, nightly_places[day_index], day_index, warnings)
            local_date = local_trip_date(trip, day_index)
            fit_hours = partial(_hours_fit, local_date=local_date)
            acts, carry_over_minutes, timing = schedule_day(
                acts, day_index, carry_over_minutes, trip.transport, router, fit_hours,
                compare_driving=trip.days <= 3 and not compared_daily_route,
                buffered=catalogue is not None, anchor=route_anchor, hotel=hotel, recover_closed=catalogue is not None,
            )
            if day_index in nightly_places:
                if not acts or not acts[-1].get('is_overnight'):
                    warnings.append(f'Ngày {day_index}: không đủ thời gian về nơi lưu trú trước nửa đêm, cần điều chỉnh lịch.')
                elif acts[-1]['travel_source'] == 'straight_line_estimate':
                    warnings.append(f"Ngày {day_index}: ước tính {acts[-1]['travel_minutes']} phút về nơi lưu trú "
                                    "theo khoảng cách giữa hai tọa độ và phương tiện đã chọn.")
                elif acts[-1]['travel_source'] == 'draft_estimate':
                    warnings.append(f"Ngày {day_index}: thiếu tọa độ, tạm dự trù {acts[-1]['travel_minutes']} phút "
                                    "về nơi lưu trú, chưa xác định quãng đường và chi phí chặng này.")
            for stop in acts:
                hotel = active_hotel(hotel, stop)
            if catalogue is not None:
                last_stop = next((item for item in reversed(acts) if not item.get('free_rest')), None)
                if last_stop:
                    route_anchor = {**last_stop, '_source_index': 'previous_day'}
                elif not acts:
                    route_anchor = None
            compared_daily_route |= timing['compared_with_osrm']
            for name in timing['removed_activities']:
                warnings.append(f'Ngày {day_index}: {name} không còn khung giờ khả thi, đã bỏ khỏi ngày này.')
            local = timing['local_travel']
            if local and local['source'] != 'osrm':
                warnings.append(
                    f'Ngày {day_index}: thời gian di chuyển nội vùng có chặng ước tính '
                    'do thiếu tuyến phù hợp hoặc tọa độ.'
                )
            routes = (
                {key: local[key] for key in ('distance_km', 'duration_minutes')}
                if local and local['source'] == 'osrm' else None
            )
            meal_coverage_by_day[day_index] = {
                meal_type_for_activity(item) for item in acts if item.get('category') == 'food'
            }
            for item in acts:
                if item['category'] == 'accommodation':
                    meal_coverage_by_day[day_index].update(_included_meals(item))
            return_dinner = None
            for item in acts:
                if item.pop('_meal_venue_closed', False):
                    item.pop('dining_type', None)
                    warnings.append(f'Ngày {day_index}: giờ ăn sau khi xếp tuyến nằm ngoài giờ mở cửa; giữ bữa và chưa xác định quán.')
                item.pop('_keep_meal_slot', None)
                if item.get('_rest'):
                    item['is_rest'] = True
                if item.get('_checkout'):
                    item['is_checkout'] = True
                if item['category'] == 'sightseeing' or (item['category'] == 'food' and valid_coordinates(item)):
                    fit = fit_hours(item.get('_opening_hours'), to_minutes(item['time']), item['duration_minutes'])
                    item['opening_hours_status'] = 'fits' if fit is True else 'closed' if fit is False else 'unverified'
                direction = item.get('intercity_direction')
                if direction and intercity:
                    leg = intercity['legs'][direction]
                    if direction == 'return' and 'dinner' not in meal_coverage_by_day[day_index]:
                        return_dinner = _plan_return_dinner(item, leg, day_index, trip, budget_level)
                        if return_dinner:
                            meal_coverage_by_day[day_index].add('dinner')
                    leg.update(
                        departure_day=day_index, departure_time=item['time'],
                        arrival_day=item['end_day'], arrival_time=item['end_time'],
                    )
                    if item['end_day'] > day_index:
                        warnings.append(
                            f'Chặng {direction == "outbound" and "đi" or "về"} đến lúc {item["end_time"]} '
                            f'ngày {item["end_day"]}.'
                        )
                    if item['end_day'] > trip.days:
                        required_expense_missing = True
                        budget_gaps.append({'category': 'transport', 'day': day_index,
                                            'message': 'Chặng liên tỉnh đến sau ngày cuối của chuyến.'})
                        warnings.append(
                            'Chặng liên tỉnh kéo dài qua số ngày yêu cầu. '
                            'Cần đổi giờ hoặc phương tiện để hoàn thành trong chuyến.'
                        )
                if item.get('_late_checkin') and not item.get('_checkin_hours_known'):
                    warnings.append(
                        f'Ngày {day_index}: khung nhận phòng từ 14:00 là dự kiến, cần xác nhận với nơi lưu trú.'
                    )
            if timing['adjusted_activities']:
                warnings.append(f'Ngày {day_index}: đã điều chỉnh giờ {timing["adjusted_activities"]} hoạt động.')
            if timing['removed_activities']:
                required_expense_missing = True
                for item in timing['unscheduled_activities']:
                    if not item.get('intercity_direction'):
                        budget_gaps.append({'day': day_index, 'message': f'Chưa xếp được {item["location"]}.'})
            timing['replaced_activities'] = sum(item.get('timing_change') == 'venue_replaced' for item in acts)
            timing['moved_to_day'] = sum(item.get('timing_change') == 'moved_day' for item in acts)
            days.append({'day': day_index, 'activities': acts, 'route_summary': routes, 'timing': timing,
                         **({'shared_costs': [return_dinner]} if return_dinner else {}),
                         **({'date': local_date.isoformat()} if local_date else {})})
            continue

        # Thời gian còn lại từ chuyến đi qua đêm hôm trước
        earliest_start = carry_over_minutes

        # Điều chỉnh lịch trình và lấy thời gian kết thúc
        acts, last_end = normalize_schedule(
            acts,
            warnings,
            day_index,
            earliest_start=earliest_start
        )

        places_by_index = {index: place for index, _, place in verified_days[day_index - 1]}
        for activity in acts:
            place = places_by_index[activity['_source_index']]
            if (
                _is_dining_stop(activity, place) and _has_verified_venue(place)
                and _dining_opening(activity, place) is False
            ):
                warnings.append(
                    f'Ngày {day_index}: Giờ ăn sau điều chỉnh nằm ngoài giờ mở cửa '
                    f'được ghi nhận của {activity["location"]}. Chưa xác định quán cho bữa này.'
                )
                activity.update(
                    location='Chưa xác định địa điểm', location_id=None,
                    address=None, lat=None, lng=None, coordinate_source=None,
                )

        # Chỉ chuyển thời gian sang ngày sau nếu
        # hoạt động cuối thực sự là chuyến di chuyển qua đêm.
        carry_over_minutes = 0

        if acts and last_end is not None and last_end > 1440:
            last_activity = acts[-1]

            description = (
                str(last_activity.get('activity', '')) + ' ' +
                str(last_activity.get('location', ''))
            ).lower()

            is_transport = any(
                word in description
                for word in [
                    'xe khách', 'bến xe', 'tàu hỏa',
                    'nhà ga', 'sân bay', 'chuyến bay',
                    'di chuyển liên tỉnh', 'xe giường nằm'
                ]
            )

            if is_transport:
                carry_over_minutes = last_end - 1440

        # Không gọi optimize(acts) vì có thể
        # làm thay đổi thứ tự lịch trình AI.
        routes = route_summary(
            acts,
            trip.transport
        )

        if (
            trip.transport == 'driving'
            and len(acts) > 1
            and routes is None
        ):
            warnings.append(
                f'Ngày {day_index}: Chưa đủ dữ liệu định tuyến '
                'bằng OSRM cho chặng di chuyển trong ngày.'
            )


        days.append({
            'day': day_index,
            'activities': acts,
            'route_summary': routes
        })

    if intercity:
        for direction, leg in intercity['legs'].items():
            if 'departure_time' not in leg:
                required_expense_missing = True
                budget_gaps.append({'category': 'transport',
                                    'message': f'Chưa xếp được chặng {"đi" if direction == "outbound" else "về"}.'})
                warnings.append(f'Chặng {"đi" if direction == "outbound" else "về"} chưa xếp được vào số ngày yêu cầu.')

    route_input = {
        'departure': trip.departure, 'destination': trip.destination, 'transport': trip.transport,
        'days': days, 'intercity_timing': intercity['legs'] if intercity else {},
    }
    expected_directions = None
    if intercity:
        expected_directions = ('outbound', 'return') if intercity['round_trip'] else ('outbound',)
    timing_validation = None
    if optimize_timing:
        route_prices = {}
        trip_route = build_trip_routes(route_input, expected_days=trip.days, expected_directions=expected_directions,
                                       price_targets=route_prices)
        timing_validation = audit_timing(days, trip_route, trip.days)
        if any(timing_validation[key] for key in
               ('overlaps', 'outside_opening_hours', 'duration_outliers', 'insufficient_transfers')):
            required_expense_missing = True
            budget_gaps.append({'message': 'Lịch còn khung giờ cần điều chỉnh trước khi chốt dự toán.'})
            warnings.append('Kiểm tra cuối phát hiện khung giờ cần điều chỉnh trước khi sử dụng.')
        final_stays = []
        for day in days:
            raw_by_index = {index: raw for index, raw, _ in verified_days[day['day'] - 1]}
            final_stays.append({'activities': [
                {**raw_by_index.get(item['_source_index'], {}), **item}
                for item in day['activities'] if item['category'] == 'accommodation'
            ]})
        lodging_plans = _plan_accommodation_stays(final_stays, trip, finalized=True)
        if catalogue is not None and any(plan['nights'] and not any(
            (day['day'], item['_source_index']) in plan['events'] and valid_coordinates(item)
            for day in days for item in day['activities']
            ) for plan in lodging_plans.values()):
            required_expense_missing = True
            incomplete_categories.add('accommodation')
            budget_gaps.append({'category': 'accommodation', 'message': 'Chưa xác minh nơi lưu trú cho toàn bộ số đêm.'})
            warnings.append('Chưa xác minh cơ sở lưu trú cho toàn bộ số đêm. Tiền phòng dùng khung dự toán và cần xác nhận.')
        sightseeing_estimate_present = _price_final_visits_and_meals(
            days, lodging_plans, trip, budget_level, warnings, pricing_notes, meal_coverage_by_day,
            evidence_pricing=catalogue is not None,
        )

    _apply_accommodation_estimates(
        days,
        lodging_plans,
        trip,
        budget_level,
        warnings,
        pricing_notes,
        finalized=optimize_timing,
    )
    in_transit_nights = {night for leg in (intercity['legs'].values() if intercity else [])
                         for night in range(leg.get('departure_day', 1), leg.get('arrival_day', 1))
                         if night < trip.days}
    required_nights = max(0, trip.days - 1 - len(in_transit_nights))
    planned_nights = len({
        night for plan in lodging_plans.values()
        for night in range(plan['start_day'], plan['start_day'] + plan['nights'])
        if night not in in_transit_nights
    }) if catalogue is not None else sum(plan['nights'] for plan in lodging_plans.values())
    if required_nights > planned_nights:
        required_expense_missing = True
        incomplete_categories.add('accommodation')
        budget_gaps.append({'category': 'accommodation',
                            'message': f'Chưa có dự toán lưu trú cho {required_nights - planned_nights} đêm.'})
        warnings.append(
            'Số đêm lưu trú trong lịch trình chưa đủ bao phủ chuyến đi; '
            'dự toán có thể chưa bao gồm đầy đủ tiền phòng.'
        )

    for plan in lodging_plans.values():
        has_included_breakfast = any(
            (day['day'], activity.get('_source_index')) in plan['events']
            and 'breakfast' in _included_meals(activity)
            for day in days
            for activity in day['activities']
        )
        if not has_included_breakfast:
            continue
        start_day = min(event[0] for event in plan['events'])
        for day_index in range(
            start_day + 1,
            min(trip.days, start_day + plan['nights']) + 1
        ):
            meal_coverage_by_day.setdefault(day_index, set()).add(
                'breakfast'
            )

    transport_activities = [
        activity
        for day in days
        for activity in day['activities']
        if activity.get('category') == 'transport'
    ]
    if optimize_timing:
        if _apply_final_transport(days, trip_route, trip, transport_activities, warnings):
            required_expense_missing = True
            incomplete_categories.add('transport')
            transport_details = transport_activities or (days[0].get('shared_costs', []) if days else [])
            unknown_legs = next((item['cost_details'].get('unknown_legs') for item in transport_details
                                 if item.get('category') == 'transport' and item.get('cost_details')), None)
            budget_gaps.append({'category': 'transport', 'message':
                                f'{unknown_legs} chặng chưa đủ dữ liệu để tính chi phí.' if unknown_legs
                                else 'Chưa xác định được chi phí theo phương tiện đã chọn.'})
    elif transport_activities and trip.transport == 'walking':
        target = transport_activities[0]
        walking = estimate_transport_cost_details(
            0,
            trip.people,
            'walking',
            trip.days
        )
        target['estimated_cost'] = 0
        target['cost_details'] = walking['cost_details']
        for activity in transport_activities[1:]:
            activity['estimated_cost'] = 0
            activity['cost_details'] = {
                'category': 'transport',
                'total': 0,
                'verification_status': 'included_in_route_estimate',
                'note': 'Đã gộp vào dự toán toàn tuyến để tránh tính trùng.',
            }

    elif transport_activities:
        route = _transport_route_distance(trip, transport_activities, days)
        route_distance = route['distance_km']
        transport_explicitly_included = any(
            has_explicit_free_or_included_entry(activity)
            for activity in transport_activities
        )
        reference = (
            estimate_transport_cost_details(
                route_distance,
                trip.people,
                trip.transport,
                trip.days
            )
            if route_distance is not None
            else None
        )
        current_transport_cost = sum(
            activity['estimated_cost']
            for activity in transport_activities
            if isinstance(activity.get('estimated_cost'), (int, float))
            and not isinstance(activity.get('estimated_cost'), bool)
            and activity['estimated_cost'] > 0
        )

        if reference is not None and not transport_explicitly_included:
            target = transport_activities[0]
            target['estimated_cost'] = reference['estimated_cost']
            target['cost_details'] = dict(reference['cost_details'])
            target['cost_details']['leg_kind'] = route['leg_kind']
            target['cost_details']['distance_basis'] = {
                'osrm': 'OSRM',
                'mixed': 'OSRM và dữ liệu tuyến một phần hoặc ước tính',
                'straight_line_fallback': 'Dự toán từ tọa độ đường thẳng',
            }[route['basis']]
            if route['basis'] == 'mixed':
                target['cost_details']['note'] = (
                    'Dự toán từ chặng OSRM và phần tuyến có thể ước tính. '
                    'Các chặng chưa đủ dữ liệu cần kiểm tra bổ sung.'
                )
            if route['basis'] == 'straight_line_fallback':
                target['cost_details']['note'] = (
                    'OSRM không cung cấp đủ dữ liệu; quãng đường được suy '
                    'ra từ tọa độ địa lý bằng hệ số đường bộ tham khảo '
                    '1,25. Khung giá chưa xác minh.'
                )

            if current_transport_cost > 0 and (
                current_transport_cost != reference['estimated_cost']
            ):
                warnings.append(
                    'Chi phí di chuyển do Gemini không được giữ làm tổng '
                    'khi backend đã tính lại từ quãng đường và phương tiện.'
                )

            for activity in transport_activities[1:]:
                activity['estimated_cost'] = 0
                activity['cost_details'] = {
                    'category': 'transport',
                    'total': 0,
                    'verification_status': 'included_in_route_estimate',
                    'note': 'Đã gộp vào dự toán toàn tuyến để tránh tính trùng.',
                }
        elif transport_explicitly_included:
            for activity in transport_activities:
                if activity.get('estimated_cost') not in (None, 0):
                    activity['estimated_cost'] = 0
                activity['cost_details'] = {
                    'category': 'transport',
                    'total': 0,
                    'source': 'Explicitly marked included',
                    'verification_status': 'explicit_free_or_included',
                    'note': 'Chi phí đã bao gồm theo lịch trình.',
                }
        else:
            warnings.append(
                'Không đủ tọa độ hoặc dữ liệu định tuyến để tính chi phí '
                'phương tiện bằng backend; không suy diễn quãng đường là 0 km.'
            )
            for activity in transport_activities:
                if activity.get('cost_details') is None:
                    activity['cost_details'] = {
                        'category': 'transport',
                        'mode': trip.transport,
                        'people': trip.people,
                        'total': activity.get('estimated_cost'),
                        'source': 'Gemini estimate',
                        'verified_on': None,
                        'verification_status': 'unverified_estimate',
                        'note': (
                            'Chi phí vận chuyển do Gemini dự toán; backend '
                            'chưa đủ dữ liệu để tính lại từ quãng đường.'
                        ),
                    }

    if not optimize_timing:
        trip_route = build_trip_routes(route_input, expected_days=trip.days, expected_directions=expected_directions)
    if intercity:
        for leg in intercity['legs'].values():
            leg.pop('geometry', None)
    budget = None if trial else current_budget()
    selected_places = []
    for day in days:
        day_places = {index: place for index, _, place in verified_days[day['day'] - 1]}
        for activity in day['activities']:
            place = day_places.get(activity.pop('_source_index'))
            if optimize_timing:
                if activity.get('is_overnight'):
                    place = nightly_places.get(day['day'], place)
                _display_verified_name(activity, place, trip.destination)
                _clean_timing_fields(activity)
                activity.pop('_sightseeing_evidence', None)
            if budget and place and activity.get('coordinate_source') and not activity.get('is_overnight'):
                if activity.get('location_id'):
                    budget.locations_reused.add(activity['location_id'])
                elif place.get('source_verified'):
                    selected_places.append(place)

    if optimize_timing:
        # Preserve the route built before pricing, including the original
        # arrival marker names used for the ends of intercity legs.
        for stop in trip_route['stops']:
            activity = route_prices.get(stop['id'])
            if activity is not None:
                stop['estimated_cost'] = activity.get('estimated_cost')
                if not activity.get('intercity_direction'):
                    stop['location'] = activity['location']

    if budget:
        budget.locations_saved += remember_verified_places(trip.destination, selected_places)
        if budget.skipped:
            warnings.append(
                'Đã giới hạn lượt tra cứu dịch vụ ngoài cho lịch trình này. '
                'Một số địa điểm hoặc tuyến đường có thể chưa xác minh được.'
            )

    for day_index in range(1, min(trip.days, len(days)) + 1):
        covered_meals = meal_coverage_by_day.get(day_index, set())
        required_meals = _required_meals(day_index, intercity) if optimize_timing else {'breakfast', 'lunch', 'dinner'}
        missing_meals = [
            label
            for meal, label in (
                ('breakfast', 'bữa sáng'),
                ('lunch', 'bữa trưa'),
                ('dinner', 'bữa tối')
            )
            if meal in required_meals and meal not in covered_meals
        ]
        if missing_meals:
            required_expense_missing = True
            incomplete_categories.add('food')
            budget_gaps.append({'category': 'food', 'day': day_index,
                                'message': f'Chưa có dự toán cho {", ".join(missing_meals)}.'})
            warnings.append(
                f'Ngày {day_index}: Chưa có hoạt động hoặc thông tin '
                f'đã bao gồm cho {", ".join(missing_meals)}; '
                'dự toán ăn uống có thể chưa đầy đủ.'
            )
        if optimize_timing:
            days[day_index - 1]['timing']['missing_meals'] = missing_meals

    if optimize_timing:
        arrival_day = (intercity['legs'].get('outbound', {}).get('arrival_day', 1) if intercity else 1)
        overnight = trip.days > arrival_day and len(days) >= trip.days
        transitions = [activity for day in days for activity in day['activities']
                       if activity['category'] == 'accommodation']
        timing_validation['missing_checkin'] = overnight and not any(
            _accommodation_transition(item, 'checkin') for item in transitions)
        timing_validation['missing_checkout'] = overnight and not any(
            item.get('is_checkout') for item in days[-1]['activities'])
        timing_validation['unknown_legs'] = trip_route['total']['unknown_legs']
        timing_validation['missing_meals'] = sum(len(day['timing']['missing_meals']) for day in days)

    if not optimize_timing and trip.transport != 'walking':
        if not transport_activities:
            required_expense_missing = True
            warnings.append(
                'Chưa có hoạt động di chuyển riêng; chưa xác định được '
                'chi phí hành trình từ điểm xuất phát đến điểm đến.'
            )
        else:
            leg_kind = _transport_leg_kind(transport_activities)
            if leg_kind is None:
                required_expense_missing = True
                warnings.append(
                    'Chưa xác minh được hoạt động và chi phí chiều về '
                    'nơi xuất phát.'
                )

            if not any(
                activity.get('estimated_cost') is not None
                for activity in transport_activities
            ):
                required_expense_missing = True
                warnings.append(
                    'Chi phí phương tiện chưa xác định được; cần bổ sung '
                    'giá vé, nhiên liệu hoặc chi phí thuê xe phù hợp.'
                )

    if sightseeing_estimate_present:
        warnings.append(
            'Chi phí tham quan trong lịch trình là giá dự toán tham khảo, '
            'không phải giá dịch vụ trực tiếp đã xác minh.'
        )
    requested_services = {normalize_name(service) for service in getattr(trip, 'sightseeing_services', ())}
    unmatched_service_count = 0
    if requested_services:
        matched_services = {
            service for day in days for item in day['activities']
            for charge in (item.get('cost_details') or {}).get('charges', [])
            for service in charge['selected_services']
        }
        unmatched_service_count = len(requested_services - matched_services)
        if unmatched_service_count:
            required_expense_missing = True
            incomplete_categories.add('sightseeing')
            budget_gaps.append({'category': 'sightseeing',
                                'message': f'Chưa tính được giá cho {unmatched_service_count} dịch vụ đã chọn.'})
            pricing_notes.add('Chưa tính được giá của một số dịch vụ tham quan đã chọn vì chưa ghép được địa điểm hoặc hạng vé.')

    categories = (
        'transport',
        'accommodation',
        'food',
        'sightseeing',
        'other'
    )
    daily = daily_budget_totals(days, budget_level)
    incomplete_categories.update(category for day in daily for category in day['incomplete_categories'])
    breakdown = {category: sum(day['breakdown'][category] for day in daily) for category in categories}
    subtotal = sum(breakdown.values())
    unknown_cost_count = sum(day['unknown_cost_count'] for day in daily) + unmatched_service_count
    reserve_rate = PRICE_RANGES[budget_level]['reserve']
    reserve_amount = calculate_reserve(subtotal, budget_level)
    estimated_total = subtotal + reserve_amount
    budget_status = calculate_budget_status(
        estimated_total,
        trip.budget
    )
    is_complete = (
        unknown_cost_count == 0
        and not required_expense_missing
    )

    if not is_complete:
        warnings.append(
            (f'Có {unknown_cost_count} khoản chưa xác định được chi phí. ' if unknown_cost_count
             else 'Lịch trình còn nội dung cần xác nhận. ') +
            'Tổng kinh phí chưa đầy đủ; chưa thể kết luận chuyến đi nằm '
            'trong ngân sách.'
        )

    if estimated_total > trip.budget:
        warnings.append(
            'Tổng kinh phí dự kiến đã bao gồm dự phòng vượt ngân sách. '
            'Hãy điều chỉnh lịch trình.'
        )

    for note in sorted(note for note in pricing_notes if note):
        message = f'Ghi chú giá: {note}'
        if message not in warnings:
            warnings.append(message)

    if optimize_timing:
        logging.getLogger(__name__).info(
            'itinerary stages days=%s catalog=%s draft=%s verified=%s enriched=%s scheduled=%s '
            'unresolved=%s unknown_legs=%s',
            trip.days, len(catalogue or []),
            [len(day.get('activities') or []) if isinstance(day, dict) else 0 for day in source_days],
            verified_counts, [len(day) for day in verified_days], [len(day['activities']) for day in days],
            unresolved, trip_route['total']['unknown_legs'],
        )
    mark_overnight_stays(days, trip_route)
    return {
        'destination': trip.destination,
        'departure': trip.departure,
        'transport': trip.transport,
        'days': days,
        'trip_route': trip_route,
        **({'intercity_timing': intercity['legs'] if intercity else {}, 'timezone': VIETNAM_TIMEZONE,
            'timing_validation': timing_validation} if optimize_timing else {}),
        'total_estimated_cost': subtotal,
        'budget_summary': {
            'budget_level': budget_level,
            'budget': trip.budget,
            'breakdown': breakdown,
            'subtotal': subtotal,
            'reserve_rate': reserve_rate,
            'reserve_amount': reserve_amount,
            'estimated_total': estimated_total,
            'remaining': budget_status['remaining'],
            'exceeded': budget_status['exceeded'],
            'pricing_notes': sorted(
                note for note in pricing_notes if note
            ),
            'within_budget': (
                budget_status['within_budget']
                if is_complete
                else None
            ),
            'unknown_cost_count': unknown_cost_count,
            **({'budget_gaps': budget_gaps} if budget_gaps else {}),
            **({'daily_breakdown': daily, 'incomplete_categories': sorted(incomplete_categories), 'allocation_note':
                'Tiền phòng ghi vào ngày đầu của kỳ lưu trú. Chi phí di chuyển chung ghi vào ngày của hoạt động di chuyển đầu tiên, hoặc ngày đầu nếu lịch chỉ có chặng nội vùng.'}
               if optimize_timing else {}),
            'is_complete': is_complete
        }
    }
