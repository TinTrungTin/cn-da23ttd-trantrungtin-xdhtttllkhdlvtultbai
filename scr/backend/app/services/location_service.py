import unicodedata
from copy import deepcopy
from threading import RLock
import logging
from datetime import datetime, timedelta, timezone
import re
import time
import json
from functools import lru_cache
from pathlib import Path

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from app.database import SessionLocal, VerifiedLocation, VerifiedLocationCheck
from .api_budget import current_budget


LOCATION_CATALOG_TTL_SECONDS = 6 * 60 * 60
LOCATION_CATALOG_CACHE = {}
_catalog_lock = RLock()
_catalog_revision = 0
ADMINISTRATIVE_DATA_PATH = (
    Path(__file__).resolve().parents[1]
    / 'data'
    / 'administrative_locations.json'
)


# Chuan hoa ten dia diem
def normalize_name(value):
    return _normalized_string(str(value or ''))


@lru_cache(maxsize=4096)
def _normalized_string(value):
    value = str(value or "").lower().strip()

    value = value.replace("đ", "d")

    value = unicodedata.normalize("NFD", value)

    value = "".join(
        c for c in value
        if unicodedata.category(c) != "Mn"
    )

    value = re.sub(r"[^a-z0-9\s]", " ", value)

    return " ".join(value.split())


def street_address_key(address):
    """Normalize a numbered address or an explicitly named street."""
    parts = str(address or '').split(',', 2)
    street = re.sub(r'^so (?:nha )?(?=\d)', '', normalize_name(parts[0]))
    if re.fullmatch(r'\d+[a-z]?(?: \d+[a-z]?)*', street):
        if len(parts) < 2 or not parts[1].strip() or resolve_location(parts[1]):
            return ''
        street = f'{street} {normalize_name(parts[1])}'
    if not re.match(r'^\d|^(?:duong|pho) ', street):
        return ''
    return re.sub(r'(^|\s)(?:duong|pho) ', r'\1', street)


@lru_cache(maxsize=1)
def _load_administrative_data():
    try:
        with ADMINISTRATIVE_DATA_PATH.open(
            'r',
            encoding='utf-8'
        ) as source:
            data = json.load(source)
    except (OSError, json.JSONDecodeError) as error:
        print(
            f"[ADMINISTRATIVE DATA ERROR] {type(error).__name__}",
            flush=True
        )
        return {
            'current': [],
            'legacy': [],
            'places': [],
        }

    for key in ('current', 'legacy', 'places'):
        if not isinstance(data.get(key), list):
            data[key] = []
    return data


def _record_aliases(record):
    aliases = {
        normalize_name(record.get('name'))
    }
    aliases.update(
        normalize_name(alias)
        for alias in record.get('aliases', [])
    )
    return {
        alias
        for alias in aliases
        if alias
    }


def resolve_location(value):
    result = _resolve_location(str(value or '').strip())
    return {**result, 'aliases': set(result['aliases'])} if result else None


@lru_cache(maxsize=2048)
def _resolve_location(value):
    normalized = normalize_name(value)
    if not normalized:
        return None

    data = _load_administrative_data()

    # Specific places have priority so a city/district is not replaced
    # by the name of the newly merged province.
    for record in data['places']:
        if normalized in _record_aliases(record):
            return {
                'kind': 'place',
                'name': record['name'],
                'canonical': normalize_name(record['name']),
                'current': record.get('current', ''),
                'place_kind': record.get('kind', ''),
                'search_centers': tuple(record.get('search_centers', ())),
                'aliases': _record_aliases(record),
            }

    for record in data['current']:
        if normalized in _record_aliases(record):
            return {
                'kind': 'current',
                'name': record['name'],
                'canonical': normalize_name(record['name']),
                'current': record['name'],
                'aliases': _record_aliases(record),
            }

    for record in data['legacy']:
        if normalized in _record_aliases(record):
            return {
                'kind': 'legacy',
                'name': record['name'],
                'canonical': normalize_name(record['name']),
                'current': record['current'],
                'aliases': _record_aliases(record),
            }

    parts = [part.strip() for part in str(value).split(',') if part.strip()]
    if len(parts) > 1:
        parent = resolve_location(parts[-1])
        if parent:
            known = resolve_location(parts[0])
            if (len(parts) == 2 and known and known.get('place_kind') in {'city', 'town', 'district', 'island'}
                    and normalize_name(known['current']) == normalize_name(parent['name'])):
                return known
            local = normalize_name(parts[0])
            short = re.sub(r'^(?:phuong|xa|huyen|quan|thi tran|thi xa|thanh pho|tp|khu du lich) ', '', local)
            return {'kind': 'place', 'name': ', '.join(parts), 'canonical': ', '.join(
                        [normalize_name(part) for part in parts[:-1]] + [normalize_name(parent['name'])]),
                    'current': parent['current'], 'place_kind': 'qualified',
                    'parents': tuple(parts[1:]), 'aliases': {local, short} - {''}}
    short = re.sub(r'^(?:tinh|thanh pho|tp|huyen|thi xa|quan) ', '', normalized)
    if short != normalized:
        known = resolve_location(short)
        if known and (normalized.startswith('tinh ') or known.get('place_kind') in {
                'city', 'town', 'district', 'island'}):
            return known
    match = re.fullmatch(r'(phuong|xa|quan|huyen|thi xa|thi tran|thanh pho|tp|khu du lich) (.+)', normalized)
    if match:
        return {'kind': 'place', 'name': value, 'canonical': normalized, 'current': '',
                'place_kind': 'local', 'aliases': {normalized, match[2]}}
    return None


