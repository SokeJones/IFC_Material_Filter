import importlib.util
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from batch_export import (assert_support_shells_geometry_free, count_unreachable_entities,
                          forward_refs, prune_unused_type_declarations, reachable_ids,
                          retained_context_product_counts)
from fakes import FakeEntity
from reachability_diagnostics import ReachabilityDiagnostics


class MockGraph:
    schema = 'IFC4'

    def __init__(self, relations=None, types=None, inverse=None):
        self.relations = relations or []
        self.types = types or []
        self.inverse = inverse or {}
        self.removed = []

    def by_type(self, name):
        if name == 'IfcRelDeclares':
            return self.relations
        if name == 'IfcRelDefinesByType':
            return self.types
        if name == 'IfcProduct':
            return []
        raise AssertionError(name)

    def remove(self, entity):
        self.removed.append(entity)

    def get_inverse(self, entity):
        return self.inverse.get(entity.id(), [])


class MockDeclares:
    def __init__(self, definitions):
        self.RelatedDefinitions = tuple(definitions)


class MockTypeRelation:
    def __init__(self, typ, objects):
        self.RelatingType = typ
        self.RelatedObjects = tuple(objects)


class ReachabilityTests(unittest.TestCase):
    def test_reachability_preserves_shared_nodes(self):
        geom = FakeEntity(5, 'IfcShapeRepresentation')
        one = FakeEntity(1, 'IfcShapeRepresentation', (geom,))
        two = FakeEntity(2, 'IfcShapeRepresentation', (geom,))
        unused = FakeEntity(9, 'IfcShapeRepresentation')
        self.assertEqual(reachable_ids([one, two]), {1, 2, 5})
        self.assertNotIn(unused.id(), reachable_ids([one, two]))

    def test_zero_id_transient_does_not_enter_serialized_keep_set(self):
        real = FakeEntity(7, 'IfcShapeRepresentation')
        inline = FakeEntity(0, 'IfcShapeRepresentation', (real,))
        root = FakeEntity(1, 'IfcShapeRepresentation', (inline,))
        self.assertEqual(reachable_ids([root]), {1, 7})

    def test_forward_relationship_refs_are_discovered(self):
        item = FakeEntity(2, 'IfcShapeRepresentation')
        root = FakeEntity(1, 'IfcShapeRepresentation', ((item,),))
        self.assertEqual(list(forward_refs(root)), [item])

    def test_preserves_material_properties_and_shape_aspects_only_for_roots(self):
        mat = FakeEntity(1, 'IfcMaterial')
        prop = FakeEntity(2, 'IfcMaterialProperties', refs=(mat,))
        unused = FakeEntity(99, 'IfcMaterialProperties')
        shape = FakeEntity(3, 'IfcProductDefinitionShape')
        aspect = FakeEntity(4, 'IfcShapeAspect', refs=(shape,))
        layer_set = FakeEntity(5, 'IfcMaterialLayerSet')
        layer_prop = FakeEntity(6, 'IfcMaterialProperties', refs=(layer_set,))
        graph = MockGraph(inverse={1: [prop, unused], 3: [aspect], 5: [layer_prop]})
        graph.inverse[1] = [prop]
        live = reachable_ids([mat, shape, layer_set], graph)
        self.assertEqual(live, {1, 2, 3, 4, 5, 6})
        self.assertNotIn(99, live)


class ReachabilityDiagnosticsTests(unittest.TestCase):
    def test_reachability_diagnostics_do_not_change_selection(self):
        child = FakeEntity(2, 'IfcCartesianPoint')
        inline = FakeEntity(0, 'IfcCartesianPoint', (child,))
        root = FakeEntity(1, 'IfcWall', (inline,))
        d = ReachabilityDiagnostics()
        self.assertEqual(reachable_ids([root]), reachable_ids([root], diagnostics=d))
        self.assertEqual(d.report()['visited_serialized_entities'], 2)
        self.assertEqual(d.report()['transient_inline_visits'], 1)
        self.assertEqual(d.report()['first_discovery_path'][0]['name'], 'root')

    def test_inverse_discovery_reports_source_and_relationship_class(self):
        owner = FakeEntity(1, 'IfcWall', supers={'IfcObjectDefinition'})
        inverse = FakeEntity(3, 'IfcRelDefinesByProperties', supers={'IfcRelationship'})

        class FakeModel:
            def get_inverse(self, obj):
                return [inverse] if obj.id() == 1 else []

        diag = ReachabilityDiagnostics()
        self.assertEqual(reachable_ids([owner], FakeModel(), diag), {1, 3})
        r = diag.report()
        self.assertEqual(r['newly_discovered_inverse_relationship_classes'][0]['name'],
                         'IfcRelDefinesByProperties')
        self.assertEqual(r['largest_inverse_fanout_sources'][0]['source_step'], 1)
        self.assertEqual(r['first_discovery_path'][0]['count'], 1)


