import contextlib
import copy
import io
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

import app
from common.database import save_flight_quotes
from common.flight_details import FlightDataError, collect_details
from common.query import CollectionStopped
from common.qunar import QunarFlights, parse_qunar

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/qunar_dom.json').read_text())


class QunarTests(unittest.TestCase):
    def parse(self, snapshot=None):
        return parse_qunar(snapshot or FIXTURE, '2027-01-28', 'CAN', 'HRB')

    def test_real_dom_types_and_partial_transfer_details(self):
        direct, stop, transfer = self.parse()
        self.assertEqual([q['flight_type'] for q in (direct, stop, transfer)], ['nonstop', 'stopover', 'transfer'])
        self.assertEqual(direct['price'], 4150)
        self.assertEqual(direct['departure_time'], '2027-01-28 07:45')
        self.assertEqual(direct['departure_airport_name'], '白云T2')
        self.assertEqual(stop['transfer_count'], 0)
        self.assertIsNone(stop['segments'][0]['stop_count'])
        self.assertEqual(transfer['flight_numbers'], '9C8679 / MU8007')
        self.assertEqual(transfer['transfer_cities'], ['石家庄'])
        self.assertEqual(transfer['arrival_time'], '2027-01-29 09:55')
        self.assertEqual(transfer['duration_minutes'], 855)
        self.assertEqual(transfer['transfer_count'], 1)
        self.assertIsNone(transfer['max_wait_minutes'])
        self.assertIsNone(transfer['overnight_transfer'])
        self.assertEqual(transfer['segments'], [])

    def test_rejects_stale_loading_empty_and_invalid_prices(self):
        for change in ({'url': FIXTURE['url'].replace('2027-01-28', '2027-01-29')}, {'loading': True}, {'rows': []}):
            with self.subTest(change=change), self.assertRaises(FlightDataError):
                self.parse({**FIXTURE, **change})
        for field, value in [('price',''), ('price','0'), ('price','1O00'), ('price_class','fontPrice'), ('cross_day','次日'), ('duration','1时')]:
            snapshot = copy.deepcopy(FIXTURE)
            snapshot['rows'][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(FlightDataError):
                self.parse(snapshot)

    def test_deduplicates_same_itinerary_but_preserves_distinct_transfers(self):
        snapshot = copy.deepcopy(FIXTURE)
        cheap = copy.deepcopy(snapshot['rows'][-1]); cheap['price'] = '1800'
        another = copy.deepcopy(cheap); another['airline'] = '春秋9C8679 东航MU8009'
        snapshot['rows'] += [cheap, another]
        quotes = self.parse(snapshot)
        self.assertEqual(len(quotes), 4)
        self.assertEqual(quotes[2]['price'], 1800)

    def test_browser_waits_for_stable_render_and_stops_on_denial(self):
        browser = QunarFlights('qunar')
        browser.open = Mock(); browser.tab = Mock()
        browser.tab.listen.wait.return_value = False
        browser.tab.run_js.side_effect = [{**FIXTURE, 'loading': True}, FIXTURE, FIXTURE]
        self.assertEqual(len(browser.fetch('CAN', 'HRB', '2027-01-28')), 3)
        self.assertEqual(browser.tab.run_js.call_count, 3)
        browser.tab.listen.wait.return_value = Namespace(response=Namespace(status=None, body=None))
        browser.tab.run_js.side_effect = [FIXTURE, FIXTURE]
        self.assertEqual(len(browser.fetch('CAN', 'HRB', '2027-01-28')), 3)
        browser.tab.listen.wait.return_value = Namespace(response=Namespace(status=403, body='forbidden'))
        with self.assertRaises(CollectionStopped):
            browser.fetch('CAN', 'HRB', '2027-01-28')

    def test_platform_storage_cleanup_and_failed_collection_preserves_data(self):
        args = Namespace(start_date='2027-01-28', end_date='2027-01-28', routes=[('广州','哈尔滨')], progress_json=True)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'qunar_info.sqlite'
            save_flight_quotes(path, '广州', '哈尔滨', '2027-01-28', '去哪儿', self.parse())
            with patch('common.qunar.QunarFlights') as factory, contextlib.redirect_stdout(io.StringIO()):
                factory.return_value.fetch.side_effect = FlightDataError('没有可确认的报价')
                self.assertEqual(collect_details('qunar', path, args), 1)
            self.assertEqual(len(app.get_db_data(path)), 3)
            self.assertEqual(app.get_db_data(path)[-1]['source'], 'details')
            with patch.object(app, 'BASE_DIR', Path(root)):
                self.assertIn(path, app.cleanup_db_paths('all'))
                self.assertEqual(app.cleanup_db_paths('qunar'), [path])
                response = app.app.test_client().get('/api/data')
                self.assertEqual(response.status_code, 200)
                self.assertEqual({row['platform'] for row in response.get_json()}, {'去哪儿'})

    def test_calendar_mode_rejected_before_launch(self):
        with patch.object(app.subprocess, 'Popen') as launch:
            response = app.app.test_client().post('/api/run_script', json={'type':'qunar', 'mode':'calendar'})
        self.assertEqual(response.status_code, 400)
        launch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
