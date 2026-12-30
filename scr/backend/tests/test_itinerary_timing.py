from types import SimpleNamespace
from unittest.mock import patch

import requests

from app.services import ai_service
from app.services.api_budget import claim_api_call, itinerary_api_budget
from app.services.itinerary_timing import intercity_routes, schedule_day, to_minutes
from tests.support import OfflineTestCase
from tests.test_itinerary_duplicates import activity, located


class TimedItineraryTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.trip = SimpleNamespace(
            departure='Hà Nội', destination='Ninh Bình', days=1, people=2,
            budget=5000000, transport='driving', preferences=[],
        )
        self.origin = (21.03, 105.85)
        self.target = (20.25, 105.97)
        self.venues = [
            located('Quán sáng Mẫu', 'VL-1', lat=20.252, lng=105.972, destination='Ninh Bình'),
            located('Quán trưa Mẫu', 'VL-2', lat=20.253, lng=105.972, destination='Ninh Bình'),
            located('Bảo tàng Mẫu', 'VL-3', lat=20.251, lng=105.970, category='sightseeing', destination='Ninh Bình'),
            located('Khách sạn Mẫu', 'VL-4', lat=20.254, lng=105.974, category='accommodation', destination='Ninh Bình'),
            located('Quán thay thế Mẫu', 'VL-5', lat=20.2525, lng=105.973, destination='Ninh Bình'),
        ]
        self.venues[0]['amenity'] = 'restaurant'
        self.venues[0]['breakfast'] = 'yes'
        self.venues[1]['amenity'] = 'restaurant'
        self.venues[4]['amenity'] = 'restaurant'
        self.venues[4]['lunch'] = 'yes'
        self.venues[4]['opening_hours'] = '11:00-16:00'
        by_id = {place['location_id']: place for place in self.venues}
        self.enterContext(patch('app.services.ai_service.find_verified_location_by_id',
                                side_effect=lambda identifier, *_: by_id.get(identifier)))
        self.enterContext(patch('app.services.ai_service.geocode_location',
                                side_effect=lambda name, *_: self.origin if name == 'Hà Nội' else self.target))
        self.enterContext(patch('app.services.ai_service.geocode_location_with_source',
                                return_value={'coordinates': (None, None), 'source': None}))
        self.enterContext(patch('app.services.ai_service.get_location_catalog',
                                return_value=[self.venues[4]]))
        self.enterContext(patch('app.services.ai_service.suggest_verified_alternative', return_value=None))
        self.enterContext(patch('app.services.ai_service.find_nearby_restaurants', return_value=[]))
        self.enterContext(patch('app.services.ai_service.find_verified_location', return_value=self.target))
        self.enterContext(patch('app.services.ai_service.remember_verified_places', return_value=0))
        self.router = self.enterContext(patch('app.services.ai_service.route_summary', side_effect=self.route))
        self.out_minutes = 120
        self.back_minutes = 126

    def route(self, points, mode, *, include_legs=False):
        if not claim_api_call('osrm'):
            return None
        latlng = [(p['lat'], p['lng']) for p in points]
        if latlng == [self.origin, self.target, self.origin]:
            return {'distance_km': 198, 'duration_minutes': self.out_minutes + self.back_minutes,
                    'legs': [{'distance_km': 96, 'duration_minutes': self.out_minutes},
                             {'distance_km': 102, 'duration_minutes': self.back_minutes}]}
        return {'distance_km': 2 * (len(points) - 1), 'duration_minutes': 8 * (len(points) - 1),
                'legs': [{'distance_km': 2, 'duration_minutes': 8} for _ in points[1:]]}

    def days(self, *activities):
        self.trip.days = len(activities)
        warnings = []
        result = ai_service.finalize({'days': [{'activities': day} for day in activities]},
                                     self.trip, warnings, optimize_timing=True)
        return result, warnings

    @staticmethod
    def visit(time='09:30', **kwargs):
        return activity(time, 'Bảo tàng Mẫu', 'Tham quan', 'sightseeing', location_id='VL-3', **kwargs)

    @staticmethod
    def meal(time, description, venue='VL-1', **kwargs):
        return activity(time, 'Quán Mẫu', description, 'food', location_id=venue, **kwargs)

    def test_lunch_before_checkin_keeps_direct_route(self):
        lunch = self.meal('13:07', 'Ăn trưa', 'VL-2', duration_minutes=55)
        checkin = activity('15:30', 'Khách sạn Mẫu', 'Nhận phòng', 'accommodation', location_id='VL-4')
        result, _ = self.days([lunch, checkin], [self.visit()])
        items = result['days'][0]['activities']
        pause = next(item for item in items if item.get('free_rest'))
        self.assertEqual((pause['time'], pause['end_time']), ('14:02', '14:32'))
        self.assertEqual(pause['location'], 'Nghỉ ngơi tự do')
        self.assertFalse(any(pause[k] for k in ('location_id', 'address', 'lat', 'lng', 'estimated_cost')))
        self.assertEqual(items[items.index(pause)+1]['travel_source'], 'osrm')

    def test_active_hotel_detour_requires_time_and_ends_at_checkout(self):
        hotel = dict(location='Khách sạn Mẫu', lat=20.254, lng=105.974, coordinate_source='catalogue',
                     _source_index='hotel', location_id='VL-4')
        lunch = dict(time='12:00', location='Quán trưa', lat=20.253, lng=105.972,
                     _source_index=1, _meal='lunch', duration_minutes=55, fixed_time=True)
        visit = dict(time='14:00', location='Bảo tàng', lat=20.251, lng=105.970,
                     _source_index=2, duration_minutes=45, fixed_time=True)
        checkout = dict(hotel, time='10:00', _checkout=True, duration_minutes=30, fixed_time=True)
        for entries, free in [([lunch, visit], False), ([checkout, lunch, visit], True),
                              ([lunch, dict(visit, time='13:26')], True)]:
            items, _, timing = schedule_day(entries, 2, 0, 'driving', None, None, hotel=hotel, buffered=True)
            pause = items[-2]
            self.assertEqual(pause['free_rest'], free)
            if not free:
                self.assertEqual(pause['location_id'], 'VL-4')
                self.assertEqual(pause['estimated_cost'], 0)
                self.assertGreater(pause['travel_minutes'], 0)
                self.assertGreater(items[-1]['travel_minutes'], 0)
                self.assertEqual(timing['local_travel']['duration_minutes'],
                                 pause['travel_minutes'] + items[-1]['travel_minutes'])

    def test_one_day_unknown_or_repeated_rest_skips_map_and_cost(self):
        for name, category in [('Quán trưa Mẫu', 'food'), ('Không rõ', 'other')]:
            result, _ = self.days([self.meal('12:00', 'Ăn trưa', 'VL-2'),
                                   activity('13:00', name, 'Nghỉ ngơi', category, location_id='VL-2'),
                                   self.visit('14:00')])
            items = result['days'][0]['activities']
            pauses = [item for item in items if item.get('free_rest')]
            self.assertEqual(len(pauses), 1)
            self.assertEqual(pauses[0]['estimated_cost'], 0)
            self.assertFalse(any(stop['activity'] == 'Nghỉ ngơi' for stop in result['trip_route']['stops']))
            self.assertEqual(result['trip_route']['local']['unknown_legs'], 0)
            self.assertEqual(result['timing_validation']['overlaps'], 0)

    def test_verified_cafe_rest_is_a_paid_routed_stop(self):
        cafe = self.venues[4]
        cafe.update(name='Cà phê Mẫu', amenity='cafe', opening_hours='08:00-20:00')
        day = [self.meal('12:00', 'Ăn trưa', 'VL-2'),
               activity('13:15', cafe['name'], 'Nghỉ chân uống cà phê', location_id='VL-5'),
               self.visit('14:30')]
        result = ai_service.finalize({'days': [{'activities': day}]}, self.trip, [],
                                     optimize_timing=True, catalogue=self.venues)
        stop = next(a for a in result['days'][0]['activities'] if a.get('location_id') == 'VL-5')
        self.assertEqual(stop['dining_type'], 'cafe')
        self.assertGreater(stop['travel_minutes'], 0)
        self.assertGreater(stop['estimated_cost'], 0)

    def test_intercity_arrival_pause_has_no_route_point(self):
        self.out_minutes = 200
        result, _ = self.days([self.visit('11:00')])
        items = result['days'][0]['activities']
        leg = result['intercity_timing']['outbound']
        self.assertEqual(leg['break_minutes'], 15)
        self.assertEqual(items[0]['duration_minutes'], 215)
        self.assertEqual(items[1]['time'], leg['arrival_time'])
        self.assertEqual(len([s for s in result['trip_route']['stops'] if s['activity'] == 'Nghỉ ngơi']), 0)
        self.assertTrue(items[1]['free_rest'])
        self.assertIsNone(items[1]['lat'])
        self.assertEqual(items[1]['duration_minutes'], 30)
        self.assertEqual(items[2]['travel_source'], 'osrm')

    def test_evening_visit_precedes_single_measured_return(self):
        hotel = activity('14:00', 'Khách sạn Mẫu', 'Nhận phòng', 'accommodation', location_id='VL-4')
        dinner = self.meal('18:00', 'Ăn tối', 'VL-2')
        for existing in ([], [dict(hotel, time='19:30', activity='Lưu trú')]):
            result, _ = self.days([hotel, dinner, *existing, self.visit('20:00')], [])
            day = result['days'][0]
            items = day['activities']
            self.assertEqual(len([a for a in items if a.get('is_overnight')]), 1)
            self.assertEqual(items[-2]['category'], 'sightseeing')
            end = items[-1]
            self.assertEqual(end['travel_source'], 'osrm')
            self.assertEqual(to_minutes(end['time']), to_minutes(items[-2]['end_time']) + 8)
            self.assertEqual(end['location_id'], 'VL-4')
            self.assertEqual(day['timing']['local_travel']['duration_minutes'],
                             sum(a['travel_minutes'] for a in items))
            self.assertEqual(result['timing_validation']['overlaps'], 0)

    def test_unknown_dinner_keeps_room_without_making_up_distance(self):
        hotel = activity('14:00', 'Khách sạn Mẫu', 'Nhận phòng', 'accommodation', location_id='VL-4')
        result, warnings = self.days([hotel, activity('18:00', 'Chưa xác định địa điểm', 'Ăn tối')], [])
        end = result['days'][0]['activities'][-1]
        self.assertEqual(end['location_id'], 'VL-4')
        self.assertEqual(end['travel_source'], 'draft_estimate')
        self.assertTrue(any('thiếu tọa độ' in warning for warning in warnings))

    def test_change_of_hotel_uses_the_current_booking(self):
        second = located('Homestay Mẫu', 'VL-6', lat=20.258, lng=105.976, category='accommodation',
                         address='Địa chỉ mẫu', destination='Ninh Bình')
        venues = {v['location_id']: v for v in [*self.venues, second]}
        def stay(key, time, label):
            return activity(time, venues[key]['name'], label, 'accommodation', location_id=key)
        with patch.object(ai_service, 'find_verified_location_by_id', side_effect=lambda key, *_: venues.get(key)):
            result, _ = self.days([stay('VL-4', '14:00', 'Nhận phòng'), self.visit('17:00')],
                                  [stay('VL-4', '09:00', 'Trả phòng'), stay('VL-6', '15:00', 'Nhận phòng'),
                                   self.meal('18:00', 'Ăn tối', 'VL-2')],
                                  [stay('VL-6', '09:00', 'Trả phòng')])
        for day, key in zip(result['days'], ['VL-4', 'VL-6']):
            end = day['activities'][-1]
            self.assertTrue(end['is_overnight'])
            for field in ('location_id', 'lat', 'lng', 'address'):
                self.assertEqual(end[field], venues[key][field])

    def test_overnight_display_preserves_billing_and_route_times(self):
        def stay(time, description):
            return activity(time, 'Khách sạn Mẫu', description, 'accommodation', location_id='VL-4')

        result, _ = self.days([stay('14:00', 'Nhận phòng'), self.visit('16:00'), stay('18:45', 'Lưu trú')],
                              [stay('09:00', 'Trả phòng')])
        stays = [a for day in result['days'] for a in day['activities'] if a['category'] == 'accommodation']
        self.assertEqual([bool(a.get('is_overnight')) for a in stays], [False, True, False])
        self.assertGreater(stays[0]['estimated_cost'], 0)
        self.assertEqual(stays[1]['estimated_cost'], 0)
        self.assertEqual(stays[1]['duration_minutes'], 45)
        marked = [s for s in result['trip_route']['stops'] if s.get('is_overnight')]
        self.assertEqual(len(marked), 1)
        for item in (stays[1], marked[0]):
            self.assertTrue(item['charged_at_checkin'])
            self.assertEqual((item['time'], item['end_time']), ('18:45', '19:30'))

    def test_overnight_excludes_short_visits_transitions_and_return_days(self):
        checkin = dict(category='accommodation', location='A', activity='Nhận phòng', time='18:00',
                       cost_details={'nights': 2}, estimated_cost=500000)
        stay = dict(checkin, activity='Lưu trú', time='18:45', estimated_cost=0,
                    cost_details={'basis': 'included_in_lodging_stay', 'nights': 2})
        checkout = dict(stay, activity='Trả phòng', is_checkout=True)
        for entries in ([checkin], [checkin, checkout], [checkin, checkout, stay],
                        [checkin, dict(stay, time='13:00')], [checkin, dict(stay, is_rest=True)],
                        [checkin, dict(stay, location='B')], [checkin, stay, {'category': 'food'}]):
            ai_service.mark_overnight_stays([{'activities': entries}, {'activities': []}], {})
            self.assertFalse(any(a.get('is_overnight') for a in entries))
        ai_service.mark_overnight_stays([{'activities': [checkin, stay]}], {})
        self.assertNotIn('is_overnight', stay)

    def test_saved_overnight_does_not_assume_payment_from_zero_cost(self):
        booked = dict(category='accommodation', activity='Nhận phòng', location='A',
                      cost_details={'nights': 2}, estimated_cost=None)
        stay = dict(category='accommodation', activity='Lưu trú', location='A', time='18:45',
                    cost_details={'basis': 'included_in_lodging_stay'}, estimated_cost=0)
        days = [{'activities': [booked]}, {'activities': [stay]}, {'activities': []}]
        route = {'stops': [dict(day=2, kind='accommodation', time='18:45', location='A')]}
        ai_service.mark_overnight_stays(days, route)
        for item in (stay, route['stops'][0]):
            self.assertTrue(item['is_overnight'])
            self.assertFalse(item['charged_at_checkin'])

    def test_one_day_has_distinct_measured_outbound_and_return_in_one_request(self):
        result, _ = self.days([self.meal('07:30', 'Ăn sáng'), self.visit(), self.meal('12:30', 'Ăn trưa', 'VL-2')])
        legs = result['intercity_timing']
        self.assertEqual((legs['outbound']['departure_time'], legs['outbound']['arrival_time']), ('06:00', '08:00'))
        self.assertEqual((legs['return']['departure_time'], legs['return']['arrival_time']), ('16:30', '18:36'))
        self.assertEqual((legs['outbound']['distance_km'], legs['return']['distance_km']), (96, 102))
        self.assertEqual(self.router.call_count, 2)
        self.assertEqual(result['days'][0]['activities'][1]['time'], '08:08')
        self.assertEqual(result['days'][0]['activities'][1]['travel_source'], 'osrm')
        self.assertGreater(result['budget_summary']['breakdown']['transport'], 0)

    def test_long_outbound_continues_into_day_two_with_rest_before_activities(self):
        self.out_minutes = 450
        outbound = activity('22:00', 'Hà Nội → Ninh Bình', 'Di chuyển liên tỉnh', 'transport', journey_leg='outbound')
        result, warnings = self.days([outbound, self.visit()], [self.meal('06:00', 'Ăn sáng')], [self.visit()])
        first = result['days'][0]['activities']
        second = result['days'][1]['activities']
        arrival = result['intercity_timing']['outbound']
        self.assertEqual(len(result['days']), 3)
        self.assertEqual([a['intercity_direction'] for a in first], ['outbound'])
        self.assertEqual((arrival['arrival_day'], arrival['arrival_time']), (2, '06:00'))
        self.assertTrue(first[0]['ends_next_day'])
        self.assertGreaterEqual(to_minutes(second[0]['time']), to_minutes('06:30'))
        self.assertTrue(any('ngày 2' in warning for warning in warnings))

    def test_late_arrival_drops_visits_that_cannot_fit_and_reports_breaks(self):
        self.out_minutes = 540
        source = [
            activity('09:00', 'Hà Nội → Ninh Bình', 'Di chuyển liên tỉnh', 'transport', journey_leg='outbound'),
            self.meal('07:30', 'Ăn sáng'), self.visit('10:00'),
        ]
        result, warnings = self.days(source, [self.meal('12:00', 'Ăn trưa', 'VL-2')])
        first = result['days'][0]
        self.assertEqual(result['intercity_timing']['outbound']['break_minutes'], 45)
        self.assertTrue(any(a['activity'] == 'Nghỉ ngơi' for a in first['activities']))
        self.assertIn('Quán sáng Mẫu', first['timing']['removed_activities'])
        self.assertGreaterEqual(to_minutes(first['activities'][-1]['time']), to_minutes('18:45'))
        self.assertTrue(any('khung giờ khả thi' in warning for warning in warnings))

    def test_checkout_is_added_and_precedes_confirmed_return_cutoff(self):
        hotel = activity('10:30', 'Khách sạn Mẫu', 'Nhận phòng', 'accommodation', location_id='VL-4')
        return_leg = activity('13:00', 'Ninh Bình → Hà Nội', 'Quay về', 'transport', journey_leg='return')
        result, _ = self.days([hotel], [self.visit('12:50'), return_leg])
        self.assertEqual(next(a for a in result['days'][0]['activities'] if a['category']=='accommodation')['time'], '14:00')
        final = result['days'][-1]['activities']
        checkout = next(a for a in final if 'trả phòng' in a['activity'])
        self.assertLessEqual(to_minutes(checkout['end_time']), 720)
        self.assertEqual(final[-1]['time'], '13:00')
        self.assertEqual(final[-1]['intercity_direction'], 'return')
        self.assertTrue(result['days'][-1]['timing']['removed_activities'])

    def test_late_return_arrival_is_reported_without_an_extra_itinerary_day(self):
        self.back_minutes = 360
        end_leg = activity('22:00', 'Ninh Bình → Hà Nội', 'Trở về', 'transport', journey_leg='return')
        result, warnings = self.days([self.visit(), end_leg])
        self.assertEqual(len(result['days']), 1)
        self.assertEqual(result['intercity_timing']['return']['arrival_day'], 2)
        self.assertTrue(result['days'][0]['activities'][-1]['ends_next_day'])
        self.assertTrue(any('qua số ngày yêu cầu' in item for item in warnings))

    def test_seven_days_use_estimates_after_the_fifth_osrm_call(self):
        # Non-repeating lodging checkpoints make every day require a route.
        days = [[activity('10:00', 'Khách sạn Mẫu', 'Gửi hành lý', 'accommodation', location_id='VL-4'),
                 self.meal('12:30', 'Ăn trưa', 'VL-2')] for _ in range(7)]
        extra = [located(f'Quán cơm số {idx}', f'VL-{100+idx}', lat=20.252 + idx * .0001,
                         lng=105.971, destination='Ninh Bình') for idx in range(7)]
        with (
            itinerary_api_budget() as budget,
            patch('app.services.ai_service.get_location_catalog', return_value=extra),
        ):
            result, _ = self.days(*days)
        self.assertEqual(len(result['days']), 7)
        self.assertEqual(budget.calls['osrm'], 5)
        self.assertEqual(result['days'][0]['timing']['local_travel']['source'], 'osrm')
        self.assertEqual(result['days'][-1]['timing']['local_travel']['source'], 'estimate')

    def test_meal_replacement_is_routed_after_verified_selection(self):
        self.trip.departure = self.trip.destination
        result, _ = self.days([
            self.meal('07:30', 'Ăn sáng'),
            self.visit('09:30'),
            self.meal('12:30', 'Ăn trưa', travel_minutes=70),
        ])
        stops = result['days'][0]['activities']
        self.assertEqual(stops[2]['location_id'], 'VL-5')
        self.assertEqual(stops[2]['travel_minutes'], 8)
        self.assertEqual(stops[2]['travel_source'], 'osrm')
        self.assertEqual(self.router.call_count, 1)

    def test_dinner_after_arrival_is_priced_once_without_changing_the_route(self):
        self.back_minutes = 323
        self.trip.return_time = '14:37'
        result, _ = self.days([self.meal('07:30', 'Ăn sáng'), self.meal('12:30', 'Ăn trưa', 'VL-2')])
        day = result['days'][0]
        leg = result['intercity_timing']['return']
        dinner, = [item for item in day['shared_costs'] if item.get('return_dinner')]
        self.assertEqual((leg['arrival_time'], leg['break_minutes']), ('20:30', 30))
        self.assertEqual((dinner['time'], dinner['end_time']), ('20:30', '21:30'))
        self.assertFalse(leg['dinner']['on_road'])
        self.assertNotIn('bữa tối', day['timing']['missing_meals'])
        self.assertEqual(result['budget_summary']['breakdown']['food'],
                         dinner['estimated_cost'] + sum(item['estimated_cost'] for item in day['activities']
                                                        if item['category'] == 'food'))
        self.assertEqual(result['trip_route']['return']['duration_minutes'], 323)
        self.assertFalse(any(stop['activity'] == dinner['activity'] for stop in result['trip_route']['stops']))
        self.assertEqual(self.router.call_count, 2)

    def test_dinner_during_road_break_extends_existing_break_only(self):
        self.back_minutes = 323
        self.trip.return_time = '16:00'
        result, _ = self.days([self.meal('07:30', 'Ăn sáng'), self.meal('12:30', 'Ăn trưa', 'VL-2')])
        leg = result['intercity_timing']['return']
        self.assertEqual((leg['dinner']['time'], leg['dinner']['end_time']), ('18:30', '19:30'))
        self.assertEqual((leg['break_minutes'], leg['arrival_time']), (75, '22:38'))
        self.assertEqual(result['timing_validation']['overlaps'], 0)
        self.assertEqual(result['trip_route']['return']['duration_minutes'], 323)

    def test_dinner_on_an_overnight_return_keeps_the_arrival_day(self):
        self.back_minutes = 450
        self.trip.return_time = '17:00'
        result, _ = self.days([self.meal('12:30', 'Ăn trưa', 'VL-2')])
        leg = result['intercity_timing']['return']
        self.assertEqual((leg['arrival_day'], leg['arrival_time']), (2, '01:45'))
        self.assertEqual((leg['dinner']['day'], leg['dinner']['time']), (1, '19:30'))
        self.assertTrue(leg['dinner']['on_road'])

    def test_no_second_dinner_when_one_is_scheduled_before_return(self):
        self.trip.return_time = '19:00'
        dinner = self.meal('17:00', 'Ăn tối', 'VL-2')
        result, _ = self.days([dinner])
        self.assertNotIn('dinner', result['intercity_timing']['return'])
        self.assertEqual(len([item for item in result['days'][0]['activities'] if item['category'] == 'food']), 1)

    def test_unarranged_expense_keeps_positive_groups_provisional_with_a_reason(self):
        self.trip.return_time = '13:00'
        result, warnings = self.days([self.meal('07:30', 'Ăn sáng'), self.visit('12:50')])
        summary = result['budget_summary']
        self.assertIsNone(summary['within_budget'])
        self.assertFalse(summary['is_complete'])
        self.assertGreater(summary['breakdown']['transport'], 0)
        self.assertGreater(summary['breakdown']['food'], 0)
        self.assertTrue(any('Bảo tàng Mẫu' in gap['message'] for gap in summary['budget_gaps']))
        self.assertFalse(any('Có 0 khoản' in warning for warning in warnings))

    def test_verified_vietnamese_label_keeps_the_same_activity_and_map_stop(self):
        self.venues[2]['dining_tags'] = {'name:vi': 'Bảo tàng tỉnh Mẫu'}
        result, _ = self.days([self.visit()])
        visit = next(item for item in result['days'][0]['activities'] if item['category'] == 'sightseeing')
        stop = next(item for item in result['trip_route']['stops'] if item['kind'] == 'sightseeing')
        self.assertEqual((visit['location'], visit['location_id']), ('Bảo tàng tỉnh Mẫu', 'VL-3'))
        self.assertEqual((stop['location'], stop['lat'], stop['lng']), (visit['location'], visit['lat'], visit['lng']))


