import unittest
from unittest.mock import patch

from app.services.ai_service import _dining_preferences, _hours_fit
from app.services.geocoding_service import (
    _read_dining_results,
    dining_venue_type,
    geocode_location_with_source,
)
from tests.support import OfflineTestCase
from tests.test_dining_recovery import restaurant


class DiningEvidenceTests(OfflineTestCase):
    def parsed(self, *rows):
        return _read_dining_results(
            [*rows, {'type': 'count'}], ((11.94, 108.442),), 1300, 'Đà Lạt',
        )

    def test_excludes_conflicting_lodging_and_wrong_features_from_map(self):
        rows = self.parsed(
            restaurant(1, 'Khu biệt thự mẫu'),
            restaurant(2, 'Tên ngắn', tourism='hotel'),
            restaurant(3, 'Nhà ở mẫu', landuse='residential'),
            restaurant(4, 'Cửa hàng mẫu', amenity='convenience', shop='convenience'),
            restaurant(5, 'Công viên mẫu', leisure='park'),
            restaurant(6, 'Quán đã ngừng hoạt động', disused='yes'),
            restaurant(7, 'Quán dành cho khách lưu trú', access='private'),
            restaurant(8, 'Cửa hàng quần áo mẫu', shop='clothes'),
        )
        self.assertEqual(rows, [])

    def test_generic_name_accepted_as_restaurant_with_type_evidence(self):
        generic = restaurant(1, 'Sunrise', cuisine='vietnamese', opening_hours='Mo-Su 09:00-22:00')
        result, = self.parsed(generic)
        self.assertEqual(result['name'], 'Sunrise')
        self.assertEqual(dining_venue_type(result), 'restaurant')
        self.assertIsNotNone(_dining_preferences(result, 'Ăn trưa', opening=True))
        self.assertFalse(_hours_fit(result['opening_hours'], 450, 45))

    def test_a_named_restaurant_inside_a_hotel_is_distinct_from_the_hotel(self):
        rows = self.parsed(
            restaurant(1, 'Khách sạn mẫu', tourism='hotel'),
            restaurant(2, 'Nhà hàng Vườn trong khách sạn Mẫu', building='hotel', cuisine='vietnamese'),
        )
        self.assertEqual([row['map_id'] for row in rows], ['node/2'])

    def test_dish_only_needs_a_source_discriminator(self):
        dish = 'Bánh Mì Xíu Mại'
        rows = self.parsed(
            restaurant(1, dish, amenity='fast_food'),
            restaurant(2, dish, amenity='fast_food', **{'addr:street': 'Yersin', 'addr:housenumber': '72'}),
            restaurant(3, f'{dish} Hồng', amenity='fast_food'),
        )
        self.assertEqual([row['map_id'] for row in rows], ['node/2', 'node/3'])
        self.assertEqual(rows[0]['name'], dish)
        self.assertEqual(rows[1]['name'], f'{dish} Hồng')

    def test_nominatim_food_does_not_turn_hotel_into_restaurant(self):
        bad = {
            'name': 'Tên mẫu', 'display_name': 'Tên mẫu, Đà Lạt, Việt Nam',
            'address': {'city': 'Đà Lạt'},
            'lat': '11.94', 'lon': '108.44', 'category': 'amenity', 'type': 'restaurant',
            'extratags': {'tourism': 'hotel'},
        }
        good = {**bad, 'lat': '11.95', 'extratags': {'cuisine': 'vietnamese', 'dinner': 'yes'}}
        with (
            patch('app.services.geocoding_service.search_verified_locations', return_value=[]),
            patch('app.services.geocoding_service.search_location', return_value=[bad, good]) as lookup,
        ):
            result = geocode_location_with_source(
                'Tên mẫu', 'Đà Lạt', category='food', role='food',
            )
        lookup.assert_called_once_with('Tên mẫu, Đà Lạt', None, include_tags=True)
        self.assertEqual(result['coordinates'], (11.95, 108.44))
        self.assertEqual(result['dining_tags']['dinner'], 'yes')


