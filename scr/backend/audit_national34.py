"""Audit stored test responses, never connect to the configured production DB."""
import csv
from collections import Counter
import json
from pathlib import Path
import subprocess
from validate_national34 import configure, cases, OUT

configure(False)
from app.database import engine
from app.services.location_service import resolve_location, resolve_legacy_province, normalize_name
from app.services.budget_service import calculate_reserve
from app.services.maps_service import valid_coordinates
from app.services.optimizer import km

ROOT = Path(__file__).resolve().parents[1]
read = lambda p: json.loads(Path(p).read_text('utf8'))
admin = read('app/data/administrative_locations.json')
refs = read('app/data/reference_places.json')
names = {code: province for code, province, _ in cases()}
assert len(names) == len(set(names.values())) == len(list(cases())) == 34
boundaries = read(OUT/'boundaries.json')['features']
assert {f['properties']['code']: normalize_name(f['properties']['name']) for f in boundaries} == {
    code: normalize_name(name) for code, name in names.items()}
for file in OUT.glob('*.geojson'):
    detailed = read(file)['features'][0]
    assert str(detailed['id']) == file.name[:2]
    next(f for f in boundaries if f['properties']['code']==file.name[:2])['geometry'] = detailed['geometry']


def province(label):
    return (resolve_location(label) or {}).get('current', '').replace('TP. ', '')


def contains(ring, x, y):
    odd = False
    for (a, b, *_), (c, d, *_) in zip(ring, ring[1:]):
        if (b > y) != (d > y) and x < a + (c-a)*(y-b)/(d-b):
            odd = not odd
    return odd


def inside(p, code):
    if not valid_coordinates(p):
        return False
    geo = next(f['geometry'] for f in boundaries if f['properties']['code'] == code)
    polygons = [geo['coordinates']] if geo['type'] == 'Polygon' else geo['coordinates']
    return any(contains(poly[0], p['lng'], p['lat']) and
               not any(contains(h, p['lng'], p['lat']) for h in poly[1:]) for poly in polygons)


def catalogue():
    with engine.connect() as c:
        rows = [dict(r) for r in c.exec_driver_sql(
            'select v.id,v.name,v.category,v.destination,v.latitude as lat,v.longitude as lng,'
            'v.source,c.source_object_id as map_id,c.verified_at from verified_locations v '
            'left join verified_location_checks c on c.location_id=v.id order by v.id').mappings()]
    # Restrict to the original export, before any test-created lookup entries.
    rows = [r for r in rows if r['id'] in read(OUT/'snapshot.json')]
    assert len(rows) == len(read(OUT/'snapshot.json'))
    for r in rows:
        r['evidence'] = bool(r['map_id'] and r['verified_at'])
    for r in refs:
        r['evidence'] = bool(r.get('checked_on') and r.get('source_url'))
    return rows


def aliases(r):
    result = {normalize_name(s) for s in [r['name'], *r.get('aliases', [])]}
    if 'khu sinh thai trang an ninh binh' in result:
        result.add('trang an')
    if 'vuon hoa thanh pho da lat' in result:
        result.add('vuon hoa da lat')
    return result


def same(a, b):
    if a.get('map_id') and a.get('map_id') == b.get('map_id'):
        return True
    if not aliases(a) & aliases(b):
        return False
    return not (valid_coordinates(a) and valid_coordinates(b)) or km(a, b) <= .3


