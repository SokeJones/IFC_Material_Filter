import csv
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from step_prune import prune_serialized_ifc

class StepPruneTests(unittest.TestCase):
    def test_preserves_header_kept_entities_and_footer(self):
        text=(b'ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n'
              b'#1=IFCWALL(\'a\');\n'
              b'#2=IFCWALL(\'b\');\n'
              b'#3=IFCMATERIAL(\'Name with ; inside\');\n'
              b'ENDSEC;\nEND-ISO-10303-21;\n')
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'in.ifc';q=Path(td)/'out.ifc'
            p.write_bytes(text)
            stats=prune_serialized_ifc(p,q,{1,3},notify=lambda _:None,report_every_bytes=12)
            actual=q.read_bytes()
            self.assertIn(b'#1=',actual)
            self.assertIn(b'#3=',actual)
            self.assertNotIn(b'#2=',actual)
            self.assertIn(b'END-ISO-10303-21;',actual)
            self.assertEqual(stats['records_kept'],2)
            self.assertEqual(stats['records_removed'],1)
    def test_multiline_record(self):
        text=b'ISO-10303-21;\nDATA;\n#1=IFCFOO(\n  #3,\n  $);\n#2=IFCBAR($);\n#3=IFCMATERIAL(\'Name\');\nENDSEC;\n'
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'a.ifc';q=Path(td)/'b.ifc'
            p.write_bytes(text)
            prune_serialized_ifc(p,q,{1,3},notify=lambda _:None)
            out=q.read_bytes()
            self.assertIn(b'#1=IFCFOO(\n  #3,\n  $);',out)
            self.assertNotIn(b'#2=IFCBAR',out)
    def test_step_zero_is_rejected_before_file_creation(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'in.ifc'
            q = Path(td) / 'out.ifc'
            p.write_bytes(b'DATA;\n#1=IFCWALL($);\nENDSEC;\n')
            with self.assertRaisesRegex(ValueError, 'invalid STEP IDs'):
                prune_serialized_ifc(p, q, {0, 1}, notify=lambda _: None)
            self.assertFalse(q.exists())

    def test_missing_selected_id_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'a.ifc';q=Path(td)/'b.ifc'
            p.write_bytes(b'DATA;\n#1=IFCFOO($);\nENDSEC;\n')
            with self.assertRaisesRegex(RuntimeError,'expected'):
                prune_serialized_ifc(p,q,{1,9},notify=lambda _:None)
            self.assertFalse(q.exists())
    def test_missing_ids_report_exact_identity(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            inp=Path(td)/'in.ifc'; out=Path(td)/'out.ifc'
            inp.write_bytes(b'DATA;\n#10=IFCFOO($);\n#11=IFCBAR($);\nENDSEC;\n')
            with self.assertRaisesRegex(RuntimeError, '12'):
                prune_serialized_ifc(inp,out,{10,12},notify=lambda _:None)
            diagnostic=json.loads(out.with_suffix('.step_prune_diagnostics.json').read_text())
            self.assertEqual(diagnostic['missing_ids'],[12])
            self.assertFalse(out.exists())

    def test_duplicate_ids_fail_closed(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            inp=Path(td)/'in.ifc'; out=Path(td)/'out.ifc'
            inp.write_bytes(b'DATA;\n#10=IFCFOO($);\n#10=IFCBAR($);\nENDSEC;\n')
            with self.assertRaisesRegex(RuntimeError, 'duplicates'):
                prune_serialized_ifc(inp,out,{10},notify=lambda _:None)
            report=json.loads(out.with_suffix('.step_prune_diagnostics.json').read_text())
            self.assertEqual(report['duplicate_step_ids'],[10])
            self.assertFalse(out.exists())

    def test_truncated_record_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'a.ifc';q=Path(td)/'b.ifc'
            p.write_bytes(b'DATA;\n#1=IFCFOO(\n')
            with self.assertRaisesRegex(ValueError,'Truncated'):
                prune_serialized_ifc(p,q,{1},notify=lambda _:None)
            self.assertFalse(q.exists())

    def test_serialized_bytes_by_class(self):
        data = (b'ISO-10303-21;\nDATA;\n#1=IFCCARTESIANPOINT((1.,2.));\n'
                b'#2=IFCCARTESIANPOINT((3.,4.));\n#3=IFCWALL(\n$);\nENDSEC;\nEND-ISO-10303-21;\n')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src = root/'a.ifc'; src.write_bytes(data)
            out = root/'b.ifc'; report = root/'classes.csv'
            stats = prune_serialized_ifc(src, out, {1, 3}, lambda _:None, class_report=report)
            self.assertEqual(stats['records_kept'], 2)
            with report.open(encoding='utf-8-sig', newline='') as f:
                rows = {r['ifc_class']:r for r in csv.DictReader(f)}
            self.assertEqual(rows['IFCCARTESIANPOINT']['retained_records'], '1')
            self.assertEqual(rows['IFCCARTESIANPOINT']['pruned_records'], '1')
            self.assertEqual(rows['IFCWALL']['retained_records'], '1')
            self.assertNotIn(b'#2=',out.read_bytes())

if __name__=='__main__':unittest.main()
