import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from filter_engine import output_paths
from ifc_fixtures import ifcopenshell, material_model


class OutputPathTests(unittest.TestCase):
    def test_output_names_for_both_engines(self):
        p=Path('filtered.ifc')
        paths=output_paths(p,'both')
        self.assertEqual(paths['ifcpatch'].name,'filtered_ifcpatch.ifc')
        self.assertEqual(paths['batch'].name,'filtered_batch.ifc')
        self.assertEqual(output_paths(p,'batch'), {'batch':p})


@unittest.skipIf(ifcopenshell is None, 'Requires IfcOpenShell')
class ExportIntegration(unittest.TestCase):
    def test_audit_reflects_retained_support_shell_and_opening(self):
        import csv
        from filter_engine import export_ifc
        f, wall, _, direct, *_ = material_model('IFC4')
        new = ifcopenshell.guid.new
        shell = f.create_entity('IfcElementAssembly', GlobalId=new(),
                                Name='Geometry-free assembly shell',
                                PredefinedType='NOTDEFINED')
        opening = f.create_entity('IfcOpeningElement', GlobalId=new(), Name='Support void')
        f.create_entity('IfcRelAggregates', GlobalId=new(),
                        RelatingObject=shell, RelatedObjects=[direct])
        f.create_entity('IfcRelVoidsElement', GlobalId=new(),
                        RelatingBuildingElement=direct,
                        RelatedOpeningElement=opening)
        with tempfile.TemporaryDirectory() as folder:
            src, out = Path(folder)/'original.ifc', Path(folder)/'subset.ifc'
            f.write(str(src))
            result = export_ifc(str(src), str(out), 'Concrete', engine='batch',
                                validation='basic', save_audit=True, save_reports=False,
                                notify=lambda _: None)
            self.assertEqual(result['selected'], 2)
            self.assertTrue(out.is_file())
            with out.with_suffix('.audit.csv').open(encoding='utf-8-sig', newline='') as h:
                rows = {row['global_id']: row for row in csv.DictReader(h)}
            self.assertEqual((rows[shell.GlobalId]['decision'], rows[shell.GlobalId]['reason']),
                             ('KEEP_SUPPORT', 'support_shell'))
            self.assertEqual((rows[opening.GlobalId]['decision'], rows[opening.GlobalId]['reason']),
                             ('KEEP_SUPPORT', 'support_opening'))
            self.assertEqual(rows[direct.GlobalId]['decision'], 'KEEP')
            self.assertEqual({e.GlobalId for e in ifcopenshell.open(str(out)).by_type('IfcElement')},
                             {wall.GlobalId, direct.GlobalId, shell.GlobalId, opening.GlobalId})

    def test_end_to_end_extraction_preserves_metadata_for_three_schemas(self):
        from filter_engine import export_ifc
        for schema in ('IFC2X3', 'IFC4', 'IFC4X3'):
            with self.subTest(schema=schema):
                f, wall, drop, direct, used_type, unused_type = material_model(schema)
                annotation = f.create_entity('IfcAnnotation',
                                            GlobalId=ifcopenshell.guid.new(),
                                            Name='Plan reference')
                f.create_entity('IfcRelContainedInSpatialStructure',
                                GlobalId=ifcopenshell.guid.new(),
                                RelatingStructure=f.by_type('IfcBuildingStorey')[0],
                                RelatedElements=[annotation])
                with tempfile.TemporaryDirectory() as folder:
                    source = Path(folder)/'source.ifc'
                    dest = Path(folder)/'filtered.ifc'
                    f.write(str(source))
                    result = export_ifc(str(source), str(dest), 'Concrete',
                                        engine='batch', validation='basic',
                                        save_audit=False, save_reports=False,
                                        notify=lambda _: None)
                    out = ifcopenshell.open(str(dest))
                    self.assertEqual(result['selected'], 2)
                    self.assertEqual({e.GlobalId for e in out.by_type('IfcElement')},
                                     {wall.GlobalId, direct.GlobalId})
                    self.assertEqual(len(out.by_type('IfcShapeAspect')), 1)
                    self.assertEqual(result['engines']['batch']['validation']
                                     ['retained_non_element_products'].get('IfcAnnotation'), 1)
                    self.assertEqual(len(out.by_type('IfcExtendedMaterialProperties'
                                                      if schema == 'IFC2X3'
                                                      else 'IfcMaterialProperties')), 1)
                    if schema != 'IFC2X3':
                        self.assertNotIn(unused_type.GlobalId,
                                         {typ.GlobalId for typ in out.by_type('IfcTypeProduct')})

    def run_export(self, folder, save_reports):
        from filter_engine import export_ifc
        f, *_ = material_model('IFC4')
        source = Path(folder) / 'source.ifc'
        f.write(str(source))
        export_ifc(str(source), str(Path(folder) / 'filtered.ifc'), 'Concrete',
                   save_audit=False, save_reports=save_reports, notify=lambda _: None)
        return sorted(p.name for p in Path(folder).iterdir() if p.name != 'source.ifc')

    def test_default_export_writes_only_the_ifc(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_export(folder, save_reports=False), ['filtered.ifc'])

    def test_saved_reports_are_separate_files_with_version(self):
        import json
        from version import __version__
        with tempfile.TemporaryDirectory() as folder:
            names = self.run_export(folder, save_reports=True)
            for expected in ('filtered.ifc', 'filtered.selection.timing.csv',
                             'filtered.selection.timing.metrics.csv', 'filtered.timing.csv',
                             'filtered.timing.metrics.csv', 'filtered.comparison.json',
                             'filtered.reachability.json', 'filtered.step_classes.csv'):
                self.assertIn(expected, names)
            comparison = json.loads((Path(folder) / 'filtered.comparison.json').read_text(encoding='utf-8'))
            self.assertEqual(comparison['application_version'], __version__)


if __name__ == '__main__':
    unittest.main()
