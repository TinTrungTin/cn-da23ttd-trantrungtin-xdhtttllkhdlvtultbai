import json
import re
import unicodedata
from functools import lru_cache
from math import isfinite
from pathlib import Path


DATA_PATH = (
    Path(__file__).resolve().parents[1]
    / 'data'
    / 'destination_prices.json'
)
PRICE_LEVELS = ('economy', 'standard', 'premium')
FOOD_TYPES = ('breakfast', 'lunch', 'dinner', 'snack')


class DestinationPriceDataError(ValueError):
    """Raised when the destination-price catalogue is missing or invalid."""


def _normalize_text(value):
    return _normalized_string(str(value or ''))


@lru_cache(maxsize=4096)
def _normalized_string(value):
    text = unicodedata.normalize('NFD', str(value or '').casefold())
    text = ''.join(
        character
        for character in text
        if unicodedata.category(character) != 'Mn'
    ).replace('đ', 'd')
    text = re.sub(r'[^a-z0-9]+', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()

    for suffix in (' viet nam', ' vietnam'):
        if text.endswith(suffix):
            text = text[:-len(suffix)].strip()

    return text


def _validate_price_bands(prices, label):
    if not isinstance(prices, dict):
        raise DestinationPriceDataError(f'{label}: prices must be an object')

    for level in PRICE_LEVELS:
        value = prices.get(level)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            or value < 0
        ):
            raise DestinationPriceDataError(
                f'{label}: invalid {level} price'
            )


def _validate_metadata(record, label):
    if not isinstance(record.get('verification_status'), str):
        raise DestinationPriceDataError(
            f'{label}: verification_status is required'
        )
    if record.get('source') is not None and not isinstance(
        record.get('source'), str
    ):
        raise DestinationPriceDataError(f'{label}: invalid source')
    if record.get('verified_on') is not None and not isinstance(
        record.get('verified_on'), str
    ):
        raise DestinationPriceDataError(f'{label}: invalid verified_on')


def _validate_accommodation(record, label):
    if record is None:
        return
    if not isinstance(record, dict):
        raise DestinationPriceDataError(
            f'{label}: accommodation must be an object or null'
        )
    capacity = record.get('capacity_per_room')
    if (
        isinstance(capacity, bool)
        or not isinstance(capacity, int)
        or capacity < 1
    ):
        raise DestinationPriceDataError(
            f'{label}: invalid room capacity'
        )
    _validate_price_bands(record.get('prices'), label)
    _validate_metadata(record, label)


def _validate_food(record, label):
    if record is None:
        return
    if not isinstance(record, dict) or not isinstance(
        record.get('prices'), dict
    ):
        raise DestinationPriceDataError(
            f'{label}: food must contain a prices object or be null'
        )
    for meal in FOOD_TYPES:
        _validate_price_bands(
            record['prices'].get(meal),
            f'{label}.{meal}'
        )
    _validate_metadata(record, label)


