import requests
import math
import time
import re
import unicodedata
import threading
import json
from datetime import datetime, timezone

from threading import Lock
from functools import lru_cache
from .location_service import (
    destination_aliases,
    find_verified_location_with_source,
    reference_places,
    reference_timing,
    resolve_location,
    search_verified_locations,
    street_address_key,
)
from sqlalchemy.exc import SQLAlchemyError
from .api_budget import (
    RequestBudgetExhausted, api_call_available, can_wait, claim_api_call, current_budget, request_timeout, service_lock,
    retry_delay_seconds as _retry_delay_seconds,
)


NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter"
]

DINING_OVERPASS_URLS = (
    'https://ovp.dresel.systems/api-as/interpreter',
    'https://overpass.private.coffee/api/interpreter',
)

HEADERS = {
    "User-Agent": "AITravelPlannerStudentProject/1.0"
}

request_lock = Lock()
overpass_request_lock = Lock()
success_cache_lock = Lock()
SUCCESS_CACHE = {}
CACHE_TTL_SECONDS = 6 * 60 * 60
MAX_CACHE_ENTRIES = 2048
NOMINATIM_MAX_ATTEMPTS = 2
MAX_NOMINATIM_RETRY_SECONDS = 4
MAX_OVERPASS_RETRY_SECONDS = 3

# Circuit Breaker cho Overpass API
OVERPASS_FAILURE_THRESHOLD = 2
OVERPASS_COOLDOWN_SECONDS = 60

overpass_circuit_lock = Lock()
overpass_circuit_state = {}

last_request_monotonic = 0.0
last_overpass_request_monotonic = 0.0
nominatim_request_count = 0
overpass_request_count = 0
nominatim_retry_count = 0
overpass_retry_count = 0
search_request_count = 0
mysql_lookup_count = 0
cache_hit_count = 0
location_found_count = 0
location_not_found_count = 0
total_search_duration_seconds = 0.0


def _cache_key(prefix, *parts):
    return (
        prefix,
        tuple(str(part) if isinstance(part, (float, int)) else normalize_text(part) for part in parts),
    )


def invalidate_place_searches(destination):
    with success_cache_lock:
        for key in list(SUCCESS_CACHE):
            if not isinstance(key, tuple) or len(key) != 2:
                continue
            prefix, parts = key
            if prefix in {'location', 'location-search'} and len(parts) > 1:
                resolved = resolve_location(parts[1])
                if (resolved['canonical'] if resolved else parts[1]) == destination or parts[1] == normalize_text(destination):
                    SUCCESS_CACHE.pop(key, None)


def _cache_get(key):
    now = time.monotonic()
    with success_cache_lock:
        entry = SUCCESS_CACHE.get(key)
        if not entry:
            return None
        value, expires_at = entry
        entries = value if isinstance(value, list) else [value]
        stale = any(isinstance(item, dict) and isinstance(item.get('verified_at'), datetime)
                    and (datetime.now(timezone.utc).replace(tzinfo=None) - item['verified_at']).days >= 30
                    for item in entries)
        if expires_at <= now or stale:
            SUCCESS_CACHE.pop(key, None)
            return None
        return value


def _cache_set(key, value):
    if value is None:
        return
    with success_cache_lock:
        if (
            key not in SUCCESS_CACHE
            and len(SUCCESS_CACHE) >= MAX_CACHE_ENTRIES
        ):
            oldest_key = min(
                SUCCESS_CACHE,
                key=lambda cache_key: (
                    SUCCESS_CACHE[cache_key][1]
                ),
            )
            SUCCESS_CACHE.pop(oldest_key, None)
        SUCCESS_CACHE[key] = (
            value,
            time.monotonic() + (45 if value == [] else CACHE_TTL_SECONDS),
        )


def _overpass_circuit_is_open(endpoint):
    with overpass_circuit_lock:
        state = overpass_circuit_state.get(endpoint)

        if not state:
            return False

        return time.monotonic() < state["open_until"]


def _overpass_record_success(endpoint):
    with overpass_circuit_lock:
        overpass_circuit_state.pop(endpoint, None)


def _overpass_record_failure(endpoint, retry_after=0):
    with overpass_circuit_lock:
        state = overpass_circuit_state.setdefault(
            endpoint,
            {
                "failures": 0,
                "open_until": 0.0
            }
        )

        state["failures"] += 1
        if retry_after:
            state["open_until"] = max(state["open_until"], time.monotonic() + retry_after)

        if state["failures"] >= OVERPASS_FAILURE_THRESHOLD:
            state["open_until"] = max(
                state["open_until"], time.monotonic() + OVERPASS_COOLDOWN_SECONDS,
            )
            state["failures"] = 0

            print(
                "[OVERPASS CIRCUIT OPEN]",
                flush=True
            )

def _request_overpass(endpoint, query, *, timeout=(3, 5), respect_retry_after=False):
    global last_overpass_request_monotonic
    global overpass_request_count

    with service_lock(overpass_request_lock, 'overpass') as acquired:
        if not acquired or not can_wait('overpass', max(0., 1.1 - time.monotonic() + last_overpass_request_monotonic)):
            raise RequestBudgetExhausted()
        if _overpass_circuit_is_open(endpoint):
            raise requests.ConnectionError(
                f"Overpass circuit is open: {endpoint}"
            )

        if not claim_api_call('overpass'):
            raise RequestBudgetExhausted()

        elapsed = (
            time.monotonic()
            - last_overpass_request_monotonic
        )

        if elapsed < 1.1:
            time.sleep(1.1 - elapsed)

        last_overpass_request_monotonic = time.monotonic()
        overpass_request_count += 1

        try:
            response = requests.post(
                endpoint,
                data={"data": query},
                headers=HEADERS,
                timeout=request_timeout('overpass', *timeout),
            )

            response.raise_for_status()

            data = response.json()

            if (
                not isinstance(data, dict)
                or data.get("remark")
                or not isinstance(data.get("elements"), list)
            ):
                raise ValueError(
                    "Invalid or incomplete Overpass response"
                )

            _overpass_record_success(endpoint)
            return response

        except requests.HTTPError as error:
            status = (
                error.response.status_code
                if error.response is not None
                else None
            )

            if status in {429, 500, 502, 503, 504}:
                retry_after = (
                    _retry_delay_seconds(error.response, float('inf')) if respect_retry_after else 0
                )
                _overpass_record_failure(endpoint, retry_after)

            raise

        except (
            requests.ConnectionError,
            requests.Timeout,
            ValueError
        ):
            _overpass_record_failure(endpoint)
            raise




# 1. Chuan hoa van ban
def normalize_text(text):
    return _normalized_string(str(text or ''))


@lru_cache(maxsize=4096)
def _normalized_string(text):
    text = str(text or "").lower().strip()
    text = text.replace("đ", "d")

    text = unicodedata.normalize("NFD", text)

    text = "".join(
        c for c in text
        if unicodedata.category(c) != "Mn"
    )

    text = re.sub(r"[^a-z0-9\s]", " ", text)

        # Chuẩn hóa các từ đồng nghĩa Anh - Việt
    synonyms = {
        "cave": "hang",
        "caves": "hang",
        "pagoda": "chua",
        "temple": "den",
        "mountain": "nui",
        "lake": "ho",
        "waterfall": "thac"
    }

    words = text.split()

    words = [
        synonyms.get(word, word)
        for word in words
    ]

    return " ".join(words)

