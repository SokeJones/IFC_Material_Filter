"""Batch Cleanup: default IFC material-filter export engine.

Uses relationship-aware removal, selective spatial/layer cleanup, and
forward/inverse reachability to stream-prune unreachable STEP entities from a
temporary serialization. Does not remove millions of resources one by one.
Never operate on the same file object as the IfcPatch reference engine.

Validated on the project's 40 MB and 360 MB reference IFC models with
structural parity, world-space tessellation, effective-material comparison,
and schema-error count regression checks. These results do not guarantee
correctness for every IFC schema, exporter, or unexpected relationship graph.
Standard (basic) validation remains the default; Full and independent
geometry/material comparisons are optional under Advanced Options.
"""
from __future__ import annotations
from collections import deque, Counter
from reachability_diagnostics import ReachabilityDiagnostics
from pathlib import Path
import json


def _same_entity(value, target):
    return hasattr(value, 'id') and value.id() == target


def detach_and_remove_product(model, product):
    """Adapted from proven v1.1: repair relationships without deleting shared assets."""
    pid = product.id()
    for inverse in list(model.get_inverse(product)):
        if not inverse.is_a('IfcRelationship'):
            raise RuntimeError(
                f'Unexpected inverse from #{inverse.id()} {inverse.is_a()} to '
                f'#{pid} {product.is_a()} ({getattr(product, "GlobalId", "")}); '
                'batch engine aborted safely.')
        remove_relation = False
        changes = []
        for index, value in enumerate(inverse):
            if _same_entity(value, pid):
                remove_relation = True
                break
            if isinstance(value, (tuple, list)):
                filtered = tuple(x for x in value if not _same_entity(x, pid))
                if len(filtered) != len(value):
                    if not filtered:
                        remove_relation = True
                        break
                    changes.append((index, filtered))
        if remove_relation:
            model.remove(inverse)
        else:
            for index, val in changes:
                inverse[index] = val
    if list(model.get_inverse(product)):
        raise RuntimeError(f'Unexpected remaining inverses for #{pid}')
    model.remove(product)


def forward_refs(entity):
    """IFC entity references in forward attributes, not inverse attributes."""
    for value in entity:
        if hasattr(value, 'is_a'):
            yield value
        elif isinstance(value, (list, tuple)):
            for child in value:
                if hasattr(child, 'is_a'):
                    yield child



def _space_ancestor_storey(space):
    """Find an existing storey in the spatial decomposition chain, never guess one."""
    pending = [space]
    seen = set()
    while pending:
        current = pending.pop()
        if current.id() in seen:
            continue
        seen.add(current.id())
        if current.is_a('IfcBuildingStorey'):
            return current
        for rel in getattr(current, 'Decomposes', ()) or ():
            parent = getattr(rel, 'RelatingObject', None)
            if parent is not None:
                pending.append(parent)
    return None


def remove_unselected_spaces(model, notify=print):
    """Remove spaces after planning *all* spatial moves against the intact graph.

    Discover every storey ancestor before deleting any IfcRelAggregates. In a
    nested space hierarchy, deleting a parent first otherwise makes its child's
    ancestor undiscoverable. The move plan is fail-closed: a missing ancestor
    prevents any space removal.
    """
    spaces = list(model.by_type('IfcSpace'))
    if not spaces:
        return 0, 0
    # Plan before mutations. A child may contain retained products even when
    # its ancestor space appears first in STEP entity order.
    moves = []
    for space in spaces:
        containing = [r for r in model.get_inverse(space)
                      if r.is_a('IfcRelContainedInSpatialStructure')
                      and getattr(r, 'RelatingStructure', None) == space]
        if not containing:
            continue
        storey = _space_ancestor_storey(space)
        if storey is None:
            raise RuntimeError(
                f'Cannot remove IfcSpace {space.GlobalId}: contains elements '
                'but has no ancestor IfcBuildingStorey. Export safely aborted.')
        moves.append((containing, storey))

    from placement_repair import capture_world_placements, repair_reparented_placements
    # Capture all placements before the first relationship is changed.
    affected = {}
    for relations, storey in moves:
        for rel in relations:
            for element in rel.RelatedElements:
                key = element.id()
                existing = affected.get(key)
                if existing is not None and existing.id() != storey.id():
                    raise RuntimeError(f'Conflicting spatial containers for #{key}')
                affected[key] = storey
    elements = {element.id(): element for relations, _ in moves
                for rel in relations for element in rel.RelatedElements}
    snapshots = capture_world_placements(model, elements.values())
    moved = 0
    for relations, storey in moves:
        for rel in relations:
            rel.RelatingStructure = storey
            moved += len(rel.RelatedElements)
    # Verify the actual placement parent is now the storey, not a removed
    # space. edit_object_placement guarantees world-space preservation, but
    # a placement-parent assertion is needed to detect a no-op reparent.
    repaired = repair_reparented_placements(model, snapshots, parents=affected)
    for space in spaces:
        detach_and_remove_product(model, space)
    notify(f'Discarded {len(spaces):,} unselected IfcSpace objects; '
           f'reparented {moved:,} spatially contained element references; '
           f'rebuilt {repaired:,} placement(s)')
    return len(spaces), moved


