"""Sequential API acceptance run. Requires isolated vn34 / vn34_live on port 33847."""
import argparse
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
import uvicorn

OUT = Path(__file__).parent / '__pycache__' / 'vn34'
# Code, province, destination, origin, days, interest. Codes follow QĐ 19/2025.
CASES = """01|Hà Nội|Hà Nội|Ninh Bình|3|Văn hóa
04|Cao Bằng|Cao Bằng|Hà Nội|4|Thiên nhiên
08|Tuyên Quang|Tuyên Quang|Hà Nội|3|Văn hóa
11|Điện Biên|Điện Biên|Hà Nội|5|Lịch sử
12|Lai Châu|Lai Châu|Sa Pa|4|Thiên nhiên
14|Sơn La|Sơn La|Hà Nội|4|Thiên nhiên
15|Lào Cai|Sa Pa|Hà Nội|4|Nghỉ dưỡng
19|Thái Nguyên|Thái Nguyên|Hà Nội|3|Thiên nhiên
20|Lạng Sơn|Lạng Sơn|Hà Nội|3|Văn hóa
22|Quảng Ninh|Hạ Long|Hà Nội|4|Biển
24|Bắc Ninh|Bắc Ninh|Hà Nội|3|Văn hóa
25|Phú Thọ|Phú Thọ|Hà Nội|3|Lịch sử
31|Hải Phòng|Hải Phòng|Hà Nội|3|Biển
33|Hưng Yên|Hưng Yên|Hà Nội|3|Văn hóa
37|Ninh Bình|Ninh Bình|Hà Nội|3|Thiên nhiên
38|Thanh Hóa|Thanh Hóa|Hà Nội|4|Biển
40|Nghệ An|Nghệ An|Ninh Bình|4|Lịch sử
42|Hà Tĩnh|Hà Tĩnh|Huế|4|Biển
44|Quảng Trị|Quảng Trị|Huế|3|Lịch sử
46|Huế|Huế|Đà Nẵng|3|Văn hóa
48|Đà Nẵng|Hội An|Đà Nẵng|5|Văn hóa
51|Quảng Ngãi|Quảng Ngãi|Đà Nẵng|3|Biển
52|Gia Lai|Quy Nhơn|Nha Trang|4|Biển
56|Khánh Hòa|Nha Trang|Đà Lạt|4|Nghỉ dưỡng
66|Đắk Lắk|Buôn Ma Thuột|Đà Lạt|4|Thiên nhiên
68|Lâm Đồng|Đà Lạt|TP.HCM|4|Nghỉ dưỡng
75|Đồng Nai|Đồng Nai|TP.HCM|3|Thiên nhiên
79|Hồ Chí Minh|TP.HCM|Cần Thơ|3|Đô thị
80|Tây Ninh|Tây Ninh|TP.HCM|3|Văn hóa
82|Đồng Tháp|Đồng Tháp|Cần Thơ|3|Thiên nhiên
86|Vĩnh Long|Trà Vinh|Cần Thơ|3|Văn hóa
91|An Giang|An Giang|Cần Thơ|4|Văn hóa
92|Cần Thơ|Cần Thơ|Trà Vinh|3|Đô thị
96|Cà Mau|Cà Mau|Cần Thơ|4|Thiên nhiên"""


def cases():
    for line in CASES.splitlines():
        code, province, dest, origin, days, interest = line.split('|')
        yield code, province, dict(destination=dest, departure=origin, days=int(days), people=2,
                                   budget=int(days)*3200000 + 1500000, transport='driving',
                                   preferences=[interest])


def configure(live):
    db = 'vn34_live' if live else 'vn34'
    os.environ.update(APP_ENV='test', DATABASE_URL=f'mysql+pymysql://root@127.0.0.1:33847/{db}',
                      MULTI_DAY_OPTIMIZATION='0', JWT_SECRET_KEY=secrets.token_hex(40))
    if not live:
        os.environ['GEMINI_API_KEY'] = ''
    from app.database import engine
    if (engine.url.host, engine.url.port, engine.url.database) != ('127.0.0.1', 33847, db):
        raise RuntimeError('Unexpected DB')
    with engine.connect() as c:
        if c.exec_driver_sql('select database(),@@port').one() != (db, 33847):
            raise RuntimeError('Isolation check failed')
    OUT.mkdir(parents=True, exist_ok=True)
    if not live and not (OUT/'snapshot.json').exists():
        with engine.connect() as connection:
            ids = list(connection.exec_driver_sql('SELECT id FROM verified_locations').scalars())
        (OUT/'snapshot.json').write_text(json.dumps(ids),'utf8')


