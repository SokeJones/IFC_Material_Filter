import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from version import __version__


def menu_labels(window, menu):
    labels = []
    end = menu.index('end')
    for index in range(0 if end is None else end + 1):
        kind = menu.type(index)
        if kind in ('command', 'cascade'):
            labels.append(menu.entrycget(index, 'label'))
        if kind == 'cascade':
            labels += menu_labels(window, window.nametowidget(menu.entrycget(index, 'menu')))
    return labels


class BusyWorker:
    def is_alive(self):
        return True


class GuiTestCase(unittest.TestCase):
    def setUp(self):
        patcher = patch('local_workspace.recover_abandoned')
        patcher.start()
        self.addCleanup(patcher.stop)
        try:
            self.window = app.FilterApp()
        except tk.TclError as error:
            self.skipTest(f'No Tk display available: {error}')
        self.window.withdraw()
        self.addCleanup(self.window.destroy)


class GuiDefaultsTests(GuiTestCase):
    def test_routine_defaults(self):
        w = self.window
        self.assertEqual(w.enginevar.get(), 'batch')
        self.assertEqual(w.validationvar.get(), 'basic')
        self.assertEqual(w.parentvar.get(), 'aggregates')
        self.assertFalse(w.saveauditvar.get())
        self.assertFalse(w.savereportsvar.get())
        self.assertFalse(w.dryvar.get())
        self.assertEqual(w.materials.get('1.0', 'end').strip(), '')

    def test_title_shows_central_version(self):
        self.assertEqual(self.window.title(), f'IFC Material Filter v{__version__}')

    def test_advanced_menus(self):
        labels = menu_labels(self.window, self.window.nametowidget(self.window.cget('menu')))
        self.assertEqual(labels, ['Advanced options', 'Export settings...', 'Material tools',
                                  'Scan IFC materials...', 'Verification tools', 'Verify geometry...',
                                  'Verify materials...', 'View processing log...'])

    def test_primary_button_is_centered_and_progress_is_indeterminate(self):
        self.assertEqual(self.window.runbutton.cget('style'), 'Primary.TButton')
        self.assertEqual(self.window.runbutton.pack_info()['anchor'], 'center')
        self.assertEqual(str(self.window.progress.cget('mode')), 'indeterminate')


class GuiStatusTests(GuiTestCase):
    def test_input_change_resets_progress_and_status(self):
        w = self.window
        w.statusvar.set('Filtering completed successfully.')
        w.stagevar.set('Elapsed: 3.0 seconds')
        w.filevar.set('other.ifc')
        self.assertEqual(w.statusvar.get(), 'Ready to filter an IFC model.')
        self.assertEqual(w.stagevar.get(), '')

    def test_input_change_keeps_status_while_busy(self):
        w = self.window
        w.worker = BusyWorker()
        w.statusvar.set('Filtering IFC...')
        w.filevar.set('other.ifc')
        self.assertEqual(w.statusvar.get(), 'Filtering IFC...')

    def test_controls_disabled_during_work_and_restored_after(self):
        w = self.window
        w._begin('Filtering IFC...')
        self.assertEqual(str(w.source_entry.cget('state')), 'disabled')
        self.assertEqual(str(w.runbutton.cget('state')), 'disabled')
        w._finish('Done.')
        self.assertEqual(str(w.source_entry.cget('state')), 'normal')
        self.assertEqual(str(w.runbutton.cget('state')), 'normal')
        self.assertTrue(w.stagevar.get().startswith('Elapsed:'))

    def test_audit_only_completion_is_reported_as_no_ifc(self):
        w = self.window
        w._begin('Auditing IFC...')
        w.q.put(('done', {'dry_run': True, 'audit': 'model.audit.csv'}))
        with patch.object(app, 'messagebox') as boxes:
            w._poll()
        self.assertEqual(w.statusvar.get(), 'Audit completed — no IFC exported.')
        self.assertIn('No IFC file was exported', boxes.showinfo.call_args.args[1])

    def test_error_shows_last_traceback_line(self):
        w = self.window
        w._begin('Filtering IFC...')
        w.q.put(('error', 'Traceback (most recent call last):\n  ...\nValueError: bad input'))
        with patch.object(app, 'messagebox') as boxes:
            w._poll()
        self.assertEqual(w.statusvar.get(), 'Processing failed. See processing log.')
        self.assertTrue(boxes.showerror.call_args.args[1].startswith('ValueError: bad input'))