def assert_support_shells_geometry_free(model, selected_guids, support_guids):
    """A retained nonselected aggregate shell must not expose its own shape.

    Openings are separate support objects, and may legitimately carry a
    representation. This check is deliberately limited to non-opening shells.
    """
    shell_ids = set(support_guids) - set(selected_guids)
    violations = []
    for element in model.by_type('IfcElement'):
        if element.GlobalId not in shell_ids or element.is_a('IfcOpeningElement'):
            continue
        if getattr(element, 'Representation', None) is not None:
            violations.append(element.GlobalId)
            continue
        # A type can also provide mapped geometry to an occurrence that lacks
        # its own Representation. Do not silently publish such a support shell.
        type_relations = list(getattr(element, 'IsTypedBy', ()) or ())
        type_relations.extend(rel for rel in (getattr(element, 'IsDefinedBy', ()) or ())
                              if rel.is_a('IfcRelDefinesByType'))
        if any(getattr(getattr(rel, 'RelatingType', None), 'RepresentationMaps', None)
               for rel in type_relations):
            violations.append(element.GlobalId)
    if violations:
        raise RuntimeError(
            f'{len(violations)} retained support shell(s) still have geometry; '
            f'e.g. {violations[:3]}. Export safely aborted.')
    return len(shell_ids)


def _geometry_roots_of_retained(model, keep_guids):
    """Direct product geometry plus type geometry, excluding other products."""
    roots = []
    for element in model.by_type('IfcElement'):
        if element.GlobalId not in keep_guids:
            continue
        shape = element.Representation
        if shape is not None:
            roots.append(shape)
        for rel in getattr(element, 'IsTypedBy', ()) or ():
            typ = getattr(rel, 'RelatingType', None)
            if typ is not None:
                roots.extend(getattr(typ, 'RepresentationMaps', ()) or ())
        # IFC2X3 type association may use IsDefinedBy instead of IsTypedBy.
        for rel in getattr(element, 'IsDefinedBy', ()) or ():
            if rel.is_a('IfcRelDefinesByType'):
                typ = rel.RelatingType
                roots.extend(getattr(typ, 'RepresentationMaps', ()) or ())
    return roots


def restrict_presentation_layers(model, keep_guids, notify=print):
    """Prevent shared presentation layers reconnecting removed geometry.

    Only layer assignments to geometric objects in retained element/type
    representation trees remain. Original geometry objects are not modified.
    """
    permitted = reachable_ids(_geometry_roots_of_retained(model, keep_guids))
    changed = removed_items = kept_items = 0
    for layer in model.by_type('IfcPresentationLayerAssignment'):
        items = tuple(layer.AssignedItems or ())
        selected = tuple(item for item in items if item.id() in permitted)
        removed_items += len(items) - len(selected)
        kept_items += len(selected)
        if len(selected) != len(items):
            # IFC layer AssignedItems is SET [1:?], so an empty assignment
            # must not be serialized. Delete empty layers; the STREAM prune
            # will remove any orphaned style resources.
            if selected:
                layer.AssignedItems = selected
            else:
                refs = list(model.get_inverse(layer))
                if refs:
                    raise RuntimeError(
                        f'Cannot discard empty presentation layer #{layer.id()}: '
                        f'it is referenced by {len(refs)} other IFC records')
                model.remove(layer)
            changed += 1
    notify(f'Presentation layer clipping: {changed:,} modified/removed layers, '
           f'{removed_items:,} discarded assignments, {kept_items:,} retained assignments')
    return changed, removed_items, kept_items

