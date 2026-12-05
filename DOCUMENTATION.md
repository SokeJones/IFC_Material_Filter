# IFC Material Filter — Documentation

## Overview

IFC Material Filter opens an IFC model, selects the physical elements (`IfcElement`) whose effective material matches one or more exact material names, and writes a new IFC that contains only those elements plus what they need to stay valid (spatial structure, support shells, openings, types, geometry, materials). The GUI (`app.py`) and CLI (`cli.py`) both call `filter_engine.export_ifc`, which selects elements and then hands them to the default Batch Cleanup engine (`batch_export.py`).

Release history and the engine algorithm are described in `README.md` and the `PHASE_*`, `RELEASE_*` and `HOTFIX_*` notes. This file currently documents the **test models** in detail. Other modules are summarised below.

## File by file

| File | Purpose |
|---|---|
| `app.py` | Tkinter GUI |
| `cli.py` | Command-line entry point; `main(argv)` → `filter_engine.export_ifc` |
| `filter_engine.py` | Material parsing, effective material resolution, parent heuristics, audit rows, engine dispatch (`export_ifc`) |
| `batch_export.py` | Default Batch Cleanup engine: removes products, repairs relationships, removes spaces, prunes unreachable STEP records |
| `extract_export.py` | Optional IfcPatch reference engine and `validate_extraction` |
| `material_inventory.py` | Read-only material scan used by the GUI's Scan IFC materials window |
| `placement_repair.py` | Rebuilds placements of elements moved from a removed space to its storey, and of kept elements that were placed relative to a removed element (see below) |
| `geometry_verification.py` / `material_verification.py` | Optional, independent source-vs-output comparisons |
| `step_prune.py`, `local_workspace.py`, `performance.py`, `reachability_diagnostics.py`, `validation_v14.py`, `validation_v146.py` | Serialization pruning, safe output staging, timing, diagnostics and validation helpers |
| `tests/models/generate_test_models.py` | Builds the five test IFC files (see below) |
| `tests/models/*.ifc` | The generated test models, committed so they can also be opened in a viewer or the GUI |
| `tests/test_reference_models.py` | Runs the real filter on the test models and checks the expected results |
| `tests/bonsai_check.py` | Blender/Bonsai check: filters the test models, loads source and output in Bonsai, compares meshes, optionally renders before/after images |

### `placement_repair.py` — re-hosting placements of removed elements

- `reparent_placements_of_removed_hosts(model, removed_placement_ids, tolerance=1e-7)` → number of rebuilt placements. For every remaining `IfcProduct` whose `IfcLocalPlacement` chain passes through a placement of a removed element or space, it rebuilds the placement relative to the **nearest ancestor placement that still places a product** (usually the storey; absolute if none is left). The world transform is captured first and checked afterwards; any change or wrong parent aborts the export.
- Helpers: `_places_product(placement)`, `_nearest_live_ancestor(placement, removed_placement_ids)` → `(crossed_removed, live_parent)`.
- Called by `batch_export.batch_filter` in stage **B03a2 Reparent placements of removed hosts**, after space removal. `batch_filter` collects `removed_placement_ids` in B01 from the elements it is about to remove plus all `IfcSpace` placements. The timing counter is `batch_placements_rehosted`.

### `tests/models/generate_test_models.py`

- `stable_guid(model_key, element_key)` → 22-character IFC GlobalId derived from a UUID5, so every run produces the same IDs.
- `ModelBuilder(model_key, schema, length_prefix=None)`: creates the project, units, representation contexts and (IFC2X3 only) the mandatory owner history. Helper methods create placements, box geometry (`IfcExtrudedAreaSolid`), type-mapped geometry, material definitions (single material, layer set usage, profile set usage, constituent set, material list), relationships (aggregate, nest, contain, void, fill, type, property set) and presentation layers/styles. `write(output_dir)` saves `<model_key>.ifc`.
- `build_01_…` to `build_05_…(output_dir)`: one function per model, each returning the written path.
- `generate_all(output_dir)`: builds all five; `main()` writes them to `tests/models/`.

Regenerate after changing the script:

```powershell
.venv\Scripts\python tests\models\generate_test_models.py
```

### `tests/test_reference_models.py`

- `FilterRun(source, materials, parent_mode, validation)`: runs `export_ifc` with the audit CSV into a temporary folder and exposes `kept()` (name → decision/reason), `output_names()`, `element(name)` and the reopened output model.
- Test classes, one per model, plus `GeneratorReproducibility` (committed files equal generator output; valid models have zero schema errors).
- All tests are skipped when IfcOpenShell is not installed, like the other integration tests.

### `tests/bonsai_check.py` — check the models in Blender/Bonsai

Runs inside Blender, not with the project Python:

