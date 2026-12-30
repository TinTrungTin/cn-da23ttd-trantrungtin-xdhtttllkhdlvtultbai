import unittest

from app.services import location_service
from app.services.geocoding_service import result_matches_destination
from app.services.location_service import (
    destination_aliases,
    resolve_legacy_province,
    resolve_location,
)

from tests.support import OfflineTestCase


CURRENT_PROVINCES = [
    'Hà Nội',
    'Hải Phòng',
    'Hưng Yên',
    'Bắc Ninh',
    'Ninh Bình',
    'Quảng Ninh',
    'Cao Bằng',
    'Lạng Sơn',
    'Lào Cai',
    'Tuyên Quang',
    'Thái Nguyên',
    'Phú Thọ',
    'Lai Châu',
    'Điện Biên',
    'Sơn La',
    'Thanh Hóa',
    'Nghệ An',
    'Hà Tĩnh',
    'Quảng Trị',
    'Huế',
    'Đà Nẵng',
    'Quảng Ngãi',
    'Gia Lai',
    'Khánh Hòa',
    'Lâm Đồng',
    'Đắk Lắk',
    'Đồng Nai',
    'Tây Ninh',
    'TP. Hồ Chí Minh',
    'Cần Thơ',
    'Đồng Tháp',
    'Vĩnh Long',
    'Cà Mau',
    'An Giang',
]


LEGACY_TO_CURRENT = {
    'An Giang': 'An Giang',
    'Bà Rịa - Vũng Tàu': 'TP. Hồ Chí Minh',
    'Bạc Liêu': 'Cà Mau',
    'Bắc Giang': 'Bắc Ninh',
    'Bắc Kạn': 'Thái Nguyên',
    'Bắc Ninh': 'Bắc Ninh',
    'Bến Tre': 'Vĩnh Long',
    'Bình Dương': 'TP. Hồ Chí Minh',
    'Bình Định': 'Gia Lai',
    'Bình Phước': 'Đồng Nai',
    'Bình Thuận': 'Lâm Đồng',
    'Cà Mau': 'Cà Mau',
    'Cao Bằng': 'Cao Bằng',
    'Cần Thơ': 'Cần Thơ',
    'Đà Nẵng': 'Đà Nẵng',
    'Đắk Lắk': 'Đắk Lắk',
    'Đắk Nông': 'Lâm Đồng',
    'Điện Biên': 'Điện Biên',
    'Đồng Nai': 'Đồng Nai',
    'Đồng Tháp': 'Đồng Tháp',
    'Gia Lai': 'Gia Lai',
    'Hà Giang': 'Tuyên Quang',
    'Hà Nam': 'Ninh Bình',
    'Hà Nội': 'Hà Nội',
    'Hà Tĩnh': 'Hà Tĩnh',
    'Hải Dương': 'Hải Phòng',
    'Hải Phòng': 'Hải Phòng',
    'Hậu Giang': 'Cần Thơ',
    'Hòa Bình': 'Phú Thọ',
    'Hồ Chí Minh': 'TP. Hồ Chí Minh',
    'Hưng Yên': 'Hưng Yên',
    'Khánh Hòa': 'Khánh Hòa',
    'Kiên Giang': 'An Giang',
    'Kon Tum': 'Quảng Ngãi',
    'Lai Châu': 'Lai Châu',
    'Lâm Đồng': 'Lâm Đồng',
    'Lạng Sơn': 'Lạng Sơn',
    'Lào Cai': 'Lào Cai',
    'Long An': 'Tây Ninh',
    'Nam Định': 'Ninh Bình',
    'Nghệ An': 'Nghệ An',
    'Ninh Bình': 'Ninh Bình',
    'Ninh Thuận': 'Khánh Hòa',
    'Phú Thọ': 'Phú Thọ',
    'Phú Yên': 'Đắk Lắk',
    'Quảng Bình': 'Quảng Trị',
    'Quảng Nam': 'Đà Nẵng',
    'Quảng Ngãi': 'Quảng Ngãi',
    'Quảng Ninh': 'Quảng Ninh',
    'Quảng Trị': 'Quảng Trị',
    'Sóc Trăng': 'Cần Thơ',
    'Sơn La': 'Sơn La',
    'Tây Ninh': 'Tây Ninh',
    'Thái Bình': 'Hưng Yên',
    'Thái Nguyên': 'Thái Nguyên',
    'Thanh Hóa': 'Thanh Hóa',
    'Thừa Thiên Huế': 'Huế',
    'Tiền Giang': 'Đồng Tháp',
    'Trà Vinh': 'Vĩnh Long',
    'Tuyên Quang': 'Tuyên Quang',
    'Vĩnh Long': 'Vĩnh Long',
    'Vĩnh Phúc': 'Phú Thọ',
    'Yên Bái': 'Lào Cai',
}


