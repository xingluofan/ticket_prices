"""Collect Qunar's rendered H5 one-way flight offers."""
import argparse
from pathlib import Path

from common.flight_details import collect_details
from common.query import calendar_arguments


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='去哪儿 H5 单程航班方案采集')
    args = calendar_arguments(parser, default_mode='details')
    if args.mode != 'details':
        parser.error('去哪儿目前仅支持 --mode details，不支持低价日历')
    raise SystemExit(collect_details('qunar', Path(__file__).with_name('qunar_info.sqlite'), args))
