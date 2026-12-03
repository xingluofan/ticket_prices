import argparse
import contextlib
import io
import unittest
from unittest.mock import patch

import app
from common.query import calendar_arguments


class CollectionSettingsTests(unittest.TestCase):
    def payload(self):
        return dict(type='qunar', mode='details', departures=['CAN'], arrivals=['HRB'],
                    start_date='2027-01-28', end_date='2027-01-30')

    def test_api_rejects_invalid_window_counts_without_launching(self):
        for value in (0, 7, -1, 1.5, True, None, '3', [], {}):
            with self.subTest(value=value), patch.object(app.subprocess, 'Popen') as launch:
                response = app.app.test_client().post('/api/run_script', json={**self.payload(), 'concurrency': value})
                self.assertEqual(response.status_code, 400)
                launch.assert_not_called()

    def test_api_passes_default_and_selected_count_to_cli(self):
        for value in (None, 1, 3, 6):
            payload = self.payload()
            if value is not None:
                payload['concurrency'] = value
            with self.subTest(value=value), patch.object(app.subprocess, 'Popen') as launch:
                process = launch.return_value.__enter__.return_value
                process.stdout = []
                process.returncode = 0
                response = app.app.test_client().post('/api/run_script', json=payload)
                self.assertIn('[DONE]', response.get_data(as_text=True))
                command = launch.call_args.args[0]
                self.assertEqual(command[command.index('--concurrency') + 1], str(value or 1))

    def test_cli_default_and_bounds(self):
        base = ['qunar.py', '--departures', '["CAN"]', '--arrivals', '["HRB"]']
        for value in (None, '1', '6', '0', '7', '1.5'):
            with self.subTest(value=value), patch('sys.argv', base + (['--concurrency', value] if value else [])), contextlib.redirect_stderr(io.StringIO()):
                if value in ('0', '7', '1.5'):
                    with self.assertRaises(SystemExit):
                        calendar_arguments(argparse.ArgumentParser())
                else:
                    self.assertEqual(calendar_arguments(argparse.ArgumentParser()).concurrency, int(value or 1))