def prune_unused_type_declarations(model, notify=print):
    """M1: remove unused *product type* entries from IFC4+ project declarations.

    IFC4 IfcRelDeclares can root an entire otherwise-unused type's
    RepresentationMaps and material associations. Never strip other declared
    definitions (property templates, schedules, etc.). A product type is
    considered used if a surviving IfcRelDefinesByType refers to it; these
    relationships were already repaired when rejected elements were removed.
    Other paths to a type, if any, are handled conservatively by reachability.
    """
    if str(getattr(model, 'schema', '')).upper().startswith('IFC2X3'):
        return 0, 0  # IfcRelDeclares was introduced in IFC4.
    used_type_ids = {
        rel.RelatingType.id()
        for rel in model.by_type('IfcRelDefinesByType')
        if getattr(rel, 'RelatingType', None) is not None
        and bool(getattr(rel, 'RelatedObjects', ()) or ())
    }
    removed_entries = removed_relations = 0
    for rel in list(model.by_type('IfcRelDeclares')):
        definitions = tuple(rel.RelatedDefinitions or ())
        retained = tuple(definition for definition in definitions
                         if not (definition.is_a('IfcTypeProduct')
                                 and definition.id() not in used_type_ids))
        removed_entries += len(definitions) - len(retained)
        if len(definitions) == len(retained):
            continue
        if retained:
            rel.RelatedDefinitions = retained
        else:
            model.remove(rel)
            removed_relations += 1
    if removed_entries:
        notify(f'Unused IFC type declarations: {removed_entries:,} removed; '
               f'{removed_relations:,} empty declaration relationships removed')
    return removed_entries, removed_relations


def retained_context_product_counts(model):
    """M6 diagnostics: non-element products are context, not material matches."""
    classes = Counter(
        p.is_a() for p in model.by_type('IfcProduct')
        if not p.is_a('IfcElement') and not p.is_a('IfcSpatialStructureElement')
    )
    return dict(sorted(classes.items()))


def live_roots(model, keep_guids):
    """Select primary roots; relationships resolved by inverse-aware traversal."""
    roots = []
    roots.extend(model.by_type('IfcProject'))
    roots.extend(e for e in model.by_type('IfcSpatialStructureElement')
                 if not e.is_a('IfcSpace'))
    roots.extend(e for e in model.by_type('IfcElement') if e.GlobalId in keep_guids)
    return roots


