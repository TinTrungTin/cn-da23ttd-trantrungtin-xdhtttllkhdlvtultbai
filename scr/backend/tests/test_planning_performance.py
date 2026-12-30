from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock, patch

import requests
from fastapi import HTTPException

from app.services import ai_service as ai, geocoding_service as geo, location_service as loc, maps_service as maps
from app.services.api_budget import current_budget, itinerary_api_budget, claim_api_call
from tests.support import OfflineTestCase


class PerformanceTests(OfflineTestCase):
    def test_deadline_leaves_time_for_local_work_and_cache(self):
        with itinerary_api_budget() as budget:
            budget.started -= 28
            geo._cache_set('local', [1])
            self.assertEqual(geo._cache_get('local'), [1])
            self.assertFalse(any(claim_api_call(p) for p in ('gemini', 'overpass', 'nominatim', 'osrm')))
            self.assertFalse(budget.calls)

    def test_no_late_retries(self):
        for status in (429, 503, 504):
            reply = Mock(status_code=status, headers={'Retry-After': '2'})
            reply.json.return_value = {}
            with (itinerary_api_budget() as budget, patch.object(ai, '_gemini_resume', {}),
                  patch.object(requests, 'post', return_value=reply) as post, patch('time.sleep') as sleep):
                budget.started -= 12
                with self.assertRaises(HTTPException):
                    ai._generate_gemini_content('primary', 'test', 'fixture')
                post.assert_called_once()
                sleep.assert_not_called()
                self.assertLessEqual(post.call_args.kwargs['timeout'].total, 2)

    def test_timeout_does_not_repeat_generation(self):
        with (itinerary_api_budget(), patch.object(ai, '_gemini_resume', {}),
              patch.object(requests, 'post', side_effect=requests.Timeout) as post):
            with self.assertRaises(HTTPException) as raised:
                ai._generate_gemini_content('primary', 'test', 'fixture')
            self.assertEqual(raised.exception.status_code, 504)
            post.assert_called_once()

    def test_empty_success_expires_quickly(self):
        with patch.object(geo.time, 'monotonic', return_value=10):
            geo._cache_set('empty', [])
            geo._cache_set('found', [1])
        with patch.object(geo.time, 'monotonic', return_value=56):
            self.assertIsNone(geo._cache_get('empty'))
            self.assertEqual(geo._cache_get('found'), [1])

    def test_failed_route_once_per_request(self):
        points = [{'lat': 10, 'lng': 106}, {'lat': 10.1, 'lng': 106.1}]
        with patch.object(requests, 'get', side_effect=requests.Timeout) as get:
            for _ in range(2):
                with itinerary_api_budget():
                    for _ in range(3):
                        self.assertIsNone(maps.route_summary(points))
            self.assertEqual(get.call_count, 2)

    def test_catalogue_returns_private_filtered_copies(self):
        rows = tuple(dict(name=name, category='food', lat=10, lng=106, preferences=name,
                          dining_tags={'stars': '2'}) for name in ('A', 'B'))
        with itinerary_api_budget(), patch.object(loc, '_get_location_catalog', return_value=rows) as query:
            a = loc.get_location_catalog('Cần Thơ', preferences=['A'])
            a[0]['dining_tags']['stars'] = '5'
            b = loc.get_location_catalog('Can Tho', preferences=['B'])
            self.assertEqual(b[0]['name'], 'B')
            self.assertEqual(loc.get_location_catalog('Can Tho')[0]['dining_tags']['stars'], '2')
            query.assert_called_once()

    def test_two_requests_isolate_counters_and_failed_routes(self):
        barrier = Barrier(2)

        def run(n):
            with itinerary_api_budget() as budget:
                budget.attempted_routes.add(n)
                barrier.wait(timeout=5)
                for _ in range(n):
                    claim_api_call('osrm')
                return current_budget().calls['osrm'], current_budget().attempted_routes

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(run, [1, 3])), [(1, {1}), (3, {3})])
        self.assertIsNone(current_budget())
