import math
import sys
import uuid
from pathlib import Path

import ifcopenshell
import ifcopenshell.guid

MODEL_DIR = Path(__file__).resolve().parent
GUID_NAMESPACE = uuid.UUID('6f1c2a52-6a43-4f4e-9d2b-7c1f0e5a9b11')
FIXED_TIMESTAMP = '2026-12-04T00:00:00'


def stable_guid(model_key, element_key):
    return ifcopenshell.guid.compress(uuid.uuid5(GUID_NAMESPACE, f'{model_key}/{element_key}').hex)


class ModelBuilder:
    def __init__(self, model_key, schema, length_prefix=None):
        self.key = model_key
        self.f = ifcopenshell.file(schema=schema)
        self.f.header.file_name.name = f'{model_key}.ifc'
        self.f.header.file_name.time_stamp = FIXED_TIMESTAMP
        self.f.header.file_description.description = (f'IFC Material Filter test model {model_key}',)
        self.is_ifc2x3 = schema.upper().startswith('IFC2X3')
        self.owner_history = self._owner_history() if self.is_ifc2x3 else None
        self.length_scale = 0.001 if length_prefix == 'MILLI' else 1.0
        self.project = self.root('IfcProject', 'project', Name=f'Test model {model_key}',
                                 UnitsInContext=self._units(length_prefix))
        self.origin = self.axis()
        self.context = self.f.create_entity(
            'IfcGeometricRepresentationContext', ContextType='Model', CoordinateSpaceDimension=3,
            Precision=1e-5, WorldCoordinateSystem=self.origin)
        self.body = self.f.create_entity(
            'IfcGeometricRepresentationSubContext', ContextIdentifier='Body', ContextType='Model',
            ParentContext=self.context, TargetView='MODEL_VIEW')
        self.project.RepresentationContexts = [self.context]
        self.styles = {}
        self.layers = {}

    def _owner_history(self):
        person = self.f.create_entity('IfcPerson', FamilyName='Tester')
        organization = self.f.create_entity('IfcOrganization', Name='IFC Material Filter tests')
        user = self.f.create_entity('IfcPersonAndOrganization', ThePerson=person,
                                    TheOrganization=organization)
        application = self.f.create_entity(
            'IfcApplication', ApplicationDeveloper=organization, Version='1',
            ApplicationFullName='generate_test_models.py', ApplicationIdentifier='ifc-mf-tests')
        return self.f.create_entity('IfcOwnerHistory', OwningUser=user, OwningApplication=application,
                                    ChangeAction='NOCHANGE', CreationDate=1764806400)

    def _units(self, length_prefix):
        units = [
            self.f.create_entity('IfcSIUnit', UnitType='LENGTHUNIT', Prefix=length_prefix, Name='METRE'),
            self.f.create_entity('IfcSIUnit', UnitType='AREAUNIT', Name='SQUARE_METRE'),
            self.f.create_entity('IfcSIUnit', UnitType='VOLUMEUNIT', Name='CUBIC_METRE'),
            self.f.create_entity('IfcSIUnit', UnitType='PLANEANGLEUNIT', Name='RADIAN'),
        ]
        return self.f.create_entity('IfcUnitAssignment', Units=units)

    def root(self, ifc_class, element_key, **attributes):
        if self.owner_history is not None:
            attributes.setdefault('OwnerHistory', self.owner_history)
        return self.f.create_entity(ifc_class, GlobalId=stable_guid(self.key, element_key), **attributes)

    def point(self, *coordinates):
        return self.f.create_entity('IfcCartesianPoint', Coordinates=tuple(float(c) for c in coordinates))

    def direction(self, *ratios):
        return self.f.create_entity('IfcDirection', DirectionRatios=tuple(float(r) for r in ratios))

    def axis(self, x=0.0, y=0.0, z=0.0, rotation_degrees=0.0):
        if not rotation_degrees:
            return self.f.create_entity('IfcAxis2Placement3D', Location=self.point(x, y, z))
        angle = math.radians(rotation_degrees)
        return self.f.create_entity(
            'IfcAxis2Placement3D', Location=self.point(x, y, z), Axis=self.direction(0, 0, 1),
            RefDirection=self.direction(math.cos(angle), math.sin(angle), 0))

    def placement(self, relative_to=None, x=0.0, y=0.0, z=0.0, rotation_degrees=0.0):
        parent = relative_to.ObjectPlacement if relative_to is not None else None
        return self.f.create_entity('IfcLocalPlacement', PlacementRelTo=parent,
                                    RelativePlacement=self.axis(x, y, z, rotation_degrees))

    def spatial(self, ifc_class, element_key, name, parent, x=0.0, y=0.0, z=0.0,
                rotation_degrees=0.0, **attributes):
        if self.is_ifc2x3 or ifc_class in ('IfcSite', 'IfcBuilding', 'IfcBuildingStorey', 'IfcSpace'):
            attributes.setdefault('CompositionType', 'ELEMENT')
        relative_to = parent if parent is not None and parent.is_a('IfcProduct') else None
        entity = self.root(ifc_class, element_key, Name=name,
                           ObjectPlacement=self.placement(relative_to, x, y, z, rotation_degrees),
                           **attributes)
        self.aggregate(parent, [entity], f'{element_key}-decomposes')
        return entity

    def aggregate(self, parent, children, relation_key):
        return self.root('IfcRelAggregates', relation_key, RelatingObject=parent, RelatedObjects=children)

    def nest(self, parent, children, relation_key):
        return self.root('IfcRelNests', relation_key, RelatingObject=parent, RelatedObjects=children)

    def contain(self, structure, elements, relation_key):
        return self.root('IfcRelContainedInSpatialStructure', relation_key,
                         RelatingStructure=structure, RelatedElements=elements)

    def surface_style(self, name, rgb):
        if name not in self.styles:
            colour = self.f.create_entity('IfcColourRgb', Red=rgb[0], Green=rgb[1], Blue=rgb[2])
            rendering = self.f.create_entity('IfcSurfaceStyleRendering', SurfaceColour=colour,
                                             Transparency=0.0, ReflectanceMethod='NOTDEFINED')
            self.styles[name] = self.f.create_entity('IfcSurfaceStyle', Name=name, Side='BOTH',
                                                     Styles=[rendering])
        return self.styles[name]

    def style_item(self, item, style):
        if self.is_ifc2x3:
            assignment = self.f.create_entity('IfcPresentationStyleAssignment', Styles=[style])
            return self.f.create_entity('IfcStyledItem', Item=item, Styles=[assignment])
        return self.f.create_entity('IfcStyledItem', Item=item, Styles=[style])

    def box_representation(self, dx, dy, dz, style_name=None, rgb=(0.7, 0.7, 0.7)):
        position = self.f.create_entity('IfcAxis2Placement2D', Location=self.f.create_entity(
            'IfcCartesianPoint', Coordinates=(float(dx) / 2, float(dy) / 2)))
        profile = self.f.create_entity('IfcRectangleProfileDef', ProfileType='AREA', Position=position,
                                       XDim=float(dx), YDim=float(dy))
        solid = self.f.create_entity('IfcExtrudedAreaSolid', SweptArea=profile, Position=self.axis(),
                                     ExtrudedDirection=self.direction(0, 0, 1), Depth=float(dz))
        if style_name:
            self.style_item(solid, self.surface_style(style_name, rgb))
        return self.f.create_entity('IfcShapeRepresentation', ContextOfItems=self.body,
                                    RepresentationIdentifier='Body', RepresentationType='SweptSolid',
                                    Items=[solid])

    def box_shape(self, dx, dy, dz, style_name=None, layer=None):
        representation = self.box_representation(dx, dy, dz, style_name)
        if layer:
            self.layers.setdefault(layer, []).append(representation)
        return self.f.create_entity('IfcProductDefinitionShape', Representations=[representation])

    def type_map(self, dx, dy, dz):
        return self.f.create_entity('IfcRepresentationMap', MappingOrigin=self.axis(),
                                    MappedRepresentation=self.box_representation(dx, dy, dz))

    def mapped_shape(self, representation_map):
        operator = self.f.create_entity('IfcCartesianTransformationOperator3D', LocalOrigin=self.point(0, 0, 0))
        item = self.f.create_entity('IfcMappedItem', MappingSource=representation_map, MappingTarget=operator)
        representation = self.f.create_entity(
            'IfcShapeRepresentation', ContextOfItems=self.body, RepresentationIdentifier='Body',
            RepresentationType='MappedRepresentation', Items=[item])
        return self.f.create_entity('IfcProductDefinitionShape', Representations=[representation])

    def element(self, ifc_class, tag, description, placed_in, x=0.0, y=0.0, z=0.0, size=None,
                rotation_degrees=0.0, layer=None, style=None, **attributes):
        shape = self.box_shape(*size, style_name=style, layer=layer) if size else None
        return self.root(ifc_class, tag, Name=tag, Description=description, Tag=tag,
                         ObjectPlacement=self.placement(placed_in, x, y, z, rotation_degrees),
                         Representation=shape, **attributes)

    def material(self, name, category=None):
        attributes = {'Name': name}
        if not self.is_ifc2x3 and category:
            attributes['Category'] = category
        return self.f.create_entity('IfcMaterial', **attributes)

    def layer_set_usage(self, name, layers):
        material_layers = [self.f.create_entity('IfcMaterialLayer', Material=material,
                                                LayerThickness=float(thickness))
                           for material, thickness in layers]
        layer_set = self.f.create_entity('IfcMaterialLayerSet', MaterialLayers=material_layers,
                                         LayerSetName=name)
        return self.f.create_entity('IfcMaterialLayerSetUsage', ForLayerSet=layer_set,
                                    LayerSetDirection='AXIS2', DirectionSense='POSITIVE',
                                    OffsetFromReferenceLine=0.0)

    def profile_set_usage(self, name, material, dx, dy):
        profile = self.f.create_entity('IfcRectangleProfileDef', ProfileType='AREA', ProfileName=name,
                                       XDim=float(dx), YDim=float(dy))
        material_profile = self.f.create_entity('IfcMaterialProfile', Name=name, Material=material,
                                                Profile=profile)
        profile_set = self.f.create_entity('IfcMaterialProfileSet', Name=name,
                                           MaterialProfiles=[material_profile])
        return self.f.create_entity('IfcMaterialProfileSetUsage', ForProfileSet=profile_set, CardinalPoint=5)

    def constituent_set(self, name, parts):
        constituents = [self.f.create_entity('IfcMaterialConstituent', Name=label, Material=material,
                                             Fraction=float(fraction))
                        for label, material, fraction in parts]
        return self.f.create_entity('IfcMaterialConstituentSet', Name=name,
                                    MaterialConstituents=constituents)

    def associate(self, objects, material_definition, relation_key):
        return self.root('IfcRelAssociatesMaterial', relation_key, RelatedObjects=objects,
                         RelatingMaterial=material_definition)

    def define_type(self, objects, product_type, relation_key):
        return self.root('IfcRelDefinesByType', relation_key, RelatedObjects=objects,
                         RelatingType=product_type)

    def property_set(self, objects, name, values, relation_key):
        properties = [self.f.create_entity('IfcPropertySingleValue', Name=key,
                                           NominalValue=self.f.create_entity('IfcLabel', value))
                      for key, value in values.items()]
        pset = self.root('IfcPropertySet', f'{relation_key}-pset', Name=name, HasProperties=properties)
        return self.root('IfcRelDefinesByProperties', relation_key, RelatedObjects=objects,
                         RelatingPropertyDefinition=pset)

    def material_property(self, material, name, key, value):
        prop = self.f.create_entity('IfcPropertySingleValue', Name=key,
                                    NominalValue=self.f.create_entity('IfcReal', float(value)))
        if self.is_ifc2x3:
            return self.f.create_entity('IfcExtendedMaterialProperties', Material=material,
                                        ExtendedProperties=[prop], Name=name)
        return self.f.create_entity('IfcMaterialProperties', Name=name, Properties=[prop], Material=material)

    def material_colour(self, material, style_name, rgb):
        styled = self.style_item(None, self.surface_style(style_name, rgb))
        representation = self.f.create_entity('IfcStyledRepresentation', ContextOfItems=self.context,
                                              RepresentationIdentifier='Style',
                                              RepresentationType='Material', Items=[styled])
        return self.f.create_entity('IfcMaterialDefinitionRepresentation', Representations=[representation],
                                    RepresentedMaterial=material)

    def void(self, host, opening, relation_key):
        return self.root('IfcRelVoidsElement', relation_key, RelatingBuildingElement=host,
                         RelatedOpeningElement=opening)

    def fill(self, opening, filler, relation_key):
        return self.root('IfcRelFillsElement', relation_key, RelatingOpeningElement=opening,
                         RelatedBuildingElement=filler)

    def write(self, output_dir):
        for name, representations in self.layers.items():
            self.f.create_entity('IfcPresentationLayerAssignment', Name=name, AssignedItems=representations)
        path = Path(output_dir) / f'{self.key}.ifc'
        self.f.write(str(path))
        return path


