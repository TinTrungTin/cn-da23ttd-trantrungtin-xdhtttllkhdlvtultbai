from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from app.services.ai_service import _plan_accommodation_stays, _prefer_verified_economy_stays, _price_final_visits_and_meals
from app.services.budget_optimizer import build_budget_optimization
from app.services.budget_service import (
    calculate_budget_status, calculate_reserve, daily_budget_totals,
    estimate_accommodation_cost, estimate_final_transport,
)
from tests.support import OfflineTestCase
from tests.test_trip_routes import CASES, fixture_trip


def segment(kind, distance, source='osrm'):
    return {'kind': kind, 'distance_km': distance, 'source': source}


class FinalBudgetTests(OfflineTestCase):
    def test_shared_car_covers_both_directions_and_local_once(self):
        route = {'legs': [segment('outbound', 100), segment('return', 110), segment('local', 20, 'estimate')]}
        for people, vehicles in [(1, 1), (2, 1), (4, 1), (5, 2), (10, 3)]:
            with self.subTest(people=people):
                quote, unknown, distance = estimate_final_transport(route, people, 'driving', 2)
                self.assertEqual(quote['estimated_cost'], 798_000 * vehicles)
                self.assertEqual(quote['cost_details']['vehicle_count'], vehicles)
                self.assertEqual(quote['cost_details']['components'], {
                    'fuel': 460_000 * vehicles, 'toll': 138_000 * vehicles, 'parking': 200_000 * vehicles,
                })
                self.assertEqual(unknown, 0)
                self.assertEqual(distance['return']['osrm'], 110)

    def test_a_gap_never_becomes_zero_and_driving_distance_is_not_used_for_walking(self):
        route = {'legs': [segment('outbound', 60), segment('return', None, 'unknown')]}
        quote, unknown, _ = estimate_final_transport(route, 2, 'driving', 2)
        self.assertEqual(quote['cost_details']['distance_km'], 60)
        self.assertEqual(unknown, 1)
        quote, unknown, _ = estimate_final_transport(route, 2, 'walking', 2)
        self.assertIsNone(quote)
        self.assertEqual(unknown, 2)
        quote, unknown, _ = estimate_final_transport({'legs': [segment('local', None, 'unknown')]}, 1, 'walking', 1)
        self.assertEqual(quote['estimated_cost'], 0)
        self.assertEqual(unknown, 0)
        self.assertIsNone(estimate_final_transport(route, 2, 'flight', 2)[0])

    def test_bus_and_train_use_different_modes_and_each_intercity_ticket_minimum(self):
        route = {'legs': [segment('outbound', 10, 'estimate'), segment('return', 10, 'estimate'),
                          segment('local', 2, 'estimate')]}
        bus, gaps, _ = estimate_final_transport(route, 2, 'bus', 2)
        self.assertEqual(bus['estimated_cost'], 204_800)
        self.assertEqual(gaps, 0)
        train, gaps, _ = estimate_final_transport(route, 2, 'train', 2)
        self.assertEqual(train['estimated_cost'], 320_000)
        self.assertEqual(gaps, 1)

    def test_one_to_seven_day_costs_reconcile_and_checkout_does_not_add_room_cost(self):
        for count in range(1, 8):
            with self.subTest(days=count):
                case = CASES[3] if count == 1 else (*CASES[4][:2], count, *CASES[4][3:])
                with self.subTest(case=case[:4]):
                    result, _ = fixture_trip(case)
                itinerary = result['itinerary']
                summary = itinerary['budget_summary']
                daily = summary['daily_breakdown']
                self.assertEqual(len(daily), count)
                for field in ('subtotal', 'reserve_amount', 'estimated_total', 'unknown_cost_count'):
                    self.assertEqual(sum(day[field] for day in daily), summary[field])
                self.assertEqual(sum(summary['breakdown'].values()), summary['subtotal'])
                if count == 1:
                    self.assertEqual(summary['breakdown']['accommodation'], 0)
                else:
                    activities = [item for day in itinerary['days'] for item in day['activities']]
                    paid = [a for a in activities if a['category'] == 'accommodation' and a['estimated_cost']]
                    self.assertEqual(len(paid), 1)
                    self.assertEqual(paid[0]['cost_details']['nights'], count - 1)
                    self.assertTrue(all(a['estimated_cost'] == 0 for a in activities if a.get('is_checkout')))

    def test_final_stay_uses_final_checkout_date_and_minimum_rooms(self):
        hotel = {'category': 'accommodation', 'location': 'Khách sạn mẫu'}
        days = [{'activities': []}, {'activities': [{**hotel, 'activity': 'Nhận phòng', 'nights': 4}]},
                {'activities': [{**hotel, 'activity': 'Trả phòng'}]}, {'activities': []}, {'activities': []}]
        trip = SimpleNamespace(destination='Đà Lạt', days=5)
        stay = next(iter(_plan_accommodation_stays(days, trip, finalized=True).values()))
        self.assertEqual(stay['nights'], 1)
        self.assertEqual(estimate_accommodation_cost('Đà Lạt', 10, 1, 'economy', room_count=1)['estimated_cost'],
                         3_250_000)
        days[1]['activities'].clear()
        stay = next(iter(_plan_accommodation_stays(days, trip, finalized=True).values()))
        self.assertEqual(stay['nights'], 0)

    def test_check_out_and_checking_back_into_same_hotel_are_separate_stays(self):
        hotel = {'category': 'accommodation', 'location': 'Khách sạn A'}
        days = [{'activities': [{**hotel, 'activity': label, 'location_id': 'VL-10' if i % 2 == 0 else None}]}
                for i, label in enumerate(('Nhận phòng', 'Trả phòng', 'Nhận phòng', 'Trả phòng'))]
        stays = _plan_accommodation_stays(days, SimpleNamespace(destination='Huế', days=4), finalized=True)
        self.assertEqual([(stay['start_day'], stay['nights']) for stay in stays.values()], [(1, 1), (3, 1)])

    def test_economy_draft_uses_nearby_verified_stay_when_more_suitable(self):
        premium = {'category': 'accommodation', 'location': 'Khách sạn 5 sao', 'lat': 16.466, 'lng': 107.59}
        hostel = {'name': 'Nhà nghỉ Mẫu', 'location_id': 'VL-20', 'lat': 16.465, 'lng': 107.59,
                  'source': 'OpenStreetMap - Nominatim'}
        days = [[(0, {'activity': 'Nhận phòng', 'room_capacity': 5}, premium)],
                [(0, {'activity': 'Trả phòng'}, premium)]]
        with patch('app.services.ai_service.get_location_catalog', return_value=[hostel]):
            _prefer_verified_economy_stays(days, SimpleNamespace(destination='Huế', preferences=[]), [])
        self.assertEqual([day[0][2]['location_id'] for day in days], ['VL-20', 'VL-20'])
        self.assertEqual([day[0][1]['activity'] for day in days], ['Nhận phòng', 'Trả phòng'])
        self.assertNotIn('room_capacity', days[0][0][1])

    def test_unlocated_meal_replaced_attraction_unknown_price_and_explicit_free(self):
        items = [
            {'category': 'food', 'location': 'Chưa xác định địa điểm', 'activity': 'Ăn sáng', 'estimated_cost': 7},
            {'category': 'food', 'location': 'Quán trưa', 'activity': 'Ăn trưa không bao gồm trong giá', 'estimated_cost': 0},
            {'category': 'sightseeing', 'location': 'Tràng An', 'activity': 'Đi thuyền', 'estimated_cost': 9999},
            {'category': 'sightseeing', 'location': 'Điểm thay thế', 'activity': 'Tham quan', 'estimated_cost': 9999},
            {'category': 'sightseeing', 'location': 'Công viên', 'activity': 'Tham quan miễn phí'},
        ]
        warnings = []
        trip = SimpleNamespace(destination='Ninh Bình', people=4)
        _price_final_visits_and_meals([{'day': 1, 'activities': items}], {}, trip, 'economy', warnings, set(), {})
        self.assertEqual([item['estimated_cost'] for item in items], [160_000, 360_000, 600_000, None, 0])
        self.assertTrue(any('Chưa xác minh địa điểm' in warning for warning in warnings))

    def test_included_breakfast_only_waives_matching_meal(self):
        hotel = {'time': '16:00', 'category': 'accommodation', 'location': 'Khách sạn A',
                 'activity': 'Nhận phòng, giá phòng đã bao gồm bữa sáng', '_source_index': 1}
        breakfast = {'category': 'food', 'location': 'Khách sạn A', 'activity': 'Ăn sáng'}
        own_choice = {**breakfast, 'location': 'Quán B'}
        days = [{'day': 1, 'activities': [hotel]}, {'day': 2, 'activities': [breakfast, own_choice]}]
        plan = {'hotel': {'nights': 1, 'start_day': 1, 'events': [(1, 1)]}}
        _price_final_visits_and_meals(days, plan, SimpleNamespace(destination='Huế', people=2),
                                     'economy', [], set(), {})
        self.assertEqual((breakfast['estimated_cost'], own_choice['estimated_cost']), (0, 80_000))

    def test_rounding_budget_boundaries_and_unknown_amounts(self):
        days = [{'day': i, 'activities': [{'category': 'food', 'estimated_cost': 5},
                                         {'category': 'other', 'estimated_cost': amount}]}
                for i, amount in enumerate([float('nan'), -1, float('inf')], 1)]
        daily = daily_budget_totals(days, 'economy')
        self.assertEqual(sum(row['reserve_amount'] for row in daily), calculate_reserve(15, 'economy'))
        self.assertEqual(sum(row['estimated_total'] for row in daily), 17)
        self.assertEqual(sum(row['unknown_cost_count'] for row in daily), 3)
        self.assertEqual([calculate_budget_status(17, budget)['remaining'] for budget in (16, 17, 18)], [0, 0, 1])
        self.assertEqual([calculate_budget_status(17, budget)['exceeded'] for budget in (16, 17, 18)], [1, 0, 0])

    def test_budget_suggestions_cannot_count_a_price_band_as_a_confirmed_saving(self):
        result, _ = fixture_trip(CASES[2])
        itinerary = result['itinerary']
        itinerary['budget_summary']['budget'] = 100_000
        original = deepcopy(itinerary)
        optimization = build_budget_optimization(itinerary, SimpleNamespace(people=2, days=2, transport='driving'))
        self.assertEqual(itinerary, original)
        self.assertFalse(optimization['applied'])
        self.assertFalse(optimization['within_budget'])
        self.assertEqual(optimization['estimated_savings'], 0)
        self.assertEqual(optimization['proposed_total'], optimization['original_total'])
        self.assertTrue(optimization['suggestions'])
