from copy import deepcopy
from math import radians, sin, cos, asin, sqrt

from .maps_service import (
    coordinate_runs,
    route_summary,
    valid_coordinates
)


def km(a, b):
    lat1, lon1, lat2, lon2 = map(
        radians,
        [
            float(a['lat']),
            float(a['lng']),
            float(b['lat']),
            float(b['lng'])
        ]
    )

    x = (
        sin((lat2 - lat1) / 2) ** 2
        + cos(lat1) * cos(lat2)
        * sin((lon2 - lon1) / 2) ** 2
    )

    return 6371 * 2 * asin(sqrt(max(0, min(1, x))))


def total_distance(activities):
    return sum(
        km(a, b)
        for a, b in zip(
            activities, activities[1:]
        )
    )


# Thuật toán Nearest Neighbor
def nearest_neighbor(activities):
    if len(activities) < 4:
        return activities[:]

    ordered = deepcopy(activities)
    i = 1

    while i < len(ordered) - 1:
        if not is_flexible(ordered[i]):
            i += 1
            continue

        j = i
        while (
            j < len(ordered) - 1
            and is_flexible(ordered[j])
        ):
            j += 1

        block = ordered[i:j]
        pending = block[:]
        optimized_block = []
        current = ordered[i - 1]

        while pending:
            nearest = min(
                pending,
                key=lambda point: km(current, point)
            )
            optimized_block.append(nearest)
            pending.remove(nearest)
            current = nearest

        ordered[i:j] = optimized_block
        i = j

    return ordered


# Thuật toán 2-opt
def two_opt(activities):
    best = activities[:]
    improved = True

    while improved:
        improved = False

        for i in range(1, len(best) - 2):
            for j in range(i + 1, len(best) - 1):
                if not all(
                    is_flexible(a)
                    for a in best[i:j + 1]
                ):
                    continue

                candidate = (
                    best[:i]
                    + best[i:j + 1][::-1]
                    + best[j + 1:]
                )

                if (
                    total_distance(candidate)
                    < total_distance(best) - 0.000001
                ):
                    best = candidate
                    improved = True

    return best


# Chỉ xem xét các hoạt động tham quan
def is_flexible(activity):
    return (
        activity.get('category') == 'sightseeing'
        and not any(activity.get(key) for key in ('fixed_time', '_protected', '_appointment', 'is_overnight'))
        and activity.get('role') not in {'departure', 'destination', 'transit', 'accommodation', 'food', 'return'}
        and valid_coordinates(activity)
    )


def propose_route(activities):
    ordered = deepcopy(activities)

    if len(ordered) < 4:
        return ordered

    improved = True

    while improved:
        improved = False
        best_distance = total_distance(ordered)

        # Giữ nguyên điểm đầu và điểm cuối
        for i in range(1, len(ordered) - 2):

            if not is_flexible(ordered[i]):
                continue

            for j in range(i + 1, len(ordered) - 1):

                if not is_flexible(ordered[j]):
                    continue

                # Không hoán đổi qua hoạt động cố định
                if not all(
                    is_flexible(a)
                    for a in ordered[i:j + 1]
                ):
                    continue

                candidate = deepcopy(ordered)

                candidate[i], candidate[j] = (
                    candidate[j],
                    candidate[i]
                )

                candidate_distance = total_distance(
                    candidate
                )

                if candidate_distance < best_distance - 0.000001:
                    ordered = candidate
                    best_distance = candidate_distance
                    improved = True

    return ordered


# Giữ tương thích với mã nguồn cũ.
# Không tự động thay đổi lịch trình.
def optimize(activities):
    return deepcopy(activities)


# So sánh tuyến đường bằng OSRM
def propose_schedule_route(activities):
    """Reuse nearest-neighbor and 2-opt without crossing unmapped anchors."""
    candidate = activities[:]
    indexed = list(enumerate(activities))
    for run in coordinate_runs(indexed, point=lambda entry: entry[1]):
        original = [activity for _, activity in run]
        proposals = (two_opt(original), two_opt(nearest_neighbor(original)))
        candidate[run[0][0]:run[-1][0] + 1] = min((original, *proposals), key=total_distance)
    return candidate


def compare_routes(activities, transport='driving'):
    original = deepcopy(activities)

    if transport != 'driving':
        return None

    total_activities = len(original)

    # A comparison must use every stop in the proposed order.
    if not all(valid_coordinates(activity) for activity in original):
        return None

    print(
        f"OSRM: {len(original)}/{total_activities} "
        "hoạt động có tọa độ hợp lệ"
    )

    if len(original) < 2:
        return None

    before = route_summary(original, transport)

    if before is None:
        return None

    flexible_count = sum(
    1 for a in original
    if is_flexible(a)
    )

    print(
    f"[OPTIMIZER] {flexible_count}/{len(original)} "
    "hoạt động linh hoạt",
    flush=True
    )

    candidate = propose_route(original)

    if candidate == original:
        after = before.copy()
    else:
        after = route_summary(candidate, transport)

    if after is None:
        return None

    # Không chấp nhận phương án kém hơn.
    if (
        after['distance_km'] >= before['distance_km']
        or after['duration_minutes']
        > before['duration_minutes']
    ):
        candidate = original
        after = before.copy()

    return route_comparison(
        before, after,
        [a.get('location', '') for a in original],
        [a.get('location', '') for a in candidate],
        total_activities,
    )


def route_comparison(before, after, original_order, optimized_order, total_activities, *, applied=False):
    compared = len(original_order)
    is_complete = compared == total_activities
    saved_km = round(
        before['distance_km']
        - after['distance_km'], 1
    )

    saved_minutes = (
        before['duration_minutes']
        - after['duration_minutes']
    )

    improvement = (
        round(
            saved_km / before['distance_km'] * 100,
            2
        )
        if before['distance_km'] > 0
        else 0
    )

    return {
        'before': before,
        'after': after,
        'total_activities': total_activities,
        'compared_activities': compared,
        'excluded_activities': total_activities - compared,
        'complete': is_complete,
        'optimization_scope': (
            'complete' if is_complete else 'partial'
        ),
        'status': (
            'comparison_complete'
            if is_complete
            else 'incomplete_coordinates'
        ),
        'saved_km': saved_km,
        'saved_minutes': saved_minutes,
        'improvement_percent': improvement,
        'original_order': original_order,
        'optimized_order': optimized_order,
        'applied': applied,
    }