class AdministrativeLocationTests(OfflineTestCase):
    def test_all_34_current_provinces_are_recognized(self):
        self.assertEqual(len(CURRENT_PROVINCES), 34)
        self.assertEqual(
            len(location_service._load_administrative_data()['current']),
            34
        )
        for name in CURRENT_PROVINCES:
            with self.subTest(name=name):
                self.assertIsNotNone(resolve_location(name))

    def test_all_63_legacy_provinces_map_to_current_province(self):
        self.assertEqual(len(LEGACY_TO_CURRENT), 63)
        data = location_service._load_administrative_data()
        self.assertEqual(len(data['legacy']), 63)

        for old_name, current_name in LEGACY_TO_CURRENT.items():
            with self.subTest(old_name=old_name):
                resolved = resolve_legacy_province(old_name)
                self.assertIsNotNone(resolved)
                self.assertEqual(resolved['current'], current_name)

    def test_specific_places_are_not_replaced_by_new_province(self):
        cases = {
            'Trà Vinh': ('Vĩnh Long', 'city'),
            'Bến Tre': ('Vĩnh Long', 'city'),
            'Đà Lạt': ('Lâm Đồng', 'city'),
            'Phú Quốc': ('An Giang', 'district'),
            'Côn Đảo': ('TP. Hồ Chí Minh', 'district'),
            'Vũng Tàu': ('TP. Hồ Chí Minh', 'city'),
            'Hà Giang': ('Tuyên Quang', 'city'),
            'Phú Yên': ('Đắk Lắk', 'province'),
        }

        for name, (current, kind) in cases.items():
            with self.subTest(name=name):
                resolved = resolve_location(name)
                self.assertEqual(resolved['kind'], 'place')
                self.assertEqual(resolved['current'], current)
                self.assertEqual(resolved['place_kind'], kind)

        self.assertEqual(
            resolve_legacy_province('Trà Vinh')['current'],
            'Vĩnh Long'
        )
        self.assertNotIn(
            'vinh long',
            destination_aliases('Trà Vinh')
        )
        self.assertNotIn(
            'tuyen quang',
            destination_aliases('Hà Giang')
        )

    def test_accentless_and_abbreviated_names_are_recognized(self):
        cases = [
            ('Tra Vinh', 'Trà Vinh'),
            ('Ben Tre', 'Bến Tre'),
            ('Ca Mau', 'Cà Mau'),
            ('Cao Bang', 'Cao Bằng'),
            ('Dien Bien', 'Điện Biên'),
            ('Quang Ngai', 'Quảng Ngãi'),
            ('Phu Yen', 'Phú Yên'),
            ('Dak Lak', 'Đắk Lắk'),
            ('Da Lat', 'Đà Lạt'),
            ('Phu Quoc', 'Phú Quốc'),
            ('Con Dao', 'Côn Đảo'),
            ('TPHCM', 'TP. Hồ Chí Minh'),
        ]

        for value, expected_name in cases:
            with self.subTest(value=value):
                resolved = resolve_location(value)
                self.assertIsNotNone(resolved)
                self.assertEqual(resolved['name'], expected_name)

    def test_invalid_or_ambiguous_location_is_not_forced_to_an_alias(self):
        self.assertIsNone(resolve_location('Địa danh không rõ'))
        self.assertIsNone(resolve_location(''))
        self.assertIsNone(resolve_legacy_province('Không tồn tại'))

    def test_geocoding_region_filter_accepts_known_places(self):
        cases = [
            ('Trà Vinh', 'Trà Vinh, Vĩnh Long, Việt Nam'),
            ('Bến Tre', 'Bến Tre, Vĩnh Long, Việt Nam'),
            ('Cà Mau', 'Cà Mau, Việt Nam'),
            ('Cao Bằng', 'Cao Bằng, Việt Nam'),
            ('Hà Giang', 'Hà Giang, Tuyên Quang, Việt Nam'),
            ('Điện Biên', 'Điện Biên, Việt Nam'),
            ('Quảng Ngãi', 'Quảng Ngãi, Việt Nam'),
            ('Phú Yên', 'Phú Yên, Đắk Lắk, Việt Nam'),
            ('Đắk Lắk', 'Đắk Lắk, Việt Nam'),
            ('Đà Lạt', 'Đà Lạt, Lâm Đồng, Việt Nam'),
            ('Phú Quốc', 'Phú Quốc, An Giang, Việt Nam'),
            ('Côn Đảo', 'Côn Đảo, TP. Hồ Chí Minh, Việt Nam'),
            ('TP.HCM', 'Thành phố Hồ Chí Minh, Việt Nam'),
        ]

        for destination, display_name in cases:
            with self.subTest(destination=destination):
                self.assertTrue(result_matches_destination(
                    {'display_name': display_name},
                    destination
                ))

    def test_administrative_source_is_official(self):
        source = location_service._load_administrative_data()['source']
        self.assertIn('202/2025/QH15', source['name'])
        self.assertIn('1666/NQ-UBTVQH15', source['name'])
        self.assertEqual(
            source['authority'],
            'Quốc hội Việt Nam và Ủy ban Thường vụ Quốc hội'
        )


if __name__ == '__main__':
    unittest.main()
