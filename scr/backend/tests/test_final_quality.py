from unittest import TestCase
from unittest.mock import patch

from app import main
from app.services.ai_service import _meal_route_anchors, _same_visit
from app.services.budget_service import daily_budget_totals, select_budget_level
from app.services.itinerary_quality import assess_itinerary
from app.services.trip_routes import build_trip_routes


class FinalQualityTests(TestCase):
    def setUp(self):
        self.trip = main.TripInput(departure='Huế', destination='Huế', days=1, people=2, budget=1000000)
        self.visit = dict(location='Đại Nội', category='sightseeing', time='09:00', end_time='10:00',
                          duration_minutes=60, estimated_cost=None)
        self.plan = dict(days=[dict(day=1, activities=[self.visit])])
        self.plan['trip_route'] = build_trip_routes(self.plan)
        self.result = dict(itinerary=self.plan)

    def test_label_is_repaired_on_both_views(self):
        self.assertEqual(assess_itinerary(self.result, self.trip), [])
        self.assertEqual(self.plan['trip_route']['stops'][0]['activity'], 'Tham quan')
        self.assertEqual(len(self.plan['quality']['repairs']), 1)

    def test_unusable_activity(self):
        self.visit.update(location='Khu tham quan 1', end_time='08:30', lat=0, lng=0)
        self.assertTrue({'placeholder', 'time', 'coordinates'} <= set(assess_itinerary(self.result, self.trip)))

    def test_stale_route(self):
        self.plan['trip_route']['stops'][0]['time'] = '10:30'
        self.assertIn('route', assess_itinerary(self.result, self.trip))

    def test_return_to_lodging_is_a_dinner_anchor(self):
        visit = dict(self.visit, lat=16.47, lng=107.58, role='sightseeing', coordinate_source='fixture')
        hotel = {'category': 'accommodation'}
        ordered = [(0, self.visit, visit), (1, {'activity': 'Ăn tối'}, {})]
        self.assertEqual(_meal_route_anchors(ordered, 1, hotel), (visit, hotel))

    def test_landmark_with_two_map_features(self):
        point = dict(self.visit, location_id=None, map_id='one', name_keys={'dai noi'}, street='')
        self.assertTrue(_same_visit(point, dict(point, map_id='two', name_keys=set())))

    def test_unknown_price_and_double_reserve(self):
        level = select_budget_level(self.trip.budget, 2, 1)
        daily = daily_budget_totals(self.plan['days'], level)
        self.plan['budget_summary'] = dict(budget_level=level, daily_breakdown=daily, is_complete=True,
                                           subtotal=0, estimated_total=0, reserve_amount=1,
                                           budget=self.trip.budget, breakdown=daily[0]['breakdown'])
        self.assertTrue({'budget_unknown', 'budget_total'} <= set(assess_itinerary(self.result, self.trip)))

    @patch.object(main, 'SessionLocal')
    def test_compressed_save_reload(self, session):
        assess_itinerary(self.result, self.trip)
        data = main.SaveInput(itinerary=self.plan, warnings=['x' * 70000])
        db = session.return_value.__enter__.return_value
        main.save_trip(data, user_id=1)
        saved = db.add.call_args.args[0]
        self.assertTrue(saved.payload.startswith('zlib:'))
        db.scalar.return_value = saved
        self.assertEqual(main.get_trip(1, user_id=1), data.model_dump(mode='json'))