def building_skeleton(builder, storey_z=0.0, site_offset=(0.0, 0.0), site_rotation=0.0, storey_rotation=0.0):
    site = builder.spatial('IfcSite', 'site', 'Test site', builder.project,
                           site_offset[0], site_offset[1], 0.0, site_rotation)
    building = builder.spatial('IfcBuilding', 'building', 'Test building', site)
    storey = builder.spatial('IfcBuildingStorey', 'storey-00', 'Level 00', building,
                             z=storey_z, rotation_degrees=storey_rotation)
    return site, building, storey


def build_01_ifc4_material_resolution(output_dir=MODEL_DIR):
    b = ModelBuilder('01_ifc4_material_resolution', 'IFC4')
    _, _, storey = building_skeleton(b)

    concrete = b.material('Concrete', 'Concrete')
    concrete_lower = b.material('concrete', 'Concrete')
    insulation = b.material('Insulation')
    gypsum = b.material('Gypsum board')
    brick = b.material('Brick')
    steel = b.material('Steel S355', 'Steel')
    glulam = b.material('Timber, glulam GL24h', 'Wood')
    rebar = b.material('Reinforcement steel', 'Steel')
    glass = b.material('Glass ')
    b.material('Unused material')
    unused_type_material = b.material('Unused type material')
    b.material_property(concrete, 'Pset_MaterialCommon', 'MassDensity', 2400)
    b.material_colour(concrete, 'Concrete grey', (0.6, 0.6, 0.6))

    w01 = b.element('IfcWall', 'W-01', 'Direct IfcMaterial Concrete; hosts opening O-01 with door D-01',
                    storey, 0, 0, 0, (6.0, 0.25, 3.0), layer='A-WALL', style='Concrete grey')
    w02 = b.element('IfcWall', 'W-02', 'Layer set usage Concrete + Insulation + Gypsum board',
                    storey, 0, 3, 0, (6.0, 0.3125, 3.0), layer='A-WALL', style='Concrete grey')
    w03 = b.element('IfcWall', 'W-03', 'Layer set usage Brick + Insulation',
                    storey, 0, 6, 0, (6.0, 0.215, 3.0), layer='A-WALL', style='Brick red')
    s01 = b.element('IfcSlab', 'S-01', 'Direct IfcMaterial lowercase concrete (case variant)',
                    storey, 7, 0, 0, (4.0, 4.0, 0.2), layer='A-SLAB')
    s02 = b.element('IfcSlab', 'S-02', 'Direct Concrete through the relationship shared with W-01',
                    storey, 7, 5, 0, (4.0, 4.0, 0.2), layer='A-SLAB')
    b01 = b.element('IfcBeam', 'B-01', 'Material profile set usage Steel S355',
                    storey, 0, 0, 3.0, (6.0, 0.2, 0.4), layer='S-BEAM')
    f01 = b.element('IfcFooting', 'F-01', 'Constituent set Concrete + Reinforcement steel',
                    storey, 12, 0, -1.0, (2.0, 2.0, 1.0))
    p01 = b.element('IfcPlate', 'P-01', "Direct IfcMaterial named 'Glass ' with trailing space",
                    storey, 12, 3, 0, (1.0, 0.02, 2.0))
    x01 = b.element('IfcBuildingElementProxy', 'X-01', 'No material at all', storey, 12, 6, 0, (0.5, 0.5, 0.5))

    column_type = b.root('IfcColumnType', 'CT-01', Name='CT-01 Steel column type', PredefinedType='COLUMN',
                         RepresentationMaps=[b.type_map(0.3, 0.3, 3.0)])
    c01 = b.element('IfcColumn', 'C-01', 'Type-inherited Steel S355 from CT-01, mapped type geometry',
                    storey, 16, 0, 0)
    c02 = b.element('IfcColumn', 'C-02', 'Typed by CT-01 but direct Timber, glulam GL24h overrides the type',
                    storey, 16, 3, 0)
    c01.Representation = b.mapped_shape(column_type.RepresentationMaps[0])
    c02.Representation = b.mapped_shape(column_type.RepresentationMaps[0])
    unused_wall_type = b.root('IfcWallType', 'WT-UNUSED', Name='WT-UNUSED type without occurrences',
                              PredefinedType='STANDARD', RepresentationMaps=[b.type_map(1.0, 0.2, 3.0)])

    o01 = b.element('IfcOpeningElement', 'O-01', 'Opening in W-01, filled by D-01',
                    w01, 2.0, -0.05, 0, (1.0, 0.35, 2.1))
    d01 = b.element('IfcDoor', 'D-01', 'Door with Timber, glulam GL24h filling O-01',
                    o01, 0, 0.05, 0, (1.0, 0.05, 2.1))

    b.contain(storey, [w01, w02, w03, s01, s02, b01, f01, p01, x01, c01, c02, d01], 'storey-00-contains')
    b.void(w01, o01, 'void-W-01')
    b.fill(o01, d01, 'fill-O-01')
    b.define_type([c01, c02], column_type, 'type-CT-01')
    b.root('IfcRelDeclares', 'declares-types', RelatingContext=b.project,
           RelatedDefinitions=[column_type, unused_wall_type])

    b.associate([w01, s02], concrete, 'mat-concrete-direct')
    b.associate([w02], b.layer_set_usage('Concrete 200 + Insulation 100 + Gypsum 12.5',
                                         [(concrete, 0.2), (insulation, 0.1), (gypsum, 0.0125)]), 'mat-W-02')
    b.associate([w03], b.layer_set_usage('Brick 115 + Insulation 100',
                                         [(brick, 0.115), (insulation, 0.1)]), 'mat-W-03')
    b.associate([s01], concrete_lower, 'mat-S-01')
    b.associate([b01], b.profile_set_usage('Steel S355 200x400', steel, 0.2, 0.4), 'mat-B-01')
    b.associate([f01], b.constituent_set('Reinforced concrete', [('Matrix', concrete, 0.97),
                                                                 ('Reinforcement', rebar, 0.03)]), 'mat-F-01')
    b.associate([p01], glass, 'mat-P-01')
    b.associate([column_type], steel, 'mat-CT-01')
    b.associate([c02, d01], glulam, 'mat-glulam')
    b.associate([unused_wall_type], unused_type_material, 'mat-WT-UNUSED')

    b.property_set([w01, w02, w03], 'Pset_WallCommon', {'IsExternal': 'yes'}, 'pset-walls')
    b.property_set([w01, s02, f01], 'Custom_Structural', {'LoadBearing': 'yes'}, 'pset-structural')
    return b.write(output_dir)


