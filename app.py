from flask import Flask, jsonify, send_file, request, Response, stream_with_context
import sqlite3
import os
import subprocess
import sys
import json
from pathlib import Path
import common.city_code
from common.database import cleanup_prices, price_date_range
from common.query import COLLECTION_STOPPED_PREFIX, selected_routes, validate_date_range, validate_concurrency

app = Flask(__name__)
BASE_DIR = Path(__file__).resolve().parent
PLATFORMS = ('feizhu', 'xiecheng', 'qunar')

def get_db_data(db_path):
    if not os.path.exists(db_path):
        return []
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='air_info'")
        if not cursor.fetchone():
            conn.close()
            return []
        cursor.execute('SELECT * FROM air_info')
        rows = cursor.fetchall()
        conn.close()
        data = []
        for row in rows:
            try:
                detail = json.loads(row['details']) if 'details' in row.keys() and row['details'] else {}
            except (ValueError, TypeError):
                detail = {}
            if not isinstance(detail, dict):
                detail = {}
            data.append({
                **detail,
                "source": "details" if detail else "calendar",
                "flight_type": detail.get('flight_type', 'unknown'),
                "departcity": row["departcity"],
                "arrivalcity": row["arrivalcity"],
                "date": row["date"],
                "price": row["price"],
                "platform": row["platform"]
            })
        return data
    except Exception as e:
        print(f"Error reading {db_path}: {e}")
        return []

@app.route('/')
@app.route('/collect', strict_slashes=False)
def index():
    return send_file(BASE_DIR / 'index.html')

@app.route('/api/cities')
def get_cities():
    return jsonify(common.city_code.all_cities)


@app.get('/api/city-groups')
def get_city_groups():
    return jsonify(common.city_code.grouped_cities())


def cleanup_db_paths(platform):
    if platform == 'all':
        return [BASE_DIR / f'{key}_info.sqlite' for key in PLATFORMS]
    if platform in PLATFORMS:
        return [BASE_DIR / f'{platform}_info.sqlite']
    raise ValueError('请选择要清理的数据平台')


@app.get('/api/cleanup/date-range')
def cleanup_date_range():
    try:
        db_paths = cleanup_db_paths(request.args.get('platform', 'all'))
        start_date, end_date = price_date_range(db_paths)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except sqlite3.Error:
        app.logger.exception('Unable to read the locally stored price date range')
        return jsonify({"error": "无法读取本地报价日期范围，请稍后重试"}), 503
    return jsonify({"start_date": start_date, "end_date": end_date})


@app.post('/api/cleanup/preview')
@app.post('/api/cleanup')
def cleanup():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求必须是 JSON 对象"}), 400

    try:
        db_paths = cleanup_db_paths(data.get('platform'))
        before = data.get('before')
        start_date, end_date = data.get('start_date'), data.get('end_date')
        if before is not None:
            if start_date is not None or end_date is not None:
                raise ValueError('请指定一种清理日期范围')
            validate_date_range(before, before)
        else:
            if start_date is None or end_date is None:
                raise ValueError('请选择清理的起止日期')
            validate_date_range(start_date, end_date)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    expected_count = None
    if request.path == '/api/cleanup':
        expected_count = data.get('expected_count')
        if type(expected_count) is not int or expected_count < 1:
            return jsonify({"error": "请先预览需要清理的记录"}), 400

    try:
        count, deleted = cleanup_prices(
            db_paths, before, expected_count, start_date=start_date, end_date=end_date
        )
    except sqlite3.Error:
        app.logger.exception('Unable to clean up locally stored prices')
        return jsonify({"error": "无法访问本地数据库，请稍后重试"}), 503

    if expected_count is None:
        return jsonify({"count": count})
    if not deleted:
        return jsonify({"error": "匹配的记录数已变化，请重新预览", "count": count}), 409
    return jsonify({"deleted": count})


@app.route('/api/run_script', methods=['POST'])
def run_script():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求必须是 JSON 对象"}), 400
    script_type = data.get('type')
    cities = data.get('cities')
    cookie = data.get('cookie')
    departures, arrivals = data.get('departures'), data.get('arrivals')
    start_date, end_date = data.get('start_date'), data.get('end_date')
    explicit_routes = 'departures' in data or 'arrivals' in data
    mode = data.get('mode', 'calendar')
    concurrency = data.get('concurrency', 1)
    if mode not in ('calendar', 'details'):
        return jsonify({"error": "不支持的采集方式"}), 400

    if script_type not in PLATFORMS:
        return jsonify({"error": "不支持的平台"}), 400
    if script_type == 'qunar' and mode != 'details':
        return jsonify({"error": "去哪儿目前仅支持航班方案采集，请切换采集方式"}), 400
    script_name = f'{script_type}.py'

    try:
        validate_concurrency(concurrency)
        validate_date_range(start_date, end_date)
        if mode == 'details' and (not explicit_routes or not start_date):
            raise ValueError('航班方案采集需要选择城市及起止日期')
        if explicit_routes:
            if cities is not None:
                raise ValueError('请直接指定出发城市和到达城市')
            selected_routes(departures, arrivals)
            if start_date is None:
                raise ValueError('请选择出发日期范围')
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    if cities is not None and (
        not isinstance(cities, dict)
        or len(cities) < 2
        or any(not isinstance(name, str) or not name for name in cities.values())
        or len(set(cities.values())) != len(cities)
    ):
        return jsonify({"error": "请至少选择两个不同的城市"}), 400
    if cookie is not None and not isinstance(cookie, str):
        return jsonify({"error": "Cookie 必须是字符串"}), 400

    def generate():
        cmd = [sys.executable, '-u', script_name, '--progress-json', '--mode', mode, '--concurrency', str(concurrency)]
        if explicit_routes:
            cmd.extend(['--departures', json.dumps(departures), '--arrivals', json.dumps(arrivals)])
        elif cities is not None:
            cmd.extend(['--cities', json.dumps(cities)])
        if start_date is not None:
            cmd.extend(['--start-date', start_date, '--end-date', end_date])
        if cookie and script_type == 'feizhu':
            cmd.append(f'--cookie={cookie}')

        stop_reason = None
        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=BASE_DIR,
            bufsize=1
        ) as process:
            for line in process.stdout:
                line = line.rstrip()
                if line.startswith(COLLECTION_STOPPED_PREFIX):
                    stop_reason = line.removeprefix(COLLECTION_STOPPED_PREFIX)
                else:
                    yield f"data: {line}\n\n"

            process.wait()
        if process.returncode == 0:
            yield "data: [DONE]\n\n"
        elif process.returncode == 3:
            message = stop_reason or "部分航线采集失败，详情见采集日志。"
            yield f"data: [PARTIAL] {message}\n\n"
        elif process.returncode == 4:
            yield "data: [EMPTY] 所选日期内没有采集到新报价。\n\n"
        else:
            message = stop_reason or "采集失败，详情见采集日志。"
            yield f"data: [ERROR] {message}\n\n"

    return Response(stream_with_context(generate()), mimetype='text/event-stream')

@app.route('/api/data')
def get_data():
    return jsonify([
        row for name in PLATFORMS for row in get_db_data(BASE_DIR / f'{name}_info.sqlite')
    ])

if __name__ == '__main__':
    print("Starting server at http://localhost:5001")
    app.run(port=5001)
