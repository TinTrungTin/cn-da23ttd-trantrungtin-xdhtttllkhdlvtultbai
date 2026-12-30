from asyncio import run
import json
from time import perf_counter
from unittest.mock import Mock, patch

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from app.main import TripInput, database_unavailable
from app.services import ai_service, geocoding_service, maps_service
from app.services.api_budget import _limits, itinerary_api_budget
from app.services.location_service import resolve_location
from tests.support import OfflineTestCase
from tests.test_trip_routes import CASES, fixture_trip


REGIONAL_CASES = [
    *CASES,
    ('Hà Nội', 'Hà Giang', 4, 'driving', (21.0285, 105.8542), (22.8241, 104.9840)),
    ('Hà Nội', 'Cao Bằng', 3, 'driving', (21.0285, 105.8542), (22.6657, 106.2575)),
    ('Hà Nội', 'Sa Pa', 3, 'driving', (21.0285, 105.8542), (22.3364, 103.8438)),
    ('TP.HCM', 'Buôn Ma Thuột', 3, 'driving', (10.7769, 106.7009), (12.6675, 108.0378)),
    ('Cần Thơ', 'Cà Mau', 2, 'driving', (10.033, 105.787), (9.1769, 105.1524)),
    ('TP.HCM', 'Phú Quốc', 4, 'flight', (10.7769, 106.7009), (10.222, 103.967)),
    ('Điện Biên', 'Tủa Chùa', 7, 'driving', (21.386, 103.016), (21.856, 103.340)),
]
PROFILES = [(2, 10_000_000), (4, 5_000_000), (2, 4_000_000), (1, 1_000_000),
            (2, 12_000_000), (3, 9_000_000), (2, 6_000_000), (4, 7_000_000),
            (5, 8_000_000), (2, 2_000_000), (2, 14_000_000), (6, 10_000_000)]


def trip_metrics(body, calls, elapsed):
    itinerary = body['itinerary']
    route = itinerary['trip_route']
    summary = itinerary['budget_summary']
    activities = [activity for day in itinerary['days'] for activity in day['activities']]
    visits = [activity for activity in activities if activity['category'] == 'sightseeing']
    meals = [activity for activity in activities if activity['category'] == 'food']
    mapped = sum(maps_service.valid_coordinates(activity) for activity in activities)
    named_visits = [activity for activity in visits if activity.get('location_id') or
                    ai_service.normalize_name(activity['location']) not in {'', 'chua xac dinh dia diem'}]
    duplicate_visits = len(named_visits) - len({(activity.get('location_id') or activity['location'].casefold())
                                               for activity in named_visits})
    named_meals = sum(maps_service.valid_coordinates(activity) for activity in meals)
    return dict(activities=len(activities), mapped=mapped, missing=len(activities) - mapped,
                duplicate_visits=duplicate_visits, named_meals=named_meals, unknown_meals=len(meals) - named_meals,
                unknown_legs=route['total']['unknown_legs'], unknown_tickets=sum(a['estimated_cost'] is None for a in visits),
                budget=summary['budget'], cost=summary['estimated_total'],
                within_budget=summary['within_budget'], exceeded=summary['exceeded'], mode=body['mode'],
                elapsed=round(elapsed, 3), calls={provider: calls.get(provider, 0) for provider in _limits})


