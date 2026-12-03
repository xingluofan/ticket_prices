"""Collect public flight-list responses from a normal, visible browser session."""
import json
import math
import re
import socket
import time
import threading
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, parse_qs, urlsplit

from common.city_code import all_cities
from common.database import save_flight_quotes
from common.query import COLLECTION_PROGRESS_PREFIX, COLLECTION_STOPPED_PREFIX, CollectionStopped, validate_concurrency

NAMES = {'feizhu': '飞猪', 'xiecheng': '携程', 'qunar': '去哪儿'}
CITY_CODES = {name: code for code, name in all_cities.items()}
ENDPOINTS = {'feizhu': '/searchow/search.htm', 'xiecheng': '/14488/flightListSearchForH5'}
CTRIP_WINDOWS = 6
CTRIP_LAUNCH_INTERVAL = 1
QUNAR_WINDOWS = 6
QUNAR_LAUNCH_INTERVAL = 1
# These captured interfaces are domestic flight lists, not the international/港澳台 interfaces.
NON_DOMESTIC = {'HKG', 'MFM', 'TPE', 'TSA', 'KHH', 'RMQ', 'TNN', 'TTT', 'HUN', 'KNH', 'MZG', 'MFK', 'CYI'}


class FlightDataError(ValueError):
    pass


class CollectionCancelled(Exception):
    """Another window has stopped this platform's collection."""


def access_state(status, body):
    """Distinguish a recoverable login/challenge from a rejected request."""
    if status == 429:
        raise CollectionStopped('平台返回 HTTP 429（请求频率受限），已停止采集；请稍后再试')
    if status == 403:
        raise CollectionStopped('平台返回 HTTP 403（拒绝访问），已停止采集')
    text = body[:8192].lower() if isinstance(body, str) else ''
    if 'whaleguard block' in text:
        raise CollectionStopped('平台返回 WhaleGuard 拦截，已停止采集')
    action = body.get('actionType') if isinstance(body, dict) else None
    if not action and text.lstrip().startswith('{'):
        try:
            action = json.loads(text).get('actionType') or json.loads(text).get('actiontype')
        except (ValueError, AttributeError):
            pass
    if status == 401 or action == 'login':
        return '登录'
    if 'punishpath' in text or action in ('captcha', 'verify'):
        return '人工验证'
    if status == 432:
        raise CollectionStopped('平台返回 HTTP 432，未提供明确的登录或验证指引，已停止采集')
    return None


def decode_response(body):
    if isinstance(body, dict):
        return body
    if isinstance(body, bytes):
        body = body.decode('utf-8')
    if not isinstance(body, str):
        raise FlightDataError('航班接口响应不是有效 JSON')
    try:
        return json.loads(body)
    except ValueError:
        # Parse JSONP as data; never execute a response as JavaScript.
        match = re.fullmatch(r'\s*[\w.$]+\s*\((.*)\)\s*;?\s*', body, re.S)
        if match:
            try:
                return json.loads(match[1])
            except ValueError:
                pass
    raise FlightDataError('航班接口未返回数据，可能需要在采集浏览器完成登录或验证')