class TimingPolicyTests(OfflineTestCase):
    def make(self, index, time, longitude, *, fixed=False, opening=None, category='sightseeing'):
        return {
            '_source_index': index, 'location': f'Điểm {index}', 'activity': 'Tham quan',
            'time': time, 'duration_minutes': 25, 'travel_minutes': 5, 'lat': 11.94, 'lng': longitude,
            'fixed_time': fixed, 'category': category, '_opening_hours': opening,
            '_protected': fixed, '_window': (0, 1320),
        }

    def test_nearest_route_is_applied_only_when_timing_still_fits(self):
        entries = [self.make(0,'08:00',108.44,fixed=True), self.make(1,'09:00',108.448),
                   self.make(2,'10:30',108.441), self.make(3,'12:00',108.449,fixed=True)]
        scheduled, _, report = schedule_day(entries, 1, 0, 'walking', None, ai_service._hours_fit)
        self.assertTrue(report['applied'])
        self.assertEqual([item['_source_index'] for item in scheduled], [0, 2, 1, 3])
        self.assertLess(report['local_travel']['duration_minutes'], report['before_local_travel']['duration_minutes'])

    def test_optimization_cannot_move_a_visit_past_closing_or_move_fixed_points(self):
        entries = [self.make(0,'08:00',108.44,fixed=True), self.make(1,'09:00',108.448,opening='08:00-09:45'),
                   self.make(2,'10:30',108.441), self.make(3,'12:00',108.449,fixed=True)]
        scheduled, _, report = schedule_day(entries, 1, 0, 'walking', None, ai_service._hours_fit)
        self.assertFalse(report['applied'])
        self.assertEqual([item['_source_index'] for item in scheduled], [0, 1, 2, 3])
        self.assertEqual(scheduled[-1]['time'], '12:00')

    def test_overlap_cannot_displace_the_next_timed_meal(self):
        items = [
            self.make(0,'09:00',108.44,fixed=True),
            {**self.make(1,'10:30',108.442),'duration_minutes':180},
            {**self.make(2,'12:00',108.441,fixed=True,category='food'), '_window': (660, 800)},
        ]
        schedule, _, report = schedule_day(items, 1, 0, 'walking', None, ai_service._hours_fit)
        self.assertEqual(report['removed_activities'], ['Điểm 1'])
        self.assertEqual(schedule[-1]['time'], '12:00')

    def test_unsupported_modes_do_not_request_osrm_and_timeout_is_estimated(self):
        start = {'lat': 21.03, 'lng': 105.85}
        target = {'lat': 20.25, 'lng': 105.97}
        with patch('app.services.maps_service.requests.get', side_effect=TimeoutError) as get:
            self.assertEqual(intercity_routes(start, target, 'bus', True, ai_service.route_summary)[0]['source'], 'straight_line_estimate')
            self.assertEqual(intercity_routes(start, target, 'walking', True, ai_service.route_summary)[0]['source'], 'straight_line_estimate')
            get.assert_not_called()
        with patch('app.services.maps_service.requests.get', side_effect=requests.Timeout) as request:
            drive = intercity_routes(start, target, 'driving', True, ai_service.route_summary)
        request.assert_called_once()
        self.assertEqual(len(drive), 2)
        self.assertEqual(drive[0]['source'], 'straight_line_estimate')
        self.assertGreater(drive[0]['duration_minutes'], 0)


    def test_batch_keeps_known_consecutive_legs_and_marks_the_missing_coordinate(self):
        entries = [self.make(0, '08:00', 108.440), self.make(1, '09:00', 108.443),
                   self.make(2, '10:00', None), self.make(3, '11:00', 108.447)]
        def router(points, mode, *, include_legs):
            self.assertEqual([point['lng'] for point in points], [108.440, 108.443])
            return {'legs': [{'distance_km': .4, 'duration_minutes': 3}]}
        scheduled, _, report = schedule_day(entries, 1, 0, 'driving', router, ai_service._hours_fit)
        self.assertEqual([item['travel_source'] for item in scheduled], [
            'none', 'osrm', 'draft_estimate', 'draft_estimate',
        ])
        self.assertEqual(report['local_travel']['source'], 'partial')
        self.assertEqual(report['local_travel']['known_distance_km'], .4)

    def test_budget_does_not_offer_savings_for_an_already_applied_order(self):
        from app.services.budget_optimizer import _route_transport_alternative

        comparison = {'applied': True, 'before': {'distance_km': 80}, 'after': {'distance_km': 50}}
        transport = {'category': 'transport', 'estimated_cost': 300000,
                     'cost_details': {'mode': 'driving', 'distance_km': 50, 'days': 1}}
        with patch('app.services.budget_optimizer.estimate_transport_cost_details',
                   side_effect=AssertionError('Savings were already applied')):
            self.assertIsNone(_route_transport_alternative(
                {'days': [{'route_comparison': comparison}]}, [transport],
                SimpleNamespace(transport='driving', days=1, people=2),
            ))
