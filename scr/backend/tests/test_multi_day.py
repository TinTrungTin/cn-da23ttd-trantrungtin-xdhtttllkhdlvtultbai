"""Controlled schedules built from the project's Hội An reference catalogue."""
import os
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from app.services import ai_service as ai, multi_day as md
from app.services.location_service import reference_places


def fixture(groups=((4, 0), (3, 5)), budget=8000000):
    trip = SimpleNamespace(destination='Hội An', departure='Hội An', people=2, days=len(groups),
                           budget=budget, transport='motorbike', preferences=[], sightseeing_services=[])
    def points(category):
        return [ai._catalogue_stop(p, trip) for p in reference_places(trip.destination, category)]
    food, sights, hotels = map(points, ('food', 'sightseeing', 'accommodation'))
    rows = []
    for day, visits in enumerate(groups):
        stops = []
        def add(time, point, label, duration):
            raw = dict(time=time, activity=label, category=point['category'], location=point['location'],
                       duration_minutes=duration, fixed_time=point['category'] != 'sightseeing')
            stops.append((len(stops), raw, point))
        add('07:00', food[3], 'Ăn sáng', 45)
        if day == len(groups) - 1 and day:
            add('08:15', hotels[0], 'Trả phòng', 20)
        for time, i in zip(('09:30', '11:00', '12:00'), visits):
            add(time, sights[i], 'Tham quan', 45)
        add('13:15', food[1], 'Ăn trưa', 50)
        if day == 0 and len(groups) > 1:
            add('15:00', hotels[0], 'Nhận phòng', 30)
        add('18:30', food[4], 'Ăn tối', 60)
        rows.append(stops)
    return trip, rows


def optimize(trip, rows, enabled=True):
    source = [{'activities': [raw for _, raw, _ in day]} for day in rows]
    def render(days, notes, trial=False):
        return ai._render_verified(deepcopy(days), trip, notes, True, [], source,
                                   ai.select_budget_level(trip.budget, trip.people, trip.days),
                                   {}, None, [], 0, list(map(len, rows)), trial)
    with patch.dict(os.environ, MULTI_DAY_OPTIMIZATION=str(int(enabled))):
        return md.choose_plan(rows, trip, [], render, ai._timed_activity, ai.is_fixed_activity)


def visits(plan):
    return [[a['location'] for a in d['activities'] if a['category'] == 'sightseeing'] for d in plan['days']]


class MultiDayTests(unittest.TestCase):
    def setUp(self):
        self.trip, self.rows = fixture()
        self.base = optimize(self.trip, self.rows, False)

    def improved(self, trip, rows):
        before = optimize(trip, rows, False)
        after = optimize(trip, rows)
        self.assertNotEqual(list(map(set, visits(before))), list(map(set, visits(after))))
        self.assertCountEqual(sum(visits(before), []), sum(visits(after), []))
        for key in ('distance_km', 'duration_minutes'):
            self.assertLess(after['trip_route']['total'][key], before['trip_route']['total'][key])
        self.assertLessEqual(after['budget_summary']['estimated_total'], before['budget_summary']['estimated_total'])
        self.assertFalse(any(after['timing_validation'].values()))
        return after

    def test_swap(self):
        self.improved(self.trip, self.rows)

    def test_one_day(self):
        args = fixture(((4, 0),))
        self.assertEqual(optimize(*args), optimize(*args, False))

    def test_disabled(self):
        with patch.object(md, 'moves', side_effect=AssertionError) as search:
            self.assertEqual(self.base, optimize(self.trip, self.rows, False))
            search.assert_not_called()

    def test_error(self):
        with patch.object(md, 'moves', side_effect=ValueError), self.assertLogs(md.__name__):
            self.assertEqual(self.base, optimize(self.trip, self.rows))

    def test_deadline(self):
        with patch.object(md, 'SECONDS', 0):
            self.assertEqual(self.base, optimize(self.trip, self.rows))

    def test_fixed(self):
        self.rows[0][1][1]['fixed_time'] = True
        self.assertIn(visits(self.base)[0][0], visits(optimize(self.trip, self.rows))[0])

    def test_service(self):
        self.trip.sightseeing_services = [visits(self.base)[0][0]]
        self.assertEqual(optimize(self.trip, self.rows, False), optimize(self.trip, self.rows))

    def test_osrm_unavailable(self):
        self.trip.transport = 'driving'
        with patch.object(ai, 'route_summary', return_value=None):
            plan = optimize(self.trip, self.rows)
            self.assertEqual(0, plan['trip_route']['total']['osrm_legs'])
            self.assertCountEqual(sum(visits(plan), []), sum(visits(self.base), []))

    def test_many_days(self):
        args = fixture(((0,), (1,), (2,), (3,), (4,), (5,)))
        self.assertEqual(len(optimize(*args)['days']), 6)

    def test_missing_coordinates(self):
        self.rows[0][1][2]['lat'] = None
        self.assertEqual(optimize(self.trip, self.rows, False), optimize(self.trip, self.rows))

    def test_budget_exceeded(self):
        args = fixture(budget=100000)
        old = optimize(*args, False)['budget_summary']['exceeded']
        self.assertGreater(old, 0)
        self.assertLessEqual(optimize(*args)['budget_summary']['exceeded'], old)

    def test_protected_stops(self):
        def fixed(p):
            return [(d['day'], a['location'], a['time']) for d in p['days'] for a in d['activities']
                    if a['category'] != 'sightseeing']
        self.assertEqual(fixed(self.base), fixed(optimize(self.trip, self.rows)))

    def test_three_days(self):
        self.improved(*fixture(((4, 0), (3, 5), (1, 2))))

    def test_relocate(self):
        new = self.improved(*fixture(((4, 0, 2), (5,))))
        self.assertEqual([2, 2], list(map(len, visits(new))))

    def test_already_grouped(self):
        args = fixture(((4, 0, 5), (2,)))
        self.assertEqual(optimize(*args, False), optimize(*args))

    def test_opening_hours(self):
        self.rows[0][1][2]['dining_tags'] = {'opening_hours': 'Mo 09:00-10:30'}
        from datetime import date
        self.trip.departure_date = date(2026, 12, 28)
        plan = optimize(self.trip, self.rows)
        self.assertIn(visits(self.base)[0][0], visits(plan)[0])
        self.assertEqual(plan['timing_validation']['outside_opening_hours'], 0)

    def test_intercity_boundaries(self):
        trial = self.improved(self.trip, self.rows)
        for key in ('outbound', 'return'):
            with self.subTest(key=key):
                trial['intercity_timing'] = {key: {'time': '09:00'}}
                self.assertFalse(md.acceptable(self.base, trial, self.trip, set(), set()))

    def test_no_cost_or_source_regression(self):
        trial = self.improved(self.trip, self.rows)
        names = set(sum(visits(trial), []))
        self.assertTrue(md.acceptable(self.base, trial, self.trip, names, set()))
        for key in ('estimated_total', 'unknown_cost_count'):
            modified = deepcopy(trial)
            modified['budget_summary'][key] = self.base['budget_summary'][key] + 1
            self.assertFalse(md.acceptable(self.base, modified, self.trip, names, set()))
        trial['trip_route']['total']['osrm_legs'] = 1
        self.assertFalse(md.acceptable(self.base, trial, self.trip, names, set()))