# 2. Tim kiem dia diem tren OpenStreetMap
def search_location(query, viewbox=None, *, include_tags=False):
    global last_request_monotonic
    global nominatim_request_count
    global nominatim_retry_count

    query = " ".join(str(query or "").split())

    if not query:
        return []

    cache_key = _cache_key(
        "nominatim", query, viewbox, include_tags
    )

    cached = _cache_get(cache_key)

    if cached is not None:
        _record_cache_hit()
        return cached

    params = {
        "q": query,
        "format": "jsonv2",
        "limit": 20,
        "countrycodes": "vn",
        "addressdetails": 1,
        "namedetails": 1
    }

    if include_tags:
        params["extratags"] = 1
    if viewbox:
        params["viewbox"] = viewbox
        params["bounded"] = 1

    with service_lock(request_lock, 'nominatim') as acquired:
        if not acquired:
            return []

        # Kiem tra lai cache sau khi lay lock
        cached = _cache_get(cache_key)

        if cached is not None:
            _record_cache_hit()
            return cached

        for attempt in range(NOMINATIM_MAX_ATTEMPTS):

            elapsed = (
                time.monotonic()
                - last_request_monotonic
            )

            wait_seconds = max(0.0, 1.1 - elapsed)

            if wait_seconds > MAX_NOMINATIM_RETRY_SECONDS:
                print(
                    "[NOMINATIM COOLDOWN] "
                    f"Remaining: {wait_seconds:.1f}s",
                    flush=True
                )
                return []

            if not can_wait('nominatim', wait_seconds) or not claim_api_call('nominatim'):
                return []
            if wait_seconds > 0:
                time.sleep(wait_seconds)


            last_request_monotonic = time.monotonic()

            try:
                nominatim_request_count += 1

                response = requests.get(
                    NOMINATIM_URL,
                    params=params,
                    headers=HEADERS,
                    timeout=request_timeout('nominatim', 3, 5)
                )

                response.raise_for_status()
                results = response.json()

                if not isinstance(results, list):
                    raise ValueError(
                        "Invalid Nominatim response"
                    )

                if current_budget():
                    observed = datetime.now(timezone.utc).replace(tzinfo=None)
                    results = [{**item, '_observed_at': observed} for item in results if isinstance(item, dict)]
                if current_budget():
                    current_budget().failures['nominatim'] = 0
                _cache_set(cache_key, results)

                return results

            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.HTTPError,
                ValueError,
            ) as error:

                if current_budget():
                    current_budget().failures['nominatim'] += 1
                status = None
                retry_after = 0

                if isinstance(error, requests.HTTPError):

                    if error.response is not None:
                        status = error.response.status_code

                    if status not in {
                        429, 500, 502, 503, 504
                    }:
                        print(
                            f"[GEOCODING ERROR] {type(error).__name__}",
                            flush=True
                        )
                        return []

                    retry_after = _retry_delay_seconds(
                        error.response,
                        float("inf")
                    )

                    # Khong retry som hon Retry-After
                    if (
                        retry_after
                        > MAX_NOMINATIM_RETRY_SECONDS
                    ):
                        last_request_monotonic = max(
                            last_request_monotonic,
                            time.monotonic()
                            + retry_after - 1.1
                        )

                        return []

                print(
                    f"[GEOCODING RETRY] "
                    f"Lan {attempt + 1}/"
                    f"{NOMINATIM_MAX_ATTEMPTS} - {type(error).__name__}",
                    flush=True
                )

                if attempt == NOMINATIM_MAX_ATTEMPTS - 1:

                    if retry_after > 0:
                        last_request_monotonic = max(
                            last_request_monotonic,
                            time.monotonic()
                            + retry_after - 1.1
                        )

                    return []

                if not api_call_available('nominatim'):
                    claim_api_call('nominatim')
                    return []
                if not can_wait('nominatim', max(2, retry_after), 1):
                    last_request_monotonic = max(last_request_monotonic, time.monotonic() + retry_after - 1.1)
                    return []
                nominatim_retry_count += 1
                time.sleep(max(2, retry_after))

    return []



def get_geocoding_request_stats(reset=False):
    global nominatim_request_count
    global overpass_request_count
    global nominatim_retry_count
    global overpass_retry_count
    global search_request_count
    global mysql_lookup_count
    global cache_hit_count
    global location_found_count
    global location_not_found_count
    global total_search_duration_seconds

    stats = {
        'nominatim': nominatim_request_count,
        'overpass': overpass_request_count,
        'nominatim_retries': nominatim_retry_count,
        'overpass_retries': overpass_retry_count,
        'search_requests': search_request_count,
        'mysql_lookups': mysql_lookup_count,
        'cache_hits': cache_hit_count,
        'locations_found': location_found_count,
        'locations_not_found': location_not_found_count,
        'total_search_duration_seconds': round(
            total_search_duration_seconds,
            3,
        ),
    }
    if reset:
        nominatim_request_count = 0
        overpass_request_count = 0
        nominatim_retry_count = 0
        overpass_retry_count = 0
        search_request_count = 0
        mysql_lookup_count = 0
        cache_hit_count = 0
        location_found_count = 0
        location_not_found_count = 0
        total_search_duration_seconds = 0.0
    return stats


def _record_cache_hit():
    global cache_hit_count
    cache_hit_count += 1


def _record_search_result(found):
    global location_found_count
    global location_not_found_count
    if found:
        location_found_count += 1
    else:
        location_not_found_count += 1


# 3. Tinh khoang cach Haversine
def distance_km(lat1, lng1, lat2, lng2):

    radius = 6371

    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)

    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlng / 2) ** 2
    )

    a = max(0, min(1, a))

    return radius * 2 * math.asin(math.sqrt(a))


# 4. Lay danh sach ten cua ket qua
def get_result_names(result):

    names = [
        result.get("name", ""),
    ]
    names.extend(
        str(
            result.get("display_name", "")
        ).split(",")
    )

    namedetails = result.get("namedetails")

    if isinstance(namedetails, dict):
        names.extend(namedetails.values())

    return [
        normalize_text(name)
        for name in names
        if name
    ]


# 5. Tim toa do thanh pho hoac tinh
def geocode_city(city):
    city = str(city or "").strip()
    if not city:
        return None, None

    resolved = resolve_location(city)
    canonical = resolved['name'] if resolved else city
    cache_key = _cache_key("city", canonical)
    cached = _cache_get(cache_key)
    if cached is not None:
        _record_cache_hit()
        return cached

    if current_budget() is not None:
        for name in dict.fromkeys((canonical, city)):
            latitude, longitude, _ = find_verified_location_with_source(name, canonical)
            if valid_coordinate_pair(latitude, longitude):
                coordinates = (latitude, longitude)
                _cache_set(cache_key, coordinates)
                return coordinates

        # Administrative anchors are exclusively for intercity legs and search.
        anchors = [p for p in reference_places(city, 'destination')
                   if p.get('source_url') and valid_coordinate_pair(p.get('lat'), p.get('lng'))]
        if len(anchors) == 1:
            coordinates = (anchors[0]['lat'], anchors[0]['lng'])
            _cache_set(cache_key, coordinates)
            return coordinates

    target = normalize_text(city)
    accepted_names = set(resolved['aliases']) if resolved else destination_aliases(city)
    accepted_names.update({
        target,
        f"thanh pho {target}",
        f"tinh {target}",
    })
    for alias in tuple(accepted_names):
        accepted_names.update({
            f"thanh pho {alias}",
            f"tinh {alias}",
            f"phuong {alias}",
        })

    try:
        results = search_location(
            f"{canonical}, Vietnam"
        )

        candidates = []

        for result in results:

            category = result.get(
                "category",
                result.get("class", "")
            )

            address_type = result.get(
                "addresstype", ""
            )

            valid_types = {
                "city",
                "town",
                "municipality",
                "province",
                "state",
                "administrative",
                "historic",
            }
            if resolved and resolved['kind'] == 'place':
                valid_types.update({'suburb', 'quarter', 'city_district', 'village', 'ward', 'district', 'county'})
                if resolved.get('place_kind') in {'qualified', 'local'} and address_type in {'province', 'state'}:
                    continue

            tourist_area = (target.startswith('khu du lich ') and category in {'tourism', 'leisure'}
                            and result.get('type') in {'attraction', 'theme_park', 'park', 'resort'})
            if not tourist_area and (category not in {'boundary', 'place'} or address_type not in valid_types):
                continue

            # Only the feature's own names can identify the requested center.
            names = get_result_names({**result, 'display_name': str(result.get('display_name', '')).split(',')[0]})

            if not accepted_names.intersection(names):
                # A documented search center may anchor a city, never the reverse.
                centers = {normalize_text(name) for name in (resolved or {}).get('search_centers', ())}
                if not centers.intersection(names) or not result_matches_destination(result, resolved['current']):
                    continue
            elif (result.get('address') or (resolved and resolved.get('parents'))) and not result_matches_destination(result, city):
                continue
            if not valid_coordinate_pair(result.get('lat'), result.get('lon')):
                continue

            if category == "place" and address_type == "city":
                rank = 0
            elif address_type == "administrative":
                rank = 1
            elif address_type in {"city", "town"}:
                rank = 1
            elif address_type in {"province", "state"}:
                rank = 2
            else:
                rank = 3

            candidates.append((
                rank,
                float(result["lat"]),
                float(result["lon"])
            ))

        if candidates:
            candidates.sort(key=lambda item: item[0])
            _, lat, lng = candidates[0]
            if (not resolved or resolved.get('place_kind') == 'local') and any(
                rank == candidates[0][0] and distance_km(lat, lng, other_lat, other_lng) > 5
                for rank, other_lat, other_lng in candidates[1:]
            ):
                return None, None
            coordinates = (lat, lng)
            _cache_set(cache_key, coordinates)
            return coordinates

    except (
        requests.RequestException,
        ValueError,
        KeyError,
        TypeError
    ) as error:

        print(
            f"[CITY ERROR] {type(error).__name__}",
            flush=True
        )

    return None, None


