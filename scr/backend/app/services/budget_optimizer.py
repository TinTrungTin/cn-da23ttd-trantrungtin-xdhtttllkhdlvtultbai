import re
from math import isfinite

from .budget_service import (
    PRICE_RANGES,
    calculate_budget_status,
    calculate_reserve,
    estimate_food_cost,
    estimate_hotel_cost,
    estimate_transport_cost_details,
)
from .destination_price_service import destination_from_text
from .destination_price_service import get_attraction_price_for_activity
from .location_service import normalize_name


CATEGORIES = {
    'transport': 'Di chuyển',
    'accommodation': 'Lưu trú',
    'food': 'Ăn uống',
    'sightseeing': 'Tham quan',
    'other': 'Chi phí khác'
}

MEAL_KEYWORDS = {
    'breakfast': ('ăn sáng', 'bữa sáng', 'breakfast'),
    'lunch': ('ăn trưa', 'bữa trưa', 'lunch'),
    'dinner': ('ăn tối', 'bữa tối', 'dinner')
}

LOWER_LEVEL = {
    'premium': 'standard',
    'standard': 'economy'
}
PRICE_CLAIM = re.compile(
    r'\d[\d.,]*\s*(?:vnđ|vnd|đồng|usd|eur|%)(?!\w)',
    re.IGNORECASE
)
NUMERIC_SAVINGS_CLAIM = re.compile(
    r'(?:tiết kiệm|giảm|giá|chi phí|mức phí)\D{0,16}\d[\d.,]*',
    re.IGNORECASE
)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    try:
        valid = isfinite(value) and value >= 0
    except OverflowError:
        valid = False

    if not valid:
        return None

    return value


def validate_ai_suggestions(raw_suggestions):
    """Keep only qualitative suggestions; never trust Gemini cost values."""
    if raw_suggestions is None:
        return [], 0

    if not isinstance(raw_suggestions, list):
        return [], 1

    suggestions = []
    rejected = 0
    numeric_fields = (
        'current_cost',
        'alternative_cost',
        'estimated_savings'
    )

    for item in raw_suggestions[:10]:
        if not isinstance(item, dict):
            rejected += 1
            continue

        category = item.get('category')
        description = item.get('description')
        reason = item.get('reason')

        if (
            not isinstance(category, str)
            or category not in CATEGORIES
            or not isinstance(description, str)
            or not description.strip()
            or not isinstance(reason, str)
            or not reason.strip()
            or PRICE_CLAIM.search(description)
            or PRICE_CLAIM.search(reason)
            or NUMERIC_SAVINGS_CLAIM.search(description)
            or NUMERIC_SAVINGS_CLAIM.search(reason)
        ):
            rejected += 1
            continue

        valid_numbers = True

        for field in numeric_fields:
            if field not in item or item[field] is None:
                continue

            if _number(item[field]) is None:
                valid_numbers = False
                break

        if not valid_numbers:
            rejected += 1
            continue

        suggestions.append({
            'category': category,
            'description': description.strip()[:500],
            'reason': reason.strip()[:500]
        })

    return suggestions, rejected


def _activity_costs(itinerary):
    activities = []

    for day in itinerary.get('days', []):
        if not isinstance(day, dict):
            continue

        day_activities = day.get('activities', [])
        if isinstance(day_activities, list):
            activities.extend(
                activity
                for activity in day_activities
                if isinstance(activity, dict)
            )

    return activities


def _cheapest_food_cost(
    meal,
    people,
    current_cost,
    destination,
    candidate_levels,
):
    alternatives = [
        estimate_food_cost(
            meal,
            people,
            level,
            destination=destination
        )
        for level in candidate_levels
    ]
    valid = [
        amount
        for amount in alternatives
        if amount is not None and amount < current_cost
    ]
    return min(valid) if valid else None


def _cheapest_lower_hotel_cost(
    people,
    nights,
    current_cost,
    destination,
    rooms,
    capacity,
    candidate_levels,
):
    alternatives = [
        estimate_hotel_cost(
            people,
            nights,
            level,
            destination=destination,
            room_count=rooms,
            room_capacity=capacity,
        )
        for level in candidate_levels
    ]
    valid = [
        amount
        for amount in alternatives
        if amount is not None and amount < current_cost
    ]
    return min(valid) if valid else None