```powershell
& $env:BLENDER_PATH -b --python tests\bonsai_check.py --
& $env:BLENDER_PATH -b --python tests\bonsai_check.py -- --images
& $env:BLENDER_PATH -b --python tests\bonsai_check.py -- --only 03_ifc2x3
```

Options after `--`: `--images` (render PNGs), `--output DIR` (default `tests/bonsai_check_output/`, git-ignored), `--python PATH` (filter Python; default `.venv\Scripts\python.exe`, or env `FILTER_PYTHON`), `--only TEXT` (run only checks whose name contains TEXT). Exit code is 0 when everything passes, 1 otherwise. A full run with images takes about 20 seconds.

What it does:
- **Source check** for each of the five models: Bonsai loads it, and every element with IFC geometry (except openings) becomes a Blender mesh. For model 05 a duplicate GlobalId is *expected* and reported as a pass.
- **Scenario check** for each entry in `SCENARIOS` (model, materials, parent mode): runs `cli.py ... --save-audit` with the filter Python, loads the source and the output in Bonsai, and compares them by GlobalId using the audit CSV:
  - `KEEP` elements that had a mesh in the source still have one, with the same world bounding box (tolerance 0.1 mm);
  - `KEEP_SUPPORT` shells have no mesh; openings are skipped (Bonsai shows them as cuts, not objects);
  - every output element is in the source and marked kept in the audit, and every kept audit row is in the output.
- With `--images`: `<model>__source.png`, and `<scenario>__before.png` / `__after.png` rendered with the Workbench engine from the **same** camera (framed on the source), so before and after line up.
- The filtered IFCs stay in the output folder, so you can open them in Blender afterwards for a manual look.

Main functions: `run_filter` (calls `cli.py`), `load_in_bonsai` (resets to an empty scene, then `bpy.ops.bim.load_project`), `snapshot` (GlobalId → name, mesh present, world bounds), `check_source`, `check_scenario`, `render_image`.

## Test models

Every element has `Name` and `Tag` set to a short code (`W-01`, `A-01.3.1`, …) and a `Description` that says what it tests, so you can read the audit CSV or look at the model in a viewer and immediately see the intent. All valid models (01–04) pass `ifcopenshell.validate` with zero errors. They are 3–16 KB each.

### Why five models and not one

Each model exists because the previous ones *could not* cover something without breaking their own assertions:

| Model | Needed because … |
|---|---|
| 01 | Baseline: every way a material can be attached to an element, on a valid IFC4 file. Contains **no** element aggregation, so its results are identical in all three parent modes. |
| 02 | Parent-mode behaviour (`none` / `aggregates` / `aggregates+nests`) changes which elements are kept. Putting assemblies into 01 would make all of 01's counts depend on the mode. 02 also holds a fail-closed case that is only triggered by one dedicated material, so it doesn't block the other tests. |
| 03 | 01 and 02 are IFC4 in metres without spaces. The project's real reference files are **IFC2X3**, which uses different relationship attributes (`IsDefinedBy` instead of `IsTypedBy`, `IfcMaterialList`, `IfcExtendedMaterialProperties`, no `IfcRelDeclares`, mandatory owner history). Space removal and placement repair only run when spaces exist, and only show errors with rotated, offset placements and millimetre units. |
| 04 | IFC4X3 infrastructure has no `IfcBuilding`/`IfcBuildingStorey`. The engine looks for a storey above every space, so this spatial tree (`IfcBridge` → `IfcBridgePart` → `IfcSpace`) takes code paths 01–03 can't reach. It also has IFC4X3-only classes (`IfcBearing`, `IfcAlignment`). |
| 05 | Duplicate GlobalIds abort *before* anything else runs, for every material. Putting them into any other model would make that whole model unusable. |

### 01 — `01_ifc4_material_resolution.ifc` (IFC4, metres)

| Element | Material set-up | Tests |
|---|---|---|
| W-01, S-02 | Direct `Concrete`, one shared `IfcRelAssociatesMaterial` | Direct match; relationship shared between kept/removed objects |
| W-02 | Layer set usage: Concrete + Insulation + Gypsum board | Match inside a layer set |
| W-03 | Layer set usage: Brick + Insulation | Second layer-set match for `Insulation` |
| S-01 | Direct `concrete` (lower case) | Case-sensitive matching and case-variant suggestions |
| B-01 | Profile set usage `Steel S355` | Material profile sets |
| F-01 | Constituent set Concrete + Reinforcement steel | Constituent sets |
| P-01 | `Glass ` (trailing space) | Whitespace trimming |
| X-01 | None | `excluded_no_material` |
| C-01 | Type `CT-01` carries `Steel S355`; type-mapped geometry | Type-inherited material and type geometry |
| C-02 | Type `CT-01` but direct `Timber, glulam GL24h` | Occurrence overrides type; comma inside a name |
| O-01 / D-01 | Opening in W-01, door with Timber fills it | Support openings; filling element whose host is removed |
| WT-UNUSED | Declared wall type without occurrences, with own material and geometry | Unused IFC4 type pruning |
| — | `Unused material`, `Unused type material` | Inventory rows with zero matches |