def coverage():
    db = catalogue()
    print('snapshot', len(db), 'reference',len(refs))
    report = []
    points = {}
    problems = []
    duplicates = []
    for code, name, body in cases():
        assert province(body['destination']) == name
        sql, local = [[p for p in group if province(p['destination']) == name] for group in (db, refs)]
        sights = [p for p in sql+local if p['category']=='sightseeing']
        merged = []
        for p in sights:
            existing = next((q for q in merged if same(p,q)), None)
            if existing:
                duplicates.append([name,existing['name'],p['name']])
                existing['evidence'] |= p['evidence']
                existing['aliases'] = list(aliases(existing) | aliases(p))
                if not valid_coordinates(existing) and valid_coordinates(p):
                    existing.update(lat=p['lat'],lng=p['lng'])
            else:
                merged.append(dict(p))
        for p in sql+local:
            if valid_coordinates(p) and not inside(p,code):
                problems.append([name,p['category'],p['name'],p['lat'],p['lng']])
        points[code] = merged
        report.append([code,name,len(sql),len(local),sum(valid_coordinates(p) for p in sql+local),
                       sum(p['category']=='sightseeing' for p in sql),len(sights)-sum(p['category']=='sightseeing' for p in sql),
                       len(merged),sum(valid_coordinates(p) for p in merged),
                       sum(p['evidence'] and inside(p,code) for p in merged)])
    old = [r['name'] for r in admin['legacy'] if province(r['name']) != r['current'].replace('TP. ','')
           or (resolve_legacy_province(r['name']) or {}).get('current') != r['current']]
    current = [name for name in names.values() if province(name)!=name]
    formal = [s for code,name in names.items()
              for s in [('Thành phố ' if code in ('01','22','31','46','48','79','92') else 'Tỉnh ') + name]
              if province(s)!=name]
    unknown = [p['name'] for p in db+refs if province(p['destination']) not in names.values()]
    result = dict(report=report,old=old,current=current,formal=formal,unknown=unknown,
                  problems=problems,duplicates=duplicates)
    (OUT/'coverage.json').write_text(json.dumps(result,ensure_ascii=False),'utf8')
    print('coverage', [sum(c) for c in list(zip(*report))[2:]], 'issues',str(result)[-580:])
    return points


def sequence(b):
    return [[a['location'] for a in d['activities'] if a['category']=='sightseeing'] for d in b['days']]


def metrics(b):
    r = b['trip_route']['total']
    return [r['distance_km'],r['duration_minutes'],b['budget_summary']['estimated_total'],
            r['unknown_legs'],r['osrm_legs'],r['estimated_legs']]


