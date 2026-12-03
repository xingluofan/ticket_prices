import json
from datetime import date
from itertools import product

from common import city_code

COLLECTION_STOPPED_PREFIX = '[STOPPED] '
COLLECTION_PROGRESS_PREFIX = '[PROGRESS] '


class CollectionStopped(Exception):
    pass


def validate_concurrency(value):
    if type(value) is not int or not 1 <= value <= 6:
        raise ValueError('并发窗口数必须是 1 到 6 的整数')


def validate_date_range(start, end):
    if start is None and end is None:
        return
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        raise ValueError('请选择有效的开始和结束日期') from None
    if (first.isoformat(), last.isoformat()) != (start, end) or first > last:
        raise ValueError('请选择有效的起止日期，结束日期不能早于开始日期')


def selected_routes(departures, arrivals):
    cities = city_code.all_cities
    for selection in (departures, arrivals):
        if not isinstance(selection, list) or not selection:
            raise ValueError('请分别选择出发城市和到达城市')
        if any(not isinstance(code, str) or code not in cities for code in selection):
            raise ValueError('请选择城市列表中的城市')

    routes = [
        (cities[depart], cities[arrival])
        for depart, arrival in product(dict.fromkeys(departures), dict.fromkeys(arrivals))
        if depart != arrival
    ]
    if not routes:
        raise ValueError('出发城市和到达城市至少要组成一条有效航线')
    return routes


def date_in_range(flight_date, start, end):
    return (
        isinstance(flight_date, str)
        and bool(flight_date)
        and (start is None or start <= flight_date)
        and (end is None or flight_date <= end)
    )


def calendar_arguments(parser, default_mode='calendar'):
    parser.add_argument('--cities', type=json.loads)
    parser.add_argument('--departures', type=json.loads)
    parser.add_argument('--arrivals', type=json.loads)
    parser.add_argument('--start-date')
    parser.add_argument('--end-date')
    parser.add_argument('--progress-json', action='store_true', help='输出结构化采集进度')
    parser.add_argument('--mode', choices=('calendar', 'details'), default=default_mode)
    parser.add_argument('--concurrency', type=int, choices=range(1, 7), default=1,
                        help='携程、去哪儿并发窗口数，默认 1，最多 6')
    args = parser.parse_args()

    try:
        validate_date_range(args.start_date, args.end_date)
        if args.departures is not None or args.arrivals is not None:
            if args.cities is not None:
                raise ValueError('--cities 不能与 --departures 或 --arrivals 同时使用')
            args.routes = selected_routes(args.departures, args.arrivals)
            city_code.city = city_code.all_cities
        else:
            if args.cities:
                city_code.city = args.cities
            args.routes = city_code.depart_arrival()
            if not args.routes:
                raise ValueError('至少选择两个城市')
    except ValueError as error:
        parser.error(str(error))
    city_code.city_value = list(city_code.city.items())
    return args


def query_routes(platform, get_flight, args):
    counts = {'total': len(args.routes), 'updated': 0, 'empty': 0, 'failed': 0, 'skipped': 0, 'quotes': 0}
    stopped = None
    for index, (depart, arrival) in enumerate(args.routes, start=1):
        try:
            written = get_flight(depart, arrival, args.start_date, args.end_date)
        except CollectionStopped as error:
            counts['failed'] += 1
            counts['skipped'] = counts['total'] - index
            stopped = f'{error}。已停止本次{platform}采集'
            if counts['skipped']:
                stopped += f'，跳过剩余 {counts["skipped"]} 条航线'
        else:
            if written is None:
                counts['failed'] += 1
            elif written == 0:
                counts['empty'] += 1
            else:
                counts['updated'] += 1
                counts['quotes'] += written
        if args.progress_json:
            print(f'{COLLECTION_PROGRESS_PREFIX}{json.dumps(counts)}', flush=True)
        if stopped:
            break

    updated, empty, failed = counts['updated'], counts['empty'], counts['failed']
    print(f'{platform}共查询 {updated + empty + failed} 条航线，更新 {updated} 条，无报价 {empty} 条，失败 {failed} 条')
    if stopped:
        print(f'{COLLECTION_STOPPED_PREFIX}{stopped}。')
    if failed:
        return 3 if updated or empty else 1
    return 0 if updated else 4
