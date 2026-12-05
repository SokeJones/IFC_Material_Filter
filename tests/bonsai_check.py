import argparse
import csv
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import bpy
import bonsai.tool as tool
from mathutils import Vector

REPO = Path(__file__).resolve().parents[1]
MODELS = REPO / 'tests' / 'models'
DEFAULT_OUTPUT = REPO / 'tests' / 'bonsai_check_output'
DEFAULT_FILTER_PYTHON = REPO / '.venv' / 'Scripts' / 'python.exe'
POSITION_TOLERANCE_M = 1e-4

SOURCE_MODELS = (
    '01_ifc4_material_resolution',
    '02_ifc4_assemblies_and_nesting',
    '03_ifc2x3_spaces_and_placements',
    '04_ifc4x3_bridge_facility',
    '05_ifc4_duplicate_globalid',
)
MODELS_WITH_DUPLICATE_GLOBALID = {'05_ifc4_duplicate_globalid'}

SCENARIOS = (
    ('01_ifc4_material_resolution', 'Concrete', 'aggregates'),
    ('01_ifc4_material_resolution', 'Steel S355', 'aggregates'),
    ('01_ifc4_material_resolution', 'Timber, glulam GL24h', 'aggregates'),
    ('02_ifc4_assemblies_and_nesting', 'Steel S355', 'aggregates+nests'),
    ('02_ifc4_assemblies_and_nesting', 'Timber', 'aggregates'),
    ('02_ifc4_assemblies_and_nesting', 'Brick', 'aggregates'),
    ('03_ifc2x3_spaces_and_placements', 'Oak', 'aggregates'),
    ('03_ifc2x3_spaces_and_placements', 'Glass', 'aggregates'),
    ('04_ifc4x3_bridge_facility', 'Concrete C35/45', 'aggregates'),
)


def parse_args():
    argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    parser = argparse.ArgumentParser(prog='blender -b --python tests/bonsai_check.py --')
    parser.add_argument('--images', action='store_true', help='Render before/after PNG images')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT, help='Folder for filtered IFCs and images')
    parser.add_argument('--python', type=Path, default=Path(os.environ.get('FILTER_PYTHON', DEFAULT_FILTER_PYTHON)),
                        help='Python with the pinned IfcOpenShell used to run cli.py')
    parser.add_argument('--only', help='Run only scenarios whose name contains this text')
    return parser.parse_args(argv)


def scenario_name(model, materials, parent_mode):
    return f'{model}__{re.sub(r"[^A-Za-z0-9]+", "_", materials).strip("_")}__{parent_mode.replace("+", "_")}'


def run_filter(python, source, output, materials, parent_mode):
    for stale in (output, output.with_suffix('.audit.csv')):
        stale.unlink(missing_ok=True)
    command = [str(python), str(REPO / 'cli.py'), str(source), str(output), '--material', materials,
               '--parent-mode', parent_mode, '--save-audit']
    completed = subprocess.run(command, cwd=REPO, capture_output=True, text=True)
    if completed.returncode != 0:
        last_line = (completed.stderr.strip().splitlines() or ['no error output'])[-1]
        raise RuntimeError(f'cli.py failed ({completed.returncode}): {last_line}')


def read_audit(path):
    with path.open(encoding='utf-8-sig', newline='') as handle:
        return {row['global_id']: row for row in csv.DictReader(handle)}


def load_in_bonsai(path):
    bpy.ops.wm.read_homefile(use_empty=True)
    if bpy.ops.bim.load_project(filepath=str(path)) != {'FINISHED'}:
        raise RuntimeError(f'Bonsai could not load {path.name}')
    model = tool.Ifc.get()
    if model is None:
        raise RuntimeError(f'Bonsai loaded no IFC project from {path.name}')
    return model


def world_bounds(obj):
    corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    return (tuple(min(c[i] for c in corners) for i in range(3)),
            tuple(max(c[i] for c in corners) for i in range(3)))


def has_mesh(obj):
    return obj is not None and obj.type == 'MESH' and len(obj.data.vertices) > 0


def snapshot(model):
    elements = {}
    for element in model.by_type('IfcElement'):
        obj = tool.Ifc.get_object(element)
        elements.setdefault(element.GlobalId, []).append({
            'name': element.Name or element.GlobalId,
            'is_opening': element.is_a('IfcOpeningElement'),
            'has_representation': element.Representation is not None,
            'mesh': has_mesh(obj),
            'bounds': world_bounds(obj) if has_mesh(obj) else None,
        })
    return elements


def bounds_equal(first, second):
    return all(math.isclose(a, b, rel_tol=0, abs_tol=POSITION_TOLERANCE_M)
               for corner_a, corner_b in zip(first, second) for a, b in zip(corner_a, corner_b))


def scene_bounds():
    boxes = [world_bounds(obj) for obj in bpy.data.objects if has_mesh(obj)]
    if not boxes:
        return None
    return (tuple(min(box[0][i] for box in boxes) for i in range(3)),
            tuple(max(box[1][i] for box in boxes) for i in range(3)))