class MealQualityTests(unittest.TestCase):
    def test_breakfast_requires_a_signal_when_map_hours_are_unknown(self):
        self.assertIsNone(_dining_preferences({'name': 'Osaka', 'amenity': 'restaurant'}, 'Ăn sáng'))
        for name in ('Phở Ngọc', 'Bún Thủy', 'Hủ tiếu Hai', 'Bánh căn Bé'):
            with self.subTest(name=name):
                self.assertEqual(_dining_preferences({'name': name, 'amenity': 'fast_food'}, 'Ăn sáng'), 1)

    def test_lunch_dinner_and_cafe_selection_use_the_meal_evidence(self):
        rice = {'name': 'Cơm nhà Thanh', 'amenity': 'restaurant'}
        bread = {'name': 'Bánh mì Cô Mai', 'amenity': 'fast_food'}
        cafe = {'name': 'Cà phê Hoa', 'amenity': 'cafe'}
        for meal in ('Ăn trưa', 'Ăn tối'):
            with self.subTest(meal=meal):
                self.assertLess(_dining_preferences(rice, meal), _dining_preferences(bread, meal))
                self.assertIsNone(_dining_preferences(cafe, meal))
        self.assertEqual(_dining_preferences({**cafe, 'breakfast': 'yes'}, 'Ăn sáng'), 0)
        self.assertIsNone(_dining_preferences({**cafe, 'breakfast': 'no'}, 'Ăn sáng'))

    def test_weekly_hours_with_no_trip_date_are_conservative(self):
        self.assertTrue(_hours_fit('Mo-Su 06:00-11:00', 450, 45))
        self.assertFalse(_hours_fit('Mo-Su 09:00-21:00', 450, 45))
        self.assertIsNone(_hours_fit('Mo-Fr 06:00-09:00; Sa-Su off', 450, 45))
        self.assertFalse(_hours_fit('Mo-Fr 10:00-21:00; Sa-Su 09:00-21:00', 450, 45))
        self.assertTrue(_hours_fit('Mo-Su 18:00-02:00', 60, 45))
        self.assertIsNone(_hours_fit('Mo-Su 09:00-21:00; PH off', 720, 45))


class DiningScheduleTests(OfflineTestCase):
    def test_adjusted_meal_outside_mapped_hours_keeps_slot_without_venue(self):
        from types import SimpleNamespace

        from app.services.ai_service import finalize
        from tests.test_itinerary_duplicates import activity

        trip = SimpleNamespace(
            departure='Trà Vinh', destination='Đà Lạt', transport='walking',
            people=2, budget=4000000, days=1, preferences=[],
        )

        def geocode(name, *_):
            if name == 'Quán mẫu giờ đóng sớm':
                return {
                    'coordinates': (11.94, 108.442), 'name': name, 'source': 'OpenStreetMap',
                    'dining_tags': {'amenity': 'restaurant', 'opening_hours': 'Mo-Su 11:00-13:00'},
                }
            return {'coordinates': (None, None), 'source': None}

        warnings = []
        with (
            patch('app.services.ai_service.find_verified_location_by_id', return_value=None),
            patch('app.services.ai_service.suggest_verified_alternative', return_value=None),
            patch('app.services.ai_service.geocode_location_with_source', side_effect=geocode),
        ):
            result = finalize({'days': [{'activities': [
                activity('09:30', 'Điểm thăm mẫu', 'Tham quan', 'sightseeing', duration_minutes=185),
                activity('12:00', 'Quán mẫu giờ đóng sớm', 'Ăn trưa'),
            ]}]}, trip, warnings)

        meal = result['days'][0]['activities'][1]
        self.assertEqual(meal['location'], 'Chưa xác định địa điểm')
        self.assertEqual(meal['activity'], 'Ăn trưa')
        self.assertIsNone(meal['lat'])
        self.assertTrue(any('Giờ ăn sau điều chỉnh' in message for message in warnings))