Also: `IfcMaterialProperties` and an `IfcMaterialDefinitionRepresentation` (colour) on Concrete, styled items, presentation layers shared by kept and removed walls, property sets shared by several elements.

Expected: `Concrete` → W-01, W-02, S-02, F-01 + O-01 (support). `Steel S355` → C-01 (type), B-01.

### 02 — `02_ifc4_assemblies_and_nesting.ifc` (IFC4, metres)

```
A-01  Steel assembly (own geometry)      A-03  Steel assembly
 ├ A-01.1  plate, no material             └ A-03.1  Aluminium assembly
 ├ A-01.2  member, Timber                     └ A-03.1.1  plate, no material
 └ A-01.3  assembly, no material
     └ A-01.3.1  fastener, no material    A-04  assembly, no material (own geometry)
                                           ├ A-04.1  beam, Steel
W-10  wall, no material (own geometry)     └ A-04.2  beam, Timber
 ├ W-10.1  part, Brick
 ├ W-10.2  part, Insulation               N-01  column, Steel
 └ O-10  opening (void)                    └ (IfcRelNests) N-01.1  accessory, no material

G-01  assembly, no material, typed by GT-01 which has RepresentationMaps
 └ G-01.1  plate, "Type-geometry shell guard"
```

| `Steel S355` with mode | Kept |
|---|---|
| `none` | A-01, A-03, A-04.1, N-01 + A-04 (support shell) |
| `aggregates` | + A-01.1, A-01.3, A-01.3.1 (depth 2) |
| `aggregates+nests` | + N-01.1 (`parent_nest`) |

A-03.1.1 is never kept for Steel: its Aluminium parent is a boundary. `Timber` → A-01.2, A-04.2 with A-01 and A-04 as support shells whose geometry is removed. `Brick` → W-10.1, W-10 (shell) and O-10 (opening of a shell). `Type-geometry shell guard` → export aborts (support shell gets geometry from its type).

### 03 — `03_ifc2x3_spaces_and_placements.ifc` (IFC2X3, millimetres)

Site offset (100 m, 50 m) and rotated 30°, storey raised 3 m and rotated 15°.

| Element | Location | Material | Tests |
|---|---|---|---|
| W-01 | Storey | Layer set Concrete + Mineral wool | IFC2X3 layer set usage |
| W-02 + O-01 + WIN-01 | Storey | Brick; window has `IfcMaterialList` Glass + Aluminium | Material list; window kept without its wall |
| C-01 | Storey | Type `CT-01` (Steel S235) via `IfcRelDefinesByType` | IFC2X3 `IsDefinedBy` type path |
| C-02 | Space R-101 | Type-inherited Steel S235 | Typed element inside a removed space |
| FUR-01 | Space R-101 (rotated 90°) | Oak | Reparenting to storey; world placement preserved |
| FUR-02, SAN-01 | Space R-102, nested inside R-101 | Oak, Ceramic | Nested-space planning (all moves planned before deletion) |
| PRX-900 | Space R-900 directly under the building | `Orphan space material` | Fail-closed when a space has no storey above |

Oak has `IfcExtendedMaterialProperties`. Expected: `Oak` → FUR-01, FUR-02 moved to the storey, `PlacementRelTo` = storey placement, world matrices unchanged, zero schema errors, zero orphan placements, all three spaces removed.

### 04 — `04_ifc4x3_bridge_facility.ifc` (IFC4X3_ADD2, metres)

`IfcSite` → `IfcBridge` → `IfcBridgePart` (superstructure, substructure) → `IfcSpace` SP-01. Steel girders (profile sets), concrete deck (layer set) aggregating an unassigned reinforcing bar, concrete pier, elastomer `IfcBearing`, an `IfcAlignment` in the site, and a cast-iron hatch inside SP-01.

Expected: `Concrete C35/45` → D-01, P-01, RB-01 (`parent_aggregate`); the alignment is reported as a retained context product; zero schema errors. `Cast iron` → aborts (see Known limitations).

### 05 — `05_ifc4_duplicate_globalid.ifc` (IFC4, intentionally invalid)

Two walls with the same GlobalId. Both `export_ifc` and the material inventory must refuse the file.

## Non-obvious decisions