def _validate_attractions(attractions, label):
    if not isinstance(attractions, list):
        raise DestinationPriceDataError(
            f'{label}: attractions must be an array'
        )
    for index, attraction in enumerate(attractions):
        item_label = f'{label}.attractions[{index}]'
        if not isinstance(attraction, dict) or not isinstance(
            attraction.get('name'), str
        ):
            raise DestinationPriceDataError(
                f'{item_label}: a named attraction is required'
            )
        if not isinstance(attraction.get('ticket_type'), str):
            raise DestinationPriceDataError(
                f'{item_label}: ticket_type is required'
            )
        aliases = attraction.get('aliases', [])
        if not isinstance(aliases, list) or not all(
            isinstance(alias, str) for alias in aliases
        ):
            raise DestinationPriceDataError(
                f'{item_label}: aliases must be strings'
            )
        keywords = attraction.get('activity_keywords', [])
        if not isinstance(keywords, list) or not all(
            isinstance(keyword, str) for keyword in keywords
        ):
            raise DestinationPriceDataError(
                f'{item_label}: activity_keywords must be strings'
            )
        _validate_price_bands(attraction.get('prices'), item_label)
        _validate_metadata(attraction, item_label)
        if tariff := attraction.get('current_tariff'):
            if not isinstance(tariff, dict):
                raise DestinationPriceDataError(f'{item_label}: invalid current tariff')
            _validate_price_bands(tariff.get('prices'), item_label)
            _validate_metadata(tariff, item_label)
        services = attraction.get('services', [])
        if not isinstance(services, list) or any(not isinstance(service, dict) or not isinstance(service.get('name'), str)
                                                for service in services):
            raise DestinationPriceDataError(f'{item_label}: invalid services')
        for service in services:
            capacity = service.get('capacity', 1)
            if type(capacity) is not int or capacity < 1:
                raise DestinationPriceDataError(f'{item_label}: invalid service capacity')
            if service.get('prices') is not None:
                _validate_price_bands(service['prices'], item_label)
            _validate_metadata(service, item_label)
        package_days = attraction.get('package_days')
        if package_days is not None:
            groups = attraction.get('package_groups')
            if (type(package_days) is not int or package_days < 1 or not isinstance(groups, dict)
                    or any(not isinstance(rule, dict) or type(rule.get('limit')) is not int
                           or rule['limit'] < 1 or not isinstance(rule.get('names'), list)
                           or not all(isinstance(name, str) for name in rule['names'])
                           for rule in groups.values())):
                raise DestinationPriceDataError(f'{item_label}: invalid ticket package')


@lru_cache(maxsize=8)
def _load_catalogue(path):
    try:
        with Path(path).open('r', encoding='utf-8') as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as error:
        raise DestinationPriceDataError(
            f'Cannot load destination prices: {error}'
        ) from error

    if not isinstance(data, dict) or data.get('schema_version') != 1:
        raise DestinationPriceDataError(
            'Unsupported destination-price schema'
        )

    defaults = data.get('default')
    if not isinstance(defaults, dict):
        raise DestinationPriceDataError(
            'Destination-price defaults are required'
        )
    _validate_accommodation(
        defaults.get('accommodation'),
        'default.accommodation'
    )
    _validate_food(defaults.get('food'), 'default.food')
    _validate_attractions(
        defaults.get('attractions'),
        'default'
    )
    if defaults.get('local_transport') is not None and not isinstance(
        defaults.get('local_transport'), dict
    ):
        raise DestinationPriceDataError(
            'default.local_transport must be an object or null'
        )

    destinations = data.get('destinations')
    if not isinstance(destinations, list):
        raise DestinationPriceDataError(
            'destinations must be an array'
        )

    seen_names = set()
    seen_aliases = {}
    for index, destination in enumerate(destinations):
        label = f'destinations[{index}]'
        if not isinstance(destination, dict) or not isinstance(
            destination.get('name'), str
        ):
            raise DestinationPriceDataError(
                f'{label}: a destination name is required'
            )
        aliases = destination.get('aliases', [])
        if not isinstance(aliases, list) or not all(
            isinstance(alias, str) for alias in aliases
        ):
            raise DestinationPriceDataError(
                f'{label}: aliases must be strings'
            )

        canonical_key = _normalize_text(destination['name'])
        if not canonical_key or canonical_key in seen_names:
            raise DestinationPriceDataError(
                f'{label}: duplicate or empty destination name'
            )
        seen_names.add(canonical_key)

        for alias in [destination['name'], *aliases]:
            alias_key = _normalize_text(alias)
            existing_name = seen_aliases.get(alias_key)
            if existing_name is not None and existing_name != canonical_key:
                raise DestinationPriceDataError(
                    f'{label}: alias conflicts with {existing_name}'
                )
            seen_aliases[alias_key] = canonical_key

        _validate_accommodation(
            destination.get('accommodation'),
            f'{label}.accommodation'
        )
        _validate_food(
            destination.get('food'),
            f'{label}.food'
        )
        _validate_attractions(
            destination.get('attractions'),
            label
        )
        if destination.get('local_transport') is not None and not isinstance(
            destination.get('local_transport'), dict
        ):
            raise DestinationPriceDataError(
                f'{label}.local_transport must be an object or null'
            )

    return data


