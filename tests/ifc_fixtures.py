try:
    import ifcopenshell
    import ifcopenshell.guid
except ImportError:
    ifcopenshell = None


def material_model(schema):
    f = ifcopenshell.file(schema=schema)
    new = ifcopenshell.guid.new
    project = f.create_entity('IfcProject', GlobalId=new(), Name='Phase 2 fixture')
    storey = f.create_entity('IfcBuildingStorey', GlobalId=new(), Name='Test level')
    f.create_entity('IfcRelAggregates', GlobalId=new(),
                    RelatingObject=project, RelatedObjects=[storey])
    wall = f.create_entity('IfcWall', GlobalId=new(), Name='Keep by inherited Concrete')
    brick_wall = f.create_entity('IfcWall', GlobalId=new(), Name='Drop: direct Brick overrides type')
    direct_wall = f.create_entity('IfcWall', GlobalId=new(), Name='Keep direct Concrete')
    f.create_entity('IfcRelContainedInSpatialStructure', GlobalId=new(),
                    RelatingStructure=storey,
                    RelatedElements=[wall, brick_wall, direct_wall])
    concrete = f.create_entity('IfcMaterial', Name='Concrete')
    brick = f.create_entity('IfcMaterial', Name='Brick')
    unused_material = f.create_entity('IfcMaterial', Name='UnusedTypeMaterial')
    good_type = f.create_entity('IfcWallType', GlobalId=new(), PredefinedType='NOTDEFINED')
    unused_type = f.create_entity('IfcWallType', GlobalId=new(), PredefinedType='NOTDEFINED')
    f.create_entity('IfcRelDefinesByType', GlobalId=new(),
                    RelatedObjects=[wall, brick_wall], RelatingType=good_type)
    for objs, material in (([good_type], concrete), ([brick_wall], brick),
                           ([direct_wall], concrete), ([unused_type], unused_material)):
        f.create_entity('IfcRelAssociatesMaterial', GlobalId=new(),
                        RelatedObjects=objs, RelatingMaterial=material)
    if schema != 'IFC2X3':
        f.create_entity('IfcRelDeclares', GlobalId=new(), RelatingContext=project,
                        RelatedDefinitions=[good_type, unused_type])
    strength = f.create_entity('IfcPropertySingleValue', Name='Density',
                               NominalValue=f.create_entity('IfcReal', 2400.0))
    if schema == 'IFC2X3':
        f.create_entity('IfcExtendedMaterialProperties', Material=concrete,
                        ExtendedProperties=[strength], Name='MaterialDetails')
    else:
        f.create_entity('IfcMaterialProperties', Material=concrete,
                        Properties=[strength], Name='MaterialDetails')
    box = f.create_entity('IfcBoundingBox',
                          Corner=f.create_entity('IfcCartesianPoint', Coordinates=(0., 0., 0.)),
                          XDim=1., YDim=1., ZDim=1.)
    frame = f.create_entity('IfcAxis2Placement3D',
                            Location=f.create_entity('IfcCartesianPoint', Coordinates=(0., 0., 0.)))
    context = f.create_entity('IfcGeometricRepresentationContext',
                              ContextType='Model', CoordinateSpaceDimension=3,
                              WorldCoordinateSystem=frame)
    project.RepresentationContexts = [context]
    unused_box = f.create_entity('IfcBoundingBox',
                                  Corner=f.create_entity('IfcCartesianPoint',
                                      Coordinates=(0., 0., 0.)),
                                  XDim=2., YDim=2., ZDim=2.)
    unused_rep = f.create_entity('IfcShapeRepresentation',
                                 ContextOfItems=context,
                                 RepresentationIdentifier='Body',
                                 RepresentationType='BoundingBox', Items=[unused_box])
    unused_type.RepresentationMaps = [f.create_entity(
        'IfcRepresentationMap', MappingOrigin=frame,
        MappedRepresentation=unused_rep)]
    shape = f.create_entity('IfcShapeRepresentation',
                            ContextOfItems=context, RepresentationIdentifier='Body',
                            RepresentationType='BoundingBox', Items=[box])
    owner_shape = f.create_entity('IfcProductDefinitionShape', Representations=[shape])
    direct_wall.Representation = owner_shape
    f.create_entity('IfcShapeAspect', ShapeRepresentations=[shape], Name='PartOfConcrete',
                    ProductDefinitional=True, PartOfProductDefinitionShape=owner_shape)
    return f, wall, brick_wall, direct_wall, good_type, unused_type
