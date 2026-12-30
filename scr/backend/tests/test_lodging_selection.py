from unittest.mock import patch

from app.main import TripInput
from app.services import ai_service, location_service
from tests.support import OfflineTestCase


class LodgingSelectionTests(OfflineTestCase):
    def test_aliases_include_lodging_subtypes(self):
        for category in ('hotel', 'hostel', 'homestay', 'guest_house', 'Nhà nghỉ', 'Khu nghỉ dưỡng'):
            self.assertEqual(location_service._location_category(category), 'accommodation')

    def test_premium_only_catalogue_uses_verified_dynamic_lodging_for_all_events(self):
        trip = TripInput(departure='Hà Nội', destination='Ninh Bình', days=3, people=3,
                         budget=7_000_000, transport='driving', preferences=['homestay'])
        luxury = {'name': 'Khách sạn Five Star', 'category': 'accommodation', 'source': 'MySQL fixture',
                  'lat': 20.25, 'lng': 105.97, 'dining_tags': {'stars': '5'}, 'location_id': 'VL-10'}
        mapped = {
            'name': 'Homestay kiểm thử', 'category': 'accommodation', 'lat': 20.251, 'lng': 105.971,
            'source': 'OpenStreetMap - Overpass', 'source_url': 'https://www.openstreetmap.org/node/123',
            'map_id': 'node/123', 'address': 'Địa chỉ kiểm thử', 'dining_tags': {'tourism': 'guest_house'},
        }
        draft = {'days': [
            {'activities': [{'time': '16:00', 'category': 'accommodation', 'activity': 'Nhận phòng',
                             'location': luxury['name']}]},
            {'activities': [{'time': '14:00', 'category': 'other', 'activity': 'Nghỉ tại khách sạn'}]},
            {'activities': [{'time': '09:00', 'category': 'accommodation', 'activity': 'Trả phòng',
                             'location': 'Tên nháp khác'}]},
        ]}
        with (
            patch.object(ai_service, 'get_location_catalog', return_value=[luxury]),
            patch.object(ai_service, 'reference_places', return_value=[]),
            patch.object(ai_service, 'geocode_location', side_effect=lambda name, *_:
                         (21.03, 105.85) if name == 'Hà Nội' else (20.25, 105.97)),
            patch.object(ai_service, 'route_summary', return_value=None),
            patch.object(ai_service, 'search_overpass_locations', return_value=[mapped]) as search,
            patch.object(ai_service, 'find_nearby_restaurants', return_value=[]),
        ):
            itinerary = ai_service.finalize(draft, trip, [], optimize_timing=True, catalogue=[])
        search.assert_called_once_with('', 20.25, 105.97, 'accommodation', 4500, discover=True)
        stays = [item for day in itinerary['days'] for item in day['activities']
                 if item['category'] == 'accommodation']
        self.assertEqual(len(stays), 3)
        self.assertEqual({(item['location'], item['lat'], item['lng'], item['address']) for item in stays},
                         {(mapped['name'], mapped['lat'], mapped['lng'], mapped['address'])})
        self.assertTrue(stays[-1]['is_checkout'])
        paid = [item for item in stays if item['estimated_cost']]
        self.assertEqual(len(paid), 1)
        details = paid[0]['cost_details']
        self.assertEqual((details['rooms'], details['nights']), (2, 2))
        self.assertEqual(details['total'], details['unit_price'] * 4)
        self.assertEqual(details['verification_status'], 'unverified_estimate')
        self.assertTrue(any(stop['location'] == mapped['name'] for stop in itinerary['trip_route']['stops']))
