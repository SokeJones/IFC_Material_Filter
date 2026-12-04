import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'models'))

try:
    import ifcopenshell
except ImportError:
    ifcopenshell = None

MODELS = Path(__file__).resolve().parent / 'models'
MATERIAL_RESOLUTION = MODELS / '01_ifc4_material_resolution.ifc'
ASSEMBLIES = MODELS / '02_ifc4_assemblies_and_nesting.ifc'
SPACES_IFC2X3 = MODELS / '03_ifc2x3_spaces_and_placements.ifc'
BRIDGE_IFC4X3 = MODELS / '04_ifc4x3_bridge_facility.ifc'
DUPLICATE_GLOBALID = MODELS / '05_ifc4_duplicate_globalid.ifc'


def quiet(_message):
    pass


class FilterRun:
    def __init__(self, source, materials, parent_mode='aggregates', validation='basic'):
        from filter_engine import export_ifc
        self.folder = tempfile.TemporaryDirectory()
        self.source = source
        self.output = Path(self.folder.name) / 'filtered.ifc'
        self.log = []
        self.result = export_ifc(str(source), str(self.output), materials, parent_mode=parent_mode,
                                 validation=validation, save_audit=True, notify=self.log.append)
        with self.output.with_suffix('.audit.csv').open(encoding='utf-8-sig', newline='') as handle:
            self.audit = {row['name']: row for row in csv.DictReader(handle)}
        self.model = ifcopenshell.open(str(self.output))

    def kept(self):
        return {name: (row['decision'], row['reason']) for name, row in self.audit.items()
                if row['decision'] != 'REMOVE'}

    def output_names(self):
        return {element.Name for element in self.model.by_type('IfcElement')}

    def element(self, name):
        return next(e for e in self.model.by_type('IfcElement') if e.Name == name)

    def close(self):
        self.model = None
        self.folder.cleanup()


@unittest.skipIf(ifcopenshell is None, 'Requires pinned IfcOpenShell')
class ReferenceModelTestCase(unittest.TestCase):
    def run_filter(self, source, materials, parent_mode='aggregates', validation='basic'):
        run = FilterRun(source, materials, parent_mode, validation)
        self.addCleanup(run.close)
        return run


class GeneratorReproducibility(ReferenceModelTestCase):
    def test_committed_models_match_generator(self):
        from generate_test_models import generate_all
        with tempfile.TemporaryDirectory() as folder:
            for generated in generate_all(folder):
                committed = MODELS / generated.name
                self.assertTrue(committed.is_file(), f'{committed.name} missing; run generate_test_models.py')
                self.assertEqual(committed.read_bytes().replace(b'\r\n', b'\n'),
                                 generated.read_bytes().replace(b'\r\n', b'\n'),
                                 f'{committed.name} is out of date; run generate_test_models.py')

    def test_valid_models_have_no_schema_errors(self):
        from validation_v14 import full_validate
        for path in (MATERIAL_RESOLUTION, ASSEMBLIES, SPACES_IFC2X3, BRIDGE_IFC4X3):
            with self.subTest(model=path.name):
                report = full_validate(ifcopenshell.open(str(path)), quiet)
                self.assertEqual(report['schema_validation_errors'], 0)