class NationwideValidationTests(OfflineTestCase):
    def test_twelve_regions_and_mixed_modes_follow_final_schedule_and_budget_rules(self):
        for index, (case, profile) in enumerate(zip(REGIONAL_CASES, PROFILES)):
            with self.subTest(case=case[:4]):
                start = perf_counter()
                result, calls = fixture_trip(case, people=profile[0], budget=profile[1],
                                             preferences=(('Thiên nhiên', 'Ẩm thực', 'Văn hóa')[index % 3],))
                data = result['itinerary']
                summary = data['budget_summary']
                metrics = trip_metrics(result, calls, perf_counter() - start)
                self.assertEqual(len(data['days']), case[2])
                self.assertEqual(metrics['duplicate_visits'], 0)
                for provider, limit in _limits.items():
                    self.assertLessEqual(calls.get(provider, 0), limit)
                if case[3] != 'driving':
                    self.assertEqual(calls.get('osrm', 0), 0)
                    self.assertTrue(all(leg['source'] != 'osrm' for leg in data['trip_route']['legs']))
                for day in data['days']:
                    last_end = 0
                    for activity in day['activities']:
                        start = ai_service.to_minutes(activity['time'])
                        self.assertGreaterEqual(start, last_end)
                        last_end = start + activity['duration_minutes']
                self.assertEqual(sum(summary['breakdown'].values()) + summary['reserve_amount'], summary['estimated_total'])
                self.assertEqual(sum(row['estimated_total'] for row in summary['daily_breakdown']), summary['estimated_total'])
                if not summary['is_complete']:
                    self.assertIsNone(summary['within_budget'])

    def test_reference_place_matches_exact_locality_and_keeps_address_guard(self):
        with itinerary_api_budget() as budget, patch.object(geocoding_service, 'search_verified_locations', return_value=[]):
            local = geocoding_service.geocode_location_with_source(
                'Bao tang Lich su Van hoa Hoi An', 'Hội An', category='sightseeing')
            self.assertEqual(local['name'], 'Bảo tàng Hội An')
            self.assertTrue(local['source_url'].startswith('https://'))
            self.assertEqual(dict(budget.calls), {})
            trip = TripInput(departure='Đà Nẵng', destination='Hội An', days=2, budget=5000000, people=2)
            place = ai_service._verify_activity_place({'location': 'Chưa xác định địa điểm',
                'category': 'sightseeing', 'activity': 'Tham quan Hội quán Phúc Kiến'}, trip, [], lambda *_: None)
            self.assertEqual(place['location'], 'Hội quán Phúc Kiến')
            self.assertEqual(dict(budget.calls), {})
        self.assertEqual(geocoding_service.reference_places('Huế', 'sightseeing'), [])
        self.assertEqual(resolve_location('Ban Mê Thuột')['current'], 'Đắk Lắk')

    def test_arrival_and_return_times_define_required_meals(self):
        timing = {'legs': {'outbound': {'arrival_day': 2, 'arrival_time': '12:10'},
                           'return': {'departure_day': 3, 'departure_time': '12:00'}}}
        self.assertEqual(ai_service._required_meals(1, timing), set())
        self.assertEqual(ai_service._required_meals(2, timing), {'lunch', 'dinner'})
        self.assertEqual(ai_service._required_meals(3, timing), {'breakfast', 'lunch'})

    def test_heritage_package_expires_and_free_price_comes_from_published_source(self):
        def day(number, name):
            return {'day': number, 'activities': [{'location': name, 'category': 'sightseeing', 'activity': 'Tham quan'}]}
        days = [day(1, 'Chùa Cầu'), day(2, 'Hội quán Phúc Kiến'), day(3, 'Bảo tàng Hội An'), day(4, 'Nhà cổ Tấn Kỳ')]
        ai_service._price_final_visits_and_meals(days, {}, TripInput(departure='Đà Nẵng', destination='Hội An',
            people=2, days=4, budget=5_000_000), 'economy', [], set(), {})
        self.assertEqual([d['activities'][0]['estimated_cost'] for d in days], [240000, 0, 0, 240000])
        quote = ai_service.get_attraction_price_for_activity('Cần Thơ', 'Chùa Ông', 'Tham quan')
        self.assertEqual((quote['amount'], quote['verification_status']), (0, 'verified'))
        beach = ai_service.get_attraction_price_for_activity('Hội An', 'Biển An Bàng', 'Tham quan')
        self.assertEqual(beach['amount'], 0)
        self.assertTrue(beach['source_url'])
        self.assertIsNone(ai_service.get_attraction_price_for_activity('Hội An', 'Bãi biển chưa có giá', 'Tham quan'))

    def test_invalid_empty_places_and_unknown_transport_are_rejected(self):
        fields = dict(departure='Hà Nội', destination='Sa Pa', days=2, budget=5_000_000, people=2)
        for patch in ({'departure': '  '}, {'destination': '123'}, {'transport': 'hovercraft'}):
            with self.subTest(patch=patch), self.assertRaises(ValidationError):
                TripInput(**(fields | patch))

    def test_invalid_gemini_json_is_reported_without_provider_content(self):
        trip = TripInput(departure='Hà Nội', destination='Sa Pa', days=2, budget=5000000, people=2)
        malformed = {'candidates': [{'content': {'parts': [{'text': 'not-json: diagnostic marker'}]}}]}
        with (patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key', 'GEMINI_MODEL': 'test-model'}),
              patch.object(ai_service, 'get_location_catalog', return_value=[]),
              patch.object(ai_service, '_generate_gemini_content', return_value=malformed),
              self.assertRaises(HTTPException) as error):
            ai_service.generate(trip)
        self.assertEqual(error.exception.status_code, 502)
        self.assertNotIn('diagnostic marker', error.exception.detail)

    def test_no_osrm_route_falls_back_to_estimate_without_false_geometry(self):
        points = [{'lat': 16.0471, 'lng': 108.2068}, {'lat': 15.88, 'lng': 108.33}]
        response = Mock(status_code=200)
        response.json.return_value = {'code': 'NoRoute'}
        with itinerary_api_budget() as budget, patch.object(maps_service.requests, 'get', return_value=response):
            legs = ai_service.intercity_routes(*points, 'driving', False, maps_service.route_summary)
        self.assertEqual(budget.calls['osrm'], 1)
        self.assertEqual(legs[0]['source'], 'straight_line_estimate')
        self.assertNotIn('geometry', legs[0])

    def test_database_outage_returns_friendly_response_and_keeps_local_reference(self):
        error = OperationalError('SELECT value', {}, OSError('private connection detail'))
        mock_session = Mock()
        mock_session.query.side_effect = error
        with patch('app.services.location_service.SessionLocal', return_value=mock_session), itinerary_api_budget() as budget:
            results = geocoding_service.search_locations('Làng gốm Thanh Hà', 'Hội An', category='sightseeing')
        self.assertEqual(results[0]['name'], 'Làng gốm Thanh Hà')
        self.assertEqual(dict(budget.calls), {})
        message = run(database_unavailable(None, error))
        self.assertEqual(message.status_code, 503)
        self.assertNotIn('private connection detail', json.loads(message.body)['detail'])
