import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import batch_export
from local_workspace import LocalWorkspace, recover_abandoned


class WritingModel:
    def write(self, path):
        Path(path).write_text('HEADER;\nDATA;\nENDSEC;\n', encoding='ascii')


class ReopenedModel:
    schema = 'IFC2X3'

    def write(self, path):
        Path(path).write_bytes(b'unpruned IFC content')


class WorkspaceTests(unittest.TestCase):
    def test_success_publishes_and_cleans(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'scratch'
            out = Path(d) / 'share' / 'result.ifc'
            with LocalWorkspace(out, root=root, notify=lambda _: None) as w:
                self.assertNotEqual(w.directory.parent, out.parent)
                w.raw.write_bytes(b'unpruned')
                w.pruned.write_bytes(b'valid-ifc')
                w.publish(w.pruned)
                self.assertEqual(out.read_bytes(), b'valid-ifc')
            self.assertEqual(list(root.glob('run-*')), [])
            self.assertEqual(list(out.parent.glob('*.publishing.incomplete.ifc')), [])

    def test_existing_final_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'out.ifc'
            out.write_bytes(b'existing')
            with LocalWorkspace(out, root=Path(d) / 'scratch', notify=lambda _: None) as w:
                w.pruned.write_bytes(b'new')
                with self.assertRaises(FileExistsError):
                    w.publish(w.pruned)
            self.assertEqual(out.read_bytes(), b'existing')

    def test_failed_copy_removes_partial_and_preserves_final(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'out.ifc'
            with LocalWorkspace(out, root=Path(d) / 'scratch', notify=lambda _: None) as w:
                w.pruned.write_bytes(b'valid')
                def fail_copy(source, target, length):
                    target.write(b'partial')
                    raise OSError('network disconnected')
                with patch('local_workspace.shutil.copyfileobj', side_effect=fail_copy):
                    with self.assertRaisesRegex(OSError, 'network disconnected'):
                        w.publish(w.pruned)
                self.assertFalse(out.exists())
                self.assertFalse(w.staging.exists())

    def test_active_workspace_not_removed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'scratch'
            out = Path(d) / 'result.ifc'
            with LocalWorkspace(out, root=root, notify=lambda _: None) as w:
                w.raw.write_bytes(b'live')
                self.assertEqual(recover_abandoned(root, notify=lambda _:None), 0)
                self.assertTrue(w.raw.is_file())
            self.assertEqual(list(root.iterdir()), [])

    def test_abandoned_process_is_recovered(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'scratch'
            out = Path(d) / 'destination' / 'result.ifc'
            code = '''import sys
from pathlib import Path
from local_workspace import LocalWorkspace
w=LocalWorkspace(Path(sys.argv[2]),root=Path(sys.argv[1]),notify=lambda _:None)
w.__enter__()
w.raw.write_bytes(b'partly written')
w.staging.parent.mkdir(parents=True,exist_ok=True)
w.staging.write_bytes(b'partial network transfer')
import os
os._exit(9)
'''
            script = Path(d) / 'child.py'
            script.write_text(code)
            result = subprocess.run([sys.executable, str(script), str(root), str(out)],
                                    env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1])},
                                    check=False, timeout=10)
            self.assertEqual(result.returncode, 9)
            self.assertEqual(len(list(root.glob('run-*'))), 1)
            self.assertEqual(len(list(out.parent.glob('*.publishing.incomplete.ifc'))), 1)
            self.assertEqual(recover_abandoned(root, notify=lambda _:None), 1)
            self.assertEqual(list(root.glob('run-*')), [])
            self.assertEqual(list(out.parent.glob('*.publishing.incomplete.ifc')), [])
            self.assertFalse(out.exists())

    def test_workspace_cleanup_after_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'result.ifc'
            root = Path(folder) / 'workspace'
            with self.assertRaisesRegex(RuntimeError, 'synthetic failure'):
                with LocalWorkspace(out, root=root, notify=lambda _: None) as workspace:
                    workspace.raw.write_text('source')
                    workspace.pruned.write_text('partial')
                    raise RuntimeError('synthetic failure')
            self.assertEqual(list(root.glob('run-*')), [])
            self.assertFalse(out.exists())


class BatchWorkspaceTests(unittest.TestCase):
    def test_batch_serializes_and_validates_locally_before_publish(self):
        with tempfile.TemporaryDirectory() as d:
            destination = Path(d) / 'share' / 'filtered.ifc'
            events = []
            def prune(raw, temp, reachable, notify, class_report=None):
                self.assertTrue(raw.is_file())
                self.assertNotEqual(raw.parent, destination.parent)
                self.assertEqual(reachable, {1})
                temp.write_bytes(b'validated IFC bytes')
                events.append('prune')
                return {'records_kept':1, 'records_removed':2,'input_bytes':20,'output_bytes':19}
            fake_ifc = types.ModuleType('ifcopenshell')
            def open_ifc(path):
                self.assertTrue(Path(path).is_file())
                self.assertNotEqual(Path(path).parent, destination.parent)
                self.assertFalse(destination.exists())
                events.append('reopen')
                return ReopenedModel()
            fake_ifc.open = open_ifc
            with patch.object(batch_export, 'batch_filter',return_value={
                'reachable_entity_ids': {1}, 'remaining_elements': 1}), \
                 patch.object(batch_export, 'assert_support_shells_geometry_free'), \
                 patch.object(batch_export, 'retained_context_product_counts',return_value={}), \
                 patch('extract_export.validate_extraction',return_value={
                     'selected_without_representation':[], 'physical_count':1}), \
                 patch('step_prune.prune_serialized_ifc',side_effect=prune), \
                 patch.dict(sys.modules, {'ifcopenshell': fake_ifc}):
                report = batch_export.export_batch(ReopenedModel(), destination, {'GUID'}, set(),
                                                   set(), validation='basic',
                                                   save_reports=False, notify=lambda _:None)
            self.assertEqual(events,['prune','reopen'])
            self.assertEqual(destination.read_bytes(), b'validated IFC bytes')
            self.assertEqual(report['physical_count'],1)
            self.assertEqual(list(destination.parent.glob('*.publishing.incomplete.ifc')), [])

    def test_old_destination_partial_is_not_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'result.ifc'
            legacy = out.with_name(out.stem + '.unpruned.incomplete.ifc')
            legacy.write_text('belonging to another run')
            with patch.object(batch_export, 'batch_filter', side_effect=RuntimeError('stop')), \
                 patch.dict(sys.modules, {'ifcopenshell': types.ModuleType('ifcopenshell')}):
                with self.assertRaisesRegex(RuntimeError, 'stop'):
                    batch_export.export_batch(WritingModel(), out, {'x'}, set(), set(),
                                              save_reports=False, notify=lambda _: None)
            self.assertEqual(legacy.read_text(), 'belonging to another run')
            self.assertFalse(out.exists())


if __name__ == '__main__':
    unittest.main()