def render_image(path, frame):
    scene = bpy.context.scene
    scene.render.engine = 'BLENDER_WORKBENCH'
    scene.display.shading.light = 'STUDIO'
    scene.display.shading.color_type = 'OBJECT'
    scene.render.resolution_x, scene.render.resolution_y = 960, 640
    scene.render.film_transparent = False
    camera = bpy.data.objects.new('BonsaiCheckCamera', bpy.data.cameras.new('BonsaiCheckCamera'))
    scene.collection.objects.link(camera)
    scene.camera = camera
    low, high = Vector(frame[0]), Vector(frame[1])
    centre = (low + high) / 2
    size = max((high - low).length, 1.0)
    direction = Vector((1.0, -1.0, 0.8)).normalized()
    camera.location = centre + direction * size * 2
    camera.rotation_euler = (centre - camera.location).to_track_quat('-Z', 'Y').to_euler()
    camera.data.type = 'ORTHO'
    camera.data.ortho_scale = size * 1.1
    camera.data.clip_end = size * 10
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def check_source(model_stem, args):
    problems = []
    notes = []
    duplicate_expected = model_stem in MODELS_WITH_DUPLICATE_GLOBALID
    model = load_in_bonsai(MODELS / f'{model_stem}.ifc')
    for guid, entries in snapshot(model).items():
        if len(entries) > 1:
            message = f'GlobalId {guid} is shared by {", ".join(e["name"] for e in entries)}'
            (notes if duplicate_expected else problems).append(message)
        for entry in entries:
            if entry['has_representation'] and not entry['is_opening'] and not entry['mesh']:
                problems.append(f'{entry["name"]} has IFC geometry but no Blender mesh')
    if args.images:
        frame = scene_bounds()
        if frame:
            render_image(args.output / f'{model_stem}__source.png', frame)
    if duplicate_expected and not notes:
        problems.append('expected a duplicate GlobalId, but none was found')
    summary = 'expected duplicate GlobalId found' if notes else ''
    return summary, problems


def check_scenario(model_stem, materials, parent_mode, args):
    name = scenario_name(model_stem, materials, parent_mode)
    source_path = MODELS / f'{model_stem}.ifc'
    output_path = args.output / f'{name}.ifc'
    run_filter(args.python, source_path, output_path, materials, parent_mode)
    audit = read_audit(output_path.with_suffix('.audit.csv'))

    source = snapshot(load_in_bonsai(source_path))
    frame = scene_bounds()
    if args.images and frame:
        render_image(args.output / f'{name}__before.png', frame)
    output = snapshot(load_in_bonsai(output_path))
    if args.images and frame:
        render_image(args.output / f'{name}__after.png', frame)

    problems = []
    counts = {'KEEP': 0, 'KEEP_SUPPORT': 0}
    for guid, (entry,) in output.items():
        row = audit.get(guid)
        if guid not in source or row is None:
            problems.append(f'{entry["name"]} is in the output but not in the source/audit')
            continue
        decision = row['decision']
        if decision not in counts:
            problems.append(f'{entry["name"]} is in the output but the audit says {decision}')
            continue
        counts[decision] += 1
        if entry['is_opening']:
            continue
        before = source[guid][0]
        if decision == 'KEEP':
            if before['mesh'] and not entry['mesh']:
                problems.append(f'{entry["name"]} is kept but has no Blender mesh')
            elif before['bounds'] and not bounds_equal(before['bounds'], entry['bounds']):
                problems.append(f'{entry["name"]} moved or changed size: '
                                f'{_format_bounds(before["bounds"])} -> {_format_bounds(entry["bounds"])}')
        elif entry['mesh']:
            problems.append(f'{entry["name"]} is a support shell but still has a Blender mesh')
    missing = [row['name'] for guid, row in audit.items()
               if row['decision'] != 'REMOVE' and guid not in output]
    problems.extend(f'{name} is kept in the audit but missing from the output' for name in missing)
    summary = f'{counts["KEEP"]} kept, {counts["KEEP_SUPPORT"]} support'
    return name, summary, problems


def _format_bounds(bounds):
    return '[' + ', '.join('(' + ', '.join(f'{v:.4f}' for v in corner) + ')' for corner in bounds) + ']'


def print_result(label, summary, problems):
    status = 'PASS' if not problems else 'FAIL'
    print(f'BONSAI-CHECK {status}  {label}' + (f'  ({summary})' if summary else ''))
    for problem in problems:
        print(f'BONSAI-CHECK         - {problem}')


def main():
    args = parse_args()
    if not args.python.is_file():
        raise SystemExit(f'Filter Python not found: {args.python}. Create the .venv or pass --python.')
    args.output.mkdir(parents=True, exist_ok=True)
    failures = 0
    for model_stem in SOURCE_MODELS:
        if args.only and args.only not in model_stem:
            continue
        try:
            summary, problems = check_source(model_stem, args)
        except Exception as exc:
            summary, problems = '', [f'{type(exc).__name__}: {exc}']
        print_result(f'{model_stem} (source)', summary, problems)
        failures += bool(problems)
    for model_stem, materials, parent_mode in SCENARIOS:
        name = scenario_name(model_stem, materials, parent_mode)
        if args.only and args.only not in name:
            continue
        try:
            label, summary, problems = check_scenario(model_stem, materials, parent_mode, args)
        except Exception as exc:
            label, summary, problems = name, '', [f'{type(exc).__name__}: {exc}']
        print_result(label, summary, problems)
        failures += bool(problems)
    print(f'BONSAI-CHECK done: {failures} failing check(s). Files in {args.output}')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
