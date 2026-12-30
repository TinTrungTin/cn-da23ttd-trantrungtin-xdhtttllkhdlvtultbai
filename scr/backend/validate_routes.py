"""Read-only comparison using real MySQL, fixed Gemini drafts and offline HTTP."""
import argparse
import json
from contextlib import ExitStack
import os
from time import perf_counter
from unittest.mock import patch

import requests
from app.main import TripInput
from app.services import ai_service as ai, geocoding_service as geo
from app.services.api_budget import itinerary_api_budget
from app.services.maps_service import valid_coordinates
from app.services.location_service import normalize_name
from validate_locations import CASES


def measure(case, draft):
    origin, city, days = case
    trip = TripInput(departure=origin, destination=city, days=days, people=2,
                     transport='driving', budget=10000000, preferences=[])
    start = perf_counter()
    with itinerary_api_budget() as budget:
        if draft:
            content = {'days': [{'activities': [{'time': '09:00', 'category': 'sightseeing',
                        'activity': 'Tham quan', 'location': 'Chưa xác định địa điểm',
                        'lat': 0, 'lng': 0}]} for _ in range(days)]}
            response = {'candidates': [{'content': {'parts': [{'text': json.dumps(content)}]}}]}
            with patch.dict(os.environ, GEMINI_API_KEY='fixture'), patch.object(
                ai, '_generate_gemini_content', return_value=response
            ):
                result = ai.generate(trip)
            assert result['mode'] == 'ai'
        else:
            result = ai.fallback_itinerary(trip, [])
        plan = result['itinerary']
        candidates = [*ai.get_location_catalog(city, limit=500)]
        for kind in ('food', 'sightseeing', 'accommodation'):
            candidates.extend(ai.reference_places(city, kind))
    stops = [a for day in plan['days'] for a in day['activities']
             if not a.get('free_rest') and normalize_name(a.get('location')) != 'nghi ngoi tu do'
             and a.get('category') != 'summary']
    mapped = [a for a in stops if valid_coordinates(a)]
    matched = sum(any(valid_coordinates(p) and p['category'] == ('accommodation' if a.get('is_overnight') else a['category'])
                      and normalize_name(a.get('location')) in {normalize_name(n) for n in [p['name'], *p.get('aliases', [])]}
                      and geo.distance_km(a['lat'], a['lng'], p['lat'], p['lng']) < .01 for p in candidates)
                  for a in mapped)
    total = plan['trip_route']['total']
    summary = plan['budget_summary']
    cost = summary['breakdown']['transport']
    if 'transport' in summary.get('incomplete_categories', []):
        cost = f'~{cost}' if cost else '?'
    print('ROW', city, result['mode'], f'{len(mapped)}/{len(stops)}', matched,
          '/'.join(str(total[k+'_legs']) for k in ('osrm','estimated','unknown')),
          total['known_distance_km'], total['known_duration_minutes'], cost,
          '/'.join(str(budget.calls[p]) for p in ('nominatim','overpass','osrm','gemini')),
          sum(bool(day.get('timing', {}).get('applied')) for day in plan['days']),
          round(perf_counter()-start, 2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true', help='Real map services, fallback mode only')
    parser.add_argument('routes', nargs='*', type=int, choices=range(1, len(CASES) + 1))
    args = parser.parse_args()
    with ExitStack() as stack:
        stack.enter_context(patch.object(ai, 'remember_verified_places', return_value=0))
        if not args.live:
            stack.enter_context(patch('time.sleep'))
            stack.enter_context(patch('requests.sessions.Session.request', side_effect=requests.Timeout()))
        for number in args.routes or range(1, len(CASES) + 1):
            measure(CASES[number - 1], False)
            if not args.live:
                measure(CASES[number - 1], True)