def load_destination_price_data(path=None):
    """Load and validate a catalogue; raises a descriptive error on failure."""
    return _load_catalogue(str(Path(path or DATA_PATH).resolve()))


def _destination_record(destination, data):
    key = _normalize_text(destination)
    if not key:
        return None

    alias_map = {}
    for record in data['destinations']:
        canonical = _normalize_text(record['name'])
        for alias in [record['name'], *record.get('aliases', [])]:
            alias_map[_normalize_text(alias)] = record

    return alias_map.get(key)


def normalize_destination(destination):
    """Resolve only exact canonical names or explicitly configured aliases."""
    key = _normalize_text(destination)
    if not key:
        return ''
    try:
        data = load_destination_price_data()
    except DestinationPriceDataError:
        return key

    record = _destination_record(destination, data)
    return record['name'] if record else key


def destination_from_text(value, fallback=None):
    """Find a configured destination by exact token-boundary alias match."""
    text = _normalize_text(value)
    if text:
        try:
            data = load_destination_price_data()
        except DestinationPriceDataError:
            data = None

        if data is not None:
            candidates = []
            for record in data['destinations']:
                for alias in [record['name'], *record.get('aliases', [])]:
                    alias_key = _normalize_text(alias)
                    if not alias_key:
                        continue
                    if re.search(
                        rf'(?<![a-z0-9]){re.escape(alias_key)}(?![a-z0-9])',
                        text
                    ):
                        candidates.append((len(alias_key), record['name']))
            if candidates:
                return max(candidates)[1]

    return normalize_destination(fallback) if fallback else ''


def _legacy_defaults():
    from .budget_service import PRICE_RANGES

    return {
        'accommodation': {
            'unit': 'VND/room/night',
            'capacity_per_room': 2,
            'prices': {
                level: PRICE_RANGES[level]['hotel']
                for level in PRICE_LEVELS
            },
            'source': 'Existing project internal estimate',
            'verified_on': None,
            'verification_status': 'unverified_estimate',
            'note': 'Khung dự toán nội bộ, chưa được xác minh theo giá thị trường.'
        },
        'food': {
            'unit_by_meal': {
                'breakfast': 'VND/person/meal',
                'lunch': 'VND/person/meal',
                'dinner': 'VND/person/meal',
                'snack': 'VND/person/day'
            },
            'prices': {
                meal: {
                    level: PRICE_RANGES[level][meal]
                    for level in PRICE_LEVELS
                }
                for meal in FOOD_TYPES
            },
            'source': 'Existing project internal estimate',
            'verified_on': None,
            'verification_status': 'unverified_estimate',
            'note': 'Khung dự toán nội bộ, chưa được xác minh theo giá thị trường.'
        },
        'local_transport': None,
        'attractions': []
    }


def get_destination_prices(destination):
    """Return local prices overlaid on general defaults and data warnings."""
    data_warning = None
    try:
        data = load_destination_price_data()
        defaults = data['default']
        record = _destination_record(destination, data)
    except DestinationPriceDataError as error:
        defaults = _legacy_defaults()
        record = None
        data_warning = (
            f'Không tải được dữ liệu giá theo điểm đến: {error}. '
            'Đang dùng khung dự toán chung của hệ thống.'
        )

    canonical_name = (
        record['name']
        if record
        else normalize_destination(destination)
    )
    if not record and not data_warning:
        data_warning = (
            f'Chưa có dữ liệu riêng cho {destination or "địa phương này"}; '
            'đang dùng khung giá tham khảo chung.'
        )

    return {
        'destination': canonical_name,
        'known_destination': record is not None,
        'uses_general_default': record is None,
        'has_local_accommodation': bool(
            record and record.get('accommodation')
        ),
        'has_local_food': bool(record and record.get('food')),
        'has_local_transport': bool(
            record and record.get('local_transport')
        ),
        'accommodation': (
            record.get('accommodation') if record else None
        ) or defaults.get('accommodation'),
        'food': (record.get('food') if record else None) or defaults.get('food'),
        'local_transport': (
            record.get('local_transport') if record else None
        ) or defaults.get('local_transport'),
        'attractions': (
            record.get('attractions') if record else None
        ) or defaults.get('attractions', []),
        'sightseeing_estimates': {
            **defaults.get('sightseeing_estimates', {}),
            **(record.get('sightseeing_estimates', {}) if record else {}),
        },
        'warning': data_warning
    }