# 6. Rut gon ten dia diem
def clean_location(location, destination):

    location = str(location or "").strip()
    destination = str(destination or "").strip()

    location = re.sub(
        r"\s+(hoặc tương đương|hoặc tương tự).*$",
        "",
        location,
        flags=re.IGNORECASE
    ).strip()

    parts = [
        p.strip()
        for p in location.split(",")
        if p.strip()
    ]

    destination_name = normalize_text(destination)

    parts = [
        p for p in parts
        if normalize_text(p) != destination_name
        and normalize_text(p) not in {
            "vietnam", "viet nam"
        }
    ]

    cleaned = ", ".join(parts)

    # Loại bỏ tên tỉnh bị lặp ở cuối địa điểm
    words = cleaned.split()
    destination_words = destination_name.split()

    if destination_words:
        count = len(destination_words)

        if len(words) > count:
            suffix = normalize_text(
                " ".join(words[-count:])
            )

            if suffix == destination_name:
                cleaned = " ".join(words[:-count])

    return cleaned.strip(" ,")

# 7. Loai bo dia diem chung chung
def is_generic_location(location):

    name = normalize_text(location)

    generic_names = {
        "spa nghi duong",
        "khach san",
        "nha hang",
        "nha hang dia phuong",
        "quan ca phe",
        "trung tam thanh pho",
        "noi luu tru",
        "nghi ngoi",
        "homestay",
        "khu nghi duong",
        "resort",
        "chua xac dinh dia diem",
        "khach san tai",
        "nha hang tai",
        "quan ca phe tai",
    }

    if name in generic_names:
        return True

    generic_prefixes = (
        "nha hang tai ",
        "nha hang gan ",
        "khach san tai ",
        "resort tai ",
        "khu nghi duong tai ",
        "quan ca phe tai ",
        "cua hang dac san ",
        "khu vuc ",
        "chua xac dinh "
    )

    return name.startswith(generic_prefixes)


# 8. Danh gia muc do trung khop ten
def name_similarity(location, result):
    from difflib import SequenceMatcher

    ignored_words = {
        "nha", "hang", "khu", "du", "lich",
        "khach", "san", "sinh", "thai",
        "resort", "hotel", "restaurant",
        "thanh", "pho", "tinh",
        "quan", "the", "danh", "thang"
    }

    target_name = normalize_text(location)

    if not target_name:
        return 0.0

    target_tokens = [
        word for word in target_name.split()
        if word not in ignored_words
    ]

    target_clean = " ".join(target_tokens) or target_name
    target_words = set(target_clean.split())

    scores = []

    for name in get_result_names(result):
        result_name = normalize_text(name)

        if not result_name:
            continue

        if target_name == result_name:
            return 1.0

        result_tokens = [
            word for word in result_name.split()
            if word not in ignored_words
        ]

        result_clean = (
            " ".join(result_tokens) or result_name
        )

        result_words = set(result_clean.split())

        common_words = target_words & result_words

        if not common_words:
            continue

        word_score = (
            2 * len(common_words)
            / (len(target_words) + len(result_words))
        )

        sequence_score = SequenceMatcher(
            None,
            target_clean,
            result_clean
        ).ratio()

        score = (
            0.7 * word_score
            + 0.3 * sequence_score
        )

        scores.append(score)

    return max(scores, default=0.0)

def result_matches_destination(result, destination):
    resolved = resolve_location(destination)
    aliases = resolved['aliases'] if resolved else destination_aliases(destination)

    normalized_aliases = {
        normalize_text(alias)
        for alias in aliases
        if alias
    }

    if not normalized_aliases:
        return False

    expected_current = None

    if resolved and resolved.get('current'):
        expected_current = normalize_text(
            resolved['current']
        )

    administrative_values = []
    address = result.get("address")

    if isinstance(address, dict):
        if str(address.get('country_code') or 'vn').lower() != 'vn':
            return False
        administrative_keys = (
            "city", "town", "village",
            "municipality", "district",
            "city_district", "county",
            "state", "province", "region",
            "suburb", "quarter", "ward"
        )

        administrative_values.extend(
            str(address[key])
            for key in administrative_keys
            if address.get(key)
        )

    elif address:
        administrative_values.extend(
            part.strip()
            for part in str(address).split(",")
            if part.strip()
        )

    display_parts = [
        part.strip()
        for part in str(
            result.get("display_name", "")
        ).split(",")
        if part.strip()
    ]

    administrative_values.extend(display_parts[1:])

    if resolved and resolved.get('place_kind') in {'qualified', 'local'}:
        if not all(result_matches_destination(result, parent) for parent in resolved.get('parents', ())):
            return False
        if result.get('category') in {'boundary', 'place'} or normalize_text(destination).startswith('khu du lich '):
            administrative_values.append(result.get('name', ''))
        return any(re.sub(r'^(?:phuong|xa|huyen|quan|thi tran|thi xa|thanh pho|tp|khu du lich) ', '',
                          normalize_text(value)) in normalized_aliases for value in administrative_values)

    resolved_values = [
        resolve_location(value)
        for value in administrative_values
    ]

    if expected_current:
        for item in resolved_values:
            if (
                item
                and item.get('current')
                and normalize_text(item['current'])
                != expected_current
            ):
                return False

    def matches_alias(value):
        normalized_value = normalize_text(value)

        return any(
            re.search(
                rf"(?:^| ){re.escape(alias)}(?: |$)",
                normalized_value,
            )
            for alias in normalized_aliases
        )

    if any(
        matches_alias(value)
        for value in administrative_values
    ):
        return True

    if resolved and resolved['kind'] == 'current':
        return any(
            item
            and item.get('current')
            and normalize_text(item['current'])
            == expected_current
            for item in resolved_values
        )

    if result.get('type') in {
        'city', 'town', 'village',
        'administrative', 'province', 'state'
    }:
        if (
            normalize_text(result.get('name', ''))
            in normalized_aliases
        ):
            return True

    # Ho tro ket qua chi co display_name
    if display_parts:
        first_part = normalize_text(display_parts[0])

        if first_part in normalized_aliases:
            return True

    return False

def valid_coordinate_pair(lat, lng):
    if isinstance(lat, bool) or isinstance(lng, bool):
        return False
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError, OverflowError):
        return False
    return (
        math.isfinite(lat)
        and math.isfinite(lng)
        and -90 <= lat <= 90
        and -180 <= lng <= 180
    )