def _route_transport_alternative(itinerary, activities, trip):
    if getattr(trip, 'transport', None) != 'driving':
        return None

    route_saving_km = 0.0
    complete_days = 0
    for day in itinerary.get('days', []):
        if not isinstance(day, dict):
            continue
        comparison = day.get('route_comparison')
        if not isinstance(comparison, dict) or comparison.get('applied'):
            continue
        if comparison.get('excluded_activities', 0) != 0:
            continue
        before = comparison.get('before')
        after = comparison.get('after')
        before_distance = (
            _number(before.get('distance_km'))
            if isinstance(before, dict) else None
        )
        after_distance = (
            _number(after.get('distance_km'))
            if isinstance(after, dict) else None
        )
        if (
            before_distance is None
            or after_distance is None
            or after_distance >= before_distance
        ):
            continue
        route_saving_km += before_distance - after_distance
        complete_days += 1

    if route_saving_km <= 0 or complete_days == 0:
        return None

    for activity in activities:
        if activity.get('category') != 'transport':
            continue
        current_cost = _number(activity.get('estimated_cost'))
        details = activity.get('cost_details')
        if current_cost is None or not isinstance(details, dict):
            continue
        distance = _number(details.get('distance_km'))
        if distance is None or distance < route_saving_km:
            continue
        if details.get('mode') != 'driving':
            continue

        days = details.get('days', getattr(trip, 'days', 1))
        if not isinstance(days, int) or isinstance(days, bool) or days < 1:
            continue
        people = getattr(trip, 'people', None)
        if not isinstance(people, int) or isinstance(people, bool) or people < 1:
            continue

        before = estimate_transport_cost_details(
            distance,
            people,
            'driving',
            days,
        )
        after_distance = distance - route_saving_km
        after = estimate_transport_cost_details(
            after_distance,
            people,
            'driving',
            days,
        )
        if (
            before is None
            or after is None
            or before['estimated_cost'] != current_cost
            or after['estimated_cost'] >= current_cost
        ):
            continue
        return {
            'current': current_cost,
            'alternative': after['estimated_cost'],
            'saved_km': round(route_saving_km, 1),
            'days': complete_days,
        }
    return None


def _make_suggestion(
    category,
    description,
    reason,
    current_cost=None,
    alternative_cost=None,
    estimated_savings=None
):
    return {
        'category': category,
        'description': description,
        'reason': reason,
        'current_cost': current_cost,
        'alternative_cost': alternative_cost,
        'estimated_savings': estimated_savings
    }


def calculate_optimized_budget(
    original_breakdown,
    alternative_breakdown,
    level,
    budget,
):
    """Calculate an alternative budget without mutating the itinerary."""
    original = {
        category: _number(original_breakdown.get(category)) or 0
        for category in CATEGORIES
    }
    proposed = {}
    for category in CATEGORIES:
        alternative = _number(alternative_breakdown.get(category))
        proposed[category] = (
            alternative
            if alternative is not None
            else original[category]
        )

    original_subtotal = sum(original.values())
    proposed_subtotal = sum(proposed.values())
    if level not in PRICE_RANGES:
        return None

    original_reserve = calculate_reserve(original_subtotal, level)
    proposed_reserve = calculate_reserve(proposed_subtotal, level)
    original_total = original_subtotal + original_reserve
    proposed_total = proposed_subtotal + proposed_reserve
    savings = max(0, original_total - proposed_total)

    if budget is not None:
        budget_status = calculate_budget_status(proposed_total, budget)
        proposed_exceeded = budget_status['exceeded']
        proposed_remaining = budget_status['remaining']
        within_budget = budget_status['within_budget']
    else:
        proposed_exceeded = None
        proposed_remaining = None
        within_budget = None

    return {
        'original_subtotal': original_subtotal,
        'original_reserve': original_reserve,
        'original_total': original_total,
        'proposed_breakdown': proposed,
        'proposed_subtotal': proposed_subtotal,
        'proposed_reserve': proposed_reserve,
        'proposed_total': proposed_total,
        'estimated_savings': savings,
        'savings_percent': (
            savings / original_total * 100
            if original_total > 0
            else 0
        ),
        'proposed_remaining': proposed_remaining,
        'proposed_exceeded': proposed_exceeded,
        'within_budget': within_budget,
    }


