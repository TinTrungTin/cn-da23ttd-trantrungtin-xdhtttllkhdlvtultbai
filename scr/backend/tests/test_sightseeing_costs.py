from unittest.mock import patch

from app.services.budget_service import daily_budget_totals, price_sightseeing_activity
from tests.support import OfflineTestCase


class SightseeingCostTests(OfflineTestCase):
    def price(self, name, description='Tham quan', people=2, destination='Đà Lạt',
              services=(), evidence=None, billed=None, passes=None, day=1):
        item = {'location': name, 'activity': description, 'category': 'sightseeing',
                'estimated_cost': 123, '_sightseeing_evidence': evidence}
        price_sightseeing_activity(item, destination, people, 'standard', day,
                                   set() if billed is None else billed, {} if passes is None else passes, services)
        return item

    def test_free_named_site_and_unknown_draft_free_claim(self):
        free = self.price('Hồ Xuân Hương', 'Dạo quanh hồ', people=5)
        unknown = self.price('Chùa chưa có dữ liệu', 'Tham quan miễn phí', destination='Chư Păh')
        self.assertEqual(free['estimated_cost'], 0)
        self.assertEqual(free['cost_details']['fee_kind'], 'free')
        self.assertIsNone(unknown['estimated_cost'])
        self.assertEqual(unknown['cost_details']['verification_status'], 'unknown')

    def test_verified_type_and_fee_evidence_enable_reference_band_nationwide(self):
        mapped = self.price('Bảo tàng kiểm thử', people=3, destination='Chư Păh',
                            evidence={'fee': 'yes', 'osm_feature_type': 'museum'})
        self.assertEqual(mapped['estimated_cost'], 120_000)
        self.assertEqual(mapped['cost_details']['verification_status'], 'unverified_estimate')
        for evidence in ({'osm_feature_type': 'museum'}, {'fee': 'yes', 'tourism': 'park'},
                         {'fee': 'no', 'fee:conditional': 'yes @ Su'}):
            self.assertIsNone(self.price('Điểm kiểm thử', destination='Chư Păh', evidence=evidence)['estimated_cost'])

    def test_named_admission_and_required_service_are_charged_for_each_person(self):
        self.assertEqual(self.price('Nhà ga Đà Lạt, Đà Lạt', 'Chụp hình', people=4)['estimated_cost'], 200_000)
        boat = self.price('Khu du lịch sinh thái Tràng An', destination='Ninh Bình', people=3)
        self.assertEqual(boat['estimated_cost'], 900_000)
        self.assertEqual(boat['cost_details']['fee_kind'], 'required_service')

    def test_optional_cost_only_on_selection_and_bundle_includes_admission(self):
        visit = self.price('Thác Datanla', 'Trải nghiệm xe trượt', people=4)
        bundled = self.price('Datanla', services=['Xe trượt Datanla'], people=4)
        self.assertEqual(visit['estimated_cost'], 320_000)
        self.assertEqual(bundled['estimated_cost'], 1_000_000)
        self.assertEqual(bundled['cost_details']['charges'][0]['fee_kind'], 'optional')

    def test_selected_unknown_service_keeps_known_admission_and_marks_budget_incomplete(self):
        item = self.price('Ga Đà Lạt', services=['Đi tàu Ga Đà Lạt'])
        self.assertEqual(item['estimated_cost'], 100_000)
        self.assertEqual(item['cost_details']['verification_status'], 'partial_estimate')
        summary = daily_budget_totals([{'day': 1, 'activities': [item]}], 'standard')[0]
        self.assertEqual(summary['unknown_cost_count'], 1)
        self.assertEqual(summary['incomplete_categories'], ['sightseeing'])
        self.assertEqual(summary['estimated_total'], 112_000)

    def test_dedup_alias_on_same_day_but_new_visit_on_later_day(self):
        seen = set()
        self.assertEqual(self.price('Ga Đà Lạt', billed=seen)['estimated_cost'], 100_000)
        duplicate = self.price('Nhà ga Đà Lạt', billed=seen)
        self.assertEqual(duplicate['estimated_cost'], 0)
        self.assertEqual(duplicate['cost_details']['verification_status'], 'deduplicated')
        self.assertEqual(self.price('Nhà ga Đà Lạt', billed=seen, day=2)['estimated_cost'], 100_000)

    def test_group_capacity_rounds_up(self):
        with patch('app.services.budget_service.get_sightseeing_charges', return_value=[{
            'amount': 200_000, 'attraction': 'Đò kiểm thử', 'ticket_type': 'boat',
            'fee_kind': 'required_service', 'unit': 'thuyền/lượt', 'capacity': 4,
            'verification_status': 'verified',
        }]):
            item = self.price('Đò kiểm thử', people=5)
        self.assertEqual(item['estimated_cost'], 400_000)
        self.assertEqual(item['cost_details']['quantity'], 2)

    def test_dalat_prices_and_free_entry_have_source(self):
        cases = {
            'Hồ Xuân Hương': 0, 'Chợ Đà Lạt': 0, 'Chùa Linh Phước': 0,
            'Vườn Hoa Thành Phố Đà Lạt': 200_000, 'Thung Lũng Tình Yêu': 500_000,
            'Ga Đà Lạt': 100_000, 'Dinh III Bảo Đại': 50_000, 'Quảng trường Lâm Viên': 0,
            'Thiền viện Trúc Lâm': 0, 'Thác Datanla': 160_000,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                item = self.price(name)
                self.assertEqual(item['estimated_cost'], expected)
                self.assertTrue(item['cost_details']['source_url'])
        self.assertEqual(self.price('Thiền viện Trúc Lâm', services=['Cáp treo Đà Lạt khứ hồi'])['estimated_cost'], 300_000)

    def test_local_fee_reference_requires_explicit_fee_evidence(self):
        tags = {'fee': 'yes', 'tourism': 'garden'}
        self.assertEqual(self.price('Vườn mẫu', evidence=tags, people=2)['estimated_cost'], 150_000)
        self.assertIsNone(self.price('Vườn mẫu', evidence=tags, destination='Chư Păh')['estimated_cost'])

    def test_heritage_pass_consumes_a_distinct_site_and_expires(self):
        ledger, passes = set(), {}
        here = {'destination': 'Hội An', 'billed': ledger, 'passes': passes}
        self.assertEqual(self.price('Chùa Cầu', **here)['estimated_cost'], 240_000)
        self.assertEqual(self.price('Chùa Cầu', **here)['estimated_cost'], 0)
        self.assertEqual(self.price('Miếu Quan Công', **here)['estimated_cost'], 240_000)
        self.assertEqual(self.price('Nhà cổ Tấn Kỳ', **here, day=2)['estimated_cost'], 0)
        self.assertEqual(self.price('Nhà cổ Tấn Kỳ', **here, day=4)['estimated_cost'], 240_000)

    def test_two_unknown_places_never_deduplicate_into_a_zero_price(self):
        seen = set()
        first = self.price('Chưa xác định địa điểm', billed=seen)
        second = self.price('Chưa xác định địa điểm', billed=seen)
        self.assertIsNone(first['estimated_cost'])
        self.assertIsNone(second['estimated_cost'])
