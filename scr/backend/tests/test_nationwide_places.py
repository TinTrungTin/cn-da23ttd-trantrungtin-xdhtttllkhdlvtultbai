from unittest.mock import Mock, patch

from app.services import geocoding_service as geo
from app.services.api_budget import api_group, itinerary_api_budget
from app.services.location_service import (
    destination_aliases, normalize_name, resolve_location, resolve_legacy_province,
)
from tests.support import OfflineTestCase
from tests.test_administrative_locations import CURRENT_PROVINCES, LEGACY_TO_CURRENT


class NationwidePlaceTests(OfflineTestCase):
    def test_city_with_parent_reuses_local_catalogue_key(self):
        self.assertEqual(resolve_location('TP Đà Lạt, Lâm Đồng')['canonical'], 'da lat')
        self.assertNotEqual(resolve_location('Phường Đà Lạt, Lâm Đồng')['canonical'], 'da lat')

    def test_wards_require_a_nearby_sourced_anchor(self):
        self.assertIn('admin_level', geo._anchor_wards('Hà Giang', [(22.82733, 104.98417)], 'regions'))
        self.assertFalse(geo._anchor_wards('Hà Giang', [(21.81967, 105.20952)], 'regions'))
        self.assertFalse(geo._anchor_wards('Phường Hà Giang 1', [(22.82733, 104.98417)], 'regions'))

    def test_scope_needs_parent_evidence_and_ambiguous_centers_are_rejected(self):
        point = dict(name='Phường Tân Quang', category='boundary', addresstype='ward',
                     lat=21.82, lon=105.21)
        with patch.object(geo, 'search_location', return_value=[point, dict(point, lat=20)]):
            self.assertEqual(geo.geocode_city('Phường Tân Quang, Tuyên Quang'), (None, None))
            self.assertEqual(geo.geocode_city('Phường Tân Quang'), (None, None))

    def test_tourist_zone_must_have_its_own_name(self):
        point = dict(name='Khu du lịch Mẫu', category='tourism', type='attraction',
                     address={'province': 'Lâm Đồng'}, lat=11.9, lon=108.4)
        with patch.object(geo, 'search_location', return_value=[point]):
            self.assertEqual(geo.geocode_city('Khu du lịch Mẫu, Lâm Đồng'), (11.9, 108.4))
            self.assertEqual(geo.geocode_city('Khu du lịch Mẫu, Hà Nội'), (None, None))

    def test_accentless_province_sets(self):
        self.assertEqual((len(CURRENT_PROVINCES), len(LEGACY_TO_CURRENT)), (34, 63))
        for name in CURRENT_PROVINCES:
            self.assertEqual(resolve_location(normalize_name(name))['current'], name)
        for name, parent in LEGACY_TO_CURRENT.items():
            self.assertEqual(resolve_legacy_province(normalize_name(name))['current'], parent)

    def test_qualified_names_require_both_locality_and_parent(self):
        local = 'Phường Tân Quang, Tuyên Quang'
        self.assertFalse(destination_aliases(local) & destination_aliases('Phường Tân Quang, Hà Nội'))
        for ward, province, expected in [('Tân Quang', 'Tuyên Quang', True),
                                         ('Tân Quang', 'Hà Nội', False),
                                         ('Minh Xuân', 'Tuyên Quang', False)]:
            result = {'address': {'ward': ward, 'province': province}}
            self.assertEqual(geo.result_matches_destination(result, local), expected)

    def test_group_discovery_checks_identity_type_and_region_and_reuses_cache(self):
        tags = {'name': 'Market', 'name:vi': 'Chợ Tam Cờ', 'amenity': 'marketplace'}
        changes = [{}, {'closed': 'yes'}, {'amenity': 'school'}, {'addr:province': 'Hà Nội'},
                   {'access': 'private'}, {'opening_hours': 'off'}]
        elements = [dict(type='node', id=i, lat=21.82, lon=105.21, tags={**tags, **change})
                    for i, change in enumerate(changes, 1)]
        response = Mock()
        response.json.return_value = {'elements': elements + [dict(elements[0], lat=10)]}
        with patch.object(geo.requests, 'post', return_value=response) as post, itinerary_api_budget() as budget, api_group('sightseeing'):
            for _ in range(2):
                hits = geo.search_overpass_locations('', 21.82, 105.21, radius=3000,
                                                     discover=True, destination='Tuyên Quang')
                self.assertEqual([p['name'] for p in hits], ['Chợ Tam Cờ'])
                self.assertTrue(hits[0]['source_verified'])
                self.assertEqual(hits[0]['aliases'], ['Market'])
                self.assertIsNotNone(hits[0]['observed_at'])
            self.assertEqual(budget.calls['overpass'], 1)
            self.assertIn('(area.local)', post.call_args.kwargs['data']['data'])
            self.assertEqual(budget.rejected_places['node/4'], 'province')
            self.assertEqual(budget.rejected_places['node/3'], 'visit_type_or_name')
