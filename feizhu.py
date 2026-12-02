import argparse
import random
import time
from datetime import date

import requests

from XC_spider import get_feizhu_calendar_detail, get_feizhu_calendar_detail_with_cookie
from common.city_code import name_code
from common.database import LiteDb, save_prices
from common.query import calendar_arguments, date_in_range, query_routes

DB_PATH = 'feizhu_info.sqlite'
COOKIE_HEADER = None


def get_flight(departcity, arrivalcity, start_date=None, end_date=None) -> int | None:
    depart_code = name_code(name=departcity)
    arrival_code = name_code(name=arrivalcity)
    route = f'{departcity} → {arrivalcity}'
    print(f'查询飞猪 {route}')
    days = 90
    if start_date and end_date:
        days = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days + 1
    try:
        if COOKIE_HEADER:
            response = get_feizhu_calendar_detail_with_cookie(
                depart_code, arrival_code, COOKIE_HEADER, start_date, days=days
            )
        else:
            response = get_feizhu_calendar_detail(depart_code, arrival_code, start_date, days=days)
    except requests.RequestException as error:
        print(f'{route} 查询失败：{type(error).__name__}')
        return None

    data = response.get('data') if isinstance(response, dict) else None
    flights = data.get('ow') if isinstance(data, dict) else None
    if not isinstance(flights, list):
        print(f'{route} 未取得飞猪票价日历')
        return None

    prices = {}
    for flight in flights:
        if not isinstance(flight, dict):
            continue
        flight_date, price = flight.get('depDate'), flight.get('price')
        if date_in_range(flight_date, start_date, end_date) and isinstance(price, (int, float)) and price > 0:
            prices[flight_date] = price

    if not prices:
        print(f'{route} 未查到符合日期条件的报价')
        time.sleep(random.uniform(0.1, 1.5))
        return 0

    rows = [(departcity, arrivalcity, date, price, '飞猪') for date, price in prices.items()]
    save_prices(DB_PATH, rows)
    print(f'{route} 已保存 {len(rows)} 条飞猪报价')
    time.sleep(random.uniform(0.1, 1.5))
    return len(rows)


def querry_low_price():
    db = LiteDb()
    db.openDb(DB_PATH)
    try:
        return db.executeSql('SELECT * FROM air_info WHERE price = (SELECT MIN(price) FROM air_info)')
    finally:
        db.closeDb()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cookie', type=str)
    args = calendar_arguments(parser)
    COOKIE_HEADER = args.cookie
    if args.mode == 'details':
        from common.flight_details import collect_details
        raise SystemExit(collect_details('feizhu', DB_PATH, args))
    raise SystemExit(query_routes('飞猪', get_flight, args))
