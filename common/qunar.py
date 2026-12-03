"""Read the public H5 list rendered by Qunar's own browser code.

No replay of signed requests: the browser performs the normal page search.
Transfer cards expose itinerary totals, not individual leg timings.
"""
import re
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

from common.city_code import all_cities
from common.flight_details import BrowserFlights, FlightDataError, NON_DOMESTIC, access_state
from common.query import CollectionStopped

LIST_URL = 'https://touch.qunar.com/ncs/page/flightlist'
LIST_API = '/flight/api/touchInnerList'
SNAPSHOT_JS = r"""(() => {
    const text = (node, selector) => node.querySelector(selector)?.textContent?.trim() || '';
    const visible = node => !!node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden';
    return {
        url: location.href,
        body: document.body?.innerText.slice(0, 4000) || '',
        loading: [...document.querySelectorAll('.loading')].some(visible),
        rows: [...document.querySelectorAll('.list-row.item')].filter(visible).map(row => ({
            departure_time: text(row, '.from-time'), arrival_time: text(row, '.to-time'),
            departure_airport: text(row, '.from-place'), arrival_airport: text(row, '.to-place'),
            duration: text(row, '.howlong .time'), cross_day: text(row, '.add-day'),
            transfer_label: text(row, '.plane-info-icon'), transfer_city: text(row, '.stop-city'),
            airline: text(row, '.company-info'), price: text(row, '.price-info span:last-child'),
            price_class: row.querySelector('.price-info span:last-child')?.className || ''
        }))
    };
})()"""


def matches_search(snapshot, day, depart_code, arrival_code):
    url = urlsplit(snapshot.get('url', ''))
    params = parse_qs(url.query)
    return (url.hostname == 'touch.qunar.com' and url.path == '/ncs/page/flightlist'
            and all(params.get(key) == [value] for key, value in (
                ('depCity', all_cities[depart_code]), ('arrCity', all_cities[arrival_code]), ('goDate', day))))


def parse_qunar(snapshot, day, depart_code, arrival_code):
    if not matches_search(snapshot, day, depart_code, arrival_code):
        raise FlightDataError('去哪儿页面航线或日期与当前任务不一致')
    if snapshot.get('loading') or not snapshot.get('rows'):
        raise FlightDataError('去哪儿列表尚未加载或没有可确认的报价；保留已有数据')
    quotes = {}
    for row in snapshot['rows']:
        price = row.get('price', '')
        if row.get('price_class') or not re.fullmatch(r'\d+(?:\.\d{1,2})?', price) or float(price) <= 0:
            raise FlightDataError('去哪儿价格格式已变化，无法确认真实报价')
        flights = list(dict.fromkeys(re.findall(r'(?<![A-Z0-9])[A-Z0-9]{2}\d{3,4}(?!\d)', row.get('airline', ''))))
        if not flights or not row.get('departure_airport') or not row.get('arrival_airport'):
            raise FlightDataError('去哪儿列表缺少航班号或机场')
        cross = row.get('cross_day', '')
        if cross and not re.fullmatch(r'\+\d+天', cross):
            raise FlightDataError('去哪儿跨日标记无法识别')
        try:
            start = datetime.fromisoformat(day + ' ' + row['departure_time'])
            end = datetime.fromisoformat(day + ' ' + row['arrival_time']) + timedelta(days=int(cross[1:-1]) if cross else 0)
        except (ValueError, KeyError) as error:
            raise FlightDataError('去哪儿起降时间无法识别') from error
        elapsed = int((end - start).total_seconds() / 60)
        duration = re.fullmatch(r'(?:(\d+)(?:时|h))?(?:(\d+)(?:分|m))?', row.get('duration', ''))
        if elapsed <= 0 or not duration or not any(duration.groups()) or elapsed != int(duration[1] or 0) * 60 + int(duration[2] or 0):
            raise FlightDataError('去哪儿总时长与起降时间不一致')
        label, city = row.get('transfer_label', ''), row.get('transfer_city', '')
        flight_type = ('transfer' if label == '转' else 'stopover' if label == '停'
                       else 'nonstop' if not label and not city and len(flights) == 1 else 'unknown')
        single = flight_type in ('nonstop', 'stopover') and len(flights) == 1
        start, end = start.isoformat(' ', timespec='minutes'), end.isoformat(' ', timespec='minutes')
        segments = [{
            'flight_no': flights[0], 'departure_time': start, 'arrival_time': end,
            'departure_airport': None, 'arrival_airport': None,
            'departure_airport_name': row['departure_airport'], 'arrival_airport_name': row['arrival_airport'],
            'departure_terminal': '', 'arrival_terminal': '',
            # The stop badge confirms a stop, but does not disclose its count.
            'stop_count': 0 if flight_type == 'nonstop' else None,
        }] if single else []
        quote = {
            'price': float(price), 'price_basis': '平台列表价', 'tax': None,
            'flight_type': flight_type, 'flight_numbers': ' / '.join(flights),
            'departure_time': start, 'arrival_time': end,
            'departure_airport_name': row['departure_airport'], 'arrival_airport_name': row['arrival_airport'],
            'segments': segments, 'connections': [],
            'transfer_cities': [city] if flight_type == 'transfer' and city else [],
            'transfer_count': 0 if single else 1 if flight_type == 'transfer' and len(flights) == 2 and city else None,
            'max_wait_minutes': 0 if single else None, 'overnight_transfer': False if single else None,
            'duration_minutes': elapsed, 'collected_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'detail_note': ('去哪儿列表仅提供全程时间和中转城市，各航段时间、等待时长及是否过夜中转未知。'
                            if flight_type == 'transfer' else '去哪儿列表未提供经停地点和次数。' if flight_type == 'stopover'
                            else '去哪儿列表未提供可确认的航段类型。' if flight_type == 'unknown' else ''),
        }
        key = (tuple(flights), start, end, row['departure_airport'], row['arrival_airport'], label, city)
        if key not in quotes or quote['price'] < quotes[key]['price']:
            quotes[key] = quote
    return list(quotes.values())