def _price_quote(destination, record, level, unit, uses_general_default):
    prices = record.get('prices', {})
    return {
        'amount': prices.get(level),
        'level': level,
        'unit': unit or record.get('unit'),
        'destination': destination,
        'source': record.get('source'),
        'source_url': record.get('source_url'),
        'verified_on': record.get('verified_on'),
        'verification_status': record.get('verification_status'),
        'note': record.get('note'),
        'uses_general_default': uses_general_default
    }


def get_accommodation_price(destination, level):
    if level not in PRICE_LEVELS:
        raise ValueError('Muc chi tieu khong hop le')
    prices = get_destination_prices(destination)
    record = prices['accommodation']
    if record is None:
        return None
    uses_default = not prices['has_local_accommodation']
    quote = _price_quote(
        prices['destination'],
        record,
        level,
        'phòng/đêm',
        uses_default
    )
    quote['capacity_per_room'] = record.get('capacity_per_room', 2)
    if uses_default and not prices.get('warning'):
        quote['note'] = (
            'Địa phương chưa có giá lưu trú riêng; dùng khung dự toán '
            'chung chưa xác minh.'
        )
    elif prices.get('warning'):
        quote['note'] = prices['warning']
    return quote


def get_food_price(destination, meal, level):
    if meal not in FOOD_TYPES:
        raise ValueError('Loai bua an khong hop le')
    if level not in PRICE_LEVELS:
        raise ValueError('Muc chi tieu khong hop le')
    prices = get_destination_prices(destination)
    record = prices['food']
    if record is None:
        return None
    uses_default = not prices['has_local_food']
    quote = _price_quote(
        prices['destination'],
        {'prices': record.get('prices', {}).get(meal, {})},
        level,
        'người/ngày' if meal == 'snack' and record.get('unit_by_meal', {}).get(meal) == 'VND/person/day' else 'người/bữa',
        uses_default
    )
    quote['source'] = record.get('source')
    quote['verified_on'] = record.get('verified_on')
    quote['verification_status'] = record.get('verification_status')
    if prices.get('warning'):
        quote['note'] = prices['warning']
    elif uses_default:
        quote['note'] = (
            record.get('note')
            or 'Đang dùng khung dự toán chung chưa xác minh.'
        )
    else:
        quote['note'] = record.get('note')
    return quote


def get_attraction_price(
    destination,
    attraction,
    ticket_type=None,
    level='standard'
):
    if level not in PRICE_LEVELS:
        raise ValueError('Muc chi tieu khong hop le')
    prices = get_destination_prices(destination)
    target = _normalize_text(attraction)
    if not target:
        return None

    for record in prices['attractions']:
        names = [record['name'], *record.get('aliases', [])]
        if not any(_normalize_text(name) == target for name in names):
            continue
        if ticket_type and record.get('ticket_type') != ticket_type:
            continue
        return _price_quote(
            prices['destination'],
            record,
            level,
            record.get('unit'),
            False
        ) | {
            'ticket_type': record['ticket_type'],
            'prices': record['prices'],
            'verification_status': record.get('verification_status'),
            'note': record.get('note')
        }

    return None


