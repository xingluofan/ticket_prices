import argparse
import random
import time

import requests

from XC_spider import CalendarError, CtripHttpError, get_h5_calendar_detail
from common.city_code import name_code
from common.database import LiteDb, save_prices
from common.query import CollectionStopped, calendar_arguments, date_in_range, query_routes

DB_PATH = 'xiecheng_info.sqlite'


def get_flight(departcity, arrivalcity, start_date=None, end_date=None) -> int | None:
    depart_code = name_code(name=departcity)
    arrival_code = name_code(name=arrivalcity)
    route = f'{departcity} → {arrivalcity}'
    print(f'查询携程 {route}')
    try:
        response = get_h5_calendar_detail(depart_code, arrival_code, start_date)
    except (CalendarError, requests.RequestException) as error:
        if isinstance(error, CtripHttpError) and error.status_code in (401, 403, 429, 432):
            raise CollectionStopped(str(error)) from error
        reason = str(error) if isinstance(error, CalendarError) else type(error).__name__
        print(f'{route} 查询失败：{reason}')
        return None

    prices = response.get('data') if isinstance(response, dict) else None
    if not isinstance(prices, dict):
        print(f'{route} 未取得携程票价日历')
        return None

    rows = [
        (departcity, arrivalcity, date, price, '携程')
        for date, price in prices.items()
        if date_in_range(date, start_date, end_date) and isinstance(price, (int, float)) and price > 0
    ]
    if not rows:
        print(f'{route} 未查到符合日期条件的报价')
        time.sleep(random.uniform(0.1, 1.5))
        return 0

    save_prices(DB_PATH, rows)
    print(f'{route} 已保存 {len(rows)} 条携程报价')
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
    args = calendar_arguments(parser)
    if args.mode == 'details':
        from common.flight_details import collect_details
        raise SystemExit(collect_details('xiecheng', DB_PATH, args))
    raise SystemExit(query_routes('携程', get_flight, args))