def reachable_ids(roots, model=None, diagnostics=None, notify=None):
    """Preserve v1.4.3 reachability semantics, optionally record bounded diagnostics.

    A diagnostic edge records how an object was FIRST discovered, not all
    the possible paths to it. Narrow material-property/shape-aspect inverse
    traversal preserves metadata attached to retained definitions.
    """
    seen = set()
    tracing = diagnostics is not None and diagnostics.enabled
    if tracing:
        roots = list(roots)
        for obj in roots:
            diagnostics.root(obj)
        pending = deque((obj, 'root', '') for obj in roots)
    else:
        pending = deque(roots)
    while pending:
        if tracing:
            obj, inbound, source_class = pending.pop()
        else:
            obj = pending.pop()
        oid = obj.id()
        if oid <= 0:
            if tracing:
                diagnostics.transient_entity()
                pending.extend((child, 'forward_transient', obj.is_a()) for child in forward_refs(obj))
            else:
                pending.extend(forward_refs(obj))
            continue
        if oid in seen:
            continue
        seen.add(oid)
        if tracing:
            diagnostics.visited_entity(obj, inbound, source_class)
            if notify is not None and len(seen) % 500000 == 0:
                notify(f'Reachability scanned {len(seen):,} STEP entities; '
                       f'inverse-discovered {diagnostics.ingress["inverse_relationship"]:,}')
            cls = obj.is_a()
            pending.extend((child, 'forward_reference', cls) for child in forward_refs(obj))
        else:
            pending.extend(forward_refs(obj))
        if model is not None:
            if obj.is_a('IfcObjectDefinition') or obj.is_a('IfcTypeObject'):
                allowed_inverse = ('IfcRelationship',)
            elif obj.is_a('IfcRepresentationItem') or obj.is_a('IfcRepresentation'):
                allowed_inverse = ('IfcStyledItem', 'IfcPresentationLayerAssignment',
                                   'IfcPresentationLayerWithStyle')
            elif obj.is_a('IfcMaterial'):
                # IFC2X3 material property subtypes and material styles; IFC4
                # material properties are also attached inversely.
                allowed_inverse = ('IfcMaterialDefinitionRepresentation',
                                   'IfcMaterialProperties')
            elif obj.is_a().startswith('IfcMaterial'):
                # IFC4/IFC4X3: properties can be attached to layers, sets,
                # constituents and profiles, not just individual materials.
                allowed_inverse = ('IfcMaterialProperties',)
            elif obj.is_a('IfcProductDefinitionShape') or obj.is_a('IfcRepresentationMap'):
                # ShapeAspects are inverse-linked to the owner of the shape.
                allowed_inverse = ('IfcShapeAspect',)
            else:
                allowed_inverse = ()
            if allowed_inverse:
                by_class = Counter() if tracing else None
                count = 0
                for inverse in model.get_inverse(obj):
                    if any(inverse.is_a(typ) for typ in allowed_inverse):
                        if tracing:
                            pending.append((inverse, 'inverse_relationship', obj.is_a()))
                            by_class[inverse.is_a()] += 1
                            count += 1
                        else:
                            pending.append(inverse)
                if tracing:
                    diagnostics.inverse_traversal(obj, count, by_class)
    return seen


def count_unreachable_entities(model, reachable: set[int]) -> int:
    """Count unreachable serialized entities (diagnostic only).

    An optional length fast path is valid only for compatible model interfaces.
    IfcOpenShell 0.8.5 file objects do not implement __len__; they use the
    historical iterator-based count. STEP pruning uses the original reachable
    STEP ID set and is unaffected by this diagnostic count.
    """
    try:
        total = len(model)
    except (TypeError, AttributeError):
        return sum(1 for entity in model if entity.id() not in reachable)
    if total < len(reachable):
        raise RuntimeError('Reachability contains more serialized entities than source file')
    return total - len(reachable)