DINING_AMENITIES = {'restaurant', 'fast_food', 'food_court', 'cafe'}
DINING_TAGS = (
    'amenity', 'tourism', 'cuisine', 'shop', 'building', 'landuse', 'leisure',
    'access', 'disused', 'abandoned', 'opening_hours', 'food', 'dine_in', 'fee', 'fee:conditional',
    'breakfast', 'lunch', 'dinner', 'brand', 'operator', 'official_name', 'name:vi', 'official_name:vi',
    'disused:amenity', 'abandoned:amenity', 'was:amenity',
    'diet:vegetarian', 'diet:vegan', 'stars',
)


def dining_tags(tags):
    return {key: tags[key] for key in DINING_TAGS if tags.get(key)}


def dining_venue_type(candidate, *, verified_catalogue=False):
    """Resolve dining type from source tags or a typed, verified catalogue entry."""
    tags = candidate.get('dining_tags') or candidate
    amenity = tags.get('amenity')
    name = normalize_text(candidate.get('name') or candidate.get('location'))
    named_dining = re.search(r'\b(?:nha hang|quan an|restaurant|bistro|cafe|coffee|ca phe)\b', name)
    lodging_name = re.search(
        r'\b(?:khu biet thu|biet thu|khach san|hotel|homestay|resort|guest house|hostel|villa|khu dan cu)\b',
        name,
    )
    if (
        tags.get('access') in {'private', 'no', 'customers_only_guests'}
        or tags.get('disused') == 'yes' or tags.get('abandoned') == 'yes'
        or (not amenity and any(tags.get(key) for key in ('disused:amenity', 'abandoned:amenity', 'was:amenity')))
        or str(tags.get('opening_hours') or '').strip().lower() in {'closed', 'off'}
        or tags.get('dine_in') == 'no'
        or (tags.get('tourism') and tags['tourism'] != 'yes')
        or tags.get('landuse') == 'residential'
        or (tags.get('shop') and not (named_dining or tags.get('cuisine')))
        or tags.get('leisure') in {'park', 'garden', 'playground'}
        or (lodging_name and not named_dining)
    ):
        return None
    if amenity:
        return amenity if amenity in DINING_AMENITIES else None
    if verified_catalogue and not tags.get('shop'):
        return 'cafe' if re.search(r'\b(?:cafe|coffee|ca phe)\b', name) else 'food_catalogue'
    return None


def has_dining_identity(candidate):
    name = normalize_text(candidate.get('name') or candidate.get('location'))
    # A dish can be the recorded business name. Keep it when the source
    # also identifies an address, business name or operator.
    generic = re.fullmatch(
        r'(?:(?:quan|tiem|nha hang) )?(?:banh mi(?: xiu mai)?|banh can|pho(?: bo| ga)?|bun(?: bo)?|'
        r'hu tieu|com(?: tam| nieu| binh dan)?|lau|ca phe|coffee|cafe|restaurant|food court|quan an)',
        name,
    )
    tags = candidate.get('dining_tags') or candidate
    identifying_tag = any(
        normalize_text(tags.get(key)) not in {'', name}
        for key in ('brand', 'operator', 'official_name')
    )
    return bool(name and (
        not generic or candidate.get('street_address') or street_address_key(candidate.get('address'))
        or identifying_tag
    ))


def _location_category_from_result(result):
    category = result.get('category', '')
    result_type = result.get('type', '')
    if category == 'amenity' and result_type in {
        'restaurant',
        'fast_food',
        'cafe',
        'food_court',
    }:
        return 'food'
    if result_type in {
        'place_of_worship',
        'marketplace',
        'attraction',
        'museum',
        'viewpoint',
        'theme_park',
        'zoo',
        'aquarium',
        'gallery',
        'beach',
        'peak',
        'cave_entrance',
        'park',
        'garden',
        'beach_resort',
    }:
        return 'sightseeing'
    if (category, result_type) in {('highway', 'pedestrian'), ('place', 'square')}:
        return 'sightseeing'
    if category in {'tourism', 'leisure'} and result_type in {
        'homestay',
        'hotel',
        'guest_house',
        'hostel',
        'motel',
        'resort',
    }:
        return 'accommodation'
    if result_type in VISIT_FEATURES.get(category, ()):
        return 'sightseeing'
    if category in {
        'railway',
        'aeroway',
        'amenity',
    } and result_type in {
        'station',
        'bus_station',
        'aerodrome',
        'ferry_terminal',
    }:
        return 'transport'
    if result_type in {
        'station',
        'bus_station',
        'aerodrome',
        'ferry_terminal',
    }:
        return 'transport'
    return category or result_type or 'unknown'


VISIT_FEATURES = {
    'tourism': ('attraction', 'museum', 'viewpoint', 'theme_park', 'zoo', 'aquarium', 'gallery'),
    'historic': ('monument', 'memorial', 'fort', 'ruins', 'castle', 'archaeological_site', 'temple', 'citadel'),
    'amenity': ('place_of_worship', 'marketplace'),
    'highway': ('pedestrian',),
    'place': ('square',),
    'natural': ('beach', 'peak', 'cave_entrance'),
    'waterway': ('waterfall',),
    'leisure': ('park', 'garden', 'beach_resort'),
}


def _overpass_filters(category):
    filters = {
        'food': [
            'nwr["amenity"~"^(restaurant|fast_food|cafe|food_court)$"]',
        ],
        'accommodation': [
            'nwr["tourism"~"^(hotel|guest_house|hostel|motel|resort|homestay)$"]',
            'nwr["leisure"="resort"]',
        ],
        'sightseeing': [
            f'{element}["{key}"~"^({"|".join(values)})$"]'
            for key, values in VISIT_FEATURES.items()
            for element in ('way' if key == 'highway' else 'nwr',)
        ],
        'transport': [
            'nwr["amenity"~"^(bus_station|ferry_terminal)$"]',
            'nwr["railway"="station"]',
            'nwr["aeroway"="aerodrome"]',
        ],
    }
    return filters.get(category, filters['sightseeing'])


def _mapped_street(number, street):
    if not street:
        return ''
    if number:
        return street_address_key(f"{number} {street}")
    return street_address_key(street) or street_address_key(f"đường {street}")


def _osm_place_id(osm_type, osm_id):
    if osm_type in {'node', 'way', 'relation'} and osm_id is not None:
        return f'{osm_type}/{osm_id}'
    return None


def _record_rejection(element, reason):
    budget = current_budget()
    if budget and isinstance(element, dict):
        object_id = _osm_place_id(element.get('type'), element.get('id'))
        if object_id:
            budget.rejected_places[object_id] = reason


def _unavailable(tags):
    return (tags.get('access') in {'private', 'no'}
            or any(tags.get(key) == 'yes' for key in ('disused', 'abandoned', 'demolished', 'closed'))
            or str(tags.get('opening_hours', '')).strip().lower() in {'closed', 'off', '24/7 off'})


def _anchor_wards(destination, anchors, regions):
    """Only infer ward membership near a sourced POI in the requested city."""
    resolved = resolve_location(destination)
    if not resolved or resolved.get('place_kind') not in {'city', 'town'}:
        return ''
    points = [p for p in reference_places(destination, 'sightseeing')
              if p.get('source_url') and valid_coordinate_pair(p.get('lat'), p.get('lng'))]
    if points and all(any(distance_km(lat, lng, p['lat'], p['lng']) <= 2 for p in points)
                      for lat, lng in anchors):
        return f'area.{regions}["boundary"="administrative"]["admin_level"~"^(6|7|8|9|10)$"]["name"~"^(Phường|Xã|Thị trấn) "];'
    return ''


