import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import requests
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.database import Base, VerifiedLocation, VerifiedLocationCheck
from app.main import TripInput, create_itinerary
from app.services import ai_service, geocoding_service, location_service
from app.services.api_budget import api_group, claim_api_call, itinerary_api_budget
from tests.support import OfflineTestCase
from tests.test_dining_recovery import overpass, restaurant


class APIAllocationTests(OfflineTestCase):
    def test_sightseeing_cannot_consume_dining_calls(self):
        with itinerary_api_budget() as budget:
            with api_group('sightseeing'):
                self.assertEqual([claim_api_call('overpass') for _ in range(6)], [True] + [False] * 5)
                self.assertEqual([claim_api_call('nominatim') for _ in range(6)], [True, True] + [False] * 4)
            with api_group('accommodation'):
                self.assertTrue(claim_api_call('overpass'))
            with api_group('transport'):
                self.assertFalse(claim_api_call('overpass'))
            with api_group('food'):
                self.assertTrue(claim_api_call('overpass'))
                self.assertTrue(claim_api_call('overpass'))
                self.assertFalse(claim_api_call('overpass'))
                self.assertTrue(claim_api_call('nominatim'))
            self.assertEqual(budget.calls['overpass'], 4)

    def test_unused_dining_reserve_becomes_available_after_dining(self):
        with itinerary_api_budget() as budget:
            with api_group('sightseeing'):
                self.assertTrue(claim_api_call('overpass'))
            with api_group('accommodation'):
                self.assertTrue(claim_api_call('overpass'))
            with api_group('transport'):
                self.assertFalse(claim_api_call('overpass'))
                budget.food_pending = False
                self.assertTrue(claim_api_call('overpass'))
                self.assertFalse(claim_api_call('overpass'))
        with itinerary_api_budget() as next_budget:
            self.assertFalse(next_budget.calls)

    def test_denied_http_does_not_sleep_or_count_as_a_provider_failure(self):
        with (
            itinerary_api_budget(),
            api_group('sightseeing'),
            patch('app.services.geocoding_service.requests.post', side_effect=requests.Timeout) as post,
            patch('app.services.geocoding_service.time.sleep') as sleeper,
        ):
            for _ in range(3):
                self.assertEqual(geocoding_service.search_overpass_locations(
                    'Điểm mẫu', 11.94, 108.442, 'sightseeing',
                ), [])
        post.assert_called_once()
        sleeper.assert_not_called()
        first = geocoding_service.DINING_OVERPASS_URLS[0]
        self.assertEqual(geocoding_service.overpass_circuit_state[first]['failures'], 1)
        self.assertFalse(geocoding_service._overpass_circuit_is_open(first))

    def test_runtime_gemini_503_respects_retry_after_without_other_models(self):
        limited = requests.Response()
        limited.status_code = 503
        limited.headers['Retry-After'] = '60'
        limited._content = b'{"error":{"status":"UNAVAILABLE"}}'
        with (
            itinerary_api_budget() as budget,
            patch('app.services.ai_service.requests.post', return_value=limited) as post,
            patch('app.services.ai_service.requests.get') as get,
            patch('app.services.ai_service.time.sleep') as sleeper,
        ):
            with self.assertRaises(ai_service.HTTPException) as error:
                ai_service._generate_gemini_content('configured-model', 'test-key', 'test-prompt')
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(error.exception.headers['Retry-After'], '60')
        self.assertEqual(budget.calls['gemini'], 1)
        post.assert_called_once()
        get.assert_not_called()
        sleeper.assert_not_called()

    def test_verified_city_center_uses_database_and_cache_before_nominatim(self):
        with (
            itinerary_api_budget() as budget,
            patch('app.services.geocoding_service.find_verified_location_with_source',
                  return_value=(11.94, 108.442, 'Verified catalogue')) as local,
        ):
            self.assertEqual(geocoding_service.geocode_city('Đà Lạt'), (11.94, 108.442))
            self.assertEqual(geocoding_service.geocode_city('Đà Lạt'), (11.94, 108.442))
        local.assert_called_once_with('Đà Lạt', 'Đà Lạt')
        self.assertFalse(budget.calls)

    def test_osrm_honors_retry_after_without_spending_another_call(self):
        from app.services import maps_service

        limited = requests.Response()
        limited.status_code = 429
        limited.headers['Retry-After'] = '90'
        with (
            itinerary_api_budget() as budget,
            patch('app.services.maps_service.requests.get', return_value=limited) as get,
        ):
            self.assertIsNone(maps_service.route_summary([
                {'lat': 11.94, 'lng': 108.44}, {'lat': 11.95, 'lng': 108.45},
            ]))
            self.assertIsNone(maps_service.route_summary([
                {'lat': 11.94, 'lng': 108.44}, {'lat': 11.99, 'lng': 108.49},
            ]))
        get.assert_called_once()
        self.assertEqual(budget.calls['osrm'], 1)

    def test_osrm_respects_the_limit_but_reuses_route_cache_first(self):
        from app.services import maps_service

        response = requests.Response()
        response.status_code = 200
        response._content = b'{"code":"Ok","routes":[{"distance":1200,"duration":240}]}'
        with (
            itinerary_api_budget() as budget,
            patch('app.services.maps_service.requests.get', return_value=response) as get,
        ):
            initial = [{'lat': 11.94, 'lng': 108.44}, {'lat': 11.95, 'lng': 108.45}]
            self.assertIsNotNone(maps_service.route_summary(initial))
            for idx in range(1, 5):
                self.assertIsNotNone(maps_service.route_summary(
                    [initial[0], {'lat': 11.95 + idx * .01, 'lng': 108.45}],
                ))
            self.assertIsNone(maps_service.route_summary(
                [initial[0], {'lat': 11.99, 'lng': 108.49}],
            ))
            self.assertIsNotNone(maps_service.route_summary(initial))
        self.assertEqual(get.call_count, 5)
        self.assertEqual(budget.calls['osrm'], 5)


