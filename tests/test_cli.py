import contextlib
import inspect
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cli
from filter_engine import export_ifc, parse_materials


class DefaultsTests(unittest.TestCase):
    def test_public_api_defaults_match_gui_one_ifc_output(self):
        params = inspect.signature(export_ifc).parameters
        self.assertEqual(params['engine'].default, 'batch')
        self.assertEqual(params['validation'].default, 'basic')
        self.assertIs(params['save_audit'].default, False)
        self.assertIs(params['save_reports'].default, False)

    def test_cli_defaults_match_gui_one_ifc_output(self):
        parser = cli.build_parser()
        args = parser.parse_args(['source.ifc', 'result.ifc', '--material', 'A;B'])
        self.assertEqual(args.engine, 'batch')
        self.assertEqual(args.validation, 'basic')
        self.assertFalse(args.save_audit)
        self.assertFalse(args.save_reports)
        with patch.object(cli, 'export_ifc', return_value={'ok': True}) as exported:
            self.assertEqual(cli.main(['source.ifc', 'result.ifc', '--material', 'A;B']), {'ok': True})
        self.assertEqual(exported.call_args.kwargs['engine'], 'batch')
        self.assertEqual(exported.call_args.kwargs['validation'], 'basic')
        self.assertFalse(exported.call_args.kwargs['save_audit'])
        self.assertFalse(exported.call_args.kwargs['save_reports'])
        self.assertEqual(parse_materials(exported.call_args.args[2]), ['A', 'B'])


class FlagTests(unittest.TestCase):
    def test_cli_opt_in_flags_and_legacy_no_flags(self):
        p = cli.build_parser()
        enabled = p.parse_args(['a.ifc', 'b.ifc', '--material', 'X', '--save-audit', '--save-reports'])
        self.assertTrue(enabled.save_audit and enabled.save_reports)
        disabled = p.parse_args(['a.ifc', 'b.ifc', '--material', 'X', '--no-audit', '--no-reports'])
        self.assertTrue(disabled.no_audit and disabled.no_reports)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(['a.ifc', 'b.ifc', '--material', 'X', '--save-audit', '--no-audit'])

    def test_audit_only_cli_does_not_require_output_filename(self):
        with patch.object(cli, 'export_ifc', return_value={'dry_run': True}) as exported:
            result = cli.main(['source.ifc', '--material', 'Concrete', '--dry-run'])
        self.assertEqual(result, {'dry_run': True})
        self.assertEqual(exported.call_args.args[1], 'source_filtered.ifc')
        self.assertTrue(exported.call_args.kwargs['dry_run'])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(['source.ifc', '--material', 'Concrete'])


if __name__ == '__main__':
    unittest.main()