def search_overpass_locations(
    name,
    center_lat,
    center_lng,
    category='sightseeing',
    radius=80000,
    *,
    discover=False,
    destination=None,
):
    name = str(name or '').strip()
    category = str(category or '').strip().lower()
    if (not name and not discover) or not valid_coordinate_pair(center_lat, center_lng):
        return []


    cache_key = _cache_key(
        "overpass-search",
        name,
        category,
        center_lat,
        center_lng,
        radius,
        discover, destination,
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        _record_cache_hit()
        return cached

    escaped_name = re.escape(name).replace(r'\ ', ' ')
    filters = _overpass_filters(category)
    name_pattern = json.dumps(f'^{escaped_name}$', ensure_ascii=False)
    name_filter = '["name"]' if discover else f'["name"~{name_pattern},i]'
    filter_lines = [f'{item}{name_filter}' for item in filters]
    query = (
        '[out:json][timeout:20];'
        '(' + ''.join(
            f'{item}(around:{int(radius)},'
            f'{float(center_lat)},{float(center_lng)});'
            for item in filter_lines
        ) + ');'
        + ('out center tags 30;' if discover else 'out center tags;')
    )

    if discover and destination:
        # Restrict the batch to an administrative area containing the search anchor.
        resolved = resolve_location(destination)
        names = {str(destination).split(',')[0], *destination_aliases(destination)}
        if resolved:
            names.update(resolved['aliases'])
            names.add(resolved['name'].split(',')[0])
        pattern = '|'.join(re.escape(n).replace(r'\ ', ' ') for n in sorted(names))
        prefix = 'Thành phố|Thị xã|Thị trấn|Huyện|Quận|Phường|Xã'
        if resolved and resolved['kind'] == 'current':
            prefix += '|Tỉnh'
        regex = json.dumps(f'^(({prefix}) )?({pattern})$', ensure_ascii=False)
        wards = _anchor_wards(destination, [(float(center_lat), float(center_lng))], 'regions')
        query = query.replace('(around:', '(area.local)(around:').replace(
            '[timeout:20];', f'[timeout:12];is_in({float(center_lat)},{float(center_lng)})->.regions;'
            f'(area.regions["boundary"="administrative"]["name"~{regex},i];{wards})->.local;')

    endpoints = DINING_OVERPASS_URLS if current_budget() else OVERPASS_URLS
    for endpoint in endpoints:
        if _overpass_circuit_is_open(endpoint):
            continue

        try:
            response = (
                _request_overpass(endpoint, query, respect_retry_after=True)
                if current_budget() else _request_overpass(endpoint, query)
            )
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                continue
            elements = data.get('elements', [])
            if not isinstance(elements, list):
                continue

            locations = []
            observed_at = datetime.now(timezone.utc).replace(tzinfo=None)
            for element in elements:
                if not isinstance(element, dict) or not isinstance(element.get('tags'), dict):
                    _record_rejection(element, 'metadata')
                    continue
                tags = element['tags']
                element_name = str(tags.get('name:vi') or tags.get('name') or '').strip()
                if _unavailable(tags):
                    _record_rejection(element, 'unavailable')
                    continue
                if str(tags.get('addr:country', 'VN')).lower() not in {'vn', 'vietnam', 'việt nam'}:
                    _record_rejection(element, 'country')
                    continue
                if destination and any(tags.get(key) and not result_matches_destination(
                        {'address': {'province': tags[key]}},
                        (resolve_location(destination) or {}).get('current') or destination)
                        for key in ('addr:province', 'addr:state')):
                    _record_rejection(element, 'province')
                    continue
                center = element.get('center') or element
                if not isinstance(center, dict):
                    _record_rejection(element, 'geometry')
                    continue
                lat = center.get('lat')
                lng = center.get('lon')
                if (
                    not element_name
                    or not valid_coordinate_pair(lat, lng)
                ):
                    _record_rejection(element, 'name_or_coordinates')
                    continue
                if category == 'accommodation' and tags.get('tourism') not in {
                    'hotel', 'guest_house', 'hostel', 'motel', 'resort', 'homestay',
                } and tags.get('leisure') != 'resort':
                    _record_rejection(element, 'lodging_type')
                    continue

                lat = float(lat)
                lng = float(lng)
                distance = distance_km(
                    float(center_lat),
                    float(center_lng),
                    lat,
                    lng
                )
                if distance > radius / 1000:
                    _record_rejection(element, 'radius')
                    continue

                address_parts = [
                    tags.get('addr:housenumber'),
                    tags.get('addr:street'),
                    tags.get('addr:district'),
                    tags.get('addr:city'),
                    tags.get('addr:province'),
                ]
                address = ', '.join(
                    str(part).strip()
                    for part in address_parts
                    if part
                )
                if isinstance(tags.get('addr:full'), str):
                    address = tags['addr:full'].strip() or address
                map_id = _osm_place_id(element.get('type'), element.get('id'))
                evidence = {}
                if (category == 'accommodation' or destination) and map_id:
                    evidence = {
                        'source_url': f'https://www.openstreetmap.org/{map_id}',
                        'observed_at': observed_at, 'source_verified': True,
                        'mapped_city': tags.get('addr:city'),
                    }
                tags_used = dining_tags(tags)
                if category == 'accommodation':
                    tags_used['osm_feature_type'] = tags.get('tourism') or tags.get('leisure')
                elif category == 'sightseeing':
                    feature = next((tags[key] for key, values in VISIT_FEATURES.items()
                                    if tags.get(key) in values), None)
                    unsuitable = re.match(
                        r'^(?:ubnd|uy ban nhan dan|sn \d+|.*\b3s\b|nghia trang|aucune attraction touristique|no attraction)\b',
                        normalize_text(element_name),
                    )
                    if not feature or tags.get('shop') or tags.get('office') or unsuitable:
                        _record_rejection(element, 'visit_type_or_name')
                        continue
                    tags_used['osm_feature_type'] = feature
                    tags_used['aliases'] = sorted({tags.get(k) for k in ('name', 'alt_name', 'old_name')
                                                   if tags.get(k) and tags[k] != element_name})
                locations.append({
                    'name': element_name, 'aliases': tags_used.get('aliases', []),
                    'lat': lat,
                    'lng': lng,
                    'category': category,
                    'address': address or None,
                    'street_address': _mapped_street(
                        tags.get('addr:housenumber'), tags.get('addr:street'),
                    ),
                    'map_id': map_id,
                    **evidence,
                    'dining_tags': tags_used,
                    'destination': '',
                    'source': 'OpenStreetMap - Overpass',
                    'verification_status': 'verified_map_result',
                })

            locations.sort(
                key=lambda item: distance_km(
                    float(center_lat),
                    float(center_lng),
                    item['lat'],
                    item['lng']
                )
            )
            _cache_set(cache_key, locations)
            return locations

        except RequestBudgetExhausted:
            return []
        except (
            requests.RequestException,
            ValueError,
            TypeError,
        ) as error:
            global overpass_retry_count
            if not api_call_available('overpass'):
                claim_api_call('overpass')
                return []
            status = None
            retry_after = 0
            if isinstance(error, requests.HTTPError):
                status = (
                    error.response.status_code
                    if error.response is not None
                    else None
                )
                retry_after = (
                    error.response.headers.get('Retry-After', 0)
                    if error.response is not None
                    else 0
                )
            if current_budget():
                # Endpoint cooldown is already recorded by _request_overpass.
                continue
            if status in {429, 502, 503, 504}:
                overpass_retry_count += 1
                try:
                    retry_after = float(retry_after)
                except (TypeError, ValueError):
                    retry_after = 0
                time.sleep(
                    min(
                        max(1, retry_after),
                        MAX_OVERPASS_RETRY_SECONDS,
                    )
                )
            elif isinstance(error, (
                requests.Timeout,
                requests.ConnectionError,
            )):
                overpass_retry_count += 1
                time.sleep(1)
            print(
                f"[OVERPASS SEARCH ERROR] {type(error).__name__}",
                flush=True
            )
            continue

    return []


def _search_locations(
    name,
    destination,
    category=None,
    region=None,
    limit=20,
    address=None,
    role=None,
    administrative_region=None,
):
    global search_request_count
    global mysql_lookup_count
    global total_search_duration_seconds

    started_at = time.monotonic()
    search_request_count += 1
    name = str(name or '').strip()
    destination = str(destination or '').strip()
    category = str(category or '').strip().lower()
    region = str(region or '').strip()
    address = str(address or '').strip()
    administrative_region = str(
        administrative_region or ''
    ).strip()
    if not name or not destination:
        return []

    cache_key = _cache_key(
        "location-search",
        name,
        destination,
        category,
        region,
        limit,
        address,
        role,
        administrative_region,
    )

    cached = _cache_get(cache_key)
    if cached is not None:
        _record_cache_hit()
        total_search_duration_seconds += time.monotonic() - started_at
        return cached

    requested_street = street_address_key(address)

    def matches_street(candidate):
        if not requested_street:
            return True
        street = candidate.get('street_address') or street_address_key(candidate.get('address'))
        return requested_street == street or (
            not requested_street[0].isdigit()
            and requested_street == re.sub(r'^\d+\w*\s+', '', street)
        )

    scoped_region = resolve_location(administrative_region)
    expected_region = resolve_location(destination)
    if (role not in {'departure', 'transit'} and scoped_region and expected_region
            and scoped_region.get('current') and expected_region.get('current')
            and scoped_region['current'] != expected_region['current']):
        _record_search_result(False)
        return []
    mysql_lookup_count += 1
    local_locations = search_verified_locations(
        name,
        destination,
        category,
        max(limit, 20) if requested_street or limit == 1 else limit,
    )
    if requested_street:
        local_locations = [item for item in local_locations if matches_street(item)]
        if limit != 1:
            local_locations = local_locations[:limit]
    if limit == 1 and len(local_locations) > 1:
        exact = [item for item in local_locations if normalize_text(item['name']) == normalize_text(name)]
        if len(exact) != 1:
            _record_search_result(False)
            return []
        local_locations = exact
    if local_locations:
        _cache_set(cache_key, local_locations)
        _record_search_result(True)
        total_search_duration_seconds += (
            time.monotonic() - started_at
        )
        return local_locations

    search_region = region or destination
    if not scoped_region or not expected_region or scoped_region['current'] == expected_region['current']:
        requested_names = {normalize_text(name), normalize_text(clean_location(name, destination))}
        matches = [item for item in reference_places(destination, category)
                   if valid_coordinate_pair(item.get('lat'), item.get('lng')) and matches_street(item)
                   and requested_names.intersection(
                       key for alias in [item['name'], *item.get('aliases', [])]
                       for key in (normalize_text(alias), normalize_text(clean_location(alias, destination))) if key)]
        if len(matches) == 1:
            _cache_set(cache_key, matches)
            _record_search_result(True)
            total_search_duration_seconds += time.monotonic() - started_at
            return matches
    dining_name_lookup = category == 'food' and role == 'food'
    center_lat, center_lng = (
        (None, None) if dining_name_lookup else geocode_city(search_region)
    )

    has_center = valid_coordinate_pair(
        center_lat, center_lng
    )

    resolved_region = resolve_location(
        search_region
    )

    radius_km = 80

    if (
        resolved_region
        and (
            resolved_region.get('kind') == 'current'
            or resolved_region.get('place_kind') == 'province'
        )
    ):
        radius_km = 160

    viewbox = None

    if has_center:
        lat_delta = radius_km / 111

        lng_delta = radius_km / (
            111 * math.cos(math.radians(center_lat))
        )

        viewbox = (
            f"{center_lng - lng_delta},"
            f"{center_lat + lat_delta},"
            f"{center_lng + lng_delta},"
            f"{center_lat - lat_delta}"
        )

    short_name = re.sub(
        r"^(quần thể danh thắng|quan the danh thang|"
        r"khu du lịch sinh thái|khu du lich sinh thai|"
        r"khu bảo tồn đất ngập nước|khu bao ton dat ngap nuoc|"
        r"khu du lịch|khu du lich|"
        r"khu sinh thái|khu sinh thai|"
        r"danh thắng|danh thang|"
        r"nhà hàng|nha hang|"
        r"khách sạn|khach san|"
        r"khu nghỉ dưỡng|khu nghi duong)\s+",
        "",
        name,
        flags=re.IGNORECASE,
    ).strip()
    short_name = re.sub(
        r"\s+(resort|hotel|homestay|guest house)$",
        "",
        short_name,
        flags=re.IGNORECASE,
    ).strip() or name

    query_parts = [name]
    if address:
        query_parts.append(address)
    if administrative_region:
        query_parts.append(administrative_region)
    full_location = ", ".join(query_parts)

    queries = [
        f"{full_location}, {search_region}",
        f"{name}, {search_region}",
        f"{short_name}, {search_region}",
        f"{normalize_text(name)}, {search_region}",
        f"{name}, Vietnam",
        name,
    ]

    queries = list(dict.fromkeys(queries))
    if dining_name_lookup or current_budget() is not None:
        queries = queries[:1]
    seen_queries = set()
    candidates = []
    seen_coordinates = set()

    for query in queries:
        normalized_query = normalize_text(query)
        if normalized_query in seen_queries:
            continue
        seen_queries.add(normalized_query)

        results = (
            search_location(query, viewbox, include_tags=True)
            if dining_name_lookup or current_budget() is not None else search_location(query, viewbox)
        ) or []
        for result in results:
            if _unavailable(result.get('extratags') or {}) or not result_matches_destination(result, search_region):
                continue

            try:
                lat = float(result['lat'])
                lng = float(result['lon'])
            except (KeyError, TypeError, ValueError):
                continue
            if not valid_coordinate_pair(lat, lng) or (lat, lng) == (0, 0):
                continue

            result_category = _location_category_from_result(result)
            if category and result_category != category:
                continue

            score = name_similarity(short_name, result)
            if score < 0.75:
                continue

            distance = (
                distance_km(
                    center_lat,
                    center_lng,
                    lat,
                    lng
                )
                if has_center
                else 0.0
            )

            if has_center and distance > radius_km:
                continue
            result_address = result.get('address')
            street = ''
            if isinstance(result_address, dict):
                street = _mapped_street(
                    result_address.get('house_number'),
                    result_address.get('road') or result_address.get('street')
                    or result_address.get('pedestrian'),
                )
            if not matches_street({'street_address': street}):
                continue

            coordinate_key = (
                round(lat, 6),
                round(lng, 6),
            )
            if coordinate_key in seen_coordinates:
                continue
            seen_coordinates.add(coordinate_key)

            address_text = ''
            if isinstance(result_address, dict):
                address_text = ', '.join(
                    str(value).strip()
                    for value in result_address.values()
                    if value
                )

            venue_name = result.get('name') or str(result.get('display_name') or '').split(',')[0].strip()
            if not venue_name:
                continue
            tags = dining_tags(result.get('extratags') or {})
            namedetails = result.get('namedetails')
            if isinstance(namedetails, dict):
                for key in ('name:vi', 'official_name:vi'):
                    if namedetails.get(key):
                        tags.setdefault(key, namedetails[key])
            if tags.get('name:vi') and tags['name:vi'] != venue_name:
                tags['aliases'] = [venue_name]
            if result.get('category') and result.get('type'):
                tags.update(osm_category=result['category'], osm_feature_type=result['type'])
            if result_category == 'food':
                tags.setdefault('amenity', result.get('type'))
                evidence = {'name': venue_name, 'street_address': street, 'dining_tags': tags}
                if not dining_venue_type(evidence) or not has_dining_identity(evidence):
                    continue

            map_id = _osm_place_id(result.get('osm_type'), result.get('osm_id'))
            candidates.append({
                'name': tags.get('name:vi') or venue_name,
                'dining_tags': tags,
                'lat': lat,
                'lng': lng,
                'category': category or result_category,
                'address': address_text or None,
                'destination': destination,
                'source': 'OpenStreetMap - Nominatim',
                'verification_status': 'verified_nominatim',
                'observed_at': result.get('_observed_at'),
                'street_address': street,
                'map_id': map_id,
                'source_url': f'https://www.openstreetmap.org/{map_id}' if map_id else None,
                '_score': score,
                '_distance': distance,
            })

        if (
            len(candidates) == 1
            and candidates[0]['_score'] >= 0.9
        ):
            break

    if candidates:
        candidates.sort(
            key=lambda item: (
                -item['_score'],
                item['_distance'],
            )
        )
        if limit == 1 and len(candidates) > 1:
            first, second = candidates[:2]
            if (first['_score'] == second['_score']
                    and normalize_text(first['name']) == normalize_text(second['name'])
                    and distance_km(first['lat'], first['lng'], second['lat'], second['lng']) > .075):
                _record_search_result(False)
                return []
        locations = candidates[:limit]
        for location in locations:
            location.pop('_score', None)
            location.pop('_distance', None)
        _cache_set(cache_key, locations)
        _record_search_result(True)
        total_search_duration_seconds += (
            time.monotonic() - started_at
        )
        return locations

    overpass_locations = []

    # Preserve the single sightseeing request for batch discovery during planning.
    if has_center and not (category == 'sightseeing' and current_budget() and role == 'sightseeing'):
        overpass_locations = search_overpass_locations(
            name,
            center_lat,
            center_lng,
            category or 'sightseeing',
            radius=int(radius_km * 1000),
            destination=search_region,
        )
        
    if overpass_locations:
        locations = []
        for location in overpass_locations:
            if not matches_street(location) or not result_matches_destination(location, search_region):
                continue
            locations.append({**location, 'destination': destination})
            if len(locations) == limit:
                break
        if locations:
            _cache_set(cache_key, locations)
            _record_search_result(True)
            total_search_duration_seconds += (
                time.monotonic() - started_at
            )
            return locations

    _record_search_result(False)
    total_search_duration_seconds += (
        time.monotonic() - started_at
    )
    return []


def search_locations(
    name,
    destination,
    category=None,
    region=None,
    limit=20,
):
    return _search_locations(
        name,
        destination,
        category,
        region,
        limit,
    )


def _geocode_location_with_source_unified(
    location,
    destination,
    departure=None,
    address=None,
    region=None,
    category=None,
    role=None,
):
    cache_key = _cache_key(
        "location",
        location,
        destination,
        departure,
        address,
        region,
        category,
        role,
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        _record_cache_hit()
        return cached

    location = str(location or "").strip()
    destination = str(destination or "").strip()
    departure = str(departure or "").strip()
    address = str(address or "").strip()
    region = str(region or "").strip()
    category = str(category or "").strip().lower()
    role = str(role or "").strip().lower()

    if not location or not destination:
        return {
            'coordinates': (None, None),
            'source': None,
        }

    location_name = normalize_text(location)
    destination_name = normalize_text(destination)
    departure_name = normalize_text(departure)
    is_poi_category = category in {
        'sightseeing',
        'accommodation',
        'food',
    }

    if (
        role != 'transit'
        and not is_poi_category
        and departure
        and location_name in {
            departure_name,
            f"thanh pho {departure_name}",
            f"trung tam {departure_name}",
            f"trung tam thanh pho {departure_name}",
        }
    ):
        coordinates = geocode_city(departure)
        if coordinates[0] is not None:
            result = {
                'coordinates': coordinates,
                'source': 'OpenStreetMap - Nominatim',
            }
            _cache_set(cache_key, result)
            return result

    if (
        role != 'transit'
        and not is_poi_category
        and location_name in {
            destination_name,
            f"thanh pho {destination_name}",
            f"trung tam {destination_name}",
            f"trung tam thanh pho {destination_name}",
            f"thanh pho {destination_name} {destination_name}",
            f"{destination_name} {destination_name}",
        }
    ):
        coordinates = geocode_city(destination)
        if coordinates[0] is not None:
            result = {
                'coordinates': coordinates,
                'source': 'OpenStreetMap - Nominatim',
            }
            _cache_set(cache_key, result)
            return result

    route_parts = re.split(
        r"\s+[-–—]\s+|→|->",
        location,
    )
    if len(route_parts) > 1:
        normalized_parts = [
            normalize_text(part)
            for part in route_parts
        ]
        if (
            destination_name in normalized_parts
            or (
                departure_name
                and departure_name in normalized_parts
            )
        ):
            return {
                'coordinates': (None, None),
                'source': None,
            }

    cleaned = clean_location(location, destination)
    if not cleaned or is_generic_location(cleaned):
        return {
            'coordinates': (None, None),
            'source': None,
        }

    search_region = destination
    if role in {'departure', 'transit'}:
        search_region = region or (
            departure if role == 'departure' else destination
        )

    # Some names include the city as part of the venue's identity.
    reference = reference_timing({'name': location, 'category': category, 'address': address}, destination)
    lookup_name = location if reference and normalize_text(location) != normalize_text(cleaned) else cleaned
    locations = _search_locations(
        lookup_name,
        destination,
        category,
        region=search_region,
        limit=1,
        address=address,
        role=role,
        administrative_region=region,
    )
    if locations:
        location_result = locations[0]
        result = {
            'coordinates': (
                location_result['lat'],
                location_result['lng'],
            ),
            'source': location_result['source'],
            'name': location_result.get('name'),
            'location_id': location_result.get('location_id'),
            'address': location_result.get('address'),
            'street_address': location_result.get('street_address'),
            'map_id': location_result.get('map_id'),
            'dining_tags': location_result.get('dining_tags') or {},
            'verified_at': location_result.get('verified_at'),
            'observed_at': location_result.get('observed_at'),
            'source_verified': location_result.get('source_verified') or location_result.get('verification_status') == 'verified_nominatim',
            'source_url': location_result.get('coordinate_url') or location_result.get('source_url'),
        }
        _cache_set(cache_key, result)
        return result

    return {
        'coordinates': (None, None),
        'source': None,
    }


# 9. Tim toa do dia diem du lich
def geocode_location_with_source(
    location,
    destination,
    departure=None,
    address=None,
    region=None,
    category=None,
    role=None,
):
    return _geocode_location_with_source_unified(
        location,
        destination,
        departure,
        address,
        region,
        category,
        role,
    )

   
def geocode_location(
    location,
    destination,
    departure=None,
    address=None,
    region=None,
    category=None,
    role=None,
):
    result = geocode_location_with_source(
        location,
        destination,
        departure,
        address,
        region,
        category,
        role,
    )
    return result['coordinates']


# 10. Tim nha hang thay the gan dia diem tham quan

# Tim nha hang gan dia diem tham quan
def dining_result_matches_destination(candidate, destination):
    address = candidate.get('administrative_address') or {}
    expected = resolve_location(destination)
    # A matching ward or an area match does not overrule a conflicting city
    # or province explicitly recorded on the point of interest.
    if expected:
        for key in ('city', 'town', 'municipality', 'province', 'state'):
            value = address.get(key)
            if not value:
                continue
            actual = resolve_location(value)
            if actual and actual['current'] and expected['current'] and actual['current'] != expected['current']:
                return False
            if (
                key in {'city', 'town', 'municipality'}
                and expected['kind'] == 'place' and expected.get('place_kind') not in {'qualified', 'local'}
                and (not actual or actual['kind'] == 'place')
                and not result_matches_destination({'address': {key: value}}, destination)
            ):
                return False
    if result_matches_destination({'address': address}, destination):
        return True
    return bool(candidate.get('within_destination') and (
        expected or not any(address.get(key) for key in ('city', 'town', 'municipality'))
    ))


def _dining_query(anchors, radius, amenities, destination):
    filters = f'["amenity"~"^({amenities})$"]["name"]'

    def proximity(area='', extra=''):
        return '\n'.join(
            f'nwr{area}(around:{radius},{lat},{lng}){filters}{extra};'
            for lat, lng in anchors
        )

    if not destination:
        return f'[out:json][timeout:6];({proximity()});out center 40;'

    resolved = resolve_location(destination)
    names = {destination.strip(), *destination_aliases(destination)}
    if resolved:
        names.add(resolved['name'].split(',')[0])
        names.update(resolved['aliases'])
    names = '|'.join(
        re.escape(name).replace(r'\ ', ' ') for name in sorted(names) if name
    )
    prefix = 'Thành phố|Thị xã|Thị trấn|Huyện|Quận|Phường|Xã'
    if resolved and resolved['kind'] != 'place':
        prefix += '|Tỉnh'
    pattern = json.dumps(rf'^(({prefix}) )?({names})$|^.+ [-–—] ({names})$', ensure_ascii=False)
    contained = '\n'.join(f'is_in({lat},{lng});' for lat, lng in anchors)
    has_address = '[~"^addr:(city|town|village|municipality|district|suburb|ward|province|state)$"~"."]'
    return f'''[out:json][timeout:7];
    ({contained})->.around_anchors;
    (area.around_anchors["boundary"="administrative"]["name"~{pattern},i];
    {_anchor_wards(destination, anchors, 'around_anchors')})->.dining_area;
    ({proximity('(area.dining_area)')})->.in_area;
    .in_area out center 55;
    .in_area out count;
    ({proximity(extra=has_address)})->.with_address;
    (.with_address; - .in_area;);
    out center 35;
    '''


def _read_dining_results(elements, anchors, radius, destination):
    # The count record separates points selected by area from the address-only
    # fallback. A response without the marker never confers area membership.
    marker = next((i for i, element in enumerate(elements) if element.get('type') == 'count'), 0)
    venues = []
    observed = datetime.now(timezone.utc).replace(tzinfo=None)
    for index, element in enumerate(elements):
        tags = element.get('tags') or {}
        if _unavailable(tags):
            _record_rejection(element, 'unavailable')
            continue
        name = str(tags.get('name:vi') or tags.get('name') or '').strip()
        center = element.get('center') or element
        lat, lng = center.get('lat'), center.get('lon')
        if not name or not valid_coordinate_pair(lat, lng):
            _record_rejection(element, 'name_or_coordinates')
            continue
        lat, lng = float(lat), float(lng)
        distance = min(distance_km(a, b, lat, lng) for a, b in anchors)
        if distance > radius / 1000:
            _record_rejection(element, 'radius')
            continue

        address = {
            key: tags[f'addr:{key}']
            for key in (
                'housenumber', 'street', 'suburb', 'quarter', 'ward', 'village',
                'district', 'town', 'municipality', 'city', 'province', 'state',
            )
            if tags.get(f'addr:{key}')
        }
        venue = {
            'name': name,
            'address': ', '.join(str(value) for value in address.values()) or None,
            'administrative_address': address,
            'within_destination': bool(destination and index < marker),
            'street_address': _mapped_street(address.get('housenumber'), address.get('street')),
            'map_id': _osm_place_id(element.get('type'), element.get('id')),
            **dining_tags(tags),
            'lat': lat,
            'lng': lng,
            'distance_km': round(distance, 2),
            'source': 'OpenStreetMap - Overpass',
            'observed_at': observed,
        }
        if venue['map_id']:
            venue['source_url'] = f"https://www.openstreetmap.org/{venue['map_id']}"
        if not dining_venue_type(venue) or not has_dining_identity(venue):
            _record_rejection(element, 'dining_identity')
            continue
        if not destination or dining_result_matches_destination(venue, destination):
            venues.append(venue)
        else:
            _record_rejection(element, 'dining_region')
    return sorted(venues, key=lambda item: item['distance_km'])


def _search_nearby_dining(anchors, radius, venue_type, destination=None):
    amenities = {
        'restaurant': 'restaurant',
        'meal': 'restaurant|fast_food|food_court',
        'cafe': 'cafe',
        'dining': 'restaurant|fast_food|food_court|cafe',
    }[venue_type]
    query = _dining_query(anchors, radius, amenities, destination)
    endpoints = DINING_OVERPASS_URLS if destination else OVERPASS_URLS
    for endpoint in endpoints:
        if _overpass_circuit_is_open(endpoint):
            continue
        try:
            response = _request_overpass(
                endpoint, query,
                timeout=(3, 9) if destination else (3, 5),
                respect_retry_after=bool(destination),
            )
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get('elements'), list) or data.get('remark'):
                raise ValueError('Incomplete Overpass dining response')
            return _read_dining_results(data['elements'], anchors, radius, destination)
        except (requests.RequestException, ValueError) as error:
            if isinstance(error, requests.HTTPError) and error.response is not None:
                if error.response.status_code not in {429, 500, 502, 503, 504}:
                    raise
            status = getattr(getattr(error, 'response', None), 'status_code', None)
            print(f'[OVERPASS DINING] {status or type(error).__name__}', flush=True)
    raise requests.ConnectionError('No available Overpass endpoint for dining search')


@lru_cache(maxsize=256)
def _fetch_nearby_restaurants(lat, lng, radius, venue_type='restaurant', epoch=0):
    return _search_nearby_dining(((lat, lng),), radius, venue_type)[:5]


def find_nearby_restaurants(lat, lng, radius=3000, venue_type='restaurant', *,
                            destination=None, anchors=()):
    """Return scoped candidates, or None on scoped service failure."""
    if not valid_coordinate_pair(lat, lng):
        return []

    try:
        radius = max(1, min(int(radius), 4000))
        if not destination:
            return _fetch_nearby_restaurants(float(lat), float(lng), radius, venue_type, int(time.monotonic() // 45))

        points = tuple(sorted({
            (round(float(a), 4), round(float(b), 4))
            for a, b in ((lat, lng), *anchors[:2]) if valid_coordinate_pair(a, b)
        }))
        cache_key = ('dining-area', normalize_text(destination), points, radius, venue_type)
        cached = _cache_get(cache_key)
        if cached is not None:
            _record_cache_hit()
            return cached
        candidates = _search_nearby_dining(points, radius, venue_type, destination)
        _cache_set(cache_key, candidates)
        return candidates
    except RequestBudgetExhausted:
        return None if destination else []
    except (requests.RequestException, ValueError, TypeError) as error:
        print(f'[OVERPASS DINING UNAVAILABLE] {type(error).__name__}', flush=True)
        return None if destination else []


# 11. Tim khach san gan dia diem tham quan
@lru_cache(maxsize=256)
def _fetch_nearby_hotels(lat, lng, radius, epoch=0):

    query = f"""
    [out:json][timeout:15];
    (
        nwr["tourism"~"^(hotel|guest_house|hostel|motel)$"]
        ["name"](around:{radius},{lat},{lng});
    );
    out center;
    """

    endpoints = DINING_OVERPASS_URLS if current_budget() else OVERPASS_URLS
    for endpoint in endpoints:
        if _overpass_circuit_is_open(endpoint):
            continue

        try:
            response = _request_overpass(endpoint, query)

            response.raise_for_status()
            data = response.json()

            if data.get("remark"):
                raise ValueError(data["remark"])

            hotels = []

            for element in data.get("elements", []):

                tags = element.get("tags", {})
                name = tags.get("name", "").strip()

                center = element.get("center", element)

                hotel_lat = center.get("lat")
                hotel_lng = center.get("lon")

                if (
                    not name
                    or hotel_lat is None
                    or hotel_lng is None
                ):
                    continue

                hotel_lat = float(hotel_lat)
                hotel_lng = float(hotel_lng)

                distance = distance_km(
                    lat,
                    lng,
                    hotel_lat,
                    hotel_lng
                )

                if distance > radius / 1000:
                    continue

                hotels.append({
                    "name": name,
                    "lat": hotel_lat,
                    "lng": hotel_lng,
                    "distance_km": round(distance, 2),
                    "type": tags.get("tourism", ""),
                    "source": "OpenStreetMap"
                })

            hotels.sort(
                key=lambda item: item["distance_km"]
            )

            print(
                f"[HOTEL SUCCESS] Tim thay "
                f"{len(hotels)} co so luu tru",
                flush=True
            )

            return hotels[:5]

        except (
            requests.RequestException,
            ValueError,
            TypeError
        ) as error:

            print(
                f"[HOTEL ERROR] {type(error).__name__}",
                flush=True
            )

            if not current_budget():
                time.sleep(1)

    raise RuntimeError("Khong the ket noi Overpass")


def find_nearby_hotels(lat, lng, radius=3000):

    if lat is None or lng is None:
        return []

    try:
        return _fetch_nearby_hotels(
            float(lat),
            float(lng),
            int(radius), int(time.monotonic() // 45)
        )

    except (RequestBudgetExhausted, RuntimeError, ValueError, TypeError):
        return []