- **Models are generated, not hand-written.** The script is the source of truth; the `.ifc` files are committed so they can be opened directly. `test_committed_models_match_generator` fails if someone edits one without the other. Line endings are normalised in that comparison, so Git's CRLF conversion on Windows does not break it.
- **Deterministic output:** GlobalIds come from UUID5 and the STEP header timestamp is fixed, so regenerating gives byte-identical files with the pinned IfcOpenShell 0.8.5.
- **Fail-closed cases are gated by a dedicated material** (`Type-geometry shell guard`, `Orphan space material`, `Cast iron`), so a model can contain an abort scenario and still be used for normal filtering with every other material.
- **Known problems can be written as `@unittest.expectedFailure` tests.** They describe the desired behaviour, keep CI green, and are reported as "unexpected success" once the bug is fixed, which reminds you to remove the decorator. There are currently none.
- **The Bonsai check filters with the project's `.venv`, not inside Blender.** Bonsai bundles its own, newer IfcOpenShell (0.9.x). Running `filter_engine` inside Blender would test a different library version than the pinned 0.8.5 used in production, so Blender only *loads* files.
- **Bounding boxes, not triangle hashes, in the Bonsai check.** The exact geometry comparison already exists in `geometry_verification.py`. The Bonsai check answers a different question: does Bonsai, a real IFC viewer, place each kept element where it was? A 0.5 mm shift of one element was confirmed to be detected.
- **Type objects appear in the renders.** Bonsai creates an object for every type with geometry (e.g. CT-01) at the project origin. They are usually hidden behind walls in the "before" image and become visible "after".
- **Blender connector:** the Claude Blender connector's live tools (open Blender with the Blender Lab MCP add-on running, port 9876) are used for manual inspection. Its headless `_for_cli` tools don't work here: the connector does not receive `BLENDER_PATH` from the user environment. Use `bonsai_check.py` for headless runs instead.
- **Placements of removed hosts are rebuilt, not kept.** IFC placement hierarchy (`PlacementRelTo`) is independent of containment. A door is typically placed relative to its opening, which is placed relative to its wall. Keeping those placements without their products left orphan `IfcLocalPlacement` records (2 schema errors per door in IFC2X3). The door is now placed relative to the nearest surviving placement instead, so the orphaned records are no longer referenced and the existing STEP pruning drops them. Only chains that pass through a *removed* element's or space's placement are touched; orphan placements already present in the source are left alone.

## Known limitations found by the test models

1. ~~Door/window kept without its host wall leaves orphan placements.~~ **Fixed 2026-12-04** (see `reparent_placements_of_removed_hosts`). Tests: `test_kept_door_without_host_wall_leaves_no_orphan_placements`, `test_kept_window_without_host_wall_leaves_valid_ifc2x3`, `test_kept_opening_host_keeps_its_original_placement_chain`. Applies to the default Batch engine; the optional IfcPatch engine builds its output differently and was not changed.
2. **Geometry verification always reports cleared support shells as "unverified"**, so `passed` is `False` for any model where an assembly shell had its own geometry (model 02). Selected elements are verified correctly; only the shells are flagged. Test: `test_geometry_verifier_reports_only_cleared_shells_as_unverified`.
3. **IFC4X3 spaces under facility parts cannot be filtered.** `_space_ancestor_storey` only accepts `IfcBuildingStorey`, so keeping an element contained in a space under an `IfcBridgePart` aborts the export (safely, no output written). Test: `test_space_inside_facility_part_currently_fails_closed`.

## Configuration

- `BLENDER_PATH` (user environment variable): full path to `blender.exe`, used to run `tests/bonsai_check.py`. On the desktop PC: `C:\Program Files\Blender Foundation\Blender 5.3\blender.exe`. Set it on the laptop too.
- `FILTER_PYTHON` (optional): Python used by `bonsai_check.py` to run `cli.py`; defaults to `.venv\Scripts\python.exe`.
- Blender 5.3 with the Bonsai extension (tested with Bonsai 0.9.0-post1). For manual checks with Claude: the Blender Lab MCP add-on from the `https://lab.blender.org/` extensions repository, with its server started.

The tests need the pinned dependencies (`ifcopenshell==0.8.5`, `ifcpatch==0.8.5`) in the virtual environment:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install ifcopenshell==0.8.5 ifcpatch==0.8.5 "psutil>=6,<8"
.venv\Scripts\python -m unittest discover -s tests
```

## Changelog

- **2026-12-05** — Added `tests/bonsai_check.py`: headless Blender/Bonsai check of all test models and nine filter scenarios, with optional before/after images. Output folder is git-ignored.
- **2026-12-04** — Batch engine: kept elements placed relative to a removed element or space (e.g. a door whose wall and opening are filtered out) are re-placed relative to the nearest surviving placement, with an unchanged world position. Removes orphan placements and the resulting IFC2X3 schema errors. New stage B03a2.
- **2026-12-04** — Added five generated test IFC models (`tests/models/`), their generator script, and `tests/test_reference_models.py` (35 tests, 2 expected failures documenting known limitations). Created this file.