def build_02_ifc4_assemblies_and_nesting(output_dir=MODEL_DIR):
    b = ModelBuilder('02_ifc4_assemblies_and_nesting', 'IFC4')
    _, _, storey = building_skeleton(b)

    steel = b.material('Steel S355', 'Steel')
    timber = b.material('Timber')
    aluminium = b.material('Aluminium')
    brick = b.material('Brick')
    insulation = b.material('Insulation')
    guard = b.material('Type-geometry shell guard')

    a01 = b.element('IfcElementAssembly', 'A-01', 'Steel S355 assembly with own geometry',
                    storey, 0, 0, 0, (2.0, 2.0, 0.1), PredefinedType='TRUSS')
    a01_1 = b.element('IfcPlate', 'A-01.1', 'No material; child of A-01 (depth 1)', a01, 0, 0, 0.1, (1.0, 1.0, 0.02))
    a01_2 = b.element('IfcMember', 'A-01.2', 'Own Timber material; child of A-01', a01, 1, 0, 0.1, (0.1, 1.0, 0.1))
    a01_3 = b.element('IfcElementAssembly', 'A-01.3', 'No material, no geometry; child of A-01',
                      a01, 0, 1, 0.1, PredefinedType='BRACED_FRAME')
    a01_3_1 = b.element('IfcMechanicalFastener', 'A-01.3.1', 'No material; grandchild of A-01 (depth 2)',
                        a01_3, 0, 0, 0, (0.05, 0.05, 0.1))

    a03 = b.element('IfcElementAssembly', 'A-03', 'Steel S355 assembly; its child A-03.1 is Aluminium',
                    storey, 4, 0, 0, (1.0, 1.0, 0.1), PredefinedType='RIGID_FRAME')
    a03_1 = b.element('IfcElementAssembly', 'A-03.1', 'Aluminium assembly: boundary for parent climbing',
                      a03, 0, 0, 0.1, (0.5, 0.5, 0.1), PredefinedType='RIGID_FRAME')
    a03_1_1 = b.element('IfcPlate', 'A-03.1.1', 'No material; parent is Aluminium, grandparent is Steel',
                        a03_1, 0, 0, 0.1, (0.3, 0.3, 0.02))

    a04 = b.element('IfcElementAssembly', 'A-04', 'No material, own geometry: becomes a geometry-free support shell',
                    storey, 8, 0, 0, (3.0, 0.5, 0.5), PredefinedType='GIRDER')
    a04_1 = b.element('IfcBeam', 'A-04.1', 'Steel S355 beam inside material-free assembly A-04',
                      a04, 0, 0, 0, (3.0, 0.2, 0.3))
    a04_2 = b.element('IfcBeam', 'A-04.2', 'Timber beam inside material-free assembly A-04',
                      a04, 0, 0.3, 0, (3.0, 0.2, 0.3))

    w10 = b.element('IfcWall', 'W-10', 'Wall made of parts, no own material, own geometry, hosts O-10',
                    storey, 0, 4, 0, (5.0, 0.3, 3.0))
    w10_1 = b.element('IfcBuildingElementPart', 'W-10.1', 'Brick part of W-10', w10, 0, 0, 0, (5.0, 0.115, 3.0))
    w10_2 = b.element('IfcBuildingElementPart', 'W-10.2', 'Insulation part of W-10', w10, 0, 0.115, 0, (5.0, 0.1, 3.0))
    o10 = b.element('IfcOpeningElement', 'O-10', 'Opening in shell wall W-10', w10, 2, -0.05, 0, (1.0, 0.4, 2.0))

    n01 = b.element('IfcColumn', 'N-01', 'Steel S355 column nesting base plate N-01.1',
                    storey, 12, 0, 0, (0.3, 0.3, 3.0))
    n01_1 = b.element('IfcDiscreteAccessory', 'N-01.1', 'No material; nested (IfcRelNests) in N-01',
                      n01, -0.1, -0.1, -0.02, (0.5, 0.5, 0.02))

    guard_type = b.root('IfcElementAssemblyType', 'GT-01', Name='GT-01 assembly type with mapped geometry',
                        PredefinedType='USERDEFINED', ElementType='Guard assembly',
                        RepresentationMaps=[b.type_map(1.0, 1.0, 1.0)])
    g01 = b.element('IfcElementAssembly', 'G-01', 'No material, no own geometry, but typed by GT-01 with geometry',
                    storey, 16, 0, 0, PredefinedType='USERDEFINED', ObjectType='Guard assembly')
    g01_1 = b.element('IfcPlate', 'G-01.1', 'Type-geometry shell guard material; child of G-01',
                      g01, 0, 0, 0, (0.5, 0.5, 0.02))

    b.contain(storey, [a01, a03, a04, w10, n01, g01], 'storey-00-contains')
    b.aggregate(a01, [a01_1, a01_2, a01_3], 'agg-A-01')
    b.aggregate(a01_3, [a01_3_1], 'agg-A-01.3')
    b.aggregate(a03, [a03_1], 'agg-A-03')
    b.aggregate(a03_1, [a03_1_1], 'agg-A-03.1')
    b.aggregate(a04, [a04_1, a04_2], 'agg-A-04')
    b.aggregate(w10, [w10_1, w10_2], 'agg-W-10')
    b.aggregate(g01, [g01_1], 'agg-G-01')
    b.nest(n01, [n01_1], 'nest-N-01')
    b.void(w10, o10, 'void-W-10')
    b.define_type([g01], guard_type, 'type-GT-01')
    b.root('IfcRelDeclares', 'declares-types', RelatingContext=b.project, RelatedDefinitions=[guard_type])

    b.associate([a01, a03, a04_1, n01], steel, 'mat-steel')
    b.associate([a01_2, a04_2], timber, 'mat-timber')
    b.associate([a03_1], aluminium, 'mat-aluminium')
    b.associate([w10_1], brick, 'mat-brick')
    b.associate([w10_2], insulation, 'mat-insulation')
    b.associate([g01_1], guard, 'mat-guard')
    return b.write(output_dir)


