import contextlib
import io
import json
import threading
import time
import unittest
from argparse import Namespace
from unittest.mock import patch

from common.flight_details import collect_details, CollectionCancelled, CTRIP_WINDOWS, CTRIP_LAUNCH_INTERVAL
from common.query import CollectionStopped


class ParallelCollectionTests(unittest.TestCase):
    def args(self, days=3):
        return Namespace(start_date='2027-01-01', end_date=f'2027-01-{days:02}', routes=[('广州', '哈尔滨')], progress_json=True)

    def test_three_windows_start_one_second_apart_and_save_once(self):
        self.assertEqual(CTRIP_WINDOWS, 3)
        self.assertEqual(CTRIP_LAUNCH_INTERVAL, 1)
        started, finished, writes, workers = [], [], [], []
        lock = threading.Lock()
        state = {'active': 0, 'peak': 0, 'closed': 0}
        coordinator = threading.get_ident()

        class Browser:
            def __init__(self, platform, stop_event):
                self.stop_event = stop_event
                workers.append(self)
            def open(self):
                pass
            def new_window(self):
                return Browser('xiecheng', self.stop_event)
            def fetch(self, depart, arrival, day):
                with lock:
                    started.append((day, time.monotonic(), id(self)))
                    state['active'] += 1
                    state['peak'] = max(state['peak'], state['active'])
                # Three queries overlap and complete out of order.
                time.sleep(2.4 if day.endswith('01') else 1.3 if day.endswith('02') else .1)
                with lock:
                    state['active'] -= 1
                    finished.append(day)
                return [{'price': 100, 'test_day': day}]
            def close(self):
                state['closed'] += 1

        def save(path, depart, arrival, day, platform, quotes):
            self.assertEqual(threading.get_ident(), coordinator)
            self.assertEqual(quotes[0]['test_day'], day)
            writes.append(day)

        output = io.StringIO()
        with patch('common.flight_details.BrowserFlights', Browser), patch('common.flight_details.save_flight_quotes', side_effect=save), contextlib.redirect_stdout(output):
            result = collect_details('xiecheng', 'unused.sqlite', self.args())
        self.assertEqual(result, 0)
        self.assertEqual(len(workers), 3)
        self.assertEqual(state['peak'], 3)
        self.assertEqual(state['closed'], 1)
        self.assertEqual(len({w for _, _, w in started}), 3)
        self.assertEqual(len(set(writes)), 3)
        self.assertEqual(finished[0], '2027-01-03')
        for (_, first, _), (_, second, _) in zip(started, started[1:]):
            self.assertGreaterEqual(second - first, .95)
        progress = [json.loads(line[11:]) for line in output.getvalue().splitlines() if line.startswith('[PROGRESS] ')]
        self.assertEqual(progress[-1], {'total': 3, 'updated': 3, 'empty': 0, 'failed': 0, 'skipped': 0, 'quotes': 3})
        self.assertTrue(all(sum(p[k] for k in ('updated', 'empty', 'failed', 'skipped')) <= p['total'] for p in progress))

    def test_rejection_cancels_other_windows_and_pending_tasks(self):
        calls = []
        two_running = threading.Event()

        class Browser:
            def __init__(self, platform, stop_event):
                self.stop_event = stop_event
            def open(self):
                pass
            def new_window(self):
                return Browser('xiecheng', self.stop_event)
            def close(self):
                pass
            def fetch(self, depart, arrival, day):
                calls.append(day)
                if day.endswith('01'):
                    self.assert_running = two_running.wait(2)
                    raise CollectionStopped('HTTP 429')
                two_running.set()
                if self.stop_event.wait(2):
                    raise CollectionCancelled()
                raise AssertionError('Other window was not cancelled')

        output = io.StringIO()
        with patch('common.flight_details.BrowserFlights', Browser), patch('common.flight_details.save_flight_quotes') as save, contextlib.redirect_stdout(output):
            result = collect_details('xiecheng', 'unused.sqlite', self.args(6))
        self.assertEqual(result, 1)
        self.assertEqual(len(calls), 2)
        save.assert_not_called()
        progress = [json.loads(line[11:]) for line in output.getvalue().splitlines() if line.startswith('[PROGRESS] ')]
        self.assertEqual(progress[-1]['failed'], 1)
        self.assertEqual(progress[-1]['skipped'], 5)
        self.assertIn('[STOPPED] HTTP 429', output.getvalue())

    def test_fast_queries_reuse_windows_and_small_job_opens_only_one(self):
        from unittest.mock import Mock
        output = io.StringIO()
        with patch('common.flight_details.BrowserFlights') as cls, patch('common.flight_details.save_flight_quotes'), contextlib.redirect_stdout(output):
            cls.return_value.fetch.return_value = []
            result = collect_details('xiecheng', 'unused.sqlite', self.args(1))
        self.assertEqual(result, 4)
        cls.return_value.new_window.assert_not_called()
        cls.return_value.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
