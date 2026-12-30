from types import SimpleNamespace
from unittest.mock import patch

import requests

from app.main import TripInput
from app.services import ai_service, geocoding_service, itinerary_timing
from tests.support import OfflineTestCase


def place(name, *, identifier=None, osm=None, street='', lat=11.94, lng=108.44, category='food', **tags):
    return {
        'location': name, 'location_id': identifier, 'map_id': osm,
        'category': category, 'role': category, 'address': street, 'street': street,
        'lat': lat, 'lng': lng, 'coordinate_source': 'Đối chiếu kiểm thử', 'repeatable': False,
        'name_keys': ai_service._visit_names((name,), 'Đà Lạt'), 'dining_tags': tags,
    }


class DiningSelectionTests(OfflineTestCase):
    def test_breakfast_distinguishes_pho_from_pho_street(self):
        for name in ('Phố Cổ', 'Pho Co', 'Quán BBQ 123 DZÔ', 'Pho nuong ngon'):
            self.assertIsNone(ai_service._dining_preferences({'name': name, 'amenity': 'restaurant'}, 'Ăn sáng', strict=True))
        for name in ('Phở Ngọc', 'Pho Bo Hai', 'Bánh căn Lệ', 'Hủ tiếu Nam Vang'):
            self.assertEqual(ai_service._dining_preferences({'name': name, 'amenity': 'restaurant'}, 'Ăn sáng', strict=True), 1)
        cafe = {'name': 'Cà phê Mẫu', 'amenity': 'cafe'}
        self.assertIsNone(ai_service._dining_preferences(cafe, 'Ăn trưa', opening=True, strict=True))
        self.assertEqual(ai_service._dining_preferences({**cafe, 'lunch': 'yes'}, 'Ăn trưa', strict=True), 0)

    def test_identity_reconciles_ids_and_keeps_distinct_branches(self):
        first = place('Bánh căn Lệ', identifier='VL-1', osm='node/9', street='44 yersin')
        duplicate = place('Banh Can Le', identifier='VL-2', osm='node/9', street='44 yersin', lat=11.94005)
        other = place('Bánh căn Lệ', identifier='VL-3', osm='node/10', street='46 yersin', lat=11.94005)
        self.assertTrue(ai_service._same_visit(first, duplicate))
        self.assertFalse(ai_service._same_visit(first, other))
        self.assertTrue(ai_service._same_visit(first, {**duplicate, 'map_id': 'way/51'}))

    def test_dietary_tags_and_food_names_are_not_interchangeable(self):
        vegan = SimpleNamespace(preferences=['Tôi muốn ăn thuần chay'])
        vegetarian = SimpleNamespace(preferences=['Ăn chay'])
        self.assertTrue(ai_service._matches_diet({'name': 'Mẫu', 'diet:vegan': 'yes'}, vegan))
        self.assertFalse(ai_service._matches_diet({'name': 'Cơm cháy dê núi'}, vegetarian))
        self.assertTrue(ai_service._matches_diet({'name': 'Cơm chay Mẫu'}, vegetarian))
        self.assertFalse(ai_service._matches_diet({'name': 'Cơm chay Mẫu', 'diet:vegetarian': 'no'}, vegetarian))
        self.assertFalse(ai_service._matches_diet({'name': 'Cơm chay Mẫu'}, vegan))

    def test_near_different_dish_outranks_near_repeat_and_far_option(self):
        trip = TripInput(departure='Đà Lạt', destination='Đà Lạt', transport='walking',
                         days=1, budget=3_000_000, people=2)
        meal = (1, {'time': '08:00', 'activity': 'Ăn sáng'}, place('Chưa xác định địa điểm'))
        hotel = place('Khách sạn mẫu', category='accommodation')
        candidates = [
            {'name': name, 'category': 'food', 'destination': 'Đà Lạt', 'source': 'Bản đồ thử',
             'lat': lat, 'lng': 108.44, 'amenity': 'restaurant'}
            for name, lat in [('Bánh căn A', 11.9401), ('Bánh mì B', 11.9404), ('Phở C', 12.0)]
        ]
        selected = ai_service._find_replacement(
            meal, None, None, None, [], candidates, trip, 'standard', 200_000, 'Ăn sáng',
            preferred_anchors=(hotel, None), confirm_route=False, used_cuisines={'bánh căn'}, strict=True,
        )
        self.assertEqual(selected[0]['location'], 'Bánh mì B')
        self.assertIsNone(selected[2])
        self.assertIsNone(ai_service._find_replacement(
            meal, None, None, None, [], candidates[-1:], trip, 'standard', 200_000, 'Ăn sáng',
            preferred_anchors=(hotel, None), confirm_route=False, strict=True,
        ))

    def test_dynamic_failures_degrade_to_unavailable(self):
        for error in (
            requests.Timeout(),
            *(requests.HTTPError(response=response) for response in self._responses(429, 503, 504)),
        ):
            with self.subTest(error=error), patch.object(geocoding_service, '_request_overpass', side_effect=error):
                self.assertIsNone(geocoding_service.find_nearby_restaurants(
                    11.94, 108.44, venue_type='dining', destination='Đà Lạt',
                ))

    @staticmethod
    def _responses(*statuses):
        for status in statuses:
            response = requests.Response()
            response.status_code = status
            yield response

    def test_late_meal_loses_coordinates_when_known_hours_no_longer_fit(self):
        visit = {'_source_index': 0, 'time': '12:00', 'duration_minutes': 65, 'location': 'Điểm A',
                 'lat': 11.94, 'lng': 108.44, '_protected': True}
        meal = {'_source_index': 1, 'time': '12:30', 'duration_minutes': 45, 'location': 'Quán mẫu',
                'lat': 11.9401, 'lng': 108.44, '_meal': 'lunch', '_window': (660, 900),
                '_opening_hours': '11:00-13:30', '_keep_meal_slot': True, '_protected': True}
        scheduled = itinerary_timing._advance([visit, meal], 1, 0, 'walking', {}, ai_service._hours_fit)[0]
        self.assertEqual(scheduled[-1]['location'], 'Chưa xác định địa điểm')
        self.assertIsNone(scheduled[-1]['lat'])
        self.assertEqual(scheduled[-1]['travel_source'], 'draft_estimate')
