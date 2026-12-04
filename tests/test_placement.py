import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from batch_export import remove_unselected_spaces
from ifc_fixtures import ifcopenshell


@unittest.skipIf(ifcopenshell is None, 'Requires IfcOpenShell')
class NestedSpaceIntegration(unittest.TestCase):
    def test_repair_existing_containment_without_changing_world_coordinates(self):
        import numpy as np
        import ifcopenshell.util.placement
        from placement_repair import capture_world_placements, repair_reparented_placements
        f = ifcopenshell.file(schema='IFC2X3')
        guid = ifcopenshell.guid.new
        project = f.create_entity('IfcProject', GlobalId=guid())
        unit = f.create_entity('IfcSIUnit', UnitType='LENGTHUNIT', Name='METRE')
        project.UnitsInContext = f.create_entity('IfcUnitAssignment', Units=[unit])
        storey = f.create_entity('IfcBuildingStorey', GlobalId=guid())
        space = f.create_entity('IfcSpace', GlobalId=guid())
        column = f.create_entity('IfcColumn', GlobalId=guid())
        def place(parent, x):
            p = f.create_entity('IfcCartesianPoint', Coordinates=(float(x), 0., 0.))
            axis = f.create_entity('IfcAxis2Placement3D', Location=p)
            return f.create_entity('IfcLocalPlacement', PlacementRelTo=parent,
                                   RelativePlacement=axis)
        storey.ObjectPlacement = place(None, 100)
        space.ObjectPlacement = place(storey.ObjectPlacement, 10)
        column.ObjectPlacement = place(space.ObjectPlacement, 3)
        before = ifcopenshell.util.placement.get_local_placement(column.ObjectPlacement)
        snapshots = capture_world_placements(f, [column])
        self.assertEqual(repair_reparented_placements(
            f, snapshots, parents={column.id(): storey}), 1)
        after = ifcopenshell.util.placement.get_local_placement(column.ObjectPlacement)
        self.assertEqual(column.ObjectPlacement.PlacementRelTo, storey.ObjectPlacement)
        self.assertTrue(np.allclose(before, after, rtol=0, atol=1e-7))

    def test_parent_space_first_child_space_keeps_storey_and_world_coordinates(self):
        import numpy as np
        import ifcopenshell.util.placement
        f = ifcopenshell.file(schema='IFC4')
        guid = ifcopenshell.guid.new
        project = f.create_entity('IfcProject', GlobalId=guid())
        unit = f.create_entity('IfcSIUnit', UnitType='LENGTHUNIT', Name='METRE')
        project.UnitsInContext = f.create_entity('IfcUnitAssignment', Units=[unit])
        storey = f.create_entity('IfcBuildingStorey', GlobalId=guid())
        parent = f.create_entity('IfcSpace', GlobalId=guid())
        child = f.create_entity('IfcSpace', GlobalId=guid())
        column = f.create_entity('IfcColumn', GlobalId=guid())
        for a, b in ((project, storey), (storey, parent), (parent, child)):
            f.create_entity('IfcRelAggregates', GlobalId=guid(), RelatingObject=a,
                            RelatedObjects=[b])
        f.create_entity('IfcRelContainedInSpatialStructure', GlobalId=guid(),
                        RelatingStructure=child, RelatedElements=[column])
        def placement(parent_placement, x):
            point = f.create_entity('IfcCartesianPoint', Coordinates=(float(x), 0., 0.))
            axis = f.create_entity('IfcAxis2Placement3D', Location=point)
            return f.create_entity('IfcLocalPlacement', PlacementRelTo=parent_placement,
                                   RelativePlacement=axis)
        storey.ObjectPlacement = placement(None, 100.)
        parent.ObjectPlacement = placement(storey.ObjectPlacement, 10.)
        child.ObjectPlacement = placement(parent.ObjectPlacement, 5.)
        column.ObjectPlacement = placement(child.ObjectPlacement, 3.)
        before = ifcopenshell.util.placement.get_local_placement(column.ObjectPlacement)
        removed, moved = remove_unselected_spaces(f, notify=lambda _: None)
        after = ifcopenshell.util.placement.get_local_placement(column.ObjectPlacement)
        self.assertEqual((removed, moved), (2, 1))
        self.assertEqual(len(f.by_type('IfcSpace')), 0)
        self.assertTrue(np.allclose(before, after, atol=1e-7, rtol=0))
        self.assertEqual(column.ObjectPlacement.PlacementRelTo, storey.ObjectPlacement)
        self.assertEqual(f.by_type('IfcRelContainedInSpatialStructure')[0].RelatingStructure, storey)