def judge(code, row, points, ui):
    p = row['result']['itinerary']
    days, audit, route, s = p['days'],p['timing_validation'],p['trip_route'],p['budget_summary']
    acts = [a for d in days for a in d['activities']]
    sightings = [a for a in acts if a['category']=='sightseeing']
    unresolved = [a for a in sightings if not valid_coordinates(a) or not a.get('coordinate_source')]
    unique, verified, outside = set(),set(),set()
    evidence = {}
    for a in sightings:
        if a in unresolved:
            continue
        match = next((v for v in points if same(dict(a,name=a['location']),v)),None)
        key = normalize_name(match['name'] if match else a['location'])
        unique.add(key)
        evidence[key]=[a['location'],a['lat'],a['lng'],a.get('coordinate_source_url'),
                       a.get('location_id'),a.get('coordinate_source')]
        if not inside(a,code):
            outside.add(a['location'])
        elif (match and match['evidence'] and valid_coordinates(match) and km(a,match)<=.3) or (
                str(a.get('coordinate_source_url','')).startswith('https://www.openstreetmap.org/')
                and a['coordinate_source_url'].rstrip('/').split('/')[-1].isdigit()):
            verified.add(key)
    severe, gaps = [], []
    if len(days)!=row['payload']['days']:
        severe.append('thiếu ngày')
    if not unique:
        severe.append('không có điểm tham quan định vị được')
    elif len(outside)==len(unique):
        gaps.append('chưa xác nhận được điểm nằm trong tỉnh')
    for k in ('overlaps','insufficient_transfers','outside_opening_hours','outside_trip','duplicate_visits'):
        if audit.get(k):
            severe.append(k)
    if outside:
        gaps.append('ngoài đa giác cần xác minh '+', '.join(sorted(outside)))
    if unresolved:
        gaps.append('điểm chưa định vị '+str(len(unresolved)))
    if unique-verified:
        gaps.append('thiếu chứng cứ điểm '+str(len(unique-verified)))
    for k in ('missing_meals','missing_checkin','missing_checkout','duration_outliers','unknown_legs'):
        if audit.get(k):
            gaps.append(k+'='+str(audit[k]))
    for cat in ('food','accommodation'):
        if not any(a['category']==cat for a in acts) or any(
                a['category']==cat and not valid_coordinates(a) for a in acts):
            gaps.append('thiếu địa chỉ '+cat)
        outside_service = sorted({a['location'] for a in acts if a['category']==cat
                                  and valid_coordinates(a) and not inside(a, code)})
        if outside_service:
            gaps.append('kiểm tra địa giới '+cat+' '+', '.join(outside_service))
    if not all(any(a.get('is_overnight') or a.get('arrival_rest_minutes') for a in d['activities'])
               for d in days[:-1]):
        gaps.append('thiếu bằng chứng nghỉ đêm')
    if not any(d['timing']['rest_minutes'] for d in days):
        gaps.append('thiếu nghỉ')
    if any(not any(a['category']=='sightseeing' and valid_coordinates(a) for a in d['activities'])
           and not any(a.get('intercity_direction') for a in d['activities']) for d in days):
        gaps.append('ngày nội vùng trống điểm')
    directions = [a.get('intercity_direction') for a in acts if a.get('intercity_direction')]
    if directions != ['outbound','return'] or not days[0]['activities'] or not days[-1]['activities'] or (
            days[0]['activities'][0].get('intercity_direction')!='outbound' or
            days[-1]['activities'][-1].get('intercity_direction')!='return'):
        gaps.append('cần kiểm tra đầu/cuối')
    if not ui['ok'] or ui['missing'] or ui['paths']!=len(route['legs']):
        gaps.append('bản đồ thiếu điểm/đường')
    total,budget = s['estimated_total'],s['budget']
    arithmetic = (sum(s['breakdown'].values())==s['subtotal']==sum(d['subtotal'] for d in s['daily_breakdown'])
                  and s['reserve_amount']==calculate_reserve(s['subtotal'],s['budget_level'])
                  and s['subtotal']+s['reserve_amount']==total==sum(d['estimated_total'] for d in s['daily_breakdown'])
                  and s['exceeded']==max(total-budget,0) and s['remaining']==max(budget-total,0)
                  and all(sum(d['breakdown'][k] for d in s['daily_breakdown'])==v for k,v in s['breakdown'].items())
                  and ui['budgetOK'] and (total<=budget or any('vượt ngân sách' in w for w in row['result']['warnings'])))
    if not arithmetic:
        severe.append('sai đối soát kinh phí')
    if not s['is_complete']:
        gaps.append('dự toán thiếu')
    if any(d['timing'].get('opening_hours_unverified') for d in days):
        gaps.append('giờ mở cửa chưa đủ')
    verdict = 'CHƯA ĐẠT' if severe else 'ĐẠT MỘT PHẦN' if gaps else 'ĐẠT'
    return dict(status=verdict,issues=' / '.join(severe+gaps),names=sorted(unique),verified=sorted(verified),
                visits=len(sightings),located_count=len(unique),verified_count=len(verified),
                unlocated_names=[a['location'] for a in unresolved],evidence=evidence,
                unresolved=len(unresolved),arithmetic=arithmetic,
                returned_days=len(days),rest_minutes=sum(d['timing']['rest_minutes'] for d in days),
                hotels=sum(bool(a.get('is_overnight')) for a in acts),
                meals=sum(a['category']=='food' for a in acts),directions=directions,
                actual_legs=len(route['legs']),outside=sorted(outside),
                unknown=s['unknown_cost_count'],complete=s['is_complete'],total=total,
                reserve=s['reserve_amount'],utilization=round(100*total/budget,2),exceeded=s['exceeded'],
                **s['breakdown'],**ui)


