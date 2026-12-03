import contextlib
import io
import json
import threading
import time
import unittest
from argparse import Namespace
from unittest.mock import patch

from common.flight_details import collect_details, CollectionCancelled, FlightDataError, CTRIP_WINDOWS, CTRIP_LAUNCH_INTERVAL, QUNAR_WINDOWS, QUNAR_LAUNCH_INTERVAL
from common.query import CollectionStopped


class ParallelCollectionTests(unittest.TestCase):
    def args(self, days=3, concurrency=3):
        return Namespace(start_date='2027-01-01', end_date=f'2027-01-{days:02}', routes=[('广州', '哈尔滨')], progress_json=True, concurrency=concurrency)

    def test_three_windows_start_one_second_apart_and_save_once(self):
        self.assertEqual(CTRIP_WINDOWS, 6)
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

    def test_qunar_six_windows_overlap_and_reuse_for_seventh_date(self):
        self.assertEqual((QUNAR_WINDOWS, QUNAR_LAUNCH_INTERVAL), (6, 1))
        started, workers, writes = [], [], []
        lock, six_running = threading.Lock(), threading.Event()
        coordinator = threading.get_ident()

        class Browser:
            def __init__(self, platform, stop_event):
                self.stop_event = stop_event
                workers.append(self)
            def open(self):
                pass
            def new_window(self):
                return Browser('qunar', self.stop_event)
            def fetch(self, depart, arrival, day):
                with lock:
                    started.append((day, time.monotonic(), id(self)))
                    if len(started) == 6:
                        six_running.set()
                if not six_running.wait(8):
                    raise AssertionError('Six queries did not run concurrently')
                return [{'price': 100, 'test_day': day}]
            def close(self):
                pass

        def save(path, depart, arrival, day, platform, quotes):
            self.assertEqual(threading.get_ident(), coordinator)
            self.assertEqual(platform, '去哪儿')
            self.assertEqual(quotes[0]['test_day'], day)
            writes.append(day)

        output = io.StringIO()
        with patch('common.qunar.QunarFlights', Browser), patch('common.flight_details.save_flight_quotes', side_effect=save), contextlib.redirect_stdout(output):
            result = collect_details('qunar', 'unused.sqlite', self.args(7, concurrency=6))
        self.assertEqual(result, 0)
        self.assertEqual(len(workers), 6)
        self.assertEqual(len({worker for _, _, worker in started[:6]}), 6)
        self.assertEqual(len(set(writes)), 7)
        for (_, first, _), (_, second, _) in zip(started, started[1:]):
            self.assertGreaterEqual(second - first, .95)
        progress = [json.loads(line[11:]) for line in output.getvalue().splitlines() if line.startswith('[PROGRESS] ')]
        self.assertEqual(progress[-1], {'total': 7, 'updated': 7, 'empty': 0, 'failed': 0, 'skipped': 0, 'quotes': 7})

    def test_both_platforms_obey_setting_task_limit_and_default(self):
        for platform, factory, interval in (
            ('qunar', 'common.qunar.QunarFlights', 'common.flight_details.QUNAR_LAUNCH_INTERVAL'),
            ('xiecheng', 'common.flight_details.BrowserFlights', 'common.flight_details.CTRIP_LAUNCH_INTERVAL'),
        ):
            for days, concurrency, expected in ((4, None, 1), (4, 2, 2), (4, 6, 6), (1, 6, 2)):
                args = self.args(days, concurrency)
                if concurrency is None:
                    del args.concurrency
                args.routes.append(('北京', '上海'))
                with self.subTest(platform=platform, days=days, concurrency=concurrency), patch(factory) as cls, patch('common.flight_details.save_flight_quotes'), patch(interval, 0), contextlib.redirect_stdout(io.StringIO()):
                    cls.return_value.fetch.return_value = []
                    cls.return_value.new_window.return_value.fetch.return_value = []
                    self.assertEqual(collect_details(platform, 'unused.sqlite', args), 4)
                    self.assertEqual(cls.return_value.new_window.call_count, expected - 1)
                    cls.return_value.close.assert_called_once()

    def test_qunar_new_window_retains_collector_and_cancellation(self):
        from unittest.mock import Mock
        from common.qunar import QunarFlights
        stop_event = threading.Event()
        owner = QunarFlights('qunar', stop_event)
        owner.browser = Mock()
        worker = owner.new_window()
        self.assertIsInstance(worker, QunarFlights)
        self.assertIs(worker.browser, owner.browser)
        self.assertIs(worker.stop_event, stop_event)
        owner.browser.new_tab.assert_called_once_with(new_window=True)
        stop_event.set()
        with self.assertRaises(CollectionCancelled):
            worker.fetch('CAN', 'HRB', '2027-01-28')

    def test_qunar_continues_after_repeated_failures_and_reports_every_failure(self):
        reason = '去哪儿列表接口未返回成功结果；请查看采集浏览器'
        for failures in (2, 4):
            output = io.StringIO()
            with self.subTest(failures=failures), patch('common.qunar.QunarFlights') as cls, patch('common.flight_details.save_flight_quotes') as save, patch('common.flight_details.QUNAR_LAUNCH_INTERVAL', 0), contextlib.redirect_stdout(output):
                cls.return_value.fetch.side_effect = [FlightDataError(reason) for _ in range(failures)] + [[{'price': 100}]] * (4 - failures)
                result = collect_details('qunar', 'unused.sqlite', self.args(4, concurrency=1))
            self.assertEqual(result, 3 if failures == 2 else 1)
            self.assertEqual(cls.return_value.fetch.call_count, 4)
            self.assertEqual(save.call_count, 4 - failures)
            lines = output.getvalue().splitlines()
            self.assertFalse(any(line.startswith('[STOPPED]') for line in lines))
            progress = [json.loads(line[11:]) for line in lines if line.startswith('[PROGRESS] ')][-1]
            self.assertEqual(progress['failed'], failures)
            self.assertEqual(progress['skipped'], 0)
            self.assertEqual(progress['updated'], 4 - failures)
            summary = [json.loads(line[11:]) for line in lines if line.startswith('[FAILURES] ')][0]
            self.assertEqual(summary, [dict(platform='去哪儿', departcity='广州', arrivalcity='哈尔滨', date=f'2027-01-{day:02}', status='failed', reason=reason) for day in range(1, failures + 1)])

    def test_qunar_explicit_block_still_stops_and_lists_skipped_dates(self):
        output = io.StringIO()
        with patch('common.qunar.QunarFlights') as cls, patch('common.flight_details.save_flight_quotes') as save, contextlib.redirect_stdout(output):
            cls.return_value.fetch.side_effect = CollectionStopped('HTTP 403 拒绝访问')
            result = collect_details('qunar', 'unused.sqlite', self.args(4, concurrency=1))
        self.assertEqual(result, 1)
        self.assertEqual(cls.return_value.fetch.call_count, 1)
        save.assert_not_called()
        summary = [json.loads(line[11:]) for line in output.getvalue().splitlines() if line.startswith('[FAILURES] ')][0]
        self.assertEqual([item['status'] for item in summary], ['failed', 'skipped', 'skipped', 'skipped'])
        self.assertEqual(summary[-1]['date'], '2027-01-04')


if __name__ == '__main__':
    unittest.main()