def batch_filter(model, retained_guids: set[str], support_guids: set[str],
                 notify=print, timings=None, diagnostics=None):
    from contextlib import nullcontext
    def timed(label):
        return timings.stage(label) if timings else nullcontext()
    desired = retained_guids | support_guids
    with timed('B01 Invert selection and snapshot products'):
        elements = list(model.by_type('IfcElement'))
        to_remove_ids = [e.id() for e in elements if e.GlobalId not in desired]
        removed_count = len(to_remove_ids)
        removed_placement_ids = {e.ObjectPlacement.id() for e in elements
                                 if e.GlobalId not in desired and e.ObjectPlacement is not None}
        removed_placement_ids.update(s.ObjectPlacement.id() for s in model.by_type('IfcSpace')
                                     if s.ObjectPlacement is not None)
        if timings: timings.count('batch_elements_to_remove', removed_count)
    with timed('B02 Remove products / repair relationship membership'):
        for i, eid in enumerate(to_remove_ids, 1):
            try:
                product = model.by_id(eid)
            except RuntimeError:
                continue
            if product is not None:
                detach_and_remove_product(model, product)
            if i % 5000 == 0:
                notify(f'Batch engine detached {i:,} / {removed_count:,} elements')
    with timed('B03 Clear nonselected assembly geometries'):
        cleared = 0
        for obj in model.by_type('IfcElement'):
            if obj.GlobalId not in retained_guids and not obj.is_a('IfcOpeningElement'):
                if obj.Representation is not None:
                    obj.Representation = None
                    cleared += 1
        if timings: timings.count('batch_assembly_representations_cleared', cleared)
        checked_shells = assert_support_shells_geometry_free(model, retained_guids, support_guids)
        if timings: timings.count('batch_support_shells_checked', checked_shells)
    with timed('B03a Remove non-matching spaces / preserve containment'):
        removed_spaces, moved_contents = remove_unselected_spaces(model, notify)
        if timings:
            timings.count('batch_spaces_removed', removed_spaces)
            timings.count('batch_space_contents_reparented', moved_contents)
    with timed('B03a1 Remove unused IFC4+ product type declarations'):
        unused_type_declarations, empty_type_relations = prune_unused_type_declarations(model, notify)
        if timings:
            timings.count('batch_unused_product_type_declarations_removed', unused_type_declarations)
            timings.count('batch_empty_declaration_relationships_removed', empty_type_relations)
    with timed('B03a2 Reparent placements of removed hosts'):
        from placement_repair import reparent_placements_of_removed_hosts
        rehosted = reparent_placements_of_removed_hosts(model, removed_placement_ids)
        if rehosted:
            notify(f'Rebuilt {rehosted:,} placement(s) that were relative to removed elements or spaces')
        if timings:
            timings.count('batch_placements_rehosted', rehosted)
    with timed('B03b Clip presentation layers to surviving geometry'):
        layers_changed, assignments_dropped, assignments_kept = restrict_presentation_layers(
            model, desired, notify)
        if timings:
            timings.count('batch_layers_clipped', layers_changed)
            timings.count('batch_layer_assignments_removed', assignments_dropped)
            timings.count('batch_layer_assignments_kept', assignments_kept)
    with timed('B04 Build live root and reachability index'):
        roots = live_roots(model, desired)
        reachable = reachable_ids(roots, model, diagnostics=diagnostics, notify=notify)
        if 0 in reachable:
            raise AssertionError("Non-serialized STEP #0 entered reachability set")
        if timings:
            timings.count('batch_live_roots', len(roots))
            timings.count('batch_reachable_step_entities', len(reachable))
    with timed('B05 Count unreachable resources'):
        # IfcOpenShell 0.8.5 does not provide file.__len__: its diagnostic
        # count uses the iterator fallback. STEP pruning verifies IDs later.
        unreach_count = count_unreachable_entities(model, reachable)
        if timings: timings.count('batch_orphan_step_entities', unreach_count)
        notify(f'Unreachable STEP records: {unreach_count:,}')
    return {'removed_products': removed_count, 'orphan_records': unreach_count,
            'reachable_entity_ids': reachable,
            'remaining_elements': len(model.by_type('IfcElement')),
            'removed_spaces': removed_spaces,
            'reparented_spatial_contents': moved_contents,
            'layer_assignments_removed': assignments_dropped,
            'unused_type_declarations_removed': unused_type_declarations}


def export_batch(model, output_path: Path, expected_ids, opening_ids, source_represented,
                 notify=print, timings=None, validation='full', reachability_diagnostics=True, save_reports=True, source_bytes=0):
    import ifcopenshell
    from extract_export import validate_extraction
    from validation_v14 import full_validate
    from contextlib import nullcontext
    from local_workspace import LocalWorkspace, recover_abandoned
    out = Path(output_path)
    recover_abandoned(notify=notify)
    # All serialization and validation paths are local. The destination is
    # accessed only after successful validation, during staged publication.
    workspace = LocalWorkspace(out, notify=notify, source_bytes=source_bytes)
    with workspace:
        return _export_batch_in_workspace(
            model, out, expected_ids, opening_ids, source_represented,
            workspace, notify, timings, validation, reachability_diagnostics, save_reports)