def get_attraction_price_for_activity(
    destination,
    location,
    activity,
    level='standard',
    *,
    current=False,
):
    if level not in PRICE_LEVELS:
        raise ValueError('Muc chi tieu khong hop le')
    prices = get_destination_prices(destination)
    normalized_location = _normalize_text(location)
    location_name = _normalize_text(str(location or '').split(',', 1)[0])
    normalized_activity = _normalize_text(activity)

    for record in prices['attractions']:
        if current and record.get('current_tariff'):
            tariff = record['current_tariff']
            record = {**record, **tariff, 'aliases': [*record.get('aliases', []), *tariff.get('aliases', [])]}
        names = [record['name'], *record.get('aliases', [])]
        exact_name = bool({normalized_location, location_name} & {_normalize_text(name) for name in names})
        package = None
        if record.get('package_days'):
            groups = record['package_groups']
            group = 'overview' if exact_name else next((name for name, rule in groups.items()
                         if normalized_location in {_normalize_text(alias) for alias in rule['names']}), None)
            if group:
                package = {'id': record['name'], 'group': group, 'days': record['package_days'],
                           'limit': 1 if group == 'overview' else groups[group]['limit']}
        location_matches = any(
            re.search(
                rf'(?<![a-z0-9]){re.escape(_normalize_text(name))}(?![a-z0-9])',
                normalized_location
            )
            for name in names
        )
        keywords = [
            _normalize_text(keyword)
            for keyword in record.get('activity_keywords', [])
        ]
        activity_matches = any(
            keyword
            and re.search(
                rf'(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])',
                normalized_activity
            )
            for keyword in keywords
        )
        if package or (exact_name and record.get('match_place')) or (location_matches and activity_matches):
            return _price_quote(
                prices['destination'],
                record,
                level,
                record.get('unit'),
                False
            ) | {
                'ticket_type': record['ticket_type'],
                'prices': record['prices'],
                'verification_status': record.get('verification_status'),
                'note': record.get('note'),
                'attraction': record['name'],
                'fee_kind': record.get('fee_kind', 'required_service' if record['ticket_type'] == 'boat' else 'admission'),
                'capacity': record.get('capacity', 1),
                'services': record.get('services', []),
                **({'package': package} if package else {}),
            }

    return None


def get_sightseeing_charges(destination, location, activity, level, *, evidence=None, selected_services=()):
    """Resolve charges without treating a map coordinate or a draft price as fee evidence."""
    quote = get_attraction_price_for_activity(destination, location, activity, level, current=True)
    if quote:
        selected = {_normalize_text(name) for name in selected_services if _normalize_text(name)}
        services = []
        for service in quote['services']:
            matched = selected.intersection(_normalize_text(name) for name in [service['name'], *service.get('aliases', [])])
            if not service.get('required') and not matched:
                continue
            services.append(_price_quote(destination, {**service, 'prices': service.get('prices') or {}},
                                         level, service.get('unit'), False) | {
                'attraction': quote['attraction'], 'ticket_type': service['name'],
                'fee_kind': 'required_service' if service.get('required') else 'optional',
                'capacity': service.get('capacity', 1), 'includes_base': service.get('includes_base', False),
                'selected_services': sorted(matched),
            })
        return services if any(service['includes_base'] and service['amount'] is not None for service in services) else [quote, *services]

    tags = evidence or {}
    mapped_fee = _normalize_text(tags.get('fee')) if not tags.get('fee:conditional') else ''
    feature = tags.get('osm_feature_type') or tags.get('tourism')
    profile = get_destination_prices(destination)['sightseeing_estimates'].get(feature)
    if mapped_fee == 'no':
        return [{
            'destination': destination, 'attraction': location, 'ticket_type': 'admission', 'fee_kind': 'free',
            'amount': 0, 'capacity': 1, 'unit': 'người/lượt',
            'source': 'OpenStreetMap', 'verification_status': 'unverified_estimate',
            'note': 'Bản đồ ghi không thu phí vào cửa. Phí dịch vụ riêng cần kiểm tra tại điểm đến.',
        }]
    if mapped_fee == 'yes' and profile:
        return [_price_quote(destination, profile, level, profile.get('unit'), False) | {
            'attraction': location, 'ticket_type': 'admission', 'fee_kind': 'admission', 'capacity': 1,
        }]
    return [{
        'destination': destination, 'attraction': location, 'ticket_type': 'admission', 'capacity': 1,
        'amount': None, 'fee_kind': 'admission' if mapped_fee == 'yes' else 'unknown',
        'verification_status': 'unknown', 'note': 'Chưa có căn cứ xác định mức phí tham quan.',
    }]