def build_03_ifc2x3_spaces_and_placements(output_dir=MODEL_DIR):
    b = ModelBuilder('03_ifc2x3_spaces_and_placements', 'IFC2X3', length_prefix='MILLI')
    _, building, storey = building_skeleton(b, storey_z=3000.0, site_offset=(100000.0, 50000.0),
                                            site_rotation=30.0, storey_rotation=15.0)

    concrete = b.material('Concrete')
    mineral_wool = b.material('Mineral wool')
    brick = b.material('Brick')
    steel = b.material('Steel S235')
    glass = b.material('Glass')
    aluminium = b.material('Aluminium')
    oak = b.material('Oak')
    ceramic = b.material('Ceramic')
    orphan = b.material('Orphan space material')
    b.material_property(oak, 'Wood properties', 'MassDensity', 700)

    r101 = b.spatial('IfcSpace', 'R-101', 'R-101 Room', storey, 1000, 1000, 0, 90.0,
                     InteriorOrExteriorSpace='INTERNAL')
    r102 = b.spatial('IfcSpace', 'R-102', 'R-102 Room nested in R-101', r101, 500, 500, 0, -45.0,
                     InteriorOrExteriorSpace='INTERNAL')
    r900 = b.spatial('IfcSpace', 'R-900', 'R-900 Space aggregated directly under the building', building,
                     50000, 0, 0, InteriorOrExteriorSpace='INTERNAL')

    w01 = b.element('IfcWallStandardCase', 'W-01', 'Layer set Concrete + Mineral wool, in storey',
                    storey, 0, 0, 0, (8000, 300, 3000), layer='A-WALL', style='Concrete grey')
    w02 = b.element('IfcWall', 'W-02', 'Layer set Brick, in storey, hosts O-01 with window WIN-01',
                    storey, 0, 6000, 0, (8000, 240, 3000), layer='A-WALL', style='Brick red')
    o01 = b.element('IfcOpeningElement', 'O-01', 'Opening in W-02', w02, 3000, -50, 900, (1200, 340, 1200))
    win01 = b.element('IfcWindow', 'WIN-01', 'Material list Glass + Aluminium, fills O-01',
                      o01, 0, 100, 0, (1200, 60, 1200))

    column_type = b.root('IfcColumnType', 'CT-01', Name='CT-01 Steel column type', PredefinedType='COLUMN',
                         RepresentationMaps=[b.type_map(300, 300, 3000)])
    c01 = b.element('IfcColumn', 'C-01', 'Type-inherited Steel S235 (IsDefinedBy), in storey', storey, 9000, 0, 0)
    c02 = b.element('IfcColumn', 'C-02', 'Type-inherited Steel S235, contained in space R-101 and placed relative to it',
                    r101, 200, 200, 0)
    c01.Representation = b.mapped_shape(column_type.RepresentationMaps[0])
    c02.Representation = b.mapped_shape(column_type.RepresentationMaps[0])

    fur01 = b.element('IfcFurnishingElement', 'FUR-01', 'Oak, contained in R-101, placed relative to R-101',
                      r101, 1500, 700, 0, (1600, 800, 750), rotation_degrees=10.0)
    fur02 = b.element('IfcFurnishingElement', 'FUR-02', 'Oak, contained in nested R-102, placed relative to R-102',
                      r102, 300, 300, 0, (900, 450, 750))
    san01 = b.element('IfcFlowTerminal', 'SAN-01', 'Ceramic, contained in nested R-102',
                      r102, 1200, 100, 0, (600, 400, 850))
    prx900 = b.element('IfcBuildingElementProxy', 'PRX-900', 'Orphan space material, contained in R-900',
                       r900, 100, 100, 0, (500, 500, 500))

    b.contain(storey, [w01, w02, win01, c01], 'storey-00-contains')
    b.contain(r101, [c02, fur01], 'R-101-contains')
    b.contain(r102, [fur02, san01], 'R-102-contains')
    b.contain(r900, [prx900], 'R-900-contains')
    b.void(w02, o01, 'void-W-02')
    b.fill(o01, win01, 'fill-O-01')
    b.define_type([c01, c02], column_type, 'type-CT-01')

    b.associate([w01], b.layer_set_usage('Concrete 200 + Mineral wool 100',
                                         [(concrete, 200), (mineral_wool, 100)]), 'mat-W-01')
    b.associate([w02], b.layer_set_usage('Brick 240', [(brick, 240)]), 'mat-W-02')
    b.associate([win01], b.f.create_entity('IfcMaterialList', Materials=[glass, aluminium]), 'mat-WIN-01')
    b.associate([column_type], steel, 'mat-CT-01')
    b.associate([fur01, fur02], oak, 'mat-oak')
    b.associate([san01], ceramic, 'mat-SAN-01')
    b.associate([prx900], orphan, 'mat-PRX-900')
    b.property_set([fur01, fur02, san01], 'Custom_Room', {'Department': 'Test'}, 'pset-room-contents')
    return b.write(output_dir)