@unittest.skipIf(ifcopenshell is None, 'Requires IfcOpenShell')
class ReparentedPlacementIntegration(unittest.TestCase):
    def test_reparent_preserves_global_placement_and_removes_space(self):
        import numpy as np
        import ifcopenshell.util.placement
        f = ifcopenshell.file(schema='IFC4')
        p = f.create_entity('IfcProject', GlobalId=ifcopenshell.guid.new())
        unit = f.create_entity('IfcSIUnit', UnitType='LENGTHUNIT', Name='METRE')
        p.UnitsInContext = f.create_entity('IfcUnitAssignment', Units=[unit])
        storey = f.create_entity('IfcBuildingStorey', GlobalId=ifcopenshell.guid.new())
        space = f.create_entity('IfcSpace', GlobalId=ifcopenshell.guid.new())
        wall = f.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new())
        f.create_entity('IfcRelAggregates', GlobalId=ifcopenshell.guid.new(),
                        RelatingObject=p, RelatedObjects=[storey])
        f.create_entity('IfcRelAggregates', GlobalId=ifcopenshell.guid.new(),
                        RelatingObject=storey, RelatedObjects=[space])
        f.create_entity('IfcRelContainedInSpatialStructure', GlobalId=ifcopenshell.guid.new(),
                        RelatingStructure=space, RelatedElements=[wall])
        def placement(parent, x):
            point=f.create_entity('IfcCartesianPoint', Coordinates=(float(x),0.,0.))
            axis=f.create_entity('IfcAxis2Placement3D', Location=point)
            return f.create_entity('IfcLocalPlacement', PlacementRelTo=parent, RelativePlacement=axis)
        storey.ObjectPlacement = placement(None, 100)
        space.ObjectPlacement = placement(storey.ObjectPlacement, 10)
        wall.ObjectPlacement = placement(space.ObjectPlacement, 3)
        old = ifcopenshell.util.placement.get_local_placement(wall.ObjectPlacement)
        removed, moved = remove_unselected_spaces(f, lambda _:None)
        self.assertEqual((removed,moved),(1,1))
        new = ifcopenshell.util.placement.get_local_placement(wall.ObjectPlacement)
        self.assertTrue(np.allclose(old,new, atol=1e-7))
        self.assertEqual(wall.ObjectPlacement.PlacementRelTo, storey.ObjectPlacement)
        self.assertEqual(len(f.by_type('IfcSpace')),0)


@unittest.skipIf(ifcopenshell is None, 'Requires IfcOpenShell')
class PlacementUnitIntegration(unittest.TestCase):
    def test_project_millimetres_are_converted_to_si_before_repair(self):
        import numpy as np
        from placement_repair import _world_placement_si
        import ifcopenshell.util.placement
        f = ifcopenshell.file(schema='IFC4')
        project = f.create_entity('IfcProject', GlobalId=ifcopenshell.guid.new())
        unit = f.create_entity('IfcSIUnit', UnitType='LENGTHUNIT', Name='METRE', Prefix='MILLI')
        project.UnitsInContext = f.create_entity('IfcUnitAssignment', Units=[unit])
        point = f.create_entity('IfcCartesianPoint', Coordinates=(1200.0, 0.0, 0.0))
        axis = f.create_entity('IfcAxis2Placement3D', Location=point)
        placement = f.create_entity('IfcLocalPlacement', RelativePlacement=axis)
        project_matrix = ifcopenshell.util.placement.get_local_placement(placement)
        si_matrix = _world_placement_si(f, placement)
        self.assertAlmostEqual(project_matrix[0, 3], 1200.0)
        self.assertAlmostEqual(si_matrix[0, 3], 1.2)
        self.assertTrue(np.allclose(project_matrix[:3,:3], si_matrix[:3,:3]))


if __name__ == '__main__':
    unittest.main()
