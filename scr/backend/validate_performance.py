"""Single-process, read-only benchmark. No prompt, credentials or responses in output."""
import argparse
from collections import Counter
from contextlib import ExitStack
import json
import os
from time import perf_counter
from unittest.mock import patch

import requests
from fastapi import HTTPException
from sqlalchemy import event

from app import main
from app.database import engine
from app.services import ai_service as ai, geocoding_service as geo, itinerary_timing as timing
from app.services import location_service as loc, maps_service as maps
from app.services.api_budget import itinerary_api_budget
from validate_locations import CASES


def measure(case, mode, repeat):
    origin, city, days = case
    timers = Counter()
    counts = Counter()

    def profile(module, name, label):
        original = getattr(module, name)

        def wrapped(*args, **kwargs):
            start = perf_counter()
            old = maps.osrm_request_count
            try:
                value = original(*args, **kwargs)
                if name == '_cache_get' or (name == 'route_summary' and value):
                    counts['checks'] += 1
                    counts['hits'] += int(value is not None and old == maps.osrm_request_count)
                return value
            finally:
                timers[label] += perf_counter() - start
        stack.enter_context(patch.object(module, name, wrapped))

    def sql_start(conn, cursor, statement, args, context, many):
        context.start_profile = perf_counter()

    def sql_end(conn, cursor, statement, args, context, many):
        counts['sql'] += 1
        timers['sql'] += perf_counter() - context.start_profile

    with ExitStack() as stack, itinerary_api_budget() as budget:
        for key, hook in [('before_cursor_execute', sql_start), ('after_cursor_execute', sql_end)]:
            event.listen(engine, key, hook)
            stack.callback(event.remove, engine, key, hook)
        stack.enter_context(patch.object(ai, 'remember_verified_places', return_value=0))
        if mode in ('offline', 'draft'):
            stack.enter_context(patch('time.sleep'))
            stack.enter_context(patch('requests.sessions.Session.request', side_effect=requests.Timeout()))
        if mode in ('offline', 'live'):
            stack.enter_context(patch.object(main, 'generate', ai_fallback))
        elif mode == 'draft':
            content = {'days': [{'activities': [{'time': '09:00', 'category': 'sightseeing',
                       'activity': 'Tham quan', 'location': 'Chưa xác định địa điểm'}]} for _ in range(days)]}
            stack.enter_context(patch.dict(os.environ, GEMINI_API_KEY='fixture'))
            stack.enter_context(patch.object(ai, '_generate_gemini_content', return_value={
                'candidates': [{'content': {'parts': [{'text': json.dumps(content)}]}}]}))
        for module, name, label in [
            (geo, '_cache_get', 'cache'), (ai, 'get_location_catalog', 'catalog'),
            (ai, '_generate_gemini_content', 'gemini'), (ai, '_verify_activity_place', 'verify'),
            (geo, 'geocode_city', 'geo'), (geo, '_search_locations', 'search'),
            (ai, '_assign_itinerary_venues', 'venues'), (ai, '_trip_lodging', 'hotel'),
            (ai, '_complete_day_stops', 'fill'), (geo, '_request_overpass', 'overpass'),
            (ai, 'route_summary', 'route'), (timing, 'propose_schedule_route', 'opt'),
            (ai, 'schedule_day', 'schedule'), (ai, '_price_final_visits_and_meals', 'price'),
            (ai, '_apply_final_transport', 'price'), (main, 'build_budget_optimization', 'price'),
            (main, 'assess_itinerary', 'quality')]:
            profile(module, name, label)
        start = perf_counter()
        loc.resolve_location(origin)
        loc.resolve_location(city)
        timers['normalize'] = perf_counter() - start
        trip = main.TripInput(departure=origin, destination=city, days=days, people=2,
                              transport='driving', budget=10000000, preferences=[])
        row = dict(city=city, mode=mode, repeat=repeat)
        try:
            response = main.create_itinerary(trip)
        except HTTPException as error:
            row.update(status=error.status_code)
        else:
            plan = response['itinerary']
            daily = [day['activities'] for day in plan['days']]
            stops = [item for day in daily for item in day if not item.get('free_rest')
                     and loc.normalize_name(item.get('location')) != 'nghi ngoi tu do'
                     and item.get('category') != 'summary']
            totals = plan['trip_route']['total']
            money = plan['budget_summary']
            row.update(directions=sorted(plan.get('intercity_timing', {})),
                       rests=sum(bool(a.get('is_rest') or a.get('free_rest')) for items in daily for a in items),
                       budget_matches=sum(d['estimated_total'] for d in money['daily_breakdown']) == money['estimated_total'],
                       lunch_gaps=[[n, a['time']] for n, items in enumerate(daily, 1) for a in items
                                   if a.get('category') == 'food' and not maps.valid_coordinates(a)
                                   and ai.meal_type_for_activity(a) == 'lunch'])
            visits = [a for a in stops if a.get('category') == 'sightseeing']
            row.update(visits=[a['location'] for a in visits],
                       missing=[[d, a['time'], a.get('location')] for d, items in enumerate(daily, 1)
                                for a in items if a in stops and not maps.valid_coordinates(a)],
                       sources=dict(Counter(a.get('coordinate_source') or '-' for a in stops if maps.valid_coordinates(a))),
                       meals=sum(a.get('category') == 'food' for a in stops),
                       nights=sum(bool(a.get('is_overnight')) for a in stops),
                       unknown=sum(d['unknown_cost_count'] for d in money['daily_breakdown']),
                       audit=plan.get('timing_validation'), quality=plan.get('quality'))
            row.update(status=200, result=response['mode'], activities=list(map(len, daily)),
                       valid=sum(map(maps.valid_coordinates, stops)), stops=len(stops),
                       legs=[totals[k + '_legs'] for k in ('osrm', 'estimated', 'unknown')],
                       transport=money['breakdown']['transport'], total=money['estimated_total'],
                       complete=money['is_complete'], partial='transport' in money.get('incomplete_categories', []))
        timers['total'] = perf_counter() - start
        row.update(calls=dict(budget.calls), counts=dict(counts),
                   ms={k: round(v * 1000, 3) for k, v in timers.items()})
        print('PERF', json.dumps(row), flush=True)


def ai_fallback(trip):
    return ai.fallback_itinerary(trip, [])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['draft', 'offline', 'live', 'gemini'])
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--cases', type=int, nargs='+')
    args = parser.parse_args()
    for i in args.cases or range(1, len(CASES) + 1):
        for repeat in range(args.repeat):
            measure(CASES[i-1], args.mode, repeat)