class TypeDeclarationTests(unittest.TestCase):
    def test_unused_product_type_removed_but_other_declarations_preserved(self):
        used = FakeEntity(1, 'IfcWallType', supers={'IfcTypeProduct'})
        unused = FakeEntity(2, 'IfcWallType', supers={'IfcTypeProduct'})
        template = FakeEntity(3, 'IfcPropertySetTemplate')
        rel = MockDeclares([used, unused, template])
        graph = MockGraph([rel], [MockTypeRelation(used, [FakeEntity(5, 'IfcWall')])])
        self.assertEqual(prune_unused_type_declarations(graph, lambda _: None), (1, 0))
        self.assertEqual(rel.RelatedDefinitions, (used, template))

    def test_empty_ifc4_type_declaration_is_deleted(self):
        orphan = FakeEntity(1, 'IfcWallType', supers={'IfcTypeProduct'})
        rel = MockDeclares([orphan])
        graph = MockGraph([rel])
        self.assertEqual(prune_unused_type_declarations(graph, lambda _: None), (1, 1))
        self.assertEqual(graph.removed, [rel])

    def test_ifc2x3_never_reads_nonexistent_declarations(self):
        graph = MockGraph()
        graph.schema = 'IFC2X3'
        self.assertEqual(prune_unused_type_declarations(graph), (0, 0))


class ContextProductTests(unittest.TestCase):
    def test_context_class_reporting_ignores_spatial_and_elements(self):
        items = [FakeEntity(1, 'IfcWall', supers={'IfcElement'}),
                 FakeEntity(2, 'IfcBuildingStorey', supers={'IfcSpatialStructureElement'}),
                 FakeEntity(3, 'IfcGrid'), FakeEntity(4, 'IfcAnnotation')]

        class Graph(MockGraph):
            def by_type(self, name):
                return items if name == 'IfcProduct' else super().by_type(name)

        self.assertEqual(retained_context_product_counts(Graph()),
                         {'IfcAnnotation': 1, 'IfcGrid': 1})


class ShellElement:
    def __init__(self, guid, representation=None, opening=False, types=()):
        self.GlobalId = guid
        self.Representation = representation
        self.opening = opening
        self.IsTypedBy = types

    def is_a(self, ifc_class):
        return ifc_class == 'IfcOpeningElement' and self.opening


class ShellFile:
    def __init__(self, elements):
        self.elements = elements

    def by_type(self, name):
        assert name == 'IfcElement'
        return self.elements


class ShellInvariantTests(unittest.TestCase):
    def test_shell_representation_is_rejected(self):
        model = ShellFile([ShellElement('KEEP', object()), ShellElement('SHELL', object())])
        with self.assertRaisesRegex(RuntimeError, 'support shell'):
            assert_support_shells_geometry_free(model, {'KEEP'}, {'SHELL'})

    def test_shell_type_mapped_representation_is_rejected(self):
        class Type:
            RepresentationMaps = [object()]

        class Rel:
            RelatingType = Type()

        model = ShellFile([ShellElement('SHELL', types=[Rel()])])
        with self.assertRaisesRegex(RuntimeError, 'support shell'):
            assert_support_shells_geometry_free(model, set(), {'SHELL'})

    def test_geometry_free_shell_and_represented_opening_are_allowed(self):
        model = ShellFile([ShellElement('KEEP', object()), ShellElement('SHELL'),
                           ShellElement('OPENING', object(), opening=True)])
        self.assertEqual(assert_support_shells_geometry_free(
            model, {'KEEP'}, {'SHELL', 'OPENING'}), 2)


class UnreachableCountTests(unittest.TestCase):
    def test_uses_model_length_without_iterating(self):
        class Model:
            def __len__(self):
                return 10

            def __iter__(self):
                raise AssertionError('Should not iterate six million entities')

        self.assertEqual(count_unreachable_entities(Model(), {1, 2, 3}), 7)

    def test_falls_back_on_iterable_without_len(self):
        class Model:
            def __iter__(self):
                return iter([FakeEntity(1, 'X'), FakeEntity(2, 'X'), FakeEntity(3, 'X')])

        self.assertEqual(count_unreachable_entities(Model(), {1, 3}), 1)

    def test_len_raises_typeerror_and_iteration_fallback_succeeds(self):
        class Model:
            def __len__(self):
                raise TypeError('object of type file has no len()')

            def __iter__(self):
                return iter((FakeEntity(11, 'X'), FakeEntity(22, 'X'), FakeEntity(33, 'X')))

        self.assertEqual(count_unreachable_entities(Model(), {11, 33}), 1)

    @unittest.skipUnless(importlib.util.find_spec('ifcopenshell'), 'Requires IfcOpenShell')
    def test_ifcopenshell_fallback_matches_actual_step_records(self):
        import ifcopenshell
        model = ifcopenshell.file(schema='IFC4')
        a = model.create_entity('IfcCartesianPoint', Coordinates=(0.0, 0.0, 0.0))
        model.create_entity('IfcCartesianPoint', Coordinates=(2.0, 0.0, 0.0))
        reachable = {a.id()}
        expected = sum(1 for entity in model if entity.id() not in reachable)
        self.assertEqual(expected, 1)
        self.assertEqual(count_unreachable_entities(model, reachable), expected)


if __name__ == '__main__':
    unittest.main()