def run(live, retry_skipped=False):
    configure(live)
    from app import main
    from app.services import multi_day as md, optimizer as opt
    from app.services.api_budget import current_budget
    if live and not os.getenv('GEMINI_API_KEY'):
        raise RuntimeError('Missing free-tier key')
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    url = 'http://127.0.0.1:%s/api/' % sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.app, log_level='error'))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    while not server.started and thread.is_alive():
        time.sleep(.05)
    assert requests.get(url+'health', timeout=5).ok
    original, choose = requests.Session.request, md.choose_plan
    counters, attempts, trace = Counter(), [], {}

    def observe(session, method, url, **kw):
        host = urlsplit(url).hostname
        if host == '127.0.0.1':
            return original(session, method, url, **kw)
        service = ('gemini' if host == 'generativelanguage.googleapis.com' else
                   'osrm' if 'osrm' in host else 'nominatim' if 'nominatim' in host else 'overpass')
        event = [service, 'simulated_timeout' if not live else 'connection_error']
        attempts.append(event)
        if not live:
            raise requests.Timeout()
        if service == 'gemini' and any(s == 'gemini' and v == 429 for s, v in attempts):
            event[1] = 'blocked'
            raise requests.ConnectionError()
        try:
            response = original(session, method, url, **kw)
            event[1] = response.status_code
            return response
        except requests.Timeout:
            event[1] = 'timeout'
            raise

    def compare(days, trip, notes, render, prepare, fixed):
        # The selected API mode runs normally. Record the exact baseline handed to search.
        def recording(rows, warnings, trial=False):
            plan = render(rows, warnings, trial)
            if not trial:
                trace['base'] = deepcopy(plan)
            else:
                counters['renders'] += 1
            return plan
        result = choose(days, trip, notes, recording, prepare, fixed)
        trace['budget'] = dict(current_budget().calls)
        return result

    def counted(func):
        def call(*args, **kwargs):
            counters[func.__name__] += 1
            return func(*args, **kwargs)
        return call

    try:
        with patch.object(requests.Session, 'request', observe), patch.object(md, 'choose_plan', compare), \
                patch.object(opt, 'nearest_neighbor', counted(opt.nearest_neighbor)), \
                patch.object(opt, 'two_opt', counted(opt.two_opt)):
            for code, province, body in cases():
                prior = OUT/('live'+code+'.json')
                if retry_skipped:
                    if not live or not prior.exists():
                        continue
                    first = json.loads(prior.read_text('utf8'))
                    if any(s=='gemini' for s,v in first['calls']):
                        continue
                    time.sleep(6)
                for flag in ([1] if live else [0, 1]):
                    os.environ['MULTI_DAY_OPTIMIZATION'] = str(flag)
                    trace.clear()
                    attempts.clear()
                    counters.clear()
                    start = time.perf_counter()
                    r = requests.post(url+'itineraries/generate', json=body, timeout=100)
                    elapsed = round(1000*(time.perf_counter()-start), 2)
                    result = r.json() if r.status_code == 200 else {}
                    row = dict(code=code, province=province, payload=body, flag=flag, status=r.status_code,
                               result=result, ms=elapsed, calls=attempts, counters=counters, **trace)
                    name = ('live' if live else 'off'+str(flag)) + code
                    if retry_skipped:
                        row['prior'] = {k:first[k] for k in ('calls','status','ms')}
                    (OUT/(name+'.json')).write_text(json.dumps(row, ensure_ascii=False, default=str), 'utf8')
                    print(name, r.status_code, result.get('mode'), elapsed, attempts, flush=True)
                    if live and any(s == 'gemini' and v in (401,403,429,'connection_error') for s,v in attempts):
                        return
                if live:
                    time.sleep(2)
    finally:
        server.should_exit = True
        thread.join(5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live-free-tier', action='store_true')
    parser.add_argument('--retry-skipped', action='store_true')
    args = parser.parse_args()
    run(args.live_free_tier, args.retry_skipped)