def dump_csv(file, records):
    fields = list(dict.fromkeys(k for r in records for k in r))
    with (ROOT/file).open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for record in records:
            writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v
                             for k,v in record.items()})


def compare(row, baseline):
    plan = row['result']['itinerary']
    before, after = sequence(baseline), sequence(plan)
    m0, m1 = metrics(baseline), metrics(plan)
    change = [sorted(d) for d in before] != [sorted(d) for d in after]
    same_items = Counter(sum(before,[])) == Counter(sum(after,[]))
    consistent = (same_items and baseline['intercity_timing']==plan['intercity_timing']
                  and baseline['timing_validation']==plan['timing_validation'])
    if change:
        assert consistent and m1[0]<m0[0] and m1[1]<m0[1] and m1[2]<=m0[2]
    values = dict(outcome='cải thiện' if change else 'giữ nguyên',consistent=consistent,
                  visits_before=before, visits_after=after)
    for label, data in [('before',m0),('after',m1)]:
        for key,value in zip(('km','minutes','vnd','unknown','osrm','estimated'),data):
            values[key+'_'+label]=value
    for key in ('before_order','after_order','applied','before_local_travel','local_travel'):
        values['daily_'+key]=[d['timing'][key] for d in plan['days']]
    return values


def export():
    points = coverage()
    subprocess.run(['node','national34_ui.mjs'],check=True)
    ui = read(OUT/'ui.json')
    records, comparisons = [],[]
    for series in ['off1','live']:
        for code, name, body in cases():
            key=series+code
            path=OUT/(key+'.json')
            head=dict(series='fallback' if series=='off1' else 'online',code=code,province=name)
            x=dict(head,**body)
            y=dict(head)
            records.append(x)
            comparisons.append(y)
            if not path.exists():
                x.update(status='CHƯA KIỂM THỬ',issues='chưa chạy')
                y.update(outcome='chưa chạy')
                continue
            row=read(path)
            assert row['payload']==body
            result=row['result']
            calls=row['calls']
            x.update(http=row['status'],mode=result.get('mode',''),ms=row['ms'],prior=row.get('prior'),
                     **{service:sum(s==service and v not in ('blocked','simulated_timeout') for s,v in calls)
                        for service in ('gemini','osrm','nominatim','overpass')},events=calls)
            y.update(http=row['status'],ms_on=row['ms'],mode=x['mode'],**row['counters'])
            if series=='off1':
                control=read(OUT/('off0'+code+'.json'))
                assert control['payload']==body and control['status']==row['status']
                y.update(ms_off=control['ms'],same_base=control.get('base')==row.get('base'),
                         calls_off=control['calls'],
                         nn_off=control['counters'].get('nearest_neighbor',0),
                         two_opt_off=control['counters'].get('two_opt',0))
                assert y['same_base']
            if not result:
                x.update(status='CHƯA ĐẠT',issues='HTTP '+str(row['status'])+
                         (' / no_destination_content' if series=='off1' else ' / không trả lịch'))
                y.update(outcome='không có lịch')
                continue
            x.update(judge(code,row,points[code],ui[key]))
            y.update(compare(row,row['base']))
            x.update(optimization=y['outcome'],api_quality=x['status'],
                     audit=result['itinerary']['timing_validation'])
            if not x['ok']:
                raise AssertionError('Map scope or marker mismatch '+key)
            if series=='live' and x['mode']!='ai':
                x.update(status='CHƯA ĐẠT',issues='trực tuyến chuyển sang dự phòng / '+x['issues'])
    dump_csv('NATIONAL_34_PROVINCES_TEST_RESULTS.csv',records)
    dump_csv('NATIONAL_OPTIMIZATION_COMPARISON.csv',comparisons)
    (OUT/'summary.json').write_text(json.dumps([records,comparisons],ensure_ascii=False),'utf8')
    print(Counter((r['series'],r['status']) for r in records))
    print(Counter((r['series'],r['outcome']) for r in comparisons))
    return records, comparisons


if __name__=='__main__':
    export()
