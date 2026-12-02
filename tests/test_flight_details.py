import contextlib
import copy
import io
import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch, Mock

import app
from common.database import cleanup_prices, price_date_range, save_prices, save_flight_quotes
from common.flight_details import parse_feizhu, parse_ctrip, decode_response, collect_details, FlightDataError, access_state, BrowserFlights
from common.query import CollectionStopped

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/feizhu_flights.json').read_text())


class FlightDetailsTests(unittest.TestCase):
    def test_rejections_stop_and_login_is_not_confused_with_ip_block(self):
        for status, body in [(403, ''), (429, ''), (432, 'whaleguard blockId: test'), (432, {})]:
            with self.subTest(status=status, body=body), self.assertRaises(CollectionStopped):
                access_state(status, body)
        self.assertEqual(access_state(432, {'actionType': 'login'}), '登录')
        self.assertEqual(access_state(432, '{"actionType":"login"}'), '登录')
        self.assertEqual(access_state(200, 'window.punishPath="example"'), '人工验证')
        self.assertIsNone(access_state(200, FIXTURE))

    def test_second_challenge_stops_before_next_navigation(self):
        url = 'https://sjipiao.fliggy.com/searchow/search.htm?depCity=CAN&arrCity=HRB&depDate=2027-01-28'
        challenge = Namespace(url=url, resourceType='Script', response=Namespace(status=200, body='window.punishPath="example"'))
        success = Namespace(url=url, resourceType='Script', response=Namespace(status=200, body=FIXTURE))
        browser = BrowserFlights('feizhu')
        browser.open = Mock()
        browser.tab = Mock()
        browser.tab.listen.wait.side_effect = [challenge, success, challenge]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(browser.fetch('CAN','HRB','2027-01-28')), 3)
            with self.assertRaises(CollectionStopped):
                browser.fetch('CAN','HRB','2027-01-28')
        self.assertEqual(browser.tab.get.call_count, 2)
        self.assertEqual(browser.tab.listen.wait.call_count, 3)

    def test_blocked_document_stops_even_without_list_request(self):
        browser = BrowserFlights('xiecheng')
        browser.open = Mock()
        browser.tab = Mock()
        browser.tab.listen.wait.return_value = Namespace(resourceType='Document', response=Namespace(status=432, body='whaleguard block'))
        with self.assertRaises(CollectionStopped):
            browser.fetch('CAN','HRB','2027-01-28')
        self.assertEqual(browser.tab.listen.wait.call_count, 1)

    def test_consecutive_failures_stop_the_queue(self):
        args = Namespace(start_date='2027-01-28',end_date='2027-01-30',routes=[('广州','哈尔滨')],progress_json=True)
        output = io.StringIO()
        with patch('common.flight_details.BrowserFlights') as browser, patch('common.flight_details.time.sleep') as sleep, contextlib.redirect_stdout(output):
            browser.return_value.fetch.side_effect = FlightDataError('等待航班列表超时')
            self.assertEqual(collect_details('feizhu', 'unused.sqlite', args), 1)
        self.assertEqual(browser.return_value.fetch.call_count, 2)
        sleep.assert_called_once_with(5)
        self.assertIn('"skipped": 1', output.getvalue())

    def quotes(self):
        return parse_feizhu(copy.deepcopy(FIXTURE), '2027-01-28', 'CAN', 'HRB')

    def test_real_response_distinguishes_nonstop_stopover_and_overnight_transfer(self):
        quotes = self.quotes()
        self.assertEqual([q['flight_type'] for q in quotes], ['nonstop', 'stopover', 'transfer'])
        transfer = quotes[2]
        self.assertEqual(transfer['transfer_cities'], ['石家庄'])
        self.assertEqual(transfer['max_wait_minutes'], 535)
        self.assertEqual(transfer['duration_minutes'], 855)
        self.assertTrue(transfer['overnight_transfer'])
        self.assertEqual(transfer['arrival_time'], '2027-01-29 09:55')
        self.assertEqual(transfer['tax'], 380)
        self.assertEqual(transfer['price'], 1990)
        self.assertEqual(quotes[1]['transfer_count'], 0)
        self.assertEqual(quotes[1]['segments'][0]['stop_count'], 1)

    def test_bad_response_never_becomes_nonstop_or_empty_snapshot(self):
        with self.assertRaises(FlightDataError):
            decode_response('<html>请登录</html>')
        self.assertEqual(decode_response('callback123({"data":{}});'), {'data': {}})
        with self.assertRaises(FlightDataError):
            parse_feizhu(FIXTURE, '2027-01-28', 'HKG', 'HRB')
        damaged = copy.deepcopy(FIXTURE)
        damaged['data']['flight'][2]['transferFlight'] = []
        with self.assertRaises(FlightDataError):
            parse_feizhu(damaged, '2027-01-28', 'CAN', 'HRB')
        missing_stop = copy.deepcopy(FIXTURE)
        del missing_stop['data']['flight'][0]['stop']
        quote = parse_feizhu(missing_stop, '2027-01-28', 'CAN', 'HRB')[0]
        self.assertEqual(quote['flight_type'], 'unknown')
        self.assertIsNone(quote['overnight_transfer'])

    def test_legacy_migration_refresh_calendar_and_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / 'test.sqlite'
            with sqlite3.connect(db) as conn:
                conn.execute('CREATE TABLE air_info (departcity TEXT, arrivalcity TEXT, date TEXT, price INT, platform TEXT)')
                conn.execute("INSERT INTO air_info VALUES ('广州','哈尔滨','2027-01-28',1990,'飞猪')")
            old = app.get_db_data(db)
            self.assertEqual(old[0]['flight_type'], 'unknown')
            save_flight_quotes(db, '广州', '哈尔滨', '2027-01-28', '飞猪', self.quotes())
            save_flight_quotes(db, '广州', '哈尔滨', '2027-01-28', '飞猪', self.quotes())
            save_prices(db, [('广州', '哈尔滨', '2027-01-28', 1980, '飞猪')])
            rows = app.get_db_data(db)
            self.assertEqual(len(rows), 4)
            self.assertEqual(sum(r['source'] == 'details' for r in rows), 3)
            self.assertEqual(price_date_range([db]), ('2027-01-28', '2027-01-28'))
            scope = {'start_date':'2027-01-28','end_date':'2027-01-28'}
            self.assertEqual(cleanup_prices([db], **scope), (4, False))
            self.assertEqual(cleanup_prices([db], expected_count=3, **scope), (4, False))
            self.assertEqual(len(app.get_db_data(db)), 4)
            self.assertEqual(cleanup_prices([db], expected_count=4, **scope), (4, True))
            self.assertEqual(app.get_db_data(db), [])

    def test_progress_counts_route_dates_and_stops_without_erasing_previous_data(self):
        args = Namespace(start_date='2027-01-28', end_date='2027-01-30', routes=[('广州','哈尔滨')], progress_json=True)
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / 'test.sqlite'
            output = io.StringIO()
            with patch('common.flight_details.BrowserFlights') as browser, patch('common.flight_details.time.sleep'), contextlib.redirect_stdout(output):
                browser.return_value.fetch.side_effect = [self.quotes(), CollectionStopped('需要登录')]
                code = collect_details('feizhu', db, args)
            self.assertEqual(code, 3)
            progress = [json.loads(line.removeprefix('[PROGRESS] ')) for line in output.getvalue().splitlines() if line.startswith('[PROGRESS] ')]
            self.assertEqual(progress[-1], {'total':3,'updated':1,'empty':0,'failed':1,'skipped':1,'quotes':3})
            self.assertEqual(len(app.get_db_data(db)), 3)

    def test_ctrip_renderer_contract_not_live_response(self):
        # Synthetic fixture based on the captured frontend's field access, NOT a successful live response.
        segment = {'basinfo':{'flgno':'TEST123'},'dportinfo':{'city':'CAN','aport':'CAN'},'aportinfo':{'city':'HRB','aport':'HRB'},'dateinfo':{'ddate':'2027-01-28 07:00','adate':'2027-01-28 11:00'},'fsitem':[]}
        data = {'fltitem':[{'mutilstn':[segment], 'policyinfo':[{'tprice':1000}]}]}
        q = parse_ctrip(data,'2027-01-28','CAN','HRB')[0]
        self.assertEqual(q['flight_type'],'nonstop')
        segment['flagMap'] = 2097152
        q = parse_ctrip(data,'2027-01-28','CAN','HRB')[0]
        self.assertEqual(q['flight_type'],'unknown')
        self.assertIsNone(q['transfer_count'])
        with self.assertRaises(FlightDataError):
            parse_ctrip({'actionType':'login'},'2027-01-28','CAN','HRB')

    def test_api_validates_collection_mode(self):
        client = app.app.test_client()
        self.assertEqual(client.post('/api/run_script',json={'type':'feizhu','mode':'bad'}).status_code,400)
        self.assertEqual(client.post('/api/run_script',json={'type':'feizhu','mode':'details'}).status_code,400)


if __name__ == '__main__':
    unittest.main()