class VerifiedPlaceReuseTests(OfflineTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        sqlite_connect = self.engine.connect
        super().setUp()
        self.enterContext(patch.object(self.engine, 'connect', sqlite_connect))
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)
        self.enterContext(patch.object(location_service, 'SessionLocal', self.session))
        self.enterContext(patch.object(location_service, 'LOCATION_CATALOG_CACHE', {}))
        self.enterContext(patch.object(geocoding_service, 'SUCCESS_CACHE', {}))
        self.enterContext(patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key', 'GEMINI_MODEL': 'test-model'}))
        self.enterContext(patch('app.services.geocoding_service.time.sleep'))
        self.addCleanup(location_service._get_location_catalog.cache_clear)
        with self.session.begin() as db:
            anchor = VerifiedLocation(
                name='Điểm tham quan mẫu', normalized_name='diem tham quan mau', destination='da lat',
                category='sightseeing', latitude=11.94, longitude=108.442, source='Verified catalogue',
            )
            db.add(anchor)
            db.flush()
            self.anchor_id = f'VL-{anchor.id}'

    def trip(self):
        return TripInput(
            departure='Trà Vinh', destination='Đà Lạt', days=1, people=2,
            budget=4000000, transport='walking',
        )

    def count(self, model):
        with self.session() as db:
            return db.scalar(select(func.count()).select_from(model))

    def response(self):
        payload = {'days': [{'activities': [
            {'time': '09:00', 'location': 'Điểm tham quan mẫu', 'location_id': self.anchor_id,
             'category': 'sightseeing', 'activity': 'Tham quan'},
            {'time': '12:30', 'category': 'food', 'activity': 'Ăn trưa'},
        ]}]}
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(
            {'candidates': [{'content': {'parts': [{'text': json.dumps(payload)}]}}]},
        ).encode()
        return response

    def test_first_generation_saves_verified_food_and_next_reads_it_from_database(self):
        node = restaurant(91234, 'Quán cơm mẫu', **{'addr:street': 'Yersin', 'addr:housenumber': '10'})
        with (
            patch('app.services.ai_service.reference_places', return_value=[]),
            patch.object(requests, 'post', side_effect=[self.response(), overpass([node]), self.response()]) as post,
        ):
            with itinerary_api_budget() as first_budget:
                first = create_itinerary(self.trip())
            geocoding_service.SUCCESS_CACHE.clear()
            location_service.LOCATION_CATALOG_CACHE.clear()
            with itinerary_api_budget() as second_budget:
                second = create_itinerary(self.trip())
        self.assertEqual(first_budget.locations_saved, 1)
        self.assertEqual(second_budget.locations_saved, 0)
        self.assertEqual(second_budget.calls.get('overpass', 0), 0)
        self.assertEqual(self.count(VerifiedLocationCheck), 1)
        self.assertEqual(self.count(VerifiedLocation), 2)
        self.assertEqual(post.call_count, 3)
        first_meal = first['itinerary']['days'][0]['activities'][1]
        second_meal = second['itinerary']['days'][0]['activities'][1]
        self.assertEqual(first_meal['location'], 'Quán cơm mẫu')
        self.assertEqual(second_meal['location'], first_meal['location'])
        self.assertIn(second_meal['location_id'], second_budget.locations_reused)
        self.assertEqual(second_meal['estimated_cost'], second_meal['cost_details']['total'])
        self.assertTrue(any(
            all(stop[key] == second_meal[key] for key in ('location', 'lat', 'lng'))
            for stop in second['itinerary']['trip_route']['stops']
        ))

    def place(self, **changes):
        return {
            'location': 'Quán cơm mẫu',
            'map_id': 'node/91234',
            'observed_at': datetime.now(timezone.utc).replace(tzinfo=None),
            'lat': 11.94, 'lng': 108.442,
            'category': 'food',
            'dining_tags': {'amenity': 'restaurant'},
            'source_verified': True,
            'coordinate_source': 'OpenStreetMap - Overpass',
            **changes,
        }

    def test_conflicting_records_and_network_errors_are_never_written(self):
        conflict = self.place(dining_tags={'amenity': 'restaurant', 'tourism': 'hotel'})
        unverified = self.place(source_verified=False)
        no_id = self.place(map_id='')
        self.assertEqual(location_service.remember_verified_places('Đà Lạt', [conflict, unverified, no_id]), 0)
        self.assertEqual(self.count(VerifiedLocation), 1)

    def test_unique_source_id_and_normalized_name_are_preserved(self):
        self.assertEqual(location_service.remember_verified_places('Đà Lạt', [self.place()]), 1)
        self.assertEqual(location_service.remember_verified_places('Da Lat', [self.place()]), 0)
        same_name_other_address = self.place(map_id='node/9876', lat=11.98)
        self.assertEqual(location_service.remember_verified_places('Da Lat', [same_name_other_address]), 0)
        self.assertEqual(self.count(VerifiedLocationCheck), 1)
        self.assertEqual(self.count(VerifiedLocation), 2)

    def test_stale_object_expires_and_only_returns_after_fresh_evidence(self):
        self.assertEqual(location_service.remember_verified_places('Đà Lạt', [self.place()]), 1)
        with self.session.begin() as db:
            check = db.scalar(select(VerifiedLocationCheck))
            check.verified_at -= timedelta(days=31)
        with itinerary_api_budget():
            self.assertEqual(location_service.get_location_catalog('Đà Lạt', category='food'), [])
        self.assertEqual(location_service.remember_verified_places('Đà Lạt', [self.place()]), 0)
        with itinerary_api_budget():
            self.assertEqual(len(location_service.get_location_catalog('Đà Lạt', category='food')), 1)
        self.assertEqual(self.count(VerifiedLocation), 2)

    def test_gemini_outage_returns_an_explicit_partial_plan(self):
        unavailable = requests.Response()
        unavailable.status_code = 503
        unavailable.headers['Retry-After'] = '120'
        unavailable._content = b'{}'
        with (
            patch('app.services.ai_service.reference_places', return_value=[]),
            patch.object(requests, 'post', side_effect=[unavailable, overpass(), overpass()]) as post,
        ):
            result = create_itinerary(self.trip())
        self.assertEqual(result['mode'], 'demo')
        self.assertTrue(any('Gemini tạm thời không khả dụng' in item for item in result['warnings']))
        self.assertTrue(all(
            a['location'] == 'Chưa xác định địa điểm' and a['lat'] is None
            for a in result['itinerary']['days'][0]['activities'] if a['category'] == 'food'
        ))
        self.assertEqual(post.call_count, 3)

    def test_explicit_diet_is_respected_without_a_default_diet(self):
        self.assertTrue(ai_service._matches_diet(self.place(), self.trip()))
        user = self.trip().model_copy(update={'preferences': ['ăn chay']})
        self.assertFalse(ai_service._matches_diet(self.place(), user))
        self.assertTrue(ai_service._matches_diet(
            self.place(dining_tags={'amenity': 'restaurant', 'diet:vegetarian': 'yes'}), user,
        ))