class GuiDispatchTests(GuiTestCase):
    def test_work_passes_all_settings_to_export_ifc(self):
        options = ('in.ifc', 'out.ifc', ['Concrete'], 'none', False, 'both', 'full', True, True)
        with patch.object(app, 'export_ifc', return_value={'selected': 1}) as exported:
            self.window._work(options)
        self.assertEqual(exported.call_args.args, ('in.ifc', 'out.ifc', ['Concrete']))
        kwargs = exported.call_args.kwargs
        self.assertEqual((kwargs['parent_mode'], kwargs['dry_run'], kwargs['engine'],
                          kwargs['validation'], kwargs['save_audit'], kwargs['save_reports']),
                         ('none', False, 'both', 'full', True, True))
        self.assertEqual(self.window.q.get_nowait(), ('done', {'selected': 1}))

    def test_audit_only_without_output_uses_source_name(self):
        w = self.window
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'model.ifc'
            source.write_text('ISO-10303-21;')
            w.filevar.set(str(source))
            w.outputvar.set('')
            w.materials.insert('1.0', 'Concrete')
            w.dryvar.set(True)
            with patch.object(app, 'export_ifc', return_value={'dry_run': True}) as exported:
                w._start()
                w.worker.join(timeout=10)
        self.assertEqual(exported.call_args.args[1], str(source.with_name('model_filtered.ifc')))
        self.assertTrue(exported.call_args.kwargs['dry_run'])

    def test_existing_output_is_refused(self):
        w = self.window
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'model.ifc'
            output = Path(folder) / 'out.ifc'
            source.write_text('ISO-10303-21;')
            output.write_text('existing')
            w.filevar.set(str(source))
            w.outputvar.set(str(output))
            w.materials.insert('1.0', 'Concrete')
            with patch.object(app, 'messagebox') as boxes, \
                 patch.object(app, 'export_ifc') as exported:
                w._start()
        exported.assert_not_called()
        self.assertEqual(boxes.showerror.call_args.args[0], 'Output exists')


class GuiLogTests(GuiTestCase):
    def test_log_lines_are_kept_and_saved(self):
        w = self.window
        w._log('first message')
        self.assertTrue(w.log_lines[-1].endswith('] first message'))
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'log.txt'
            with patch.object(app.filedialog, 'asksaveasfilename', return_value=str(target)):
                w._save_log()
            self.assertIn('first message', target.read_text(encoding='utf-8'))


class SelftestTests(unittest.TestCase):
    def test_selftest_writes_pass_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / 'result.txt'
            with patch('selftest.run_selftest', return_value=True):
                self.assertEqual(app.main(['--selftest', '--selftest-report', str(report)]), 0)
            self.assertTrue(report.read_text(encoding='utf-8').startswith('PASS\n'))

    def test_selftest_failure_is_reported_and_has_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / 'result.txt'
            with patch('selftest.run_selftest', side_effect=RuntimeError('forced failure')):
                self.assertEqual(app.main(['--selftest', '--selftest-report', str(report)]), 1)
            self.assertIn('RuntimeError: forced failure', report.read_text(encoding='utf-8'))


class BuildWorkflowTests(unittest.TestCase):
    def test_build_is_manual_and_bundles_lazy_imports(self):
        workflow = (ROOT / '.github/workflows/build-windows.yml').read_text(encoding='utf-8')
        self.assertIn('workflow_dispatch:', workflow)
        self.assertNotIn('  push:', workflow)
        for module in ('material_inventory', 'material_verification', 'local_workspace'):
            self.assertIn(f'--hidden-import {module}', workflow)


if __name__ == '__main__':
    unittest.main()
