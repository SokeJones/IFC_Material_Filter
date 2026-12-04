import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from geometry_verification import _placements_equivalent, compare_geometry, mesh_signature
from ifc_fixtures import ifcopenshell
from material_verification import _value_signature, compare_materials, effective_material
from validation import orphan_placement_diagnostics


class AttributeEntity:
    def __init__(self, step, kind, attrs):
        self.step, self.kind, self.attrs = step, kind, attrs

    def id(self):
        return self.step

    def is_a(self):
        return self.kind

    def __iter__(self):
        return iter(self.attrs.values())

    def attribute_name(self, i):
        return list(self.attrs)[i]


class GeometrySignatureTests(unittest.TestCase):
    def test_mesh_order_and_face_winding_do_not_affect_signature(self):
        verts_a = [0,0,0, 1,0,0, 0,1,0, 1,1,0]
        faces_a = [0,1,2, 1,3,2]
        verts_b = [1,1,0, 0,1,0, 1,0,0, 0,0,0]
        faces_b = [1,2,3, 0,1,2]
        self.assertEqual(mesh_signature(verts_a, faces_a)['triangle_hash'],
                         mesh_signature(verts_b, faces_b)['triangle_hash'])
    def test_modified_triangle_fails(self):
        a = mesh_signature([0,0,0, 1,0,0, 0,1,0], [0,1,2])
        b = mesh_signature([0,0,0, 2,0,0, 0,1,0], [0,1,2])
        self.assertNotEqual(a['triangle_hash'], b['triangle_hash'])
    def test_zero_tolerance_rejected_before_import(self):
        with self.assertRaises(ValueError):
            compare_geometry('a.ifc','b.ifc',tolerance=0)
    def test_same_filename_rejected_before_import(self):
        with self.assertRaises(ValueError):
            compare_geometry('a.ifc','a.ifc')


class PlacementComparisonTests(unittest.TestCase):
    def test_placement_translation_uses_project_unit_tolerance(self):
        base = [[1,0,0,0.0],[0,1,0,0.0],[0,0,1,0.0],[0,0,0,1]]
        close = [[1,0,0,0.00009],[0,1,0,0.0],[0,0,1,0.0],[0,0,0,1]]
        far = [[1,0,0,0.00011],[0,1,0,0.0],[0,0,1,0.0],[0,0,0,1]]
        self.assertTrue(_placements_equivalent(base, close, 0.0001))
        self.assertFalse(_placements_equivalent(base, far, 0.0001))
        self.assertFalse(_placements_equivalent(base, close, 0.00001))
        self.assertTrue(_placements_equivalent(None, None, 0.0001))
        self.assertFalse(_placements_equivalent(None, base, 0.0001))

    def test_orientation_not_measured_in_length_units(self):
        base = [[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]
        changed = [[1,0.000001,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]
        self.assertFalse(_placements_equivalent(base, changed, 0.1))


class MaterialSignatureTests(unittest.TestCase):
    def test_step_ids_are_not_part_of_material_signature(self):
        a = AttributeEntity(10, 'IfcMaterial', {'Name':'Concrete', 'Description':None})
        b = AttributeEntity(900, 'IfcMaterial', {'Name':'Concrete', 'Description':None})
        self.assertEqual(_value_signature(a), _value_signature(b))

    def test_material_layer_dimensions_are_compared(self):
        mat = AttributeEntity(1, 'IfcMaterial', {'Name':'Concrete'})
        x = AttributeEntity(2, 'IfcMaterialLayer', {'Material':mat, 'LayerThickness':0.25})
        y = AttributeEntity(3, 'IfcMaterialLayer', {'Material':mat, 'LayerThickness':0.30})
        self.assertNotEqual(_value_signature(x), _value_signature(y))

    def test_direct_precedes_type(self):
        direct = AttributeEntity(1, 'IfcMaterial', {'Name':'Direct'})
        inherited = AttributeEntity(2, 'IfcMaterial', {'Name':'Type'})
        def get_material(element, should_inherit):
            return inherited if should_inherit else direct
        self.assertEqual(effective_material(object(), get_material)['material']['attributes']['Name'], 'Direct')
        self.assertEqual(effective_material(object(), get_material)['origin'], 'direct')

    def test_type_inheritance_and_no_material(self):
        inherited = AttributeEntity(2, 'IfcMaterial', {'Name':'Type'})
        def inherited_get(e, should_inherit):
            return inherited if should_inherit else None
        self.assertEqual(effective_material(object(), inherited_get)['origin'], 'type')
        self.assertEqual(effective_material(object(), lambda e, should_inherit: None)['origin'], 'none')

    def test_rejects_same_source_path(self):
        with self.assertRaises(ValueError):
            compare_materials('a.ifc', 'a.ifc')


@unittest.skipIf(ifcopenshell is None, 'Requires IfcOpenShell')
class MaterialComparisonIntegration(unittest.TestCase):
    def test_roundtrip_direct_type_and_unassigned(self):
        f = ifcopenshell.file(schema='IFC4')
        mat = f.create_entity('IfcMaterial', Name='Stahlbeton Schweiz')
        mat2 = f.create_entity('IfcMaterial', Name='Stahl')
        wall = f.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new())
        beam = f.create_entity('IfcBeam', GlobalId=ifcopenshell.guid.new())
        column = f.create_entity('IfcColumn', GlobalId=ifcopenshell.guid.new())
        walltype = f.create_entity('IfcWallType', GlobalId=ifcopenshell.guid.new(), PredefinedType='NOTDEFINED')
        f.create_entity('IfcRelAssociatesMaterial', GlobalId=ifcopenshell.guid.new(), RelatedObjects=[walltype], RelatingMaterial=mat)
        f.create_entity('IfcRelDefinesByType', GlobalId=ifcopenshell.guid.new(), RelatedObjects=[wall], RelatingType=walltype)
        f.create_entity('IfcRelAssociatesMaterial', GlobalId=ifcopenshell.guid.new(), RelatedObjects=[beam], RelatingMaterial=mat2)
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src, out = td/'original.ifc', td/'filtered.ifc'
            f.write(str(src))
            f.write(str(out))
            result = compare_materials(src, out, notify=lambda _: None)
            self.assertTrue(result['passed'], result['differences'])
            self.assertEqual(result['material_equivalent'], 3)
            self.assertEqual(result['both_without_effective_material'], 1)
            changed = ifcopenshell.open(str(out))
            changed.by_type('IfcMaterial')[1].Name = 'Changed'
            changed.write(str(out))
            result = compare_materials(src, out, notify=lambda _: None)
            self.assertFalse(result['passed'])
            self.assertEqual(result['material_mismatches'], 1)


class OrphanDiagnosticTests(unittest.TestCase):
    def test_orphan_count_is_bounded(self):
        class MockPlacement:
            def id(self): return 10
            PlacesObject = ()
            ReferencedByPlacements = ()
            PlacementRelTo = None
        class MockModel:
            def by_type(self, cls): return [MockPlacement(), MockPlacement()]
        result = orphan_placement_diagnostics(MockModel(), limit=1)
        self.assertEqual(result['total_orphan_placements'], 2)
        self.assertEqual(len(result['orphan_placements']), 1)
        self.assertTrue(result['truncated'])


if __name__ == '__main__':
    unittest.main()
