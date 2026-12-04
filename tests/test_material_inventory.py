import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fakes import FakeEntity
from ifc_fixtures import ifcopenshell, material_model
from material_inventory import scan_model_materials


def node(eid, kind, name='', refs=(), direct=None, inherited=None):
    return FakeEntity(eid, kind, refs=refs, Name=name, GlobalId=f'GID{eid:019}',
                      direct=direct, inherited=inherited)


class Rel:
    def __init__(self, parent, children):
        self.RelatingObject = parent
        self.RelatedObjects = tuple(children)


class Model:
    schema = 'IFC4'

    def __init__(self, mats, elements, aggregates=(), nests=()):
        self.items = {'IfcMaterial': mats, 'IfcElement': elements,
                      'IfcRelAggregates': aggregates, 'IfcRelNests': nests}

    def by_type(self, typ):
        return self.items[typ]


def fixture():
    concrete = node(1, 'IfcMaterial', 'Concrete')
    lowercase = node(2, 'IfcMaterial', 'concrete')
    steel = node(3, 'IfcMaterial', 'Steel')
    unused = node(4, 'IfcMaterial', 'Unused')
    e1 = node(10, 'IfcWall', direct=concrete)
    e2 = node(11, 'IfcWall', direct=lowercase)
    e3 = node(12, 'IfcBeam', inherited=steel)
    parent = node(13, 'IfcElementAssembly', direct=concrete)
    child = node(14, 'IfcBeam')
    nested_child = node(15, 'IfcBeam')
    layered = node(20, 'IfcMaterialLayerSet', refs=(node(21, 'IfcMaterialLayer', refs=(concrete,)),
                                                    node(22, 'IfcMaterialLayer', refs=(steel,))))
    e4 = node(16, 'IfcSlab', direct=layered)
    nested = node(17, 'IfcElementAssembly', direct=steel)
    return Model([concrete, lowercase, steel, unused],
                 [e1, e2, e3, parent, child, nested_child, e4, nested],
                 aggregates=[Rel(parent, [child])], nests=[Rel(nested, [nested_child])])


def getter(element, should_inherit):
    return element.direct or (element.inherited if should_inherit else None)


class MaterialScannerTests(unittest.TestCase):
    def run_scan(self, mode):
        return scan_model_materials(fixture(), mode, notify=lambda _: None,
                                    material_getter=getter)

    def test_scan_reports_exact_case_and_unused_names(self):
        result = self.run_scan('aggregates')
        by_name = {d['name']: d for d in result['materials']}
        self.assertEqual(set(by_name), {'Concrete', 'concrete', 'Steel', 'Unused'})
        self.assertEqual(by_name['Concrete'],
                         {'name': 'Concrete', 'matching_elements': 4, 'direct': 3, 'type': 0, 'parent': 1})
        self.assertEqual(by_name['concrete']['matching_elements'], 1)
        self.assertEqual(by_name['Steel']['matching_elements'], 3)
        self.assertEqual(by_name['Steel']['type'], 1)
        self.assertEqual(by_name['Unused']['matching_elements'], 0)
        self.assertEqual(result['elements_scanned'], 8)

    def test_parent_mode_changes_counts_not_material_definitions(self):
        none = {r['name']: r for r in self.run_scan('none')['materials']}
        agg = {r['name']: r for r in self.run_scan('aggregates')['materials']}
        nest = {r['name']: r for r in self.run_scan('aggregates+nests')['materials']}
        self.assertEqual(none['Concrete']['matching_elements'], 3)
        self.assertEqual(agg['Concrete']['matching_elements'], 4)
        self.assertEqual(none['Steel']['matching_elements'], 3)
        self.assertEqual(agg['Steel']['matching_elements'], 3)
        self.assertEqual(nest['Steel']['matching_elements'], 4)

    def test_scanner_rejects_duplicate_element_globalids(self):
        model = fixture()
        model.items['IfcElement'][0].GlobalId = model.items['IfcElement'][1].GlobalId
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            scan_model_materials(model, material_getter=getter, notify=lambda _: None)

    def test_scanner_rejects_unknown_parent_mode(self):
        with self.assertRaisesRegex(ValueError, 'Invalid parent mode'):
            self.run_scan('invalid')


@unittest.skipIf(ifcopenshell is None, 'Requires IfcOpenShell')
class ScannerIfcIntegration(unittest.TestCase):
    def test_real_ifc2x3_ifc4_ifc4x3_inventory_and_filter_agree(self):
        from filter_engine import export_ifc
        for schema in ('IFC2X3', 'IFC4', 'IFC4X3'):
            with self.subTest(schema=schema):
                model, wall, brick_wall, direct, *_ = material_model(schema)
                brick = next(m for m in model.by_type('IfcMaterial') if m.Name == 'Brick')
                brick.Name = 'concrete'
                unused = next(m for m in model.by_type('IfcMaterial') if m.Name == 'UnusedTypeMaterial')
                unused.Name = 'CONCRETE'
                report = scan_model_materials(model, notify=lambda _: None)
                counts = {x['name']: x['matching_elements'] for x in report['materials']}
                self.assertEqual(counts['Concrete'], 2)
                self.assertEqual(counts['concrete'], 1)
                self.assertEqual(counts['CONCRETE'], 0)
                with tempfile.TemporaryDirectory() as temp:
                    src = Path(temp) / 'source.ifc'
                    dst = Path(temp) / 'filtered.ifc'
                    model.write(str(src))
                    result = export_ifc(str(src), str(dst), 'Concrete', save_audit=False,
                                        save_reports=False, notify=lambda _: None)
                    self.assertEqual(result['selected'], counts['Concrete'])
                    self.assertTrue(dst.is_file())
                    self.assertEqual({e.GlobalId for e in ifcopenshell.open(str(dst)).by_type('IfcElement')},
                                     {wall.GlobalId, direct.GlobalId})


if __name__ == '__main__':
    unittest.main()
