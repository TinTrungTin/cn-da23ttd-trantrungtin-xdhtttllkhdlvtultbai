from types import SimpleNamespace
from unittest import TestCase

from app.main import SaveInput, _saved_payload, _trip_preview


class TripPreviewTests(TestCase):
    def preview(self, payload):
        return _trip_preview(SimpleNamespace(id=1, created_at=None, destination='Huế', payload=payload))

    def test_preview_uses_saved_total_including_reserve(self):
        plan = dict(days=[{}, {}], departure='Đà Nẵng', people=3, transport='bus',
                    total_estimated_cost=1000000, budget_summary={'estimated_total': 1100000, 'is_complete': False})
        for warnings in ([], ['x' * 70000]):
            row = self.preview(_saved_payload(SaveInput(itinerary=plan, warnings=warnings)))
            self.assertEqual((row['days'], row['people'], row['estimated_total']), (2, 3, 1100000))
            self.assertFalse(row['is_complete'])
            self.assertNotIn('payload', row)

    def test_legacy_and_broken_records(self):
        self.assertIsNone(self.preview('{"itinerary":{}}')['estimated_total'])
        self.assertEqual(self.preview('zlib:broken')['destination'], 'Huế')