class MaterialResolutionModel(ReferenceModelTestCase):
    def test_direct_layer_set_and_constituent_set_matches(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Concrete')
        self.assertEqual(run.kept(), {
            'W-01': ('KEEP', 'direct'), 'W-02': ('KEEP', 'direct'), 'S-02': ('KEEP', 'direct'),
            'F-01': ('KEEP', 'direct'), 'O-01': ('KEEP_SUPPORT', 'support_opening')})
        self.assertEqual(run.output_names(), {'W-01', 'W-02', 'S-02', 'F-01', 'O-01'})

    def test_matching_is_case_sensitive(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'concrete')
        self.assertEqual(run.output_names(), {'S-01'})

    def test_type_material_and_profile_set_usage(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Steel S355')
        self.assertEqual(run.kept(), {'C-01': ('KEEP', 'type'), 'B-01': ('KEEP', 'direct')})
        self.assertIsNotNone(run.element('C-01').Representation)

    def test_direct_material_overrides_type_material(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Steel S355')
        self.assertNotIn('C-02', run.kept())

    def test_material_name_with_comma_is_one_name(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Timber, glulam GL24h')
        self.assertEqual(run.output_names(), {'C-02', 'D-01'})

    def test_trailing_whitespace_in_ifc_material_name_is_ignored(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Glass')
        self.assertEqual(run.output_names(), {'P-01'})

    def test_or_semantics_with_partial_match_warns(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Insulation;Nonexistent')
        self.assertEqual(run.output_names(), {'W-02', 'W-03'})
        self.assertEqual(run.result['unmatched_materials'], ['Nonexistent'])
        self.assertTrue(any('WARNING' in line and 'Nonexistent' in line for line in run.log))

    def test_no_match_fails_with_case_suggestions(self):
        from filter_engine import export_ifc
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'filtered.ifc'
            with self.assertRaisesRegex(ValueError, "Concrete, concrete"):
                export_ifc(str(MATERIAL_RESOLUTION), str(output), 'Concret', notify=quiet)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_unused_type_declaration_and_unrelated_materials_are_pruned(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Steel S355')
        self.assertEqual([t.Name for t in run.model.by_type('IfcTypeProduct')], ['CT-01 Steel column type'])
        self.assertEqual([m.Name for m in run.model.by_type('IfcMaterial')], ['Steel S355'])

    def test_material_metadata_and_layers_are_preserved_for_retained_material(self):
        run = self.run_filter(MATERIAL_RESOLUTION, 'Concrete')
        self.assertEqual(len(run.model.by_type('IfcMaterialProperties')), 1)
        self.assertEqual(len(run.model.by_type('IfcMaterialDefinitionRepresentation')), 1)
        layer_items = {item.id() for layer in run.model.by_type('IfcPresentationLayerAssignment')
                       for item in layer.AssignedItems}
        retained_body = {rep.id() for name in ('W-01', 'W-02', 'S-02')
                         for rep in run.element(name).Representation.Representations}
        self.assertEqual(layer_items, retained_body)

    def test_inventory_counts(self):
        from material_inventory import scan_ifc_materials
        inventory = scan_ifc_materials(str(MATERIAL_RESOLUTION), notify=quiet)
        counts = {m['name']: (m['matching_elements'], m['direct'], m['type'], m['parent'])
                  for m in inventory['materials']}
        self.assertEqual(counts['Concrete'], (4, 4, 0, 0))
        self.assertEqual(counts['concrete'], (1, 1, 0, 0))
        self.assertEqual(counts['Steel S355'], (2, 1, 1, 0))
        self.assertEqual(counts['Unused material'], (0, 0, 0, 0))
        self.assertEqual(counts['Unused type material'], (0, 0, 0, 0))

    def test_geometry_and_material_verification_pass(self):
        from geometry_verification import compare_geometry
        from material_verification import compare_materials
        run = self.run_filter(MATERIAL_RESOLUTION, 'Concrete;Steel S355')
        self.assertTrue(compare_geometry(MATERIAL_RESOLUTION, run.output, notify=quiet)['passed'])
        self.assertTrue(compare_materials(MATERIAL_RESOLUTION, run.output, notify=quiet)['passed'])

    def test_kept_door_without_host_wall_leaves_no_orphan_placements(self):
        from geometry_verification import compare_geometry
        run = self.run_filter(MATERIAL_RESOLUTION, 'Timber, glulam GL24h', validation='full')
        self.assertEqual(run.output_names(), {'C-02', 'D-01'})
        self.assertEqual(run.result['engines']['batch']['validation']['orphan_local_placements'], 0)
        storey = run.model.by_type('IfcBuildingStorey')[0]
        self.assertEqual(run.element('D-01').ObjectPlacement.PlacementRelTo, storey.ObjectPlacement)
        self.assertTrue(compare_geometry(MATERIAL_RESOLUTION, run.output, notify=quiet)['passed'])


class AssembliesModel(ReferenceModelTestCase):
    STEEL_DIRECT = {'A-01': ('KEEP', 'direct'), 'A-03': ('KEEP', 'direct'), 'A-04.1': ('KEEP', 'direct'),
                    'N-01': ('KEEP', 'direct'), 'A-04': ('KEEP_SUPPORT', 'support_shell')}
    STEEL_AGGREGATED = {'A-01.1': ('KEEP', 'parent_aggregate'), 'A-01.3': ('KEEP', 'parent_aggregate'),
                        'A-01.3.1': ('KEEP', 'parent_aggregate')}

    def test_parent_mode_none(self):
        self.assertEqual(self.run_filter(ASSEMBLIES, 'Steel S355', 'none').kept(), self.STEEL_DIRECT)

    def test_parent_mode_aggregates(self):
        run = self.run_filter(ASSEMBLIES, 'Steel S355', 'aggregates')
        self.assertEqual(run.kept(), {**self.STEEL_DIRECT, **self.STEEL_AGGREGATED})
        self.assertEqual(run.audit['A-01.3.1']['parent_distance'], '2')

    def test_parent_mode_aggregates_and_nests(self):
        run = self.run_filter(ASSEMBLIES, 'Steel S355', 'aggregates+nests')
        self.assertEqual(run.kept(), {**self.STEEL_DIRECT, **self.STEEL_AGGREGATED,
                                      'N-01.1': ('KEEP', 'parent_nest')})

    def test_other_material_blocks_parent_climbing(self):
        run = self.run_filter(ASSEMBLIES, 'Steel S355', 'aggregates')
        self.assertEqual(run.audit['A-01.2']['reason'], 'excluded_other_material')
        self.assertEqual(run.audit['A-03.1']['reason'], 'excluded_other_material')
        self.assertEqual(run.audit['A-03.1.1']['decision'], 'REMOVE')

    def test_support_shells_lose_their_geometry(self):
        run = self.run_filter(ASSEMBLIES, 'Timber')
        self.assertEqual(run.kept(), {'A-01.2': ('KEEP', 'direct'), 'A-04.2': ('KEEP', 'direct'),
                                      'A-01': ('KEEP_SUPPORT', 'support_shell'),
                                      'A-04': ('KEEP_SUPPORT', 'support_shell')})
        self.assertIsNone(run.element('A-01').Representation)
        self.assertIsNone(run.element('A-04').Representation)
        self.assertIsNotNone(run.element('A-01.2').Representation)

    def test_opening_of_a_support_shell_is_kept(self):
        run = self.run_filter(ASSEMBLIES, 'Brick')
        self.assertEqual(run.kept(), {'W-10.1': ('KEEP', 'direct'),
                                      'W-10': ('KEEP_SUPPORT', 'support_shell'),
                                      'O-10': ('KEEP_SUPPORT', 'support_opening')})
        self.assertIsNotNone(run.element('O-10').Representation)

    def test_shell_with_type_geometry_fails_closed(self):
        from filter_engine import export_ifc
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'filtered.ifc'
            with self.assertRaisesRegex(RuntimeError, 'support shell'):
                export_ifc(str(ASSEMBLIES), str(output), 'Type-geometry shell guard', notify=quiet)
            self.assertFalse(output.exists())

    def test_inventory_matches_filter_in_aggregates_mode(self):
        from material_inventory import scan_ifc_materials
        inventory = scan_ifc_materials(str(ASSEMBLIES), parent_mode='aggregates', notify=quiet)
        counts = {m['name']: (m['matching_elements'], m['direct'], m['type'], m['parent'])
                  for m in inventory['materials']}
        self.assertEqual(counts['Steel S355'], (7, 4, 0, 3))
        self.assertEqual(counts['Aluminium'], (2, 1, 0, 1))

    def test_geometry_verifier_reports_only_cleared_shells_as_unverified(self):
        from geometry_verification import compare_geometry
        run = self.run_filter(ASSEMBLIES, 'Timber')
        report = compare_geometry(ASSEMBLIES, run.output, notify=quiet)
        shell_ids = {run.element(name).GlobalId for name in ('A-01', 'A-04')}
        self.assertEqual(report['failures'], [])
        self.assertEqual({entry['global_id'] for entry in report['unverified']}, shell_ids)


class SpacesIfc2x3Model(ReferenceModelTestCase):
    def world_matrices(self, path, names):
        import ifcopenshell.util.placement
        model = ifcopenshell.open(str(path))
        return {e.Name: ifcopenshell.util.placement.get_local_placement(e.ObjectPlacement)
                for e in model.by_type('IfcElement') if e.Name in names}

    def test_space_contents_are_reparented_with_unchanged_world_placement(self):
        import numpy
        run = self.run_filter(SPACES_IFC2X3, 'Oak', validation='full')
        self.assertEqual(run.output_names(), {'FUR-01', 'FUR-02'})
        self.assertEqual(run.model.by_type('IfcSpace'), [])
        storey = run.model.by_type('IfcBuildingStorey')[0]
        for name in ('FUR-01', 'FUR-02'):
            element = run.element(name)
            self.assertEqual(element.ContainedInStructure[0].RelatingStructure, storey)
            self.assertEqual(element.ObjectPlacement.PlacementRelTo, storey.ObjectPlacement)
        before = self.world_matrices(SPACES_IFC2X3, {'FUR-01', 'FUR-02'})
        after = self.world_matrices(run.output, {'FUR-01', 'FUR-02'})
        for name in before:
            numpy.testing.assert_allclose(after[name], before[name], atol=1e-6)
        validation = run.result['engines']['batch']['validation']
        self.assertEqual(validation['schema_validation_errors'], 0)
        self.assertEqual(validation['orphan_local_placements'], 0)

    def test_ifc2x3_type_material_and_type_geometry(self):
        run = self.run_filter(SPACES_IFC2X3, 'Steel S235')
        self.assertEqual(run.kept(), {'C-01': ('KEEP', 'type'), 'C-02': ('KEEP', 'type')})
        self.assertEqual(len(run.model.by_type('IfcRepresentationMap')), 1)

    def test_material_list_and_extended_material_properties(self):
        run = self.run_filter(SPACES_IFC2X3, 'Aluminium')
        self.assertEqual(run.output_names(), {'WIN-01'})
        self.assertEqual(len(self.run_filter(SPACES_IFC2X3, 'Oak').model
                             .by_type('IfcExtendedMaterialProperties')), 1)

    def test_geometry_verification_passes_after_reparenting(self):
        from geometry_verification import compare_geometry
        run = self.run_filter(SPACES_IFC2X3, 'Oak;Ceramic;Steel S235')
        self.assertTrue(compare_geometry(SPACES_IFC2X3, run.output, notify=quiet)['passed'])

    def test_space_without_storey_ancestor_fails_closed(self):
        from filter_engine import export_ifc
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'filtered.ifc'
            with self.assertRaisesRegex(RuntimeError, 'no ancestor IfcBuildingStorey'):
                export_ifc(str(SPACES_IFC2X3), str(output), 'Orphan space material', notify=quiet)
            self.assertFalse(output.exists())

    def test_kept_window_without_host_wall_leaves_valid_ifc2x3(self):
        import numpy
        run = self.run_filter(SPACES_IFC2X3, 'Glass', validation='full')
        self.assertEqual(run.output_names(), {'WIN-01'})
        validation = run.result['engines']['batch']['validation']
        self.assertEqual(validation['schema_validation_errors'], 0)
        self.assertEqual(validation['orphan_local_placements'], 0)
        storey = run.model.by_type('IfcBuildingStorey')[0]
        self.assertEqual(run.element('WIN-01').ObjectPlacement.PlacementRelTo, storey.ObjectPlacement)
        before = self.world_matrices(SPACES_IFC2X3, {'WIN-01'})['WIN-01']
        after = self.world_matrices(run.output, {'WIN-01'})['WIN-01']
        numpy.testing.assert_allclose(after, before, atol=1e-6)

    def test_kept_opening_host_keeps_its_original_placement_chain(self):
        run = self.run_filter(SPACES_IFC2X3, 'Brick')
        wall = run.element('W-02')
        self.assertEqual(run.element('O-01').ObjectPlacement.PlacementRelTo, wall.ObjectPlacement)


class BridgeIfc4x3Model(ReferenceModelTestCase):
    def test_facility_parts_alignment_and_aggregated_rebar(self):
        run = self.run_filter(BRIDGE_IFC4X3, 'Concrete C35/45', validation='full')
        self.assertEqual(run.kept(), {'D-01': ('KEEP', 'direct'), 'P-01': ('KEEP', 'direct'),
                                      'RB-01': ('KEEP', 'parent_aggregate')})
        validation = run.result['engines']['batch']['validation']
        self.assertEqual(validation['retained_non_element_products'], {'IfcAlignment': 1})
        self.assertEqual(validation['schema_validation_errors'], 0)
        self.assertEqual(len(run.model.by_type('IfcBridgePart')), 2)
        self.assertEqual(run.model.by_type('IfcSpace'), [])

    def test_ifc4x3_only_element_class(self):
        run = self.run_filter(BRIDGE_IFC4X3, 'Elastomer')
        self.assertEqual(run.output_names(), {'BR-01'})
        self.assertTrue(run.element('BR-01').is_a('IfcBearing'))

    def test_space_inside_facility_part_currently_fails_closed(self):
        from filter_engine import export_ifc
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'filtered.ifc'
            with self.assertRaisesRegex(RuntimeError, 'no ancestor IfcBuildingStorey'):
                export_ifc(str(BRIDGE_IFC4X3), str(output), 'Cast iron', notify=quiet)
            self.assertFalse(output.exists())


class DuplicateGlobalIdModel(ReferenceModelTestCase):
    def test_filter_rejects_duplicate_globalid(self):
        from filter_engine import export_ifc
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'filtered.ifc'
            with self.assertRaisesRegex(ValueError, 'Duplicate IfcElement.GlobalId'):
                export_ifc(str(DUPLICATE_GLOBALID), str(output), 'Concrete', notify=quiet)
            self.assertFalse(output.exists())

    def test_inventory_rejects_duplicate_globalid(self):
        from material_inventory import scan_ifc_materials
        with self.assertRaisesRegex(ValueError, 'Duplicate IfcElement.GlobalId'):
            scan_ifc_materials(str(DUPLICATE_GLOBALID), notify=quiet)


if __name__ == '__main__':
    unittest.main()