def build_budget_optimization(
    itinerary,
    trip,
    ai_suggestions=None
):
    """Calculate read-only, evidence-based budget alternatives."""
    itinerary = itinerary if isinstance(itinerary, dict) else {}
    summary = itinerary.get('budget_summary')
    summary = summary if isinstance(summary, dict) else {}

    activities = _activity_costs(itinerary)
    unknown_cost_count = sum(
        activity.get('estimated_cost') is None
        for activity in activities
    )

    if isinstance(summary.get('unknown_cost_count'), int):
        unknown_cost_count = max(
            unknown_cost_count,
            summary['unknown_cost_count']
        )

    is_complete = (
        summary.get('is_complete') is True
        and unknown_cost_count == 0
    )
    budget = _number(summary.get('budget'))
    if budget is None:
        budget = _number(getattr(trip, 'budget', None))

    level = summary.get('budget_level')
    if level not in PRICE_RANGES:
        level = None

    breakdown = summary.get('breakdown')
    if not isinstance(breakdown, dict):
        breakdown = {}
        for activity in activities:
            category = activity.get('category')
            amount = _number(activity.get('estimated_cost'))
            if category in CATEGORIES and amount is not None:
                breakdown[category] = (
                    breakdown.get(category, 0) + amount
                )

    category_costs = {
        category: _number(breakdown.get(category))
        for category in CATEGORIES
    }
    proposed_category_costs = dict(category_costs)

    subtotal = _number(summary.get('subtotal'))
    if subtotal is None and all(
        amount is not None for amount in category_costs.values()
    ):
        subtotal = sum(category_costs.values())

    reserve = _number(summary.get('reserve_amount'))
    if reserve is None and subtotal is not None and level:
        reserve = calculate_reserve(subtotal, level)

    original_total = _number(summary.get('estimated_total'))
    if (
        original_total is None
        and subtotal is not None
        and reserve is not None
    ):
        original_total = subtotal + reserve

    known_over_budget = (
        budget is not None
        and original_total is not None
        and original_total > budget
    )

    suggestions = []
    quantified_savings = 0
    quantified_categories = set()
    people = getattr(trip, 'people', None)
    days = getattr(trip, 'days', None)
    lower_level = LOWER_LEVEL.get(level)
    final_accounting = isinstance(summary.get('daily_breakdown'), list)
    alternative_level = lower_level or level
    candidate_levels = (
        (alternative_level,)
        if alternative_level in PRICE_RANGES and not final_accounting
        else ()
    )

    hotel_activities = [
        activity
        for activity in activities
        if activity.get('category') == 'accommodation'
    ]
    if (
        isinstance(people, int)
        and not isinstance(people, bool)
        and people > 0
        and candidate_levels
        and hotel_activities
    ):
        known_stays = [
            activity
            for activity in hotel_activities
            if (
                _number(activity.get('estimated_cost')) is not None
                and _number(activity.get('estimated_cost')) > 0
            )
        ]
        current_known_stays = 0
        alternative_known_stays = 0
        optimized_stays = 0

        for activity in known_stays:
            details = activity.get('cost_details')
            details = details if isinstance(details, dict) else {}
            nights = details.get('nights')
            rooms = details.get('rooms')
            capacity = details.get('room_capacity')
            if (
                not isinstance(nights, int)
                or isinstance(nights, bool)
                or nights < 1
            ):
                if details or not isinstance(days, int) or days < 2:
                    continue
                nights = days - 1

            if rooms is not None and (
                not isinstance(rooms, int)
                or isinstance(rooms, bool)
                or rooms < 1
            ):
                continue
            if capacity is not None and (
                not isinstance(capacity, int)
                or isinstance(capacity, bool)
                or capacity < 1
            ):
                continue

            destination = destination_from_text(
                details.get('destination')
                or activity.get('location'),
                itinerary.get('destination')
                or getattr(trip, 'destination', None)
            )
            current_cost = _number(activity.get('estimated_cost'))
            alternative = _cheapest_lower_hotel_cost(
                people,
                nights,
                current_cost,
                destination,
                rooms,
                capacity,
                candidate_levels,
            )
            if alternative is None:
                continue
            current_known_stays += current_cost
            alternative_known_stays += alternative
            optimized_stays += 1

        saving = current_known_stays - alternative_known_stays
        if optimized_stays and saving > 0:
            suggestions.append(_make_suggestion(
                'accommodation',
                (
                    f'Cân nhắc phân khúc {alternative_level} có giá thấp '
                    'hơn, giữ nguyên số phòng và số đêm.'
                ),
                (
                    f'Có khung giá thay thế thấp hơn cho {optimized_stays} '
                    'khoản lưu trú đã biết; chưa xác minh với nhà cung cấp.'
                ),
                current_known_stays,
                alternative_known_stays,
                saving
            ))
            quantified_savings += saving
            quantified_categories.add('accommodation')
            known_category_cost = category_costs['accommodation']
            if known_category_cost is not None:
                proposed_category_costs['accommodation'] = max(
                    0,
                    known_category_cost - saving
                )

    if (
        isinstance(people, int)
        and not isinstance(people, bool)
        and people > 0
        and candidate_levels
    ):
        current_meals = 0
        alternative_meals = 0
        meal_count = 0

        for activity in activities:
            if activity.get('category') != 'food':
                continue

            current_cost = _number(activity.get('estimated_cost'))
            if current_cost is None or current_cost == 0:
                continue

            description = (
                str(activity.get('activity') or '') + ' ' +
                str(activity.get('location') or '')
            ).lower()

            meal = next(
                (
                    meal_key
                    for meal_key, keywords in MEAL_KEYWORDS.items()
                    if any(keyword in description for keyword in keywords)
                ),
                None
            )
            if meal is None:
                continue

            destination = destination_from_text(
                activity.get('location'),
                itinerary.get('destination')
                or getattr(trip, 'destination', None)
            )
            alternative_meal = _cheapest_food_cost(
                meal,
                people,
                current_cost,
                destination,
                candidate_levels,
            )
            if alternative_meal is None:
                continue
            current_meals += current_cost
            alternative_meals += alternative_meal
            meal_count += 1

        saving = max(0, current_meals - alternative_meals)
        if meal_count and saving > 0:
            suggestions.append(_make_suggestion(
                'food',
                'Cân nhắc lựa chọn ăn uống có khung giá thấp hơn; vẫn giữ đủ các bữa chính.',
                (
                    f'Đối chiếu {meal_count} bữa đã biết với khung '
                    f'giá địa phương thấp hơn ({alternative_meals:,} VNĐ '
                    'cho các bữa được đối chiếu).'
                ),
                current_meals,
                alternative_meals,
                saving
            ))
            quantified_savings += saving
            quantified_categories.add('food')
            known_category_cost = category_costs['food']
            if known_category_cost is not None:
                proposed_category_costs['food'] = max(
                    0,
                    known_category_cost - saving
                )

    if (
        isinstance(people, int)
        and not isinstance(people, bool)
        and people > 0
        and candidate_levels
    ):
        current_sightseeing = 0
        alternative_sightseeing = 0
        sight_count = 0

        for activity in activities:
            if activity.get('category') != 'sightseeing':
                continue

            current_cost = _number(activity.get('estimated_cost'))
            if current_cost is None or current_cost <= 0:
                continue

            destination = destination_from_text(
                activity.get('location'),
                itinerary.get('destination')
                or getattr(trip, 'destination', None)
            )
            details = activity.get('cost_details')
            details = details if isinstance(details, dict) else {}
            if details.get('charges'):
                # Published tariffs and reference estimates are not discounts for the same visit.
                continue
            tickets = details.get('quantity', details.get('tickets', people))
            if (
                not isinstance(tickets, int)
                or isinstance(tickets, bool)
                or tickets < 1
            ):
                continue
            alternative_costs = []
            for candidate_level in candidate_levels:
                quote = get_attraction_price_for_activity(
                    destination,
                    activity.get('location'),
                    activity.get('activity'),
                    candidate_level
                )
                if quote is not None and quote.get('amount') is not None:
                    alternative_costs.append(
                        round(quote['amount'] * tickets)
                    )
            lower_costs = [
                amount for amount in alternative_costs
                if amount < current_cost
            ]
            if not lower_costs:
                continue
            alternative_cost = min(lower_costs)
            if alternative_cost >= current_cost:
                continue

            current_sightseeing += current_cost
            alternative_sightseeing += alternative_cost
            sight_count += 1

        saving = max(
            0,
            current_sightseeing - alternative_sightseeing
        )
        if sight_count and saving > 0:
            suggestions.append(_make_suggestion(
                'sightseeing',
                'Cân nhắc mức vé thấp hơn đã có trong khung giá cho hoạt động này.',
                (
                    f'So sánh {sight_count} hoạt động có khung giá thay thế '
                    'hợp lệ; giữ nguyên các địa điểm không có giá thay thế.'
                ),
                current_sightseeing,
                alternative_sightseeing,
                saving
            ))
            quantified_savings += saving
            quantified_categories.add('sightseeing')
            known_category_cost = category_costs['sightseeing']
            if known_category_cost is not None:
                proposed_category_costs['sightseeing'] = max(
                    0,
                    known_category_cost - saving
                )

    transport_alternative = _route_transport_alternative(
        itinerary,
        activities,
        trip,
    ) if not final_accounting or (known_over_budget and is_complete) else None
    if (
        transport_alternative is not None
        and category_costs['transport'] is not None
    ):
        saving = (
            transport_alternative['current']
            - transport_alternative['alternative']
        )
        if saving > 0:
            suggestions.append(_make_suggestion(
                'transport',
                'Dùng thứ tự điểm dừng đã được thuật toán tuyến đường đề xuất; giữ nguyên phương tiện.',
                (
                    f'Tuyến tối ưu giảm {transport_alternative["saved_km"]} '
                    'km trên các ngày đủ tọa độ; mức tiết kiệm được tính '
                    'theo cùng khung chi phí ô tô.'
                ),
                transport_alternative['current'],
                transport_alternative['alternative'],
                saving,
            ))
            quantified_savings += saving
            quantified_categories.add('transport')
            proposed_category_costs['transport'] = max(
                0,
                category_costs['transport'] - saving,
            )

    normalized_ai, _ = validate_ai_suggestions(ai_suggestions)
    if final_accounting:
        constraint_changes = re.compile(r'\b(?:doi|giam|tang|bo|rut ngan)\s+(?:so\s+)?'
                                        r'(?:nguoi|khach|ngay|dem|phuong tien|diem den|bua)\b')
        normalized_ai = [item for item in normalized_ai if known_over_budget and not constraint_changes.search(
            normalize_name(f"{item['description']} {item['reason']}")
        )]
    for suggestion in normalized_ai:
        category = suggestion['category']
        if category in quantified_categories:
            continue

        suggestions.append(_make_suggestion(
            category,
            suggestion['description'],
            suggestion['reason']
        ))
        quantified_categories.add(category)

    if known_over_budget:
        fallback_advice = {
            'accommodation': (
                'So sánh cơ sở lưu trú cùng khu vực và ngày ở; '
                'không bỏ qua số đêm hoặc phòng cần thiết.',
                'Chưa có phương án thay thế cụ thể để tính số tiền tiết kiệm.'
            ),
            'food': (
                'Ưu tiên quán ăn địa phương phù hợp ngân sách; '
                'không bỏ bữa sáng, trưa hoặc tối.',
                'Chưa đủ dữ liệu cho từng bữa để tính giá thay thế.'
            ),
            'transport': (
                'Gom các địa điểm gần nhau và giữ nguyên phương tiện '
                'người dùng đã chọn.',
                (
                    'Không quy đổi quãng đường OSRM thành tiền tiết kiệm '
                    'để tránh tính trùng hoặc giả định sai chi phí.'
                )
            ),
            'sightseeing': (
                'Cân nhắc hoạt động thay thế phù hợp sở thích, '
                'giữ lại các địa điểm chính và xác minh giá trước khi đổi.',
                'Chưa có lựa chọn và giá thay thế cụ thể để tính tiết kiệm.'
            ),
            'other': (
                'Rà soát các khoản tùy chọn nhưng giữ nguyên chi phí '
                'bắt buộc của chuyến đi.',
                'Chưa có phương án thay thế cụ thể để tính số tiền tiết kiệm.'
            )
        }

        for category, (description, reason) in fallback_advice.items():
            unresolved = category in (summary.get('incomplete_categories') or [])
            if (
                (category_costs.get(category) in (None, 0) and not unresolved)
                or category in quantified_categories
            ):
                continue

            suggestions.append(_make_suggestion(
                category,
                description,
                reason,
                current_cost=category_costs[category] or None
            ))
            quantified_categories.add(category)

    proposed_subtotal = None
    proposed_reserve = None
    proposed_total = None
    estimated_savings = None
    savings_percent = None
    savings_status = 'unknown'
    status = None

    if subtotal is not None and level:
        proposed_category_values = [
            proposed_category_costs.get(category)
            for category in CATEGORIES
        ]
        if all(
            amount is not None
            for amount in proposed_category_values
        ):
            proposed_subtotal = sum(proposed_category_values)
        else:
            proposed_subtotal = max(0, subtotal - quantified_savings)
        proposed_reserve = calculate_reserve(
            proposed_subtotal,
            level
        )
        proposed_total = proposed_subtotal + proposed_reserve

        if original_total is not None:
            if quantified_savings > 0:
                estimated_savings = max(0, original_total - proposed_total)
                savings_status = (
                    'calculated' if is_complete else 'partial'
                )
            elif quantified_savings == 0 and is_complete:
                estimated_savings = 0
                savings_status = 'zero'
            else:
                estimated_savings = 0
                savings_status = 'unknown'
            savings_percent = (
                estimated_savings / original_total * 100
                if (
                    estimated_savings is not None
                    and original_total > 0
                )
                else 0
            )

        if budget is not None:
            status = calculate_budget_status(proposed_total, budget)

    within_budget = None
    if status is not None:
        if status['within_budget'] is False:
            within_budget = False
        elif is_complete:
            within_budget = True

    return {
        'available': bool(suggestions),
        'original_total': original_total,
        'proposed_total': proposed_total,
        'proposed_subtotal': proposed_subtotal,
        'proposed_breakdown': proposed_category_costs,
        'proposed_reserve': proposed_reserve,
        'proposed_remaining': (
            status['remaining'] if status is not None else None
        ),
        'proposed_exceeded': (
            status['exceeded'] if status is not None else None
        ),
        'estimated_savings': estimated_savings,
        'savings_percent': savings_percent,
        'savings_status': savings_status,
        'note': (
            'Ngân sách chưa đủ theo dự toán hiện có. Chưa có phương án đã kiểm chứng để tính mức giảm.'
            if final_accounting and known_over_budget and not quantified_savings else
            'Có chi phí chưa xác định; phương án chỉ áp dụng phép tính '
            'cho các khoản đã biết.'
            if quantified_savings > 0 and not is_complete
            else (
                'Không có khung giá thay thế thấp hơn đủ căn cứ cho các '
                'khoản đã biết.'
                if quantified_savings == 0 and is_complete
                else (
                    'Chưa đủ dữ liệu để xác định khoản tiết kiệm; '
                    'chi phí chưa rõ không được đưa vào phép tính.'
                    if quantified_savings == 0
                    else 'Khoản tiết kiệm được tính từ các phương án giá hiện có.'
                )
            )
        ),
        'suggestions': suggestions,
        'within_budget': within_budget,
        'is_complete': is_complete,
        'applied': False
    }