def _export_batch_in_workspace(model, out, expected_ids, opening_ids, source_represented,
                               workspace, notify, timings, validation,
                               reachability_diagnostics, save_reports):
    import ifcopenshell
    from extract_export import validate_extraction
    from validation_v14 import full_validate
    from contextlib import nullcontext
    temp, raw = workspace.pruned, workspace.raw
    def timed(label):
        return timings.stage(label) if timings else nullcontext()
    reachability_diagnostics = bool(reachability_diagnostics and save_reports)
    reach_diag = ReachabilityDiagnostics(enabled=reachability_diagnostics)
    with timed('B00 Filter source graph'):
        stats = batch_filter(model, expected_ids, opening_ids, notify, timings, reach_diag)
    # Important: file.write() creates the STEP serialization without mutating
    # or deleting millions of entity records. The streaming pass copies only
    # records in the live graph, removing unused geometry/resources quickly.
    from step_prune import prune_serialized_ifc
    reachable = stats.pop('reachable_entity_ids')
    if reachability_diagnostics:
        diagnostic_path = out.with_suffix('.reachability.json')
        reach_diag.save(diagnostic_path)
        notify(f'Reachability diagnostic: {diagnostic_path}')
        stats['reachability_diagnostics'] = str(diagnostic_path)
    try:
        with timed('B06 Serialize edited IFC for streaming cleanup'):
            model.write(str(raw))
        with timed('B07 Stream-prune unreachable STEP records'):
            try:
                pruned = prune_serialized_ifc(raw, temp, reachable, notify,
                                              class_report=out.with_suffix('.step_classes.csv') if save_reports else None)
            except RuntimeError:
                # Diagnose the missing ID against the actual edited IFC graph.
                diag = temp.with_suffix('.step_prune_diagnostics.json')
                if diag.exists():
                    data = json.loads(diag.read_text(encoding='utf-8'))
                    descriptions = []
                    for eid in data.get('missing_ids', []):
                        try:
                            entity = model.by_id(int(eid))
                            descriptions.append({
                                'step_id': eid,
                                'ifc_class': entity.is_a(),
                                'global_id': getattr(entity, 'GlobalId', None),
                                'inverse_references': len(model.get_inverse(entity)),
                            })
                        except (RuntimeError, TypeError, ValueError) as exc:
                            descriptions.append({'step_id': eid, 'lookup_error': str(exc)})
                    data['missing_entity_details'] = descriptions
                    diag.write_text(json.dumps(data, indent=2), encoding='utf-8')
                    notify(f'STEP pruning diagnostic: {diag}')
                    notify(f'Missing entity details: {descriptions[:5]}')
                raise
            if timings:
                timings.count('batch_records_written', pruned['records_kept'])
                timings.count('batch_records_pruned', pruned['records_removed'])
                timings.count('batch_unpruned_bytes', pruned['input_bytes'])
                timings.count('batch_pruned_bytes', pruned['output_bytes'])
        raw.unlink(missing_ok=True)
        if save_reports:
            stats['step_class_report'] = str(out.with_suffix('.step_classes.csv'))
        with timed('B08 Reopen batch output'):
            reopened = ifcopenshell.open(str(temp))
        with timed('B09 Validate selected IDs, schema, geometry references'):
            report = validate_extraction(reopened, model.schema, expected_ids | opening_ids)
            # Context products may be retained through spatial relationships;
            # disclose them without imposing IfcPatch structural equivalence.
            report['retained_non_element_products'] = retained_context_product_counts(reopened)
            # Reject any shell geometry that might have survived serialization.
            assert_support_shells_geometry_free(reopened, expected_ids, opening_ids)
            lost = source_represented & set(report['selected_without_representation'])
            if lost:
                raise RuntimeError(f'{len(lost)} retained elements lost representations; e.g. {sorted(lost)[0]}')
        if validation == 'full':
            with timed('B10 IFC schema validation'):
                report.update(full_validate(reopened, notify))
            # Record exact problematic placements and references. We do not
            # claim source/output error parity solely from error counts.
            from validation_v146 import orphan_placement_diagnostics
            details = orphan_placement_diagnostics(reopened)
            report['orphan_local_placements'] = len(details['orphan_placements'])
            if save_reports:
                details_path = out.with_suffix('.placement_diagnostics.json')
                details_path.write_text(json.dumps(details, indent=2), encoding='utf-8')
                report['placement_diagnostics'] = str(details_path)
            notify(f'Orphan placement diagnostics: {len(details["orphan_placements"]):,} findings')
        with timed('B11 Finalize batch output'):
            workspace.publish(temp)
        report.update(stats)
        return report
    except Exception:
        # Only clean files created by this invocation: both paths were absent
        # during preflight. Do not leave .incomplete files blocking a retry.
        for partial in (temp, raw):
            try:
                partial.unlink(missing_ok=True)
            except OSError as cleanup_error:
                notify(f'WARNING: Could not remove {partial}: {cleanup_error}')
        notify('Batch export failed; local workspace cleanup will run. '
               'The final output was not replaced.')
        raise