def resolve_legacy_province(value):
    normalized = normalize_name(value)
    if not normalized:
        return None

    for record in _load_administrative_data()['legacy']:
        if normalized in _record_aliases(record):
            return {
                'name': record['name'],
                'current': record['current'],
                'aliases': _record_aliases(record),
            }
    return None


def destination_aliases(value):
    resolved = resolve_location(value)

    if resolved is None:
        normalized = normalize_name(value)
        return {normalized} if normalized else set()
    
    if resolved.get('place_kind') in {'qualified', 'local'}:
        return {normalize_name(resolved['canonical'])}
    return set(resolved['aliases'])
   
def _normalized_destination(value):
    return _destination_key(str(value or ''))


@lru_cache(maxsize=1024)
def _destination_key(value):
    resolved = resolve_location(value)
    if resolved:
        return resolved['canonical']
    return normalize_name(value)


@lru_cache(maxsize=1)
def _load_reference_places():
    try:
        return json.loads(ADMINISTRATIVE_DATA_PATH.with_name('reference_places.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        logging.getLogger(__name__).warning('Reference place catalogue unavailable')
        return []


def reference_places(destination, category):
    key = _normalized_destination(destination)
    return [{**item, 'source': 'Danh mục có nguồn đối chiếu', 'location_id': None}
            for item in _load_reference_places()
            if _normalized_destination(item['destination']) == key and item['category'] == category]


def reference_timing(place, destination):
    """Match timing evidence by object identity or a compatible name and address."""
    names = {normalize_name(name) for name in (
        place.get('name'), place.get('location'), *place.get('aliases', []),
    ) if name}
    street = street_address_key(place.get('address'))
    for reference in reference_places(destination, place['category']):
        other_id = reference.get('map_id')
        if place.get('map_id') and other_id:
            if place['map_id'] == other_id:
                return reference
            continue
        aliases = {normalize_name(name) for name in [reference['name'], *reference.get('aliases', [])]}
        other_street = street_address_key(reference.get('address'))
        if names & aliases and (not street or not other_street or street == other_street):
            return reference
    return {}


@lru_cache(maxsize=1)
def _load_dining_specialties():
    try:
        return json.loads(ADMINISTRATIVE_DATA_PATH.with_name('dining_specialties.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []


def dining_specialties(destination):
    key = _normalized_destination(destination)
    return {dish for record in _load_dining_specialties()
            if _normalized_destination(record['destination']) == key for dish in record['dishes']}


# Tra cuu dia diem da xac minh
def find_verified_location_with_source(name, destination):

    normalized = normalize_name(name)
    destination = _normalized_destination(destination)

    if not normalized or not destination:
        return None, None, None

    db = SessionLocal()

    try:
        candidates = db.query(VerifiedLocation).filter(
            VerifiedLocation.normalized_name == normalized
        ).all()

        location = next(
            (
                candidate
                for candidate in candidates
                if _normalized_destination(candidate.destination) == destination
            ),
            None
        )

        if _normalized_destination(name) == destination and getattr(location, 'category', None) != 'destination':
            # The administrative marker may have a newer ward name.
            centers = db.query(VerifiedLocation).filter_by(destination=destination, category='destination').all()
            location = centers[0] if len(centers) == 1 else None

        if location:
            print(
                f"[LOCAL DATABASE] {location.name}",
                flush=True
            )

            return (
                float(location.latitude),
                float(location.longitude),
                str(getattr(location, 'source', '') or '').strip()
                or 'MySQL verified_locations'
            )

        return None, None, None

    except SQLAlchemyError as error:
        print(
            f"[LOCAL DATABASE ERROR] {type(error).__name__}",
            flush=True
        )

        return None, None, None

    finally:
        db.close()


def find_verified_location(name, destination):
    latitude, longitude, _ = find_verified_location_with_source(
        name,
        destination
    )
    return latitude, longitude


def search_verified_locations(
    name,
    destination,
    category=None,
    limit=20,
):
    normalized = normalize_name(name)
    destination = _normalized_destination(destination)
    category = _location_category(category)

    if not normalized or not destination:
        return []

    if current_budget() and category in {'sightseeing', 'food', 'accommodation'}:
        with _catalog_lock:
            snapshot, expires = LOCATION_CATALOG_CACHE.get((destination, True), ((), 0))
        if expires > time.monotonic():
            return _match_catalog(snapshot, normalized, category, limit)

    db = SessionLocal()
    try:
        rows = [row for row in db.query(VerifiedLocation).all()
                if _normalized_destination(row.destination) == destination
                and (not category or _location_category(row.category) == category)]
        checks = _checks_for(db, rows)
        return _match_catalog((_location_dict(row, checks.get(row.id)) for row in rows),
                              normalized, category, limit)

    except SQLAlchemyError as error:
        print(
            f"[VERIFIED SEARCH ERROR] {type(error).__name__}",
            flush=True
        )
        return []

    finally:
        db.close()


def _match_catalog(items, normalized, category, limit):
    matches = []
    for item in items:
        if category and item['category'] != category:
            continue
        name = normalize_name(item['name'])
        if (normalized == name or normalized in name.split() or name in normalized.split()
                or any(normalize_name(alias) == normalized for alias in item.get('aliases', ()))):
            if _catalogue_fresh(item):
                matches.append({**item, 'verification_status': 'verified_mysql'})
    matches.sort(key=lambda item: (item['name'].casefold(), item['location_id']))
    return deepcopy(matches[:limit])


def _location_category(category):
    category = str(category or '').strip().lower()
    aliases = {
        'sightseeing': 'sightseeing',
        'attraction': 'sightseeing',
        'tourist': 'sightseeing',
        'accommodation': 'accommodation',
        'hotel': 'accommodation',
        'lodging': 'accommodation',
        'hostel': 'accommodation',
        'guest house': 'accommodation',
        'guest_house': 'accommodation',
        'motel': 'accommodation',
        'homestay': 'accommodation',
        'resort': 'accommodation',
        'khach san': 'accommodation',
        'nha nghi': 'accommodation',
        'khu nghi duong': 'accommodation',
        'food': 'food',
        'restaurant': 'food',
        'dining': 'food',
    }
    return aliases.get(category, aliases.get(normalize_name(category), category))


def _location_dict(location, check=None):
    result = {
        'location_id': f"VL-{location.id}",
        'name': location.name,
        'normalized_name': location.normalized_name,
        'destination': location.destination,
        'category': _location_category(location.category),
        'address': getattr(location, 'address', None),
        'preferences': getattr(location, 'preferences', None),
        'latitude': float(location.latitude),
        'longitude': float(location.longitude),
        'lat': float(location.latitude),
        'lng': float(location.longitude),
        'source': location.source,
    }
    if check is not None:
        result.update(
            map_id=check.source_object_id,
            dining_tags=check.source_tags,
            aliases=(check.source_tags or {}).get('aliases', []),
            verified_at=check.verified_at,
        )
        if re.fullmatch(r'(?:node|way|relation)/[1-9]\d*', check.source_object_id or ''):
            result['source_url'] = f'https://www.openstreetmap.org/{check.source_object_id}'
    return result


def _checks_for(db, rows):
    if not rows or current_budget() is None:
        return {}
    ids = [row.id for row in rows]
    return {
        entry.location_id: entry
        for entry in db.query(VerifiedLocationCheck).filter(
            VerifiedLocationCheck.location_id.in_(ids)
        ).all()
    }


def _catalogue_fresh(item):
    from .maps_service import valid_coordinates
    if not valid_coordinates(item) or (item['lat'], item['lng']) == (0, 0):
        return False
    verified_at = item.get('verified_at')
    return verified_at is None or verified_at >= _utc_now() - timedelta(days=30)


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def remember_verified_places(destination, places):
    """Persist only selected OSM objects with fresh evidence and an agreed identity."""
    from .geocoding_service import (
        VISIT_FEATURES, dining_venue_type, distance_km, has_dining_identity, valid_coordinate_pair,
    )

    destination = _normalized_destination(destination)
    if not destination:
        return 0

    observations = {}
    for place in places:
        object_id = place.get('map_id') or ''
        name = str(place.get('location') or '').strip()
        category = place.get('category')
        observed = place.get('observed_at')
        evidence = place.get('source_verified')
        if (
            not isinstance(observed, datetime) or observed < _utc_now() - timedelta(days=30)
            or not evidence or not name or not normalize_name(name)
            or not re.fullmatch(r'(?:node|way|relation)/[1-9]\d*', object_id)
            or not valid_coordinate_pair(place.get('lat'), place.get('lng'))
            or place.get('coordinate_source') not in {'OpenStreetMap - Overpass', 'OpenStreetMap - Nominatim'}
            or category not in {'food', 'sightseeing', 'accommodation'}
        ):
            continue
        tags = place.get('dining_tags') or {}
        if category == 'food' and (
            not dining_venue_type(place) or not has_dining_identity(place)
        ):
            continue
        if category != 'food' and tags.get('osm_feature_type') not in {
            'sightseeing': {value for group in VISIT_FEATURES.values() for value in group},
            'accommodation': {'hotel', 'guest_house', 'hostel', 'motel', 'resort', 'homestay'},
        }[category]:
            continue
        observations[object_id] = place
    if not observations:
        return 0

    inserted = 0
    changed = False
    try:
        with SessionLocal() as db, db.begin():
            for object_id, place in observations.items():
                name = place['location'][:255]
                normalized = normalize_name(name)
                address = str(place.get('address') or '').strip()[:500] or None
                observed = place['observed_at'].replace(microsecond=0)
                tags = place.get('dining_tags') or {}
                try:
                    with db.begin_nested():
                        check = db.query(VerifiedLocationCheck).filter_by(source_object_id=object_id).first()
                        if check:
                            if observed <= check.verified_at:
                                continue
                            row = db.get(VerifiedLocation, check.location_id)
                        else:
                            same_name = db.query(VerifiedLocation).filter_by(normalized_name=normalized).all()
                            row = next((item for item in same_name
                                        if _normalized_destination(item.destination) == destination), None)
                        if row is not None:
                            # Preserve legacy rows and reject a different point
                            # with the same name, or a materially shifted object.
                            if (
                                _normalized_destination(row.destination) != destination
                                or _location_category(row.category) != place['category']
                                or distance_km(row.latitude, row.longitude, place['lat'], place['lng']) > 0.075
                            ):
                                continue
                            old_street = street_address_key(row.address)
                            new_street = street_address_key(address)
                            if old_street and new_street and old_street != new_street:
                                continue
                            if check is None and db.get(VerifiedLocationCheck, row.id):
                                continue
                            if check is not None:
                                if normalize_name(row.name) != normalized:
                                    continue
                                row.latitude = place['lat']
                                row.longitude = place['lng']
                                row.address = address if new_street or not row.address else row.address
                                row.source = place['coordinate_source']
                        new_row = row is None
                        if new_row:
                            row = VerifiedLocation(
                                name=name, normalized_name=normalized, destination=destination,
                                category=place['category'], latitude=place['lat'], longitude=place['lng'],
                                address=address, source=place['coordinate_source'],
                            )
                            db.add(row)
                            db.flush()
                        if check is None:
                            check = VerifiedLocationCheck(location_id=row.id, source_object_id=object_id)
                            db.add(check)
                        check.source_tags = {**(check.source_tags or {}), **tags}
                        check.verified_at = observed
                        db.flush()
                    inserted += int(new_row)
                    changed = True
                except IntegrityError:
                    # A concurrent request registered the same OSM ID or
                    # legacy name key. The savepoint leaves other POIs intact.
                    continue
    except SQLAlchemyError:
        logging.getLogger(__name__).warning('Unable to commit verified itinerary locations')
        return 0

    if changed:
        from .geocoding_service import invalidate_place_searches
        invalidate_place_searches(destination)
        global _catalog_revision
        with _catalog_lock:
            _catalog_revision += 1
            LOCATION_CATALOG_CACHE.clear()
            _get_location_catalog.cache_clear()
    return inserted


@lru_cache(maxsize=128)
def _get_location_catalog(destination, category, preferences, with_checks=False, epoch=0):
    db = SessionLocal()
    try:
        rows = db.query(VerifiedLocation).all()
        canonical_destination = _normalized_destination(destination)
        rows = [row for row in rows if _normalized_destination(row.destination) == canonical_destination]
        checks = _checks_for(db, rows) if with_checks else {}
        category = _location_category(category)
        preference_values = {
            normalize_name(value)
            for value in preferences
            if normalize_name(value)
        }

        locations = []
        for row in rows:
            if (
                _normalized_destination(row.destination)
                != canonical_destination
            ):
                continue

            row_category = _location_category(row.category)
            if category and row_category != category:
                continue

            if (
                row_category == 'destination'
                or row_category not in {
                    'sightseeing',
                    'accommodation',
                    'food',
                }
            ):
                continue

            if preference_values:
                row_preferences = {
                    normalize_name(value)
                    for value in str(
                        getattr(row, 'preferences', '') or ''
                    ).split(',')
                    if normalize_name(value)
                }
                if not preference_values.intersection(row_preferences):
                    continue

            item = _location_dict(row, checks.get(row.id))
            if _catalogue_fresh(item):
                locations.append(item)

        locations.sort(
            key=lambda item: (
                item['category'],
                item['name'].casefold(),
            )
        )
        return tuple(locations)

    except SQLAlchemyError as error:
        print(
            f"[LOCATION CATALOG ERROR] {type(error).__name__}",
            flush=True
        )
        if with_checks:
            raise
        return ()

    finally:
        db.close()


def get_location_catalog(
    destination,
    category=None,
    preferences=None,
    limit=60,
):
    preference_tuple = tuple(
        str(value).strip()
        for value in (preferences or [])
        if str(value).strip()
    )
    with_checks = current_budget() is not None
    destination_key = _normalized_destination(destination)
    category_key = _location_category(category)
    # Keep a complete, unfiltered snapshot. User preferences and limits are
    # applied to a private copy; no ORM instance crosses session boundaries.
    cache_key = (destination_key, with_checks)
    now = time.monotonic()
    with _catalog_lock:
        revision = _catalog_revision
        locations, expires = LOCATION_CATALOG_CACHE.get(cache_key, (None, 0))
    if expires <= now:
        try:
            locations = _get_location_catalog(destination_key, None, (), with_checks,
                                              int(now // 45))
        except SQLAlchemyError:
            return []
        with _catalog_lock:
            if revision == _catalog_revision:
                if len(LOCATION_CATALOG_CACHE) >= 256:
                    LOCATION_CATALOG_CACHE.pop(next(iter(LOCATION_CATALOG_CACHE)))
                LOCATION_CATALOG_CACHE[cache_key] = (locations, now + (LOCATION_CATALOG_TTL_SECONDS if locations else 45))

    eligible = [item for item in locations if (not category_key or item['category'] == category_key)
                and _catalogue_fresh(item)]
    preferences = {normalize_name(value) for value in preference_tuple if normalize_name(value)}
    if preferences:
        eligible = [item for item in eligible if preferences.intersection(
            normalize_name(value) for value in str(item.get('preferences') or '').split(',')
        )] or eligible
    return deepcopy(eligible[:limit])



def format_location_catalog(locations):
    lines = []
    for location in locations:
        details = [
            location['location_id'],
            location['category'],
            location['name'],
        ]
        if location.get('address'):
            details.append(location['address'])
        if location.get('preferences'):
            details.append(location['preferences'])
        lines.append(' | '.join(details))
    return '\n'.join(lines)


def find_verified_location_by_id(
    location_id,
    destination,
    category=None,
):
    match = re.fullmatch(r"VL-(\d+)", str(location_id or '').strip())
    if not match:
        return None

    if current_budget():
        with _catalog_lock:
            items, expires = LOCATION_CATALOG_CACHE.get((_normalized_destination(destination), True), ((), 0))
        if expires > time.monotonic():
            for item in items:
                if item['location_id'] == location_id and _catalogue_fresh(item):
                    if not category or item['category'] == _location_category(category):
                        return deepcopy(item)
                    return None
    db = SessionLocal()
    try:
        location = db.query(VerifiedLocation).filter(
            VerifiedLocation.id == int(match.group(1))
        ).first()
        if not location:
            return None
        if (
            _normalized_destination(location.destination)
            != _normalized_destination(destination)
        ):
            return None

        category = _location_category(category)
        if category and _location_category(location.category) != category:
            return None

        checks = _checks_for(db, [location])
        item = _location_dict(location, checks.get(location.id))
        return item if _catalogue_fresh(item) else None

    except SQLAlchemyError as error:
        print(
            f"[LOCATION ID ERROR] {type(error).__name__}",
            flush=True
        )
        return None

    finally:
        db.close()


def suggest_verified_alternative(
    destination,
    category,
    excluded_location_id=None,
):
    locations = get_location_catalog(
        destination,
        category=category,
        limit=20,
    )
    for location in locations:
        if location['location_id'] != excluded_location_id:
            return location
    return None
