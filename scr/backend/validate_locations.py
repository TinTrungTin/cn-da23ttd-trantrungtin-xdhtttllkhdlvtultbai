"""Run with --live for read-only map tests. Default simulates timeouts."""
import argparse
from collections import Counter
from contextlib import ExitStack
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
import requests
from app.services import ai_service as ai, geocoding_service as geo
from app.services.itinerary_quality import assess_itinerary
from app.services.api_budget import itinerary_api_budget
from app.services.trip_routes import is_rest
from app.services.maps_service import valid_coordinates

CASES = [
    ('Trà Vinh','Đà Lạt',3), ('Hà Nội','Ninh Bình',3), ('TP.HCM','Vũng Tàu',2),
    ('Đà Nẵng','Hội An',6), ('Hà Nội','Tuyên Quang',3), ('Huế','Đà Nẵng',7),
    ('Trà Vinh','Cần Thơ',1), ('Hà Nội','Cao Bằng',3), ('Hà Nội','Hà Giang',4),
    ('TP.HCM','Tây Ninh',2), ('Cần Thơ','Cà Mau',3), ('Hà Nội','Điện Biên',4),
]


def run(case):
    departure, destination, days = case
    trip = SimpleNamespace(departure=departure, destination=destination, days=days,
                           people=2, budget=10000000, preferences=[], transport='driving')
    start = perf_counter()
    with itinerary_api_budget() as budget:
        result = ai.fallback_itinerary(trip, [])
        data = result['itinerary']
        print('QUALITY', destination, assess_itinerary(result, trip))
    stops = [a for d in data['days'] for a in d['activities']
             if not is_rest(a) and a.get('category') != 'summary']
    print('METRIC', destination, sum(map(valid_coordinates, stops)), len(stops),
          budget.locations_saved, len(budget.locations_reused),
          *(budget.calls[p] for p in ('nominatim','overpass','osrm','gemini')),
          round(perf_counter()-start, 2), flush=True)
    return budget.rejected_places



def inspect_batches(case):
    raw, accepted = set(), set()
    request = geo._request_overpass

    def capture(*args, **kwargs):
        response = request(*args, **kwargs)
        for item in response.json()['elements']:
            if item.get('type') != 'count' and item.get('id'):
                raw.add(f"{item['type']}/{item['id']}")
        return response

    def observe(search):
        def wrapped(*args, **kwargs):
            results = search(*args, **kwargs)
            accepted.update(item['map_id'] for item in results or [] if item.get('map_id'))
            return results
        return wrapped

    with patch.object(geo, '_request_overpass', capture), patch.object(
        geo, '_read_dining_results', observe(geo._read_dining_results)
    ), patch.object(ai, 'search_overpass_locations', observe(ai.search_overpass_locations)):
        reasons = run(case)
    print('REJECT', dict(Counter(reasons.get(key, 'unknown') for key in raw - accepted)))
    print('OSM', case[1], len(raw), len(raw & accepted), len(raw - accepted), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--before-id', type=int, help='Exclude rows at or above this ID in snapshot comparisons')
    args = parser.parse_args()
    if args.before_id:
        from sqlalchemy import event
        from sqlalchemy.orm import Session, with_loader_criteria
        from app.database import VerifiedLocation

        @event.listens_for(Session, 'do_orm_execute')
        def limit_snapshot(state):
            if state.is_select:
                state.statement = state.statement.options(
                    with_loader_criteria(VerifiedLocation, VerifiedLocation.id < args.before_id)
                )
    with ExitStack() as stack:
        stack.enter_context(patch.object(ai, 'remember_verified_places', return_value=0))
        if not args.live:
            stack.enter_context(patch('requests.sessions.Session.request', side_effect=requests.Timeout()))
            stack.enter_context(patch('time.sleep'))
        for case in CASES:
            inspect_batches(case)
