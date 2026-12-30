import json
import os
from contextlib import ExitStack
from unittest.mock import patch

from fastapi import HTTPException

from app.main import SaveInput, TripInput, create_itinerary
from app.services import ai_service, geocoding_service
from app.services.api_budget import api_group, itinerary_api_budget
from app.services.itinerary_timing import to_minutes
from tests.support import OfflineTestCase
from tests.test_trip_routes import CASES


class ItineraryQualityTests(OfflineTestCase):
    def test_breakfast_requires_relevant_evidence(self):
        for name in ('Da Hung', 'Pho nuong ngon', 'Ngoi Nha Banh XE', 'Hoa Sen', 'Quán BBQ 123 DZÔ'):
            with self.subTest(name=name):
                candidate = {'name': name, 'address': 'Địa chỉ kiểm thử', 'amenity': 'restaurant'}
                self.assertIsNone(ai_service._dining_preferences(candidate, 'Ăn sáng', True))
                self.assertIsNotNone(ai_service._dining_preferences(candidate, 'Ăn tối', True))
                self.assertEqual(ai_service._dining_preferences({**candidate, 'breakfast': 'yes'}, 'Ăn sáng'), 0)
        self.assertEqual(ai_service._dining_preferences({'name': 'Bánh mì Bà A', 'amenity': 'restaurant'}, 'Ăn sáng'), 1)

    def test_discovered_model_can_be_listed_and_still_return_404(self):
        available = {'gemini-9.9-flash-lite', 'gemini-9.9-flash', 'gemini-9.9-flash-tts'}
        result = {'candidates': []}
        with (
            patch.object(ai_service, '_available_gemini_models', return_value=available),
            patch.object(ai_service, '_request_gemini_content', side_effect=[
                ai_service.GeminiModelUnavailable(), ai_service.GeminiModelUnavailable(), result,
            ]) as request,
        ):
            self.assertEqual(ai_service._generate_gemini_content('models/configured-model', 'key', 'prompt'), result)
        self.assertEqual([call.args[0] for call in request.call_args_list],
                         ['configured-model', 'gemini-9.9-flash-lite', 'gemini-9.9-flash'])
        self.assertEqual(SaveInput(itinerary={}).mode, 'unknown')

    def test_city_aliases_share_verified_center_without_an_extra_lookup(self):
        with patch.object(geocoding_service, 'search_location', return_value=[{
            'name': 'Thành phố Hồ Chí Minh', 'category': 'place', 'addresstype': 'city',
            'lat': '10.77', 'lon': '106.70',
        }]) as search:
            self.assertEqual(geocoding_service.geocode_city('TP.HCM'), (10.77, 106.70))
            self.assertEqual(geocoding_service.geocode_city('TP. Hồ Chí Minh'), (10.77, 106.70))
        search.assert_called_once_with('TP. Hồ Chí Minh, Vietnam')

    def test_partial_overpass_response_does_not_break_fallback_discovery(self):
        from requests.exceptions import ChunkedEncodingError

        def broken_response(*_args, **_kwargs):
            self.assertTrue(geocoding_service.claim_api_call('overpass'))
            raise ChunkedEncodingError()

        with (
            itinerary_api_budget() as budget,
            api_group('sightseeing'),
            patch.object(geocoding_service, '_request_overpass', side_effect=broken_response),
        ):
            self.assertEqual(geocoding_service.search_overpass_locations('', 10.0, 105.7, discover=True), [])
            self.assertEqual(budget.calls['overpass'], 1)

    def test_all_six_trips_in_both_modes(self):
        seventh = ('Huế', 'Đà Nẵng', 7, 'driving', (16.4637, 107.5909), (16.0544, 108.2022))
        for case in (*CASES, seventh):
            for mode in ('ai', 'demo'):
                with self.subTest(destination=case[1], days=case[2], mode=mode):
                    trip = TripInput(departure=case[0], destination=case[1], days=case[2], transport=case[3],
                                     people=2, budget=10_000_000)
                    self.check_trip(trip, case[4], case[5], mode)

    def test_sparse_fallback_spreads_verified_visits_across_full_days(self):
        trip = TripInput(departure='Huế', destination='Đà Nẵng', days=7, transport='driving',
                         people=2, budget=10_000_000)
        result = self.check_trip(trip, (16.4637, 107.5909), (16.0544, 108.2022), 'demo', sight_count=3)
        visits = [day['day'] for day in result['itinerary']['days']
                  if any(item['category'] == 'sightseeing' for item in day['activities'])]
        self.assertEqual(visits, [2, 4, 6])

    def test_each_booked_night_ends_at_its_lodging_in_both_modes(self):
        cases = [CASES[0], (*CASES[2][:2], 3, *CASES[2][3:]), CASES[1], CASES[4],
                 ('Trà Vinh', 'Cần Thơ', 1, 'driving', CASES[0][4], CASES[3][4])]
        for departure, destination, days, transport, origin, target in cases:
            trip = TripInput(departure=departure, destination=destination, days=days, transport=transport,
                             people=2, budget=10_000_000)
            for mode in ('ai', 'demo'):
                with self.subTest(destination=destination, mode=mode):
                    result = self.check_trip(trip, origin, target, mode, with_hotel=True)
                    itinerary = result['itinerary']
                    route = itinerary['trip_route']
                    self.assertEqual(itinerary['timing_validation']['insufficient_transfers'], 0)
                    for day in itinerary['days']:
                        activities = day['activities']
                        nights = [item for item in activities if item.get('is_overnight')]
                        if day['day'] == days:
                            self.assertEqual(nights, [])
                            continue
                        self.assertEqual(nights, [activities[-1]])
                        end = nights[0]
                        self.assertEqual(end['location_id'], 'VL-90')
                        self.assertTrue(end['charged_at_checkin'])
                        self.assertEqual(end['estimated_cost'], 0)
                        self.assertGreater(end['travel_minutes'], 0)
                        stop = [s for s in route['stops'] if s['day'] == day['day']][-1]
                        self.assertEqual((stop['location'], stop['time']), (end['location'], end['time']))
                        self.assertTrue(stop['is_overnight'])
                        leg = next(leg for leg in route['legs'] if leg['to'] == stop['id'])
                        self.assertGreater(leg['distance_km'], 0)
                        self.assertEqual(leg['duration_minutes'], end['travel_minutes'])

    def test_unresolved_hotel_never_invents_a_route(self):
        trip = TripInput(departure='Trà Vinh', destination='Đà Lạt', days=3, transport='driving',
                         people=2, budget=10_000_000)
        for mode in ('ai', 'demo'):
            result = self.check_trip(trip, *CASES[0][4:], mode)
            for day in result['itinerary']['days'][:-1]:
                end = day['activities'][-1]
                self.assertTrue(end['is_overnight'] and end['lodging_unresolved'])
                self.assertFalse(any(end.get(key) for key in ('lat', 'lng', 'address', 'location_id')))
                self.assertEqual(end['travel_source'], 'draft_estimate')
            self.assertTrue(any('chưa xác định được vị trí nơi lưu trú' in w for w in result['warnings']))

    def test_no_city_coordinates_is_not_a_three_day_delay(self):
        trip = TripInput(departure='Hà Nội', destination='Tuyên Quang', days=3, people=2,
                         budget=10_000_000, transport='driving')
        for mode, status in [('ai', None), ('demo', 429), ('demo', 503), ('demo', 504)]:
            with self.subTest(mode=mode, status=status), itinerary_api_budget() as budget:
                # Exhaust network budgets. A cached/verified catalogue is still usable.
                for provider in ('nominatim', 'overpass', 'osrm'):
                    while budget.claim(provider):
                        pass
                result = self.check_trip(trip, (None, None), (21.82, 105.21), mode,
                                         sight_count=6, with_hotel=True, no_city=True, status=status)
                plan = result['itinerary']
                self.assertEqual(plan['intercity_timing'], {})
                self.assertEqual(plan['trip_route']['total']['unknown_legs'], 2)
                self.assertFalse(plan['budget_summary']['is_complete'])
                self.assertTrue(any('giờ khởi hành' in warning for warning in result['warnings']))
                self.assertEqual(plan['timing_validation']['overlaps'], 0)
                for day in plan['days']:
                    self.assertTrue(any(a['category'] == 'food' for a in day['activities']))
                    self.assertTrue(any(a['category'] == 'sightseeing' for a in day['activities']))
                    self.assertEqual(bool(day['activities'][-1].get('is_overnight')), day['day'] < 3)

    def check_trip(self, trip, origin, target, mode, *, sight_count=25, with_hotel=False,
                   no_city=False, status=503):
        catalog = [
            {
                'name': f'Bảo tàng mẫu {index}', 'location_id': f'VL-{index}', 'category': 'sightseeing',
                'destination': trip.destination, 'source': 'Danh mục kiểm thử',
                'lat': target[0] + index / 100000, 'lng': target[1] - index / 100000,
                'dining_tags': {'opening_hours': '08:00-18:00'},
            } for index in range(1, sight_count + 1)
        ]
        if trip.days != 3 or with_hotel:
            catalog.append({
                'name': 'Homestay mẫu', 'category': 'accommodation', 'location_id': 'VL-90',
                'destination': trip.destination, 'source': 'Danh mục kiểm thử',
                'lat': target[0] + .002, 'lng': target[1],
            })
        for index, (word, tags) in enumerate((
            ('Bánh mì', {'breakfast': 'yes'}), ('Cơm trưa', {}), ('Lẩu tối', {}),
        )):
            for shop in range(trip.days):
                catalog.append({
                    'name': f'Quán {word} số {shop}', 'location_id': f'VL-{100 + index * 10 + shop}',
                    'category': 'food', 'destination': trip.destination, 'source': 'Danh mục kiểm thử',
                    'address': f'{shop + 1} Đường kiểm thử', 'lat': target[0] + .001 + shop / 100000,
                    'lng': target[1], 'dining_tags': {'amenity': 'restaurant', **tags},
                })
        draft_activity = {'time': '09:30', 'activity': 'Tham quan', 'category': 'sightseeing', 'location': catalog[0]['name'],
                          'location_id': catalog[0]['location_id']}
        draft = {'days': [{'activities': [draft_activity]} for _ in range(trip.days)]}
        gemini_result = {'candidates': [{'content': {'parts': [{'text': json.dumps(draft)}]}}]}

        def get_catalog(_destination, category=None, **_kwargs):
            return [place for place in catalog if category is None or place['category'] == category]

        def by_id(location_id, *_args):
            return next(({**place, 'latitude': place['lat'], 'longitude': place['lng']}
                         for place in catalog if place['location_id'] == location_id), None)

        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {'GEMINI_API_KEY': 'test-key', 'GEMINI_MODEL': 'auto'}))
            stack.enter_context(patch.object(ai_service, '_generate_gemini_content', side_effect=(
                None if mode == 'ai' else HTTPException(status)), return_value=gemini_result))
            stack.enter_context(patch.object(ai_service, 'get_location_catalog', side_effect=get_catalog))
            stack.enter_context(patch.object(ai_service, 'find_verified_location_by_id', side_effect=by_id))
            if no_city:
                stack.enter_context(patch.object(ai_service, 'geocode_city', return_value=(None, None)))
            def lookup(name, *_):
                if no_city:
                    return None, None
                return origin if name == trip.departure else target

            stack.enter_context(patch.object(ai_service, 'geocode_location', side_effect=lookup))
            for name in ('reference_places', 'find_nearby_restaurants', 'search_overpass_locations'):
                stack.enter_context(patch.object(ai_service, name, return_value=[]))
            for name in ('route_summary', 'suggest_verified_alternative'):
                stack.enter_context(patch.object(ai_service, name, return_value=None))
            stack.enter_context(patch.object(ai_service, 'geocode_location_with_source',
                                             return_value={'coordinates': (None, None), 'source': None}))
            stack.enter_context(patch.object(ai_service, 'remember_verified_places', return_value=0))
            result = create_itinerary(trip)

        self.assertEqual(result['mode'], mode)
        itinerary = result['itinerary']
        self.assertEqual(len(itinerary['days']), trip.days)
        all_activities = [item for day in itinerary['days'] for item in day['activities']]
        stays = [item for item in all_activities if item['category'] == 'accommodation']
        visits = [item for item in all_activities if item['category'] == 'sightseeing']
        self.assertEqual(len(visits), len({item['location'] for item in visits}))
        self.assertTrue(all(item['lat'] is not None and item['opening_hours_status'] == 'fits' for item in visits))
        self.assertGreaterEqual(len(visits), min(2, trip.days))
        self.assertEqual(sum(item['cost_details']['nights'] for item in stays
                             if item['cost_details']['verification_status'] != 'deduplicated'), trip.days - 1)
        if trip.days > 1:
            self.assertTrue(any('Nhận phòng' in item['activity'] for item in stays))
            self.assertTrue(any(item.get('is_checkout') for item in itinerary['days'][-1]['activities']))
            self.assertEqual(sum(item['estimated_cost'] > 0 for item in stays), 1)
        if trip.days == 3 and not with_hotel:
            self.assertTrue(all(item['lat'] is None for item in stays))
            self.assertIsNone(itinerary['budget_summary']['within_budget'])
            self.assertLessEqual(to_minutes(itinerary['intercity_timing']['return']['departure_time']), 990)
        for day in itinerary['days']:
            for first, second in zip(day['activities'], day['activities'][1:]):
                self.assertLessEqual(to_minutes(first['end_time']), to_minutes(second['time']))
        return result