def build_04_ifc4x3_bridge_facility(output_dir=MODEL_DIR):
    b = ModelBuilder('04_ifc4x3_bridge_facility', 'IFC4X3')
    site = b.spatial('IfcSite', 'site', 'Test site', b.project)
    bridge = b.spatial('IfcBridge', 'bridge', 'Test bridge', site, PredefinedType='GIRDER')
    superstructure = b.spatial('IfcBridgePart', 'superstructure', 'Superstructure', bridge, z=6.0,
                               UsageType='LONGITUDINAL', PredefinedType='SUPERSTRUCTURE')
    substructure = b.spatial('IfcBridgePart', 'substructure', 'Substructure', bridge,
                             UsageType='LONGITUDINAL', PredefinedType='SUBSTRUCTURE')
    chamber = b.spatial('IfcSpace', 'SP-01', 'SP-01 Inspection chamber in the substructure', substructure,
                        10, 0, 0, PredefinedType='INTERNAL')

    steel = b.material('Steel S355', 'Steel')
    concrete = b.material('Concrete C35/45', 'Concrete')
    elastomer = b.material('Elastomer')
    cast_iron = b.material('Cast iron')

    alignment = b.root('IfcAlignment', 'AL-01', Name='AL-01 Alignment (non-element context product)',
                       ObjectPlacement=b.placement(None))
    g01 = b.element('IfcBeam', 'G-01', 'Girder, profile set usage Steel S355', superstructure,
                    0, 0, 0, (30.0, 0.5, 1.5), PredefinedType='GIRDER_SEGMENT')
    g02 = b.element('IfcBeam', 'G-02', 'Girder, profile set usage Steel S355', superstructure,
                    0, 3, 0, (30.0, 0.5, 1.5), PredefinedType='GIRDER_SEGMENT')
    d01 = b.element('IfcSlab', 'D-01', 'Deck, layer set Concrete C35/45, aggregates RB-01',
                    superstructure, 0, -1, 1.5, (30.0, 5.5, 0.25))
    rb01 = b.element('IfcReinforcingBar', 'RB-01', 'No material; aggregated by deck D-01',
                     d01, 0.1, 0.1, 0.1, (29.8, 0.02, 0.02))
    p01 = b.element('IfcColumn', 'P-01', 'Pier, direct Concrete C35/45', substructure,
                    15, 0, 0, (1.5, 4.0, 6.0), PredefinedType='PIERSTEM')
    br01 = b.element('IfcBearing', 'BR-01', 'Elastomer bearing (IFC4X3-only class)', substructure,
                     15, 0.5, 5.9, (0.4, 0.4, 0.1), PredefinedType='ELASTOMERIC')
    hatch01 = b.element('IfcBuildingElementProxy', 'HATCH-01', 'Cast iron, contained in space SP-01 (no storey above)',
                        chamber, 0.5, 0.5, 0, (0.6, 0.6, 0.05))

    b.contain(site, [alignment], 'site-contains')
    b.contain(superstructure, [g01, g02, d01], 'superstructure-contains')
    b.contain(substructure, [p01, br01], 'substructure-contains')
    b.contain(chamber, [hatch01], 'SP-01-contains')
    b.aggregate(d01, [rb01], 'agg-D-01')

    b.associate([g01, g02], b.profile_set_usage('Steel S355 girder', steel, 0.5, 1.5), 'mat-girders')
    b.associate([d01], b.layer_set_usage('Concrete C35/45 250', [(concrete, 0.25)]), 'mat-D-01')
    b.associate([p01], concrete, 'mat-P-01')
    b.associate([br01], elastomer, 'mat-BR-01')
    b.associate([hatch01], cast_iron, 'mat-HATCH-01')
    return b.write(output_dir)


