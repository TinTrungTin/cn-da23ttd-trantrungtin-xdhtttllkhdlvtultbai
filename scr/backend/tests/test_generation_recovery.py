import os
from unittest.mock import patch

from fastapi import HTTPException
import requests

from app.main import TripInput, create_itinerary
from app.services import ai_service as ai
from app.services.api_budget import itinerary_api_budget
from app.services.itinerary_quality import UNAVAILABLE_MESSAGE, assess_itinerary
from tests.support import OfflineTestCase


class GenerationRecoveryTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.trip = TripInput(departure='Hà Nội', destination='Tuyên Quang', days=3, people=2,
                              budget=10000000, transport='driving')
        self.enterContext(patch.dict(os.environ, {'GEMINI_API_KEY': 'test-key'}))
        self.enterContext(patch.object(ai, '_generate_gemini_content', side_effect=HTTPException(503)))
        for name in ('reference_places', 'get_location_catalog', 'search_overpass_locations', 'find_nearby_restaurants'):
            self.enterContext(patch.object(ai, name, return_value=[]))
        self.enterContext(patch.object(ai, 'geocode_city', return_value=(None, None)))
        self.enterContext(patch.object(ai, 'geocode_location', return_value=(None, None)))
        self.enterContext(patch.object(ai, 'geocode_location_with_source',
                                       return_value={'coordinates': (None, None), 'source': None}))
        self.enterContext(patch.object(ai, 'find_verified_location', return_value=(None, None)))
        self.enterContext(patch.object(ai, 'suggest_verified_alternative', return_value=None))
        self.enterContext(patch.object(ai, 'remember_verified_places', return_value=0))

    def test_no_city_no_catalogue_no_providers_is_retryable(self):
        with itinerary_api_budget() as budget, self.assertRaises(HTTPException) as caught:
            for provider in ('nominatim', 'overpass', 'osrm', 'gemini'):
                while budget.claim(provider):
                    pass
            create_itinerary(self.trip)
        self.assertEqual((caught.exception.status_code, caught.exception.detail), (503, UNAVAILABLE_MESSAGE))

    def test_missing_coordinates_and_hours_are_not_invalid_visits(self):
        places = [dict(name=f'Bảo tàng mẫu {i}', category='sightseeing', source='Danh mục kiểm thử',
                       location_id=f'VL-{i}', address=f'{i} Phố mẫu', lat=None, lng=None) for i in range(1, 5)]
        ai.get_location_catalog.side_effect = lambda *_, category=None, **kw: (
            places if category in (None, 'sightseeing') else [])
        ai.geocode_location.side_effect = requests.Timeout
        result = create_itinerary(self.trip)
        visits = [a for day in result['itinerary']['days'] for a in day['activities'] if a['category'] == 'sightseeing']
        self.assertGreaterEqual(len(visits), 2)
        self.assertTrue(all(a['opening_hours_status'] == 'unverified' and a['lat'] is None for a in visits))
        self.assertTrue(any('chưa có tọa độ' in w for w in result['warnings']))
        self.assertEqual(result['itinerary']['optimization_summary']['valid_activities'], 0)

    def test_empty_or_superficial_success_is_rejected(self):
        for activities in ([], [{'category': 'food', 'location': 'Chưa xác định địa điểm'},
                               {'category': 'other', 'is_overnight': True}]):
            days = [{'day': n, 'activities': activities} for n in range(1, 4)]
            with patch('app.main.generate', return_value={'mode': 'demo', 'itinerary': {'days': days}}), \
                    self.assertRaises(HTTPException) as caught:
                create_itinerary(self.trip)
            self.assertEqual(caught.exception.detail, UNAVAILABLE_MESSAGE)

    def test_failed_ai_plan_is_rebuilt_using_catalogue(self):
        ai.get_location_catalog.side_effect = lambda *_, category=None, **kw: (
            [dict(name=f'Công viên mẫu {i}', category='sightseeing', source='Danh mục kiểm thử',
                  location_id=f'VL-{i}', lat=21.8 + i / 1000, lng=105.2) for i in range(4)]
            if category in (None, 'sightseeing') else [])
        with patch('app.main.generate', return_value={'mode': 'ai', 'itinerary': {'days': []}}):
            result = create_itinerary(self.trip)
        self.assertEqual(result['mode'], 'demo')
        self.assertEqual(len(result['itinerary']['days']), 3)
        self.assertGreater(result['itinerary']['optimization_summary']['valid_activities'], 0)

    def test_inconsistent_plan_is_not_reported_as_complete(self):
        visit = dict(category='sightseeing', location='Bảo tàng mẫu', time='09:00', duration_minutes=60)
        days = [{'day': n, 'activities': [visit, dict(visit, time='09:30', estimated_cost=100,
                 cost_details={'basis': 'included_in_lodging_stay'})]} for n in range(1, 4)]
        result = {'itinerary': {'days': days, 'trip_route': {'stops': [], 'legs': [{'to': 2}]}}}
        self.assertEqual(assess_itinerary(result, self.trip), ['duplicate_cost', 'overlaps', 'route'])

    def test_no_intercity_estimate_respects_requested_time_limits(self):
        self.trip.departure_time = '11:00'
        self.trip.return_time = '14:00'
        ai.get_location_catalog.side_effect = lambda *_, category=None, **kw: (
            [dict(name=f'Công viên mẫu {i}', category='sightseeing', source='Danh mục kiểm thử',
                  location_id=f'VL-{i}', lat=21.8 + i / 1000, lng=105.2) for i in range(6)]
            if category in (None, 'sightseeing') else [])
        result = create_itinerary(self.trip)['itinerary']
        self.assertGreaterEqual(result['days'][0]['activities'][0]['time'], '11:00')
        self.assertLessEqual(result['days'][-1]['activities'][-1]['end_time'], '14:00')

    def test_room_nights_cannot_be_billed_twice(self):
        room = dict(category='accommodation', location='Khách sạn mẫu', estimated_cost=700000,
                    cost_details={'nights': 2})
        visit = dict(category='sightseeing', location='Bảo tàng mẫu')
        days = [{'day': n, 'activities': [visit, room]} for n in range(1, 4)]
        self.assertIn('duplicate_cost', assess_itinerary({'itinerary': {'days': days}}, self.trip))
