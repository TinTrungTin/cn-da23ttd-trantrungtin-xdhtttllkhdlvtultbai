from functools import lru_cache
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import requests
from sqlalchemy.engine import Engine

from app.services import (
    destination_price_service,
    geocoding_service,
    location_service,
    maps_service,
)


class OfflineTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(
            requests.Session,
            'request',
            side_effect=AssertionError('Mock HTTP requests in the unit test'),
        ))
        self.enterContext(patch.object(
            Engine,
            'connect',
            side_effect=AssertionError('Mock database access in the unit test'),
        ))

        self.enterContext(patch.multiple(
            geocoding_service,
            SUCCESS_CACHE={},
            overpass_circuit_state={},
            last_request_monotonic=0.0,
            last_overpass_request_monotonic=0.0,
            nominatim_request_count=0,
            overpass_request_count=0,
            nominatim_retry_count=0,
            overpass_retry_count=0,
            search_request_count=0,
            mysql_lookup_count=0,
            cache_hit_count=0,
            location_found_count=0,
            location_not_found_count=0,
            total_search_duration_seconds=0.0,
        ))
        self.enterContext(patch.multiple(
            maps_service, route_cache={}, osrm_request_count=0,
            osrm_next_request=0.0, osrm_cooldown_until=0.0,
            time=SimpleNamespace(monotonic=monotonic, sleep=Mock()),
        ))
        self.enterContext(patch.object(
            location_service, 'LOCATION_CATALOG_CACHE', {},
        ))

        for service, name in (
            (geocoding_service, '_fetch_nearby_hotels'),
            (geocoding_service, '_fetch_nearby_restaurants'),
            (location_service, '_get_location_catalog'),
            (location_service, '_load_administrative_data'),
            (destination_price_service, '_load_catalogue'),
        ):
            cached = getattr(service, name)
            fresh_cache = lru_cache(**cached.cache_parameters())(cached.__wrapped__)
            self.enterContext(patch.object(service, name, fresh_cache))
