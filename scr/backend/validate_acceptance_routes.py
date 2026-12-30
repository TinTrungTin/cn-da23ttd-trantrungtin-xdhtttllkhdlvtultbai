"""Controlled orders of real catalogue points. Pass --live for one OSRM pair."""
import csv
import sys
from pathlib import Path

from app.services import optimizer as opt
from app.services.ai_service import _hours_fit
from app.services.api_budget import itinerary_api_budget
from app.services.itinerary_timing import schedule_day
from app.services.location_service import get_location_catalog
from app.services.maps_service import route_summary


def experiment():
    city = 'Đà Lạt'
    visits = get_location_catalog(city, category='sightseeing')
    hotels = get_location_catalog(city, category='accommodation')
    food = get_location_catalog(city, category='food')
    points = [visits[i] for i in (2, 6, 1, 3, 4, 5)]
    for case in ['flexible', 'few', 'fixed', 'meal_hotel', 'missing', 'hours', 'ordered', 'osrm']:
        if case == 'osrm' and '--live' not in sys.argv:
            continue
        sequence = points[:3] if case == 'few' else points[:]
        if case == 'meal_hotel':
            sequence[0], sequence[3] = hotels[0], food[0]
        if case == 'ordered':
            sequence = opt.propose_schedule_route(sequence)
        entries = []
        for i, point in enumerate(sequence):
            fixed = (case == 'fixed' and i == 2) or point['category'] != 'sightseeing'
            entries.append(dict(_source_index=i, location=point['name'], category=point['category'],
                                time=f'{8 + i * 2:02}:00', duration_minutes=30, travel_minutes=10,
                                lat=point['lat'], lng=point['lng'], fixed_time=fixed, _protected=fixed,
                                _window=(0, 1320), _opening_hours='08:00-10:45' if case == 'hours' and i == 1 else None))
        if case == 'missing':
            entries[2].update(lat=None, lng=None)
        nn = opt.nearest_neighbor(entries) if case != 'missing' else None
        km = lambda items: round(opt.total_distance(items), 3) if items else ''
        with itinerary_api_budget():
            _, _, report = schedule_day(entries, 1, 0, 'driving', route_summary if case == 'osrm' else None,
                                        _hours_fit, compare_driving=True)
        before, after = report['before_local_travel'], report['local_travel']
        initial, final = report['before_order'], report['after_order']
        assert sorted(final) == sorted(e['location'] for e in entries)
        assert all(final[i] == e['location'] for i, e in enumerate(entries) if not opt.is_flexible(e))
        if case in ('hours', 'few', 'ordered'):
            assert initial == final
        row = dict(case=case, source=before['source'], applied=report['applied'],
                   osrm_compared=report['compared_with_osrm'], direct_km=km(entries) if nn else '',
                   nn_km=km(nn), nn_2opt_km=km(opt.two_opt(nn)) if nn else '')
        for metric in ('distance_km', 'duration_minutes'):
            a, b = before[metric], after[metric]
            if before['source'] == 'partial':
                a = b = None
            row.update({metric + '_before': a, metric + '_after': b,
                        metric + '_saved': round(a - b, 2) if a is not None else '',
                        metric + '_percent': round((a - b) * 100 / a, 2) if a else ''})
        yield dict(row, original=' → '.join(initial), final=' → '.join(final))


if __name__ == '__main__':
    rows = list(experiment())
    with (Path(__file__).resolve().parents[1] / 'ROUTE_OPTIMIZATION_EXPERIMENT_RESULTS.csv').open(
            'w', encoding='utf-8-sig', newline='') as output:
        writer = csv.DictWriter(output, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
