import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from performance import PerformanceLog


class PerformanceTests(unittest.TestCase):
    def test_perf_csv_has_all_stage_rows_and_total(self):
        messages = []
        timing = PerformanceLog(messages.append)
        with timing.stage('material selection'):
            pass
        with timing.stage('export'):
            pass
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'check.timing.csv'
            timing.save(target)
            with target.open(encoding='utf-8-sig', newline='') as f:
                records = list(csv.DictReader(f))
        self.assertEqual([row['stage'] for row in records],
                         ['material selection', 'export', 'TOTAL elapsed'])
        self.assertTrue(all(float(row['duration_seconds']) >= 0 for row in records))

    def test_stage_records_memory_columns_and_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = PerformanceLog(lambda _: None, label='batch')
            log.count('output_bytes', 123)
            with log.stage('batch test'):
                pass
            output = Path(tmp) / 'timing.csv'
            summary = log.save(output)
            self.assertIn('peak_rss_mib', output.read_text(encoding='utf-8-sig'))
            self.assertTrue(output.with_suffix('.metrics.csv').is_file())
            self.assertEqual(summary['output_bytes'], 123)

    def test_reportless_performance_does_not_write_files(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('os.getcwd', return_value=directory):
                perf = PerformanceLog(lambda _s: None)
                perf.count('selected_elements', 5)
                result = perf.finish()
            self.assertEqual(result['selected_elements'], 5)
            self.assertNotIn('timing_csv', result)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_saved_performance_creates_both_files(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'example.timing.csv'
            perf = PerformanceLog(lambda _s: None)
            result = perf.save(output)
            self.assertTrue(output.exists())
            self.assertTrue(output.with_suffix('.metrics.csv').exists())
            self.assertEqual(result['timing_csv'], str(output))

    def test_selection_and_engine_reports_do_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            stem = Path(tmp) / 'model_filtered'
            select_csv = stem.with_suffix('.selection.timing.csv')
            engine_csv = stem.with_suffix('.timing.csv')
            sel = PerformanceLog(lambda _: None, label='selection')
            with sel.stage('02b Validate original IFC baseline'):
                pass
            sel.finish(select_csv)
            eng = PerformanceLog(lambda _: None, label='batch')
            with eng.stage('B02 Remove products'):
                pass
            eng.finish(engine_csv)
            self.assertNotEqual(select_csv, engine_csv)
            self.assertTrue(select_csv.with_suffix('.metrics.csv').exists())
            self.assertTrue(engine_csv.with_suffix('.metrics.csv').exists())
            with select_csv.open(encoding='utf-8-sig') as f:
                stages = [r['stage'] for r in csv.DictReader(f)]
            self.assertIn('02b Validate original IFC baseline', stages)
            with engine_csv.open(encoding='utf-8-sig') as f:
                stages = [r['stage'] for r in csv.DictReader(f)]
            self.assertIn('B02 Remove products', stages)
            self.assertNotIn('02b Validate original IFC baseline', stages)

    def test_sampler_explicit_stop_is_idempotent(self):
        perf = PerformanceLog(lambda message: None)
        try:
            perf.stop_sampling()
            perf.stop_sampling()
            self.assertTrue(perf._stop.is_set())
            if perf._sample_thread:
                self.assertFalse(perf._sample_thread.is_alive())
        finally:
            perf.stop_sampling()


if __name__ == '__main__':
    unittest.main()