def moment(value):
    if not isinstance(value, str):
        raise FlightDataError('缺少航段日期和时间')
    stamp = re.fullmatch(r'/Date\((-?\d+)([+-]\d{4})?\)/', value)
    if stamp:
        zone = datetime.strptime(stamp[2], '%z').tzinfo if stamp[2] else timezone.utc
        return datetime.fromtimestamp(int(stamp[1]) / 1000, zone).replace(tzinfo=None)
    try:
        # Domestic lists use local airport times (UTC+8); retain that display convention.
        return datetime.fromisoformat(value.replace('Z', '+00:00')).replace(tzinfo=None)
    except ValueError as error:
        raise FlightDataError('无法解析航段日期和时间') from error


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def normalize(price, segments, *, transfer_known=True, tax=None, price_basis='平台列表价'):
    if not numeric(price) or price <= 0 or not segments:
        raise FlightDataError('航班方案缺少有效价格或航段')
    for segment in segments:
        start, end = moment(segment['departure_time']), moment(segment['arrival_time'])
        if end <= start or not segment['flight_no'] or not segment['departure_airport'] or not segment['arrival_airport']:
            raise FlightDataError('航段时间或机场信息不完整')
        segment['departure_time'] = start.isoformat(' ', timespec='minutes')
        segment['arrival_time'] = end.isoformat(' ', timespec='minutes')
    connections = []
    for previous, following in zip(segments, segments[1:]):
        wait = int((moment(following['departure_time']) - moment(previous['arrival_time'])).total_seconds() / 60)
        if wait < 0:
            raise FlightDataError('中转航段时间顺序异常')
        connections.append({
            'city': previous.get('transfer_city') or previous['arrival_airport_name'],
            'arrival_airport': previous['arrival_airport'],
            'departure_airport': following['departure_airport'],
            'wait_minutes': wait,
            'overnight': previous['arrival_time'][:10] != following['departure_time'][:10],
        })
    stops = [s.get('stop_count') for s in segments]
    known = transfer_known and all(type(s) is int and s >= 0 for s in stops)
    flight_type = 'unknown' if not transfer_known else 'transfer' if connections else 'stopover' if any(type(s) is int and s > 0 for s in stops) else 'nonstop' if known else 'unknown'
    start, end = segments[0]['departure_time'], segments[-1]['arrival_time']
    return {
        'price': price, 'price_basis': price_basis, 'tax': tax,
        'flight_type': flight_type, 'segments': segments, 'connections': connections,
        'departure_time': start, 'arrival_time': end,
        'flight_numbers': ' / '.join(s['flight_no'] for s in segments),
        'transfer_cities': [c['city'] for c in connections],
        'transfer_count': len(connections) if transfer_known and (known or connections) else None,
        'max_wait_minutes': max((c['wait_minutes'] for c in connections), default=0) if transfer_known and (known or connections) else None,
        'overnight_transfer': any(c['overnight'] for c in connections) if transfer_known and (known or connections) else None,
        'duration_minutes': int((moment(end) - moment(start)).total_seconds() / 60),
        'collected_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }


def parse_feizhu(payload, day, depart_code, arrival_code):
    data = payload.get('data', {})
    if not isinstance(data, dict) or not isinstance(data.get('flight'), list):
        raise FlightDataError('飞猪没有返回有效航班列表')
    if (data.get('depCityCode'), data.get('arrCityCode')) != (depart_code, arrival_code):
        raise FlightDataError('飞猪响应航线与所选航线不一致')
    airports = data.get('airportMap', {})
    quotes = []
    for flight in data['flight']:
        raw_segments = [flight] + flight.get('transferFlight', [])
        if flight.get('isTransfer') and len(raw_segments) < 2:
            raise FlightDataError('飞猪中转方案缺少后续航段')
        if moment(flight.get('depTime')).date().isoformat() != day:
            continue
        segments = [{
            'flight_no': raw.get('flightNo'),
            'departure_time': raw.get('depTime'), 'arrival_time': raw.get('arrTime'),
            'departure_airport': raw.get('depAirport'), 'arrival_airport': raw.get('arrAirport'),
            'departure_airport_name': airports.get(raw.get('depAirport'), raw.get('depAirport')),
            'arrival_airport_name': airports.get(raw.get('arrAirport'), raw.get('arrAirport')),
            'departure_terminal': raw.get('depTerm', ''), 'arrival_terminal': raw.get('arrTerm', ''),
            'stop_count': raw.get('stop'),
        } for raw in raw_segments]
        for index, raw in enumerate(raw_segments[1:]):
            segments[index]['transfer_city'] = raw.get('totalInfo', {}).get('transferCity')
        taxes = [(r.get('buildPrice'), r.get('oilPrice')) for r in raw_segments]
        tax = sum(a + b for a, b in taxes) if all(numeric(a) and numeric(b) for a, b in taxes) else None
        quote = normalize(flight.get('cabin', {}).get('price'), segments, tax=tax, price_basis='不含税费')
        quotes.append(quote)
    return deduplicate(quotes)


def parse_ctrip(payload, day, depart_code, arrival_code):
    # Field paths follow the H5 list's own mutilstn / policyinfo renderer.
    if not isinstance(payload.get('fltitem'), list):
        raise FlightDataError('携程没有返回有效航班列表，可能需要登录或接口已调整')
    airports = {a['aport']: a.get('aportsname', a['aport']) for a in payload.get('acinfo', [])}
    cities = {a['city']: a.get('cityname', a['city']) for a in payload.get('ccinfo', [])}
    quotes = []
    for item in payload['fltitem']:
        raw_segments = item.get('mutilstn') or []
        if not raw_segments:
            raise FlightDataError('携程方案缺少航段')
        first, last = raw_segments[0], raw_segments[-1]
        if moment(first.get('dateinfo', {}).get('ddate')).date().isoformat() != day:
            continue  # The list can include explicit nearby-date recommendations.
        if first.get('dportinfo', {}).get('city') != depart_code or last.get('aportinfo', {}).get('city') != arrival_code:
            continue  # Do not save nearby-city recommendations under the requested route.
        segments = []
        for raw in raw_segments:
            dep, arr = raw.get('dportinfo', {}), raw.get('aportinfo', {})
            stops = raw.get('fsitem')
            segments.append({
                'flight_no': raw.get('basinfo', {}).get('flgno'),
                'departure_time': raw.get('dateinfo', {}).get('ddate'),
                'arrival_time': raw.get('dateinfo', {}).get('adate'),
                'departure_airport': dep.get('aport'), 'arrival_airport': arr.get('aport'),
                'departure_airport_name': airports.get(dep.get('aport'), dep.get('aport')),
                'arrival_airport_name': airports.get(arr.get('aport'), arr.get('aport')),
                'departure_terminal': dep.get('bsname', ''), 'arrival_terminal': arr.get('bsname', ''),
                'transfer_city': cities.get(arr.get('city'), arr.get('city')),
                'stop_count': len(stops) if isinstance(stops, list) else None,
                'stop_cities': [s.get('city', '') for s in stops or []],
            })
        prices = [p['tprice'] for p in item.get('policyinfo', []) if numeric(p.get('tprice')) and p['tprice'] > 0]
        if not prices:
            raise FlightDataError('携程方案缺少列表价格')
        # Special interline flags need additional parsing: never mislabel them as nonstop.
        known = not any((r.get('flagMap', 0) & 2097152) for r in raw_segments)
        quotes.append(normalize(min(prices), segments, transfer_known=known))
    return deduplicate(quotes)


def deduplicate(quotes):
    result = {}
    for quote in quotes:
        key = tuple((s['flight_no'], s['departure_time'], s['arrival_time'], s['departure_airport'], s['arrival_airport']) for s in quote['segments'])
        if key not in result or quote['price'] < result[key]['price']:
            result[key] = quote
    return list(result.values())


class BrowserFlights:
    def __init__(self, platform, stop_event=None):
        self.platform = platform
        self.browser = None
        self.tab = None
        self.verifications = 0
        self.stop_event = stop_event

    def check_cancelled(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise CollectionCancelled()

    def new_window(self):
        self.open()
        worker = type(self)(self.platform, self.stop_event)
        worker.browser = self.browser
        worker.tab = self.browser.new_tab(new_window=True)
        worker.tab.set.load_mode.none()
        return worker

    def open(self):
        if self.browser:
            return
        try:
            from DrissionPage import Chromium, ChromiumOptions
        except ImportError as error:
            raise CollectionStopped('航班方案采集需要安装依赖：python -m pip install DrissionPage') from error
        options = ChromiumOptions(read_file=False)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            options.set_local_port(sock.getsockname()[1])
        options.set_user_data_path(Path(__file__).resolve().parents[1] / 'logs' / 'browser' / self.platform)
        chrome = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
        if chrome.is_file():
            options.set_browser_path(str(chrome))
        options.set_argument('--window-size=1200,900')
        try:
            self.browser = Chromium(options)
            self.tab = self.browser.latest_tab
            self.tab.set.load_mode.none()
        except Exception as error:
            raise CollectionStopped('无法打开采集浏览器，请安装 Chrome，并关闭上次采集打开的窗口后重试') from error

    def fetch(self, depart_code, arrival_code, day):
        self.check_cancelled()
        if depart_code in NON_DOMESTIC or arrival_code in NON_DOMESTIC:
            raise FlightDataError('当前航班详情接口仅支持内地航线；港澳台请先使用低价日历，类型显示未知')
        self.open()
        if self.platform == 'feizhu':
            url = 'https://sjipiao.fliggy.com/homeow/trip_flight_search.htm?' + urlencode({
                'depCity': depart_code, 'arrCity': arrival_code, 'depDate': day, 'tripType': 0,
            })
        else:
            url = 'https://m.ctrip.com/html5/flight/taro/first?' + urlencode({
                'dcity': depart_code, 'acity': arrival_code, 'ddate': day, 'tripType': 'ONE_WAY',
            })
        # Also observe the main document: a blocked page may never call the list API.
        self.tab.listen.start(targets=[ENDPOINTS[self.platform], url.split('?')[0]])
        self.tab.get(url)
        deadline = time.monotonic() + 45
        prompted = False
        while time.monotonic() < deadline:
            self.check_cancelled()
            packet = self.tab.listen.wait(timeout=1, raise_err=False)
            if not packet:
                continue
            status = packet.response.status
            body = packet.response.body
            required = access_state(status, body)
            if required:
                if not prompted:
                    self.verifications += 1
                    if self.verifications > 1:
                        raise CollectionStopped('本次任务再次要求登录或验证，已停止该平台采集，避免继续触发限制')
                    print(f'{NAMES[self.platform]}需要{required}（HTTP {status}），请在打开的浏览器完成；最多等待 120 秒。', flush=True)
                    prompted = True
                    deadline = time.monotonic() + 120
                continue
            if packet.resourceType == 'Document':
                if status >= 400:
                    raise CollectionStopped(f'平台页面返回 HTTP {status}，已停止采集')
                continue
            if self.platform == 'feizhu':
                params = parse_qs(urlsplit(packet.url).query)
                if any(params.get(k, [None])[0] != v for k, v in [('depCity', depart_code), ('arrCity', arrival_code), ('depDate', day)]):
                    continue
            else:
                params = packet.request.postData
                if isinstance(params, str):
                    params = json.loads(params)
                search = (params or {}).get('searchitem', [{}])[0]
                if (search.get('dccode'), search.get('accode'), search.get('dtime')) != (depart_code, arrival_code, day):
                    continue
            if status != 200:
                raise FlightDataError(f'航班列表返回 HTTP {status}')
            payload = decode_response(body)
            parser = parse_feizhu if self.platform == 'feizhu' else parse_ctrip
            return parser(payload, day, depart_code, arrival_code)
        if prompted:
            raise CollectionStopped('登录或验证未完成，已停止该平台采集；已有数据保留')
        raise FlightDataError('等待航班列表超时，请查看平台页面是否需要登录或验证')

    def close(self):
        if self.browser:
            self.browser.quit()


def collect_details(platform, db_path, args):
    concurrency = getattr(args, 'concurrency', 1)
    try:
        validate_concurrency(concurrency)
    except ValueError as error:
        print(f'{COLLECTION_STOPPED_PREFIX}{error}')
        return 1
    if not args.start_date or not args.end_date:
        print(f'{COLLECTION_STOPPED_PREFIX}航班方案采集需要起止日期')
        return 1
    if platform == 'xiecheng':
        return collect_ctrip_parallel(db_path, args)
    if platform == 'qunar':
        from common.qunar import QunarFlights
        return collect_parallel(platform, db_path, args, QunarFlights, min(QUNAR_WINDOWS, concurrency), QUNAR_LAUNCH_INTERVAL)
    days = (date.fromisoformat(args.end_date) - date.fromisoformat(args.start_date)).days + 1
    counts = dict(total=len(args.routes) * days, updated=0, empty=0, failed=0, skipped=0, quotes=0)
    browser = BrowserFlights(platform)
    stopped = None
    consecutive_failures = 0
    processed = 0
    try:
        for depart, arrival in args.routes:
            for offset in range(days):
                if processed:
                    time.sleep(5)
                processed += 1
                day = (date.fromisoformat(args.start_date) + timedelta(days=offset)).isoformat()
                print(f'查询{NAMES[platform]} {depart} → {arrival} {day} 航班方案', flush=True)
                started = time.monotonic()
                try:
                    quotes = browser.fetch(CITY_CODES[depart], CITY_CODES[arrival], day)
                    save_flight_quotes(db_path, depart, arrival, day, NAMES[platform], quotes)
                    counts['updated' if quotes else 'empty'] += 1
                    counts['quotes'] += len(quotes)
                    consecutive_failures = 0
                    print(f'{day} 已保存 {len(quotes)} 个航班方案，耗时 {time.monotonic() - started:.1f} 秒', flush=True)
                except CollectionStopped as error:
                    counts['failed'] += 1
                    stopped = str(error)
                    counts['skipped'] = counts['total'] - sum(counts[k] for k in ('updated', 'empty', 'failed'))
                except (FlightDataError, KeyError, TypeError, ValueError) as error:
                    counts['failed'] += 1
                    consecutive_failures += 1
                    print(f'{day} 采集失败：{error}；保留已有数据', flush=True)
                    if consecutive_failures >= 2:
                        stopped = '连续两项查询失败，已停止该平台采集，请检查页面和日志后再试'
                        counts['skipped'] = counts['total'] - sum(counts[k] for k in ('updated', 'empty', 'failed'))
                except Exception as error:
                    counts['failed'] += 1
                    stopped = f'浏览器或数据库异常（{type(error).__name__}），已停止采集'
                    counts['skipped'] = counts['total'] - sum(counts[k] for k in ('updated', 'empty', 'failed'))
                if args.progress_json:
                    print(COLLECTION_PROGRESS_PREFIX + json.dumps(counts), flush=True)
                if stopped:
                    break
            if stopped:
                break
    finally:
        browser.close()
    if stopped:
        print(COLLECTION_STOPPED_PREFIX + stopped, flush=True)
    if counts['failed']:
        return 3 if counts['updated'] or counts['empty'] else 1
    return 0 if counts['updated'] else 4


def collect_ctrip_parallel(db_path, args):
    return collect_parallel('xiecheng', db_path, args, BrowserFlights, min(CTRIP_WINDOWS, getattr(args, 'concurrency', 1)), CTRIP_LAUNCH_INTERVAL)


def collect_parallel(platform, db_path, args, browser_class, max_windows, launch_interval):
    """Reuse independent windows and enforce a global query launch interval.

    Only the coordinator writes SQLite and emits progress. A denied request
    cancels the platform queue, including other windows waiting for a response.
    """
    name = NAMES[platform]
    first = date.fromisoformat(args.start_date)
    days = (date.fromisoformat(args.end_date) - first).days + 1
    tasks = [(depart, arrival, (first + timedelta(days=offset)).isoformat())
             for depart, arrival in args.routes for offset in range(days)]
    counts = dict(total=len(tasks), updated=0, empty=0, failed=0, skipped=0, quotes=0)
    if not tasks:
        return 4
    stop_event = threading.Event()
    owner = browser_class(platform, stop_event)
    stopped = None
    consecutive_failures = 0
    completed_tasks = set()
    task_errors = {}

    def progress():
        if args.progress_json:
            print(COLLECTION_PROGRESS_PREFIX + json.dumps(counts), flush=True)

    def fetch(worker, task):
        try:
            return worker.fetch(CITY_CODES[task[0]], CITY_CODES[task[1]], task[2])
        except CollectionCancelled:
            raise
        except CollectionStopped:
            stop_event.set()
            raise
        except (FlightDataError, KeyError, TypeError, ValueError):
            raise
        except Exception:
            stop_event.set()
            raise

    try:
        owner.open()
        workers = [(1, owner)]
        for number in range(2, min(max_windows, len(tasks)) + 1):
            workers.append((number, owner.new_window()))
        print(f'{name}使用 {len(workers)} 个窗口并发，任务启动间隔 {launch_interval} 秒，共 {len(tasks)} 项', flush=True)
        pending = {}
        next_index = 0
        next_launch = 0
        with ThreadPoolExecutor(max_workers=len(workers), thread_name_prefix=platform) as pool:
            while pending or (next_index < len(tasks) and not stop_event.is_set()):
                if workers and next_index < len(tasks) and not stop_event.is_set() and time.monotonic() >= next_launch:
                    number, worker = workers.pop(0)
                    task = tasks[next_index]
                    next_index += 1
                    started = time.monotonic()
                    print(f'[窗口 {number}] 查询{name} {task[0]} → {task[1]} {task[2]} 航班方案', flush=True)
                    future = pool.submit(fetch, worker, task)
                    pending[future] = (number, worker, task, started)
                    next_launch = started + launch_interval
                timeout = None
                if workers and next_index < len(tasks) and not stop_event.is_set():
                    timeout = max(0, next_launch - time.monotonic())
                if not pending:
                    stop_event.wait(timeout or 0)
                    continue
                done, _ = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
                for future in done:
                    number, worker, task, started = pending.pop(future)
                    workers.append((number, worker))
                    try:
                        quotes = future.result()
                        save_flight_quotes(db_path, *task, name, quotes)
                        completed_tasks.add(task)
                        counts['updated' if quotes else 'empty'] += 1
                        counts['quotes'] += len(quotes)
                        consecutive_failures = 0
                        print(f'[窗口 {number}] {task[0]} → {task[1]} {task[2]} 已保存 {len(quotes)} 个方案，耗时 {time.monotonic() - started:.1f} 秒', flush=True)
                    except CollectionCancelled:
                        counts['skipped'] += 1
                    except CollectionStopped as error:
                        counts['failed'] += 1
                        task_errors[task] = str(error)
                        stopped = stopped or str(error)
                        stop_event.set()
                    except (FlightDataError, KeyError, TypeError, ValueError) as error:
                        counts['failed'] += 1
                        task_errors[task] = str(error)
                        consecutive_failures += 1
                        print(f'[窗口 {number}] {task[0]} → {task[1]} {task[2]} 采集失败：{error}；保留已有数据', flush=True)
                        if platform != 'qunar' and consecutive_failures >= 2:
                            stopped = stopped or f'连续两项查询失败，已停止{name}采集'
                            stop_event.set()
                    except Exception as error:
                        counts['failed'] += 1
                        task_errors[task] = f'浏览器或数据库异常（{type(error).__name__}）'
                        stopped = stopped or f'浏览器或数据库异常（{type(error).__name__}），已停止{name}采集'
                        stop_event.set()
                    progress()
    except Exception as error:
        stop_event.set()
        counts['failed'] += 1
        stopped = str(error) if isinstance(error, CollectionStopped) else f'无法启动{name}多窗口采集（{type(error).__name__}）'
    finally:
        try:
            owner.close()
        except Exception:
            print('采集窗口未能自动关闭，请手动关闭本次采集窗口', flush=True)
    counts['skipped'] = counts['total'] - sum(counts[k] for k in ('updated', 'empty', 'failed'))
    progress()
    incomplete = [
        {'platform': name, 'departcity': task[0], 'arrivalcity': task[1], 'date': task[2],
         'status': 'failed' if task in task_errors else 'skipped',
         'reason': task_errors.get(task, stopped or '任务未完成')}
        for task in tasks if task not in completed_tasks
    ]
    print(f'{name}采集汇总：共 {counts["total"]} 项，更新 {counts["updated"]} 项，无报价 {counts["empty"]} 项，失败 {counts["failed"]} 项，跳过 {counts["skipped"]} 项', flush=True)
    if incomplete:
        print(f'{name}未完成任务明细：', flush=True)
        for item in incomplete:
            label = '失败' if item['status'] == 'failed' else '跳过'
            print(f'[{label}] {item["departcity"]} → {item["arrivalcity"]} {item["date"]}：{item["reason"]}', flush=True)
        if args.progress_json:
            print('[FAILURES] ' + json.dumps(incomplete, ensure_ascii=False), flush=True)
    if stopped:
        print(COLLECTION_STOPPED_PREFIX + stopped, flush=True)
    if counts['failed']:
        return 3 if counts['updated'] or counts['empty'] else 1
    return 0 if counts['updated'] else 4