def build_05_ifc4_duplicate_globalid(output_dir=MODEL_DIR):
    b = ModelBuilder('05_ifc4_duplicate_globalid', 'IFC4')
    _, _, storey = building_skeleton(b)
    concrete = b.material('Concrete')
    brick = b.material('Brick')
    w01 = b.element('IfcWall', 'W-01', 'Concrete wall; shares its GlobalId with W-02', storey, 0, 0, 0, (4, 0.2, 3))
    w02 = b.element('IfcWall', 'W-02', 'Brick wall; duplicate GlobalId of W-01', storey, 0, 3, 0, (4, 0.2, 3))
    w02.GlobalId = w01.GlobalId
    b.contain(storey, [w01, w02], 'storey-00-contains')
    b.associate([w01], concrete, 'mat-W-01')
    b.associate([w02], brick, 'mat-W-02')
    return b.write(output_dir)


BUILDERS = (
    build_01_ifc4_material_resolution,
    build_02_ifc4_assemblies_and_nesting,
    build_03_ifc2x3_spaces_and_placements,
    build_04_ifc4x3_bridge_facility,
    build_05_ifc4_duplicate_globalid,
)


def generate_all(output_dir=MODEL_DIR):
    return [build(output_dir) for build in BUILDERS]


def main():
    for path in generate_all():
        print(f'{path.name}: {path.stat().st_size:,} bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