class QunarFlights(BrowserFlights):
    def fetch(self, depart_code, arrival_code, day):
        from DrissionPage.errors import ContextLostError

        if depart_code in NON_DOMESTIC or arrival_code in NON_DOMESTIC:
            raise FlightDataError('去哪儿当前采集入口仅支持内地航线，暂不支持港澳台航线')
        self.check_cancelled()
        date.fromisoformat(day)
        self.open()
        url = LIST_URL + '?' + urlencode({
            'depCity': all_cities[depart_code], 'arrCity': all_cities[arrival_code], 'goDate': day,
            'from': 'touch_index_search', 'child': 0, 'baby': 0, 'cabinType': 0,
        })
        self.tab.listen.start(targets=[LIST_API, LIST_URL])
        self.tab.get(url)
        # Concurrent pages can finish rendering later even when their requests succeed.
        deadline, previous, prompted = time.monotonic() + 90, None, False
        while time.monotonic() < deadline:
            self.check_cancelled()
            packet = self.tab.listen.wait(timeout=1, raise_err=False)
            required = None
            # Cancelled/redirected browser requests can have no HTTP response.
            # Keep waiting for the rendered list instead of treating None as a status.
            if packet and isinstance(packet.response.status, int):
                status, body = packet.response.status, packet.response.body
                required = access_state(status, body)
                if not required and status >= 400:
                    raise FlightDataError(f'去哪儿页面或列表返回 HTTP {status}')
                if isinstance(body, dict) and body.get('ret') is False:
                    raise FlightDataError('去哪儿列表接口未返回成功结果；请查看采集浏览器')
            try:
                snapshot = self.tab.run_js('return ' + SNAPSHOT_JS)
            except ContextLostError:
                continue
            body_text = snapshot.get('body', '')
            if any(word in body_text for word in ('访问受限', '访问过于频繁', '请求过于频繁', '禁止访问')):
                raise CollectionStopped('去哪儿页面提示访问受限，已停止采集并保留已有数据')
            if not snapshot.get('rows') and any(word in body_text for word in ('请完成验证', '滑动验证', '拖动滑块')):
                required = '人工验证'
            if urlsplit(snapshot.get('url', '')).hostname in ('user.qunar.com', 'passport.qunar.com'):
                required = '登录'
            if required:
                previous = None
                if not prompted:
                    self.verifications += 1
                    if self.verifications > 1:
                        raise CollectionStopped('去哪儿再次要求登录或验证，已停止采集')
                    print(f'去哪儿需要{required}，请在采集浏览器手动完成；最多等待 120 秒。', flush=True)
                    prompted, deadline = True, time.monotonic() + 120
                continue
            if matches_search(snapshot, day, depart_code, arrival_code) and snapshot.get('rows') and not snapshot.get('loading'):
                # Two complete, identical rendered lists avoid storing a partially rendered batch.
                if previous == snapshot['rows']:
                    return parse_qunar(snapshot, day, depart_code, arrival_code)
                previous = snapshot['rows']
            else:
                previous = None
        if prompted:
            raise CollectionStopped('去哪儿登录或验证未完成，已停止采集')
        raise FlightDataError('去哪儿列表加载超时或未返回可确认的报价；保留已有数据')
