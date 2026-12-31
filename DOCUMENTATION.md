# IFC Material Filter — Documentation

Version described: **1.6.2** (`version.py`).

This file explains how the software works internally. For a quick start, see `README.md`. Older notes for each release are in `docs/history/`.

---

## 1. Overview

IFC Material Filter takes a large IFC building model and writes a **new, smaller IFC**. The new file contains only the physical elements (`IfcElement`) whose material matches one or more material names you enter, for example `Concrete` or `Steel`. The original IFC is never modified or overwritten.

The project includes:

- a **Tkinter desktop GUI** (`app.py`), which is built into a portable Windows EXE by GitHub Actions
- a **command-line interface** (`cli.py`)
- a shared **filter engine** (`filter_engine.py`), which decides *what* to keep
- two **export engines**, which decide *how* the smaller IFC is written:
  - **Batch Cleanup** (`batch_export.py`, the default): edits an in-memory copy of the model, then streams the saved STEP text and drops unreachable records (`step_prune.py`)
  - **IfcPatch** (`extract_export.py`, a reference engine): builds a new model with IfcPatch's `ExtractElements` recipe
- **optional tools**: a material inventory scanner and checks that compare geometry and materials between the source and the filtered file
- **infrastructure**: a local scratch workspace with crash recovery, timing and memory logging, validation helpers, and a self-test for the frozen EXE

### How the parts fit together

```
 app.py (GUI) ─┐
               ├─> filter_engine.export_ifc()
 cli.py ───────┘        │
                        │ 1. open the source IFC, choose the elements to keep (material rules)
                        │ 2. add support shells and openings
                        │ 3. optionally write the audit CSV
                        │
                        ├─> batch_export.export_batch()        (engine = batch, default)
                        │      ├─ local_workspace.LocalWorkspace  (local temp folder + safe publish)
                        │      ├─ placement_repair               (keeps positions when hosts are removed)
                        │      ├─ reachability_diagnostics       (optional report)
                        │      ├─ step_prune.prune_serialized_ifc
                        │      ├─ extract_export.validate_extraction
                        │      └─ validation                     (Full validation only)
                        │
                        └─> extract_export.export_and_validate() (engine = ifcpatch)
                               └─ local_workspace.LocalWorkspace

 app.py "Material tools"     ─> material_inventory.scan_ifc_materials()
 app.py "Verification tools" ─> geometry_verification.compare_geometry()
                                material_verification.compare_materials()
 every engine stage          ─> performance.PerformanceLog (timing, RAM, counters)
 app.py --selftest           ─> selftest.run_selftest()
```

---

## 2. What happens during one filtering run

All steps run inside `filter_engine.export_ifc()`. The numbered labels, such as `01` or `B06`, are the stage names that appear in the processing log and in the timing CSVs.

### 2.1 Pre-checks (before the IFC is opened)

- Material names are parsed. Names are split on new lines and `;`, trimmed, and duplicates removed. Commas stay part of a name. If no names remain, the run stops.
- The engine, validation level and parent mode are checked against their allowed values.
- The input file must exist. The input, output and audit paths must all be different.
- If any output file already exists, the run stops with `FileExistsError`. **Nothing is ever overwritten.**
- `local_workspace.recover_abandoned()` deletes local workspaces left behind by earlier runs that crashed.

### 2.2 Selection (stages 01–06)

| Stage | What it does |
|---|---|
| 01 Open source IFC | `ifcopenshell.open()` |
| 02 Index physical elements | Lists every `IfcElement`. If two elements share a `GlobalId`, the run stops, because a duplicate ID makes the selection ambiguous. |
| 02b | **Full validation only:** validates the source first, so its errors can be compared with the output's later. |
| 03 Build parent relationship index | Maps each child to its parents through `IfcRelAggregates` and `IfcRelNests`. |
| 04 Material selection and audit rows | Decides for each element whether to keep it (the rules are below). |
| 05 Supporting assemblies and openings | Adds parent "shells" and openings (see below). |
| 06 Write audit CSV | Only when **Save audit CSV** is on or in **Audit only** mode. |

**Selection rules (stage 04), applied to each `IfcElement`:**

1. **Find the element's effective material.** A material assigned directly to the element wins (`get_material(should_inherit=False)`). If there is none, the material from the element's type is used (`should_inherit=True`). If neither exists, the element has no material.
2. **Search the material tree for matching names.** `find_matching_materials()` walks the material structure (layer sets, layers, constituent sets, profile sets and so on) and collects every `IfcMaterial.Name` that **exactly** matches a requested name. The comparison is case-sensitive, and only leading and trailing spaces are trimmed. One layer set can match several names. Results are cached per material root, because many elements share the same layer set.
3. **Decide:**
   - The element's own material matches → **KEEP**, with reason `direct` or `type`.
   - The element has a material, but it doesn't match → **REMOVE** (`excluded_other_material`). Its parents are *not* checked.
   - The element has no material, and parent mode is not `none` → walk up its parents, breadth-first. The first ancestor whose own material matches selects the element (`parent_aggregate` or `parent_nest`). The walk continues past an ancestor **only if that ancestor has no material at all**. An ancestor with a non-matching material stops that branch.
   - Otherwise → **REMOVE** (`excluded_no_material`).
4. **Check the result.** If no element matched, the run stops. The error suggests similar names, such as a version with different capitalisation or a near match. If only some names matched, a warning lists the unmatched names, and the export continues with the ones that did match.

**Support objects (stage 05):**

- **Support shells.** Every ancestor of a kept element that is itself an `IfcElement` is retained. Both aggregate and nest relations count here, whatever the parent mode. This keeps the assembly structure and the placement chain intact. The shell's own geometry is removed later, so it doesn't appear in a viewer.
- **Support openings.** Every `IfcOpeningElement` that voids a kept element or a shell is retained, so holes in walls stay holes.
- In the audit, these objects have decision `KEEP_SUPPORT` with reason `support_shell` or `support_opening`. They are **not** counted as selected.

**Audit CSV columns:** `global_id, ifc_class, name, decision (KEEP/REMOVE/KEEP_SUPPORT), reason, matched_materials, parent_global_id, parent_distance`. The file is UTF-8 with a BOM, so Excel opens it correctly.

In **Audit only** (`dry_run`) mode, the run stops here and returns the counts.

### 2.3 Batch Cleanup engine (default, stages B-0 to B11)

Batch Cleanup does not copy the wanted elements into a new model. It deletes the unwanted ones and their relationships from a fresh copy of the source, saves the result to STEP, and then streams that file, keeping only the records that are still reachable. This is much faster than calling `model.remove()` millions of times.

| Stage | What it does |
|---|---|
| B-0 | Frees the selection model, caches and indexes, then runs garbage collection to lower peak memory use. |
| B-1 | Opens a **second, independent** copy of the source IFC. The engine never edits the model used for selection. |
| (workspace) | Creates a local scratch folder and checks that there is enough free disk space (see `local_workspace.py`). |
| B01 | Lists the elements to remove: everything that is neither selected nor a support object. |
| B02 | `detach_and_remove_product()` for each element: removes the element from every relationship that refers to it, deletes relationships that become empty, then deletes the element. Shared resources, such as property sets used by other elements, are **not** deleted here. |
| B03 | Removes `Representation` from every retained element that isn't selected and isn't an opening, which turns support shells into geometry-free shells. Then checks that no shell still has geometry, including mapped geometry inherited from its type. |
| B03a | **Removes all `IfcSpace` objects.** Elements contained in a space are moved to the space's ancestor `IfcBuildingStorey`, and their placements are rebuilt so their real-world position doesn't change (`placement_repair.py`). If a space contains elements but has no ancestor storey, the export stops. |
| B03a1 | IFC4 and later only: removes product types that no element uses any more from `IfcRelDeclares`, because otherwise the project would keep their geometry and materials alive. Other declarations are kept. |
| B03a2 | `reparent_placements_of_removed_hosts()`: kept elements that were placed relative to a removed element or space (for example a door whose wall is filtered out) are re-placed relative to the nearest surviving placement. Their real-world position does not change. |
| B03b | Trims presentation layers so they refer only to geometry of retained elements or their types, and deletes layers that end up empty. Otherwise a shared layer would keep deleted geometry reachable. |
| B04 | Builds the **set of reachable records**. The starting points are `IfcProject`, every spatial structure element except spaces, and the retained elements. From there it follows every forward reference, and a limited list of reverse references (see below). |
| B05 | Counts unreachable records. This is for the log only. |
| B06 | Writes the edited model to `unpruned.ifc` in the local workspace. |
| B07 | `step_prune.prune_serialized_ifc()` copies the STEP text and keeps only reachable records. Optionally it writes a CSV of kept and removed bytes per IFC class. |
| B08 | Reopens the pruned file. |
| B09 | `validate_extraction()`: the schema is unchanged; every required GlobalId is present; no unexpected element has geometry; selected elements that had geometry in the source still have it; support shells have no geometry. |
| B10 | **Full validation only:** IfcOpenShell schema validation plus orphan-placement diagnostics. |
| B11 | `LocalWorkspace.publish()`: copies the file to a temporary staging name next to the destination, flushes it to disk, then renames it to the final name. |

**Reverse references followed in B04.** Forward references alone would miss data that points *to* a retained object:

- object or type definitions → every `IfcRelationship` that points to them (property sets, materials, types, containment and so on)
- representation items and representations → `IfcStyledItem`, presentation layer assignments
- `IfcMaterial` → `IfcMaterialDefinitionRepresentation`, `IfcMaterialProperties`
- other `IfcMaterial*` entities → `IfcMaterialProperties`
- `IfcProductDefinitionShape` and `IfcRepresentationMap` → `IfcShapeAspect`

Records with an ID of 0 or less are inline values that aren't written to the file. They are followed but never added to the keep set; `#0` is rejected explicitly.

### 2.4 IfcPatch engine (reference, stages 07–13)

| Stage | What it does |
|---|---|
| 07 | `ifcpatch.execute(recipe='ExtractElements')` with a selector built from every kept GlobalId, including openings. Assets are not merged by name. |
| 08 | Removes geometry from elements that were not selected, which IfcPatch keeps as assembly parents. Openings keep their geometry. |
| 09–11 | Writes the file to the local workspace, reopens it, and runs `validate_extraction()` plus the same check that no geometry was lost. |
| 12 | **Full validation only:** schema validation. |
| 13 | Safe publish to the destination, as in B11. |

### 2.5 "Both" mode

Runs IfcPatch first, then Batch, and writes `<name>_ifcpatch.ifc` and `<name>_batch.ifc`. Afterwards, `compare_outputs()` checks that every selected GlobalId has the same class and the same "has geometry" flag in both files, and that neither file contains extra non-opening elements with geometry. If the Batch file is more than 1.5 times the size of the IfcPatch file, a warning is logged. If the two outputs don't match, the run fails.

---

## 3. File by file

### Application entry points

#### `app.py` — desktop GUI (Tkinter)
- **`FilterApp(tk.Tk)`** is the main window. Its fields are input IFC, material names (multi-line text box) and output IFC, plus the **Filter IFC** button, an indeterminate progress bar and a status line. On startup, `recover_abandoned()` runs in a background thread.
- **Threading model:** all heavy work runs in a daemon `threading.Thread`. The worker sends `(kind, data)` messages to `self.q`. `_poll()` reads the queue every 120 ms on the Tk thread and updates the GUI. Message kinds are `log`, `done`, `scan_done`, `geometry_done`, `materials_done` and `error`.
- **Main methods:**
  - `_start()` checks the inputs, refuses existing output files, and starts `_work()`, which calls `export_ifc()`.
  - `_advanced_settings()` opens the **Export settings** window: engine, validation level, parent mode, Save audit CSV, Save detailed reports, and Audit only.
  - `_start_material_scan()`, `_scan_work()` and `_show_material_scan()` open the material inventory window. It has a case-insensitive search and multi-select, and **Use selected materials** fills the material field with the exact names. Results are cached by `_source_fingerprint()`, which combines path, size, modification time and parent mode. Changing any of these discards the cache.
  - `_begin_verification(kind)` and `_verify_work()` ask for the filtered IFC and run geometry or material verification.
  - `_open_log()`, `_log()`, `_save_log()` and `_copy_log()` handle the processing log window. Every message is stored in `self.log_lines` with a timestamp.
  - `_begin()` and `_finish()` disable or enable the controls, start or stop the progress bar, and show the elapsed time.
- **`main(argv)`** starts the GUI normally. With `--selftest --selftest-report PATH`, it runs `selftest.run_selftest()` without a window and writes `PASS` or `FAIL` plus a traceback to `PATH`. A windowed EXE has no console, so CI reads this file instead.

#### `cli.py` — command line
- **`build_parser()`** defines these options:
  - `input`, plus `output`, which is optional with `--dry-run`
  - `--material`, which can be repeated and is split like the GUI field
  - `--parent-mode`, `--engine`, `--validation` and `--dry-run`
  - `--save-audit` and `--save-reports`
  - `--no-audit` and `--no-reports`, which are deprecated and do nothing (they are already the defaults)
- **`main(argv)`** calls `export_ifc()` with the same defaults as the GUI. Without an output path in dry-run mode, it uses `<input>_filtered.ifc` as the base name for the audit.

### Core logic

#### `filter_engine.py` — selection and orchestration
| Function | Input → Output | Purpose |
|---|---|---|
| `parse_materials(value)` | string or list → list of unique, trimmed names | Splits on new lines and `;`. Commas are allowed inside names. |
| `find_matching_materials(roots, wanted)` | material root entities and a set of names → set of matched names | Depth-first walk over `IfcMaterial*` entities only, safe against cycles. |
| `ensure_unique_element_globalids(elements)` | elements → None, or raises `ValueError` | Refuses models with duplicate element GlobalIds. |
| `_material_suggestions(requested, available)` | name and available names → up to 3 suggestions | Same-letters-different-case matches first, then fuzzy matches (`difflib`, cutoff 0.6). For messages only; it never changes the selection. |
| `assess_selection(selected, rows, wanted, available, notify)` | → list of unmatched names | Stops when nothing matched; warns when only some names matched. |
| `export_ifc(input_path, output_path, materials, parent_mode='aggregates', audit_path=None, dry_run=False, notify=print, engine='batch', validation='basic', save_audit=False, save_reports=False)` | → result dict (`selected`, `total`, `counts`, `unmatched_materials`, `audit`, `comparison`, `selection_timing`, `engines`) | **Main public API**, used by both the GUI and the CLI. Runs everything in section 2. |
| `output_paths(path, engine)` | → `{engine_name: Path}` | Returns `_ifcpatch.ifc` and `_batch.ifc` for `both`; otherwise the given path. |
| `compare_outputs(ref, trial, selected_ids, source_represented)` | → parity dict | Structural comparison for "Both" mode. It does not compare geometry. |

#### `batch_export.py` — Batch Cleanup engine
| Function | Purpose |
|---|---|
| `detach_and_remove_product(model, product)` | Removes one product and repairs every relationship that pointed to it. If anything other than an `IfcRelationship` refers to the product, it aborts, because that case is unexpected. |
| `forward_refs(entity)` | Yields the entity references in an entity's attributes, including those inside lists. |
| `_space_ancestor_storey(space)` | Walks up `Decomposes` to find an existing `IfcBuildingStorey`. It never guesses one. |
| `remove_unselected_spaces(model, notify)` → `(spaces_removed, references_moved)` | **Plans** every move before changing anything: it records positions, points containment at the storey, rebuilds placements, then deletes every space. |
| `assert_support_shells_geometry_free(model, selected, support)` | Raises if a non-opening shell has its own geometry or geometry from its type. |
| `_geometry_roots_of_retained(model, keep)` | The representations and type `RepresentationMaps` of retained elements. |
| `restrict_presentation_layers(model, keep, notify)` → `(changed, removed, kept)` | B03b, described above. |
| `prune_unused_type_declarations(model, notify)` → `(entries, relations)` | B03a1, described above. Skipped for IFC2X3. |
| `retained_context_product_counts(model)` | Counts retained `IfcProduct`s that are neither elements nor spatial structure, such as grids and annotations. Reported for information. |
| `live_roots(model, keep)` | The starting points for B04. |
| `reachable_ids(roots, model=None, diagnostics=None, notify=None)` → set of STEP IDs | Walk over forward references and the allowed reverse references. Without `model`, it follows forward references only. |
| `count_unreachable_entities(model, reachable)` | Diagnostic count. IfcOpenShell 0.8.5 has no `len(model)`, so it iterates. |
| `batch_filter(model, retained, support, notify, timings, diagnostics)` | Runs B01–B05 and returns statistics plus `reachable_entity_ids`. |
| `export_batch(model, output_path, expected_ids, opening_ids, source_represented, ...)` | Public entry point. Opens a `LocalWorkspace` and runs `_export_batch_in_workspace()`, which covers B00–B11. On any error, it deletes the partial files and re-raises the error. |

Note: `opening_ids` in `export_batch` actually receives **openings and shells together**, the full support set.

#### `extract_export.py` — IfcPatch engine and shared validation
| Function | Purpose |
|---|---|
| `selection_query(globalids)` | Builds a comma-separated GlobalId selector. It rejects an empty set and IDs that are not 22 characters from `[A-Za-z0-9_$]`. |
| `extract_selected(model, input_path, requested, notify)` | Runs IfcPatch `ExtractElements`. |
| `strip_unselected_assembly_geometry(output, selected, notify)` | Stage 08, described above. |
| `validate_extraction(output, original_schema, expected_ids)` → report dict | **Used by both engines.** Checks the schema, missing IDs, and unexpected elements with geometry, and returns `selected_count`, `physical_count`, `nonselected_shells_or_openings`, `selected_without_representation` and `output_geometry_refs`. |
| `export_and_validate(...)` | Public entry point: runs stages 07–13 in a `LocalWorkspace`. |

#### `step_prune.py` — fast STEP record filter
- **`prune_serialized_ifc(source, destination, keep_ids, notify, report_every_bytes=64 MiB, class_report=None)`** → `{records_kept, records_removed, input_bytes, output_bytes}`.
- It reads the STEP file line by line. A line that matches `#<id>=<CLASS>(` starts a record, and the record ends at the line whose last non-blank character is `;`, so multi-line records work. Header, `DATA;` and footer lines are copied unchanged.
- **It refuses output (fail-closed)** in these cases:
  - the destination already exists
  - the keep set is empty or contains an ID ≤ 0
  - a new record starts before the previous one has ended
  - the last record is truncated
  - a kept ID was not found in the file
  - the file contains duplicate STEP IDs

  For the last two cases it writes `<dest>.step_prune_diagnostics.json` and deletes the output.
- It assumes the line layout that `ifcopenshell.file.write()` produces. It is not a general STEP parser.

#### `placement_repair.py` — keeps positions when spaces or host elements are removed
- `_world_placement_si(model, placement)` returns the 4×4 world matrix in metres.
- `capture_world_placements(model, elements)` returns a list of `(element, world matrix)` pairs, captured **before** anything changes.
- `_explicitly_reparent(model, element, world_si, parent_placement)` calculates the relative placement against the storey's placement (`np.linalg.solve`), builds a new `IfcAxis2Placement3D` with re-normalised axes, and sets `PlacementRelTo`. It refuses if the placement is shared with another product.
- `repair_reparented_placements(model, snapshots, tolerance=1e-7, parents=None)` → number repaired. For each element, it either reparents the placement explicitly (when a target storey is given) or calls `ifcopenshell.api.geometry.edit_object_placement`. It then checks that the world matrix hasn't changed by more than `tolerance`, and raises if it has.
- `reparent_placements_of_removed_hosts(model, removed_placement_ids, tolerance=1e-7)` → number of rebuilt placements. For every remaining `IfcProduct` whose `IfcLocalPlacement` chain passes through a placement of a removed element or space, it rebuilds the placement relative to the **nearest ancestor placement that still places a product** (usually the storey; absolute if none is left). The world transform is captured first and checked afterwards; any change or wrong parent aborts the export.
- Helpers: `_places_product(placement)`, `_nearest_live_ancestor(placement, removed_placement_ids)` → `(crossed_removed, live_parent)`.
- Called by `batch_export.batch_filter` in stage **B03a2 Reparent placements of removed hosts**, after space removal. `batch_filter` collects `removed_placement_ids` in B01 from the elements it is about to remove plus all `IfcSpace` placements. The timing counter is `batch_placements_rehosted`.

#### `local_workspace.py` — local scratch folder, safe publish and crash recovery
- **`workspace_root()`** returns `<local folder>\IFCMaterialFilter\Work`. On Windows, the first of `LOCALAPPDATA`, `TEMP`, `TMP` or `USERPROFILE` that is on a **fixed local disk** is used, checked with `GetDriveTypeW == DRIVE_FIXED`. Network and UNC paths are refused. On POSIX, it uses `XDG_CACHE_HOME`, falling back to the system temp folder.
- **`LocalWorkspace(destination, root=None, notify=print, source_bytes=0)`** is a context manager.
  - When it starts, it checks free space against `max(1 GiB, 3 × source size + 512 MiB)` and creates `run-<uuid>/`. It holds an exclusive OS lock on `.run.lock` (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX) and writes `run.json` containing the owner, ID and destination.
  - Attributes: `raw` is `unpruned.ifc` and `pruned` is `pruned.ifc`, both in the run folder.
  - `publish(validated_ifc)` copies the file to `<dest>.<uuid>.publishing.incomplete.ifc` next to the destination. It opens that file with `x` mode, so it fails if the file exists, then calls `fsync`. Finally it renames the file to the destination on Windows, or creates a hardlink and unlinks the staging name on POSIX. A destination that already exists is never replaced.
  - On exit, it always removes the staging file and the run folder contents, then releases the lock and removes the folder. If cleanup fails, `run.json` is kept so the next start can retry.
- **`recover_abandoned(root=None, notify=print)`** → number recovered. For each `run-<valid uuid>` folder whose lock can be taken, which means its owning process is gone, it deletes the matching destination staging file and the folder contents. Folders that are locked, not owned by this app, or are symlinks are left alone.

### Optional tools

#### `material_inventory.py` — "Scan IFC materials..."
- `PARENT_MODES = ('none', 'aggregates', 'aggregates+nests')`.
- `scan_model_materials(model, parent_mode, notify, material_getter=None)` → `{schema, elements_scanned, parent_mode, materials: [{name, matching_elements, direct, type, parent}]}`. It uses the same material walk and the same direct-before-type rule as the filter, but tests **every** declared `IfcMaterial` name. The counts mean "elements this name would select if it were the only name entered". Rows overlap, so they can't be added together. Support shells and openings are not counted. `material_getter` can be swapped out in unit tests. The scanner never changes the model.
- `scan_ifc_materials(input_path, parent_mode, notify)` opens the file and calls the function above. It writes no files.

#### `geometry_verification.py` — compare geometry (opt-in)
- `mesh_signature(vertices, faces, tolerance)` rounds vertices to the tolerance grid and sorts each triangle's vertices and then the triangle list, so mesh order and winding don't matter. It returns `{triangle_count, vertex_count, triangle_hash (SHA-256)}`.
- `_placement_signature(product)` returns the full world placement matrix.
- `_placements_equivalent(a, b, tolerance)` compares the translation within `tolerance` project units and the rotation within `1e-8`.
- `_scan_model(path, guids, tolerance, notify)` triangulates each GUID in world coordinates. Each result is OK, NO_REPRESENTATION, MISSING or UNVERIFIED (with a reason).
- **`compare_geometry(source, filtered, report_path=None, tolerance=0.0001, notify)`** → report dict. It checks every `IfcElement` in the filtered file against the source and writes `<filtered>.geometry_comparison.json`. Geometry that fails to triangulate is reported as **unverified**, never as passed.
- When run as a script: `python geometry_verification.py SRC FILTERED [--tolerance-project-units X]`. It exits with code 0 on pass and 2 otherwise.

#### `material_verification.py` — compare materials (opt-in)
- `_value_signature(value)` turns an entity tree into plain dicts and lists of attribute names and values. STEP IDs are left out, and cycles are marked.
- `effective_material(element, get_material, cache)` → `{origin: direct|type|none, material: signature}`.
- **`compare_materials(source, filtered, report_path=None, notify)`** → report dict. For each retained element, it compares the class, the origin, and the full material tree, including layer thicknesses. It writes `<filtered>.material_comparison.json`.
- When run as a script: `python material_verification.py SRC FILTERED`, which exits with 0 or 2.

### Support modules

#### `performance.py` — timing and memory
- **`PerformanceLog(notify, label)`** starts a background thread that samples the process's memory use (RSS) every 0.15 s with `psutil`, if `psutil` is installed.
  - `stage(label)` is a context manager that logs `>>> label...` and `<<< label: N s | RSS M MiB`.
  - `count(key, value)` records a counter.
  - `finish(filename=None)` stops sampling. With a filename, it writes `<filename>` (stages) and `<filename stem>.metrics.csv` (counters). It always returns a summary dict.
  - `stop_sampling()` can safely be called more than once; `export_ifc` calls it in `finally`.

#### `reachability_diagnostics.py`
- **`ReachabilityDiagnostics(enabled=True, top_n=30)`** collects counters during `reachable_ids()`: classes visited, how each record was first found, reverse-reference expansions, and the 30 records with the most reverse references (kept in a heap). Memory use is bounded, because it never keeps one record per entity. `save(path)` writes `<out>.reachability.json`. It is enabled only with **Save detailed reports**.

#### `validation.py`
- `full_validate(model, notify)` → `{schema_validation_errors, schema_validation_warnings, schema_validation_examples, express_where_rules_checked: False}`. It runs `ifcopenshell.validate.validate(express_rules=False)` and counts log records with `ErrorCounter`.
- `orphan_placement_diagnostics(model, limit=500)` finds `IfcLocalPlacement`s that no product uses. It is diagnostic only, because source files often contain these too.

#### `selftest.py`
- `run_selftest()` builds a tiny IFC4 model with one Concrete wall and one Steel wall, filters for `Concrete` with the Batch engine, and checks that only the Concrete wall remains and that no extra files were created. It is used by `app.py --selftest` in CI.

#### `version.py`
- `__version__`: the single version string, shown in the window title and in reports.

### Tests (`tests/`)

Run them with `.venv\Scripts\python -m unittest discover -s tests -v`: 149 tests. Tests that need IfcOpenShell are **skipped** when it isn't installed, so a run without IfcOpenShell (52 skipped) doesn't prove the integration works.

The files are grouped by topic. Each file is named after the part of the software it tests, not after a version.

| File | Covers |
|---|---|
| `fakes.py` (helper, not a test) | `FakeEntity(step_id, ifc_class, refs=(), supers=(), **attributes)`: a stand-in IFC entity with `id()`, `is_a()` and iteration over `refs`. `supers` lists the parent classes that `is_a(name)` also accepts. |
| `ifc_fixtures.py` (helper) | `material_model(schema)` builds a real IFC with a storey, three walls, wall types, Concrete/Brick materials, material properties, a shape aspect and an unused type. It returns `(model, wall, brick_wall, direct_wall, used_type, unused_type)`. It also exports `ifcopenshell`, or `None` when not installed, for skip decisions. |
| `test_selection.py` | Parsing names, case-sensitive matching, the material tree walk, duplicate GlobalIds, suggestions and warnings |
| `test_material_inventory.py` | Scanner counts per parent mode, case variants, scanner and filter agreeing on real IFC2X3/IFC4/IFC4X3 |
| `test_batch_engine.py` | Reachability rules, `#0` handling, reachability diagnostics, type-declaration pruning, context products, shell checks, unreachable count |
| `test_batch_integration.py` | Batch engine on real IFC: shared property sets, space removal, presentation layer clipping, three schemas |
| `test_placement.py` | Placement repair: nested spaces, reparenting, millimetre projects |
| `test_step_prune.py` | Header and footer kept, multi-line records, missing, duplicate and truncated records, per-class report |
| `test_extraction.py` | `selection_query`, `validate_extraction`, removal of shell geometry |
| `test_export.py` | `export_ifc` end to end: output names, audit `KEEP_SUPPORT` rows, three schemas, default run writes only the IFC, report files and version |
| `test_cli.py` | CLI and API defaults, opt-in flags, audit only without an output path |
| `test_performance.py` | Timing CSVs, metrics, no files without reports, sampler stop |
| `test_verification.py` | Mesh and placement comparison, material signatures, material comparison round trip, orphan placements |
| `test_workspace.py` | Local workspace, safe publish, crash recovery (using a subprocess killed with `os._exit`), Batch working locally before publishing |
| `test_app.py` | **Real GUI behaviour.** It creates the hidden Tk window and checks defaults, menus, status resets, control locking, audit-only and error messages, settings passed to `export_ifc`, and log saving. Dialogs are patched, and the test is skipped if no Tk display exists. It also covers the self-test report and the build workflow (manual trigger, bundled lazy imports). |
| `test_reference_models.py` | The real filter on the five generated test models (see section 7) |
| `models/generate_test_models.py` (helper) | Builds the five test IFC files in `tests/models/` |
| `bonsai_check.py` (run inside Blender, not by `unittest`) | Loads source and filtered models in Bonsai and compares them |

#### `tests/models/generate_test_models.py`

- `stable_guid(model_key, element_key)` → 22-character IFC GlobalId derived from a UUID5, so every run produces the same IDs.
- `ModelBuilder(model_key, schema, length_prefix=None)`: creates the project, units, representation contexts and (IFC2X3 only) the mandatory owner history. Helper methods create placements, box geometry (`IfcExtrudedAreaSolid`), type-mapped geometry, material definitions (single material, layer set usage, profile set usage, constituent set, material list), relationships (aggregate, nest, contain, void, fill, type, property set) and presentation layers/styles. `write(output_dir)` saves `<model_key>.ifc`.
- `build_01_…` to `build_05_…(output_dir)`: one function per model, each returning the written path.
- `generate_all(output_dir)`: builds all five; `main()` writes them to `tests/models/`.

Regenerate after changing the script:

```powershell
.venv\Scripts\python tests\models\generate_test_models.py
```

#### `tests/test_reference_models.py`

- `FilterRun(source, materials, parent_mode, validation)`: runs `export_ifc` with the audit CSV into a temporary folder and exposes `kept()` (name → decision/reason), `output_names()`, `element(name)` and the reopened output model.
- Test classes, one per model, plus `GeneratorReproducibility` (committed files equal generator output; valid models have zero schema errors).
- All tests are skipped when IfcOpenShell is not installed, like the other integration tests.

#### `tests/bonsai_check.py` — check the models in Blender/Bonsai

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

### Other files

- `requirements.txt`: the pinned runtime and build dependencies (see Configuration).
- `.gitignore`: keeps these out of Git:
  - the virtual environment and Python caches
  - PyInstaller output (`build/`, `dist/`, `*.spec`) and ZIP packages
  - `.env`
  - **all `*.ifc` files except `tests/models/*.ifc`**: reference models are hundreds of MB, and test outputs are temporary, but the small generated test models belong in Git
  - `tests/bonsai_check_output/`
  - editor files
  - local Claude settings and worktrees
- `.venv/` (not in Git): the local virtual environment, holding IfcOpenShell 0.8.5, IfcPatch 0.8.5 and psutil. Create it with `python -m venv .venv`, then `.venv\Scripts\python -m pip install ifcopenshell==0.8.5 ifcpatch==0.8.5 "psutil>=6,<8"`. Python 3.13 works locally; CI builds with 3.12.
- `.github/workflows/build-windows.yml`: the Windows build (see Configuration).
- `README.md`: short: what it is, how to install, how to run.
- `docs/history/`: the old notes, kept unchanged for reference:
  - `README_v1_6_2.md`: the previous long README, with every release's notes
  - `RELEASE_V1_6_1.md`, `RELEASE_V1_6_2.md`, `PHASE_*.md`, `HOTFIX_V1561.md`, `PLACEMENT_HOTFIX_*.md`, `C2_REVIEW_RESOLUTION.md`: notes on each release or review, including acceptance tests
  - `V1_5_UI.md`, `V1_6_UI.md`: the GUI layout and how to test it by hand
  - `GITHUB_BUILD_TROUBLESHOOTING.md`: how to read a failed Actions build

---

## 4. Files a run can create

`<out>` is the chosen output path without `.ifc`.

| File | When it is created |
|---|---|
| `<out>.ifc` | Every normal export |
| `<out>_batch.ifc`, `<out>_ifcpatch.ifc` | Engine = Both, in place of `<out>.ifc` |
| `<out>.audit.csv` | Save audit CSV, or Audit only |
| `<out>.selection.timing.csv` and `.selection.timing.metrics.csv` | Save detailed reports |
| `<engine output>.timing.csv` and `.timing.metrics.csv` | Save detailed reports |
| `<out>.comparison.json` | Save detailed reports (run summary and errors; parity results in Both mode) |
| `<out>.reachability.json`, `<out>.step_classes.csv` | Save detailed reports, Batch engine |
| `<out>.placement_diagnostics.json` | Save detailed reports and Full validation, Batch engine |
| `<filtered>.geometry_comparison.json`, `<filtered>.material_comparison.json` | Always written when you run the matching verification tool |
| `%LOCALAPPDATA%\IFCMaterialFilter\Work\run-<uuid>\` | Temporary during a run. Deleted afterwards, or on the next start after a crash. |
| `<dest>.<uuid>.publishing.incomplete.ifc` | Temporary staging file during publish only |

---

## 5. Non-obvious decisions and known limitations

**Design decisions**
- **Material names are case-sensitive and must match exactly.** `Concrete` and `concrete` are different names in IFC. Matching them silently could pick the wrong elements, so case-only differences are only *suggested*.
- **Parent inheritance is a heuristic.** IFC itself does not say that children inherit an aggregate parent's material. The `aggregates` default suits typical exports, such as curtain walls and assemblies. An ancestor with a *different* material stops the upward search, so a child is never claimed through an unrelated assembly.
- **Batch Cleanup is the default engine.** It was validated against the project's 40 MB and 360 MB reference models for structure, world-space geometry and materials, and it produced fewer schema errors. IfcPatch is kept as an independent reference for comparison. See `docs/history/C2_REVIEW_RESOLUTION.md`.
- **Serialize, then prune the text.** Removing millions of unused geometry records one by one with IfcOpenShell is very slow. Writing the file once and streaming it through a set of keep IDs is fast. The cost is that `step_prune` depends on IfcOpenShell's output layout, and it fails rather than guessing when the layout is unexpected.
- **Two independent model instances.** Batch edits a freshly opened copy, so the selection model is never changed. The selection model is freed first to reduce peak memory use.
- **Spaces are always removed.** Spaces aren't elements and would bring back room geometry. Contained elements are moved to the storey, and their placements are rebuilt explicitly. Changing containment alone does not update `PlacementRelTo`, and the IfcOpenShell geometry API needs owner history in IFC2X3.
- **Fail closed everywhere.** Missing IDs, leftover geometry on shells, a moved placement, duplicate GlobalIds or an unexpected reverse reference all stop the export, and **nothing is published**.
- **Work happens on a local disk, and only the final copy goes to the destination.** Writing gigabytes to a network share is slow and fragile. The staging file plus rename means a half-written file never appears under the final name.
- **Reports are off by default.** Normal use produces exactly one IFC file.
- **Standard validation is a quick structural check,** not full schema validation. Full validation skips EXPRESS WHERE rules, and errors already in the source can still be there.

**Test models, Bonsai check and placement repair**
- **Models are generated, not hand-written.** The script is the source of truth; the `.ifc` files are committed so they can be opened directly. `test_committed_models_match_generator` fails if someone edits one without the other. Line endings are normalised in that comparison, so Git's CRLF conversion on Windows does not break it.
- **Deterministic output:** GlobalIds come from UUID5 and the STEP header timestamp is fixed, so regenerating gives byte-identical files with the pinned IfcOpenShell 0.8.5.
- **Fail-closed cases are gated by a dedicated material** (`Type-geometry shell guard`, `Orphan space material`, `Cast iron`), so a model can contain an abort scenario and still be used for normal filtering with every other material.
- **Known problems can be written as `@unittest.expectedFailure` tests.** They describe the desired behaviour, keep CI green, and are reported as "unexpected success" once the bug is fixed, which reminds you to remove the decorator. There are currently none.
- **The Bonsai check filters with the project's `.venv`, not inside Blender.** Bonsai bundles its own, newer IfcOpenShell (0.9.x). Running `filter_engine` inside Blender would test a different library version than the pinned 0.8.5 used in production, so Blender only *loads* files.
- **Bounding boxes, not triangle hashes, in the Bonsai check.** The exact geometry comparison already exists in `geometry_verification.py`. The Bonsai check answers a different question: does Bonsai, a real IFC viewer, place each kept element where it was? A 0.5 mm shift of one element was confirmed to be detected.
- **Type objects appear in the renders.** Bonsai creates an object for every type with geometry (e.g. CT-01) at the project origin. They are usually hidden behind walls in the "before" image and become visible "after".
- **Blender connector:** the Claude Blender connector's live tools (open Blender with the Blender Lab MCP add-on running, port 9876) are used for manual inspection. Its headless `_for_cli` tools don't work here: the connector does not receive `BLENDER_PATH` from the user environment. Use `bonsai_check.py` for headless runs instead.
- **Placements of removed hosts are rebuilt, not kept.** IFC placement hierarchy (`PlacementRelTo`) is independent of containment. A door is typically placed relative to its opening, which is placed relative to its wall. Keeping those placements without their products left orphan `IfcLocalPlacement` records (2 schema errors per door in IFC2X3). The door is now placed relative to the nearest surviving placement instead, so the orphaned records are no longer referenced and the existing STEP pruning drops them. Only chains that pass through a *removed* element's or space's placement are touched; orphan placements already present in the source are left alone.

**Implementation notes by module**

These notes record the reasoning that used to sit in code comments. The code itself has no comments, following the project's coding rule.

- `filter_engine.py`
  - The CLI's repeated `--material` gives a list. Each entry is split exactly like the GUI text box, so the OR logic is the same in both.
  - Material matches are cached per material *root*, such as a layer set, not per element. Thousands of elements usually share a few roots.
  - In the parent walk, an ancestor that has *any* material, even a non-matching or blank-named one, is a boundary. The walk never skips past it.
  - Audit rows for shells and openings are changed to `KEEP_SUPPORT` afterwards. The selection counts and the `KEEP`-only set of required IDs stay unchanged.
  - Selection timing and engine timing go to separate CSVs, so one never overwrites the other.
  - In Both mode, a failing engine doesn't stop the other one. The comparison JSON is still written, and then the first engine error is raised, showing the last line of its traceback.
  - The memory sampler is stopped in `finally`, so an early error doesn't leave the thread running.
  - Leftover `.incomplete` files in the destination folder are never deleted automatically, because it can't be proven which run owns them.
- `batch_export.py`
  - `remove_unselected_spaces` plans every move before changing anything. With nested spaces, deleting a parent space first would make the child's storey impossible to find, and a child can come before its parent in STEP order.
  - After reparenting, the placement parent is checked explicitly, so a reparent that silently did nothing is detected.
  - IFC2X3 links types through `IsDefinedBy` with `IfcRelDefinesByType`, while IFC4 uses `IsTypedBy`. Both are checked everywhere types matter.
  - A type can give an element geometry through `RepresentationMaps` even when the element has no `Representation`. The shell check catches this too.
  - `IfcPresentationLayerAssignment.AssignedItems` is `SET [1:?]`. An empty layer would be invalid IFC, so it is deleted rather than emptied.
  - `IfcRelDeclares` exists only from IFC4 onwards, so type-declaration pruning is skipped for IFC2X3.
  - Material properties are attached in reverse direction. In IFC4/IFC4X3 they can hang on layers, sets, constituents and profiles, not just on `IfcMaterial`. Shape aspects point back to the shape that owns them.
  - `model.write()` produces the STEP text without deleting millions of records in memory. The streaming prune then copies only the reachable ones.
  - If pruning fails, the missing IDs are looked up in the edited model, and their class, GlobalId and number of reverse references are added to the diagnostics.
  - After the export is reopened, the shell-geometry check runs again, in case geometry came back through serialization.
  - On failure, only the files this run created are deleted. Both paths were checked to be absent beforehand.
- `extract_export.py`
  - Openings are passed to IfcPatch explicitly instead of relying on the recipe to bring them along. `ExtractElements` is called with "merge assets by name" off.
  - IfcPatch may rebuild extra openings for voids, so unselected openings are allowed in validation and keep their geometry.
- `step_prune.py`: STEP strings can contain `;`. A record therefore ends only where the *last* non-blank character of a line is `;`. Any mismatch writes diagnostics and refuses the output.
- `placement_repair.py`
  - A placement shared by another product is never changed, because that would move the other product too.
  - The `edit_object_placement` path exists only for callers that don't name a new parent. Space removal always names the storey.
- `local_workspace.py`
  - The disk-space margin exists because serialization can make the file bigger than the source.
  - The staging file is opened in `x` mode, so a stale or competing staging file makes the publish fail instead of being overwritten.
  - On Windows, a rename never replaces an existing file. On POSIX, a hardlink gives the same "never overwrite" guarantee.
  - Windows can't delete a locked open file. So cleanup deletes the contents while holding the lock, then unlocks and deletes the lock file.
  - `run.json` is deleted last. If cleanup is interrupted, the next start can still identify the folder and retry.
  - `DRIVE_FIXED` (value 3) is the Windows drive type for local disks.
- `geometry_verification.py`
  - Placement matrices are compared numerically, not rounded. Rounding each element separately creates false differences at rounding boundaries.
  - Source and output always use the same triangulation settings, with openings subtracted.
- `material_verification.py`: IFC typed values, such as a length measure, behave like entities but have no STEP ID. They are compared by value. Material signatures are cached per material root.
- `material_inventory.py`: the parent walk stops at any ancestor that has a material, the same as in the filter. Unlike the filter, it collects the matches from *all* matching parents instead of the first one.
- `validation.py`: `PlacesObject` is `SET [1:1]` in IFC2X3/IFC4, so a local placement without a product is an orphan.
- `app.py`
  - Changing the input path resets the status line, but not while a run is busy.
  - The inventory keeps names in its list order when filling the material field.
  - Error dialogs show the last traceback line, because that line has the actual error.
  - The windowed EXE has no console, so `--selftest` writes a PASS/FAIL file for CI to read.
  - Audit only without an output path saves the audit next to the source as `<source>_filtered.audit.csv`.

**Known limitations**
- Geometry verification compares triangulated meshes within a tolerance. It is not proof that the exact BREP geometry is the same. Elements that fail to triangulate are reported as unverified.
- `compare_outputs` (Both mode) checks structure only.
- Crash cleanup happens on the **next** start, not when the crash occurs. A file in an unknown folder, such as a legacy v1.6.1 `.unpruned.incomplete.ifc`, is never deleted automatically.
- On Windows, the final publish is a rename, not an atomic transaction. If a network share disconnects at that moment, a staging file can be left behind, and it is cleaned up on the next run.
- **The STEP-prune diagnostic file is lost on failure.** `<pruned>.step_prune_diagnostics.json` is written inside the local workspace, which is deleted when the export fails. Only the first 5 missing-entity details reach the processing log.
- `step_prune` only works with IfcOpenShell's one-record-per-line serialization.
- `placement_repair` and IfcOpenShell need `numpy`. It isn't listed in `requirements.txt`, because IfcOpenShell installs it.
- The GUI tests use a hidden window and patched dialogs. Layout, look and the material scan window are still checked by hand (see `docs/history/V1_6_UI.md`).
- **v1.6.2 is not yet accepted.** The Windows run, the real-model regression tests and the forced-close tests are still pending (see `docs/history/RELEASE_V1_6_2.md`).
**Known limitations found by the test models**

1. ~~Door/window kept without its host wall leaves orphan placements.~~ **Fixed 2026-12-04** (see `reparent_placements_of_removed_hosts`). Tests: `test_kept_door_without_host_wall_leaves_no_orphan_placements`, `test_kept_window_without_host_wall_leaves_valid_ifc2x3`, `test_kept_opening_host_keeps_its_original_placement_chain`. Applies to the default Batch engine; the optional IfcPatch engine builds its output differently and was not changed.
2. **Geometry verification always reports cleared support shells as "unverified"**, so `passed` is `False` for any model where an assembly shell had its own geometry (model 02). Selected elements are verified correctly; only the shells are flagged. Test: `test_geometry_verifier_reports_only_cleared_shells_as_unverified`.
3. **IFC4X3 spaces under facility parts cannot be filtered.** `_space_ancestor_storey` only accepts `IfcBuildingStorey`, so keeping an element contained in a space under an `IfcBridgePart` aborts the export (safely, no output written). Test: `test_space_inside_facility_part_currently_fails_closed`.

---

## 6. Configuration

**Dependencies** (`requirements.txt`):

| Package | Version | Purpose |
|---|---|---|
| `ifcopenshell` | `==0.8.5` | Pinned on purpose: the code relies on this version's API, for example `get_local_placement`, and on the fact that `file` objects have no `__len__` |
| `ifcpatch` | `==0.8.5` | The reference engine |
| `psutil` | `>=6,<8` | Memory sampling. Optional: without it, the memory columns are 0. |
| `pyinstaller` | `>=6,<8` | EXE build only |

**Environment variables** (no secrets are used):

| Variable | Used for |
|---|---|
| `LOCALAPPDATA`, `TEMP`, `TMP`, `USERPROFILE` | Windows: where the local workspace goes; the first one on a fixed disk wins |
| `XDG_CACHE_HOME` | POSIX: where the local workspace goes; falls back to the system temp folder |

**Bonsai check only** (`tests/bonsai_check.py`):
- `BLENDER_PATH` (user environment variable): full path to `blender.exe`, used to run `tests/bonsai_check.py`. On the desktop PC: `C:\Program Files\Blender Foundation\Blender 5.3\blender.exe`. Set it on the laptop too.
- `FILTER_PYTHON` (optional): Python used by `bonsai_check.py` to run `cli.py`; defaults to `.venv\Scripts\python.exe`.
- Blender 5.3 with the Bonsai extension (tested with Bonsai 0.9.0-post1). For manual checks with Claude: the Blender Lab MCP add-on from the `https://lab.blender.org/` extensions repository, with its server started.

**Disk space:** the local workspace needs at least `max(1 GiB, 3 × input size + 512 MiB)` free.

**GUI settings** (Advanced options → Export settings) and their CLI equivalents:

| Setting | Default | Options | CLI flag |
|---|---|---|---|
| Engine | `batch` | `batch`, `ifcpatch`, `both` | `--engine` |
| Validation | `basic` (Standard) | `basic`, `full` | `--validation` |
| Parent mode | `aggregates` | `none`, `aggregates`, `aggregates+nests` | `--parent-mode` |
| Save audit CSV | off | | `--save-audit` |
| Save detailed reports | off | | `--save-reports` |
| Audit only | off | | `--dry-run` |

**Running:**
- GUI: `python app.py`
- CLI: `python cli.py source.ifc filtered.ifc --material "Concrete;Steel"`
- CLI, audit only: `python cli.py source.ifc --dry-run --material "Concrete"`
- CLI with reports: `python cli.py source.ifc filtered.ifc --material "Concrete" --save-reports`
- Self-test: `python app.py --selftest --selftest-report result.txt`
- Tests: `python -m unittest discover -s tests -v`

**Windows EXE build:** `.github/workflows/build-windows.yml` runs **manually only** (Actions → *Build Windows portable EXE* → Run workflow). It does the following on `windows-latest` with Python 3.12:
1. installs the requirements and checks the key imports
2. runs all tests
3. builds a one-file windowed EXE with PyInstaller
4. runs the frozen EXE's `--selftest`
5. uploads `IFC_Material_Filter_Windows.zip` and the build logs, which are kept for 30 days

### Regression baseline for the cleanup

The code cleanup must not change any result. The git tag **`v1.6.2`** marks the last version before the cleanup started, and serves as the reference.

1. **Make the reference outputs once,** from the tagged code, in a separate folder:
   ```powershell
   git worktree add ..\baseline-v1.6.2 v1.6.2
   ```
   For each reference model, run:
   ```powershell
   .venv\Scripts\python ..\baseline-v1.6.2\cli.py <model>.ifc C:\ifc-baseline\<model>_filtered.ifc --material "<names>" --save-audit
   ```
2. **Make new outputs after each cleanup phase,** the same way with the current `cli.py`, into another folder such as `C:\ifc-check\`.
3. **Compare:**
   - The audit CSVs must be byte-identical:
     ```powershell
     fc.exe /b <baseline audit> <new audit>
     ```
   - Material and geometry verification, run with the baseline output as "source" and the new output as "filtered", must report `passed: true` with 0 mismatches and 0 unverified:
     ```powershell
     .venv\Scripts\python material_verification.py <baseline ifc> <new ifc>
     ```
     and the same with `geometry_verification.py`. Both exit with code 0 on a pass.

The IFC files themselves are not compared byte for byte, because the STEP header contains a timestamp. Keep the IFC folders outside the repository, since IFC files are not tracked in Git.

---

## 7. Test models

Every element has `Name` and `Tag` set to a short code (`W-01`, `A-01.3.1`, …) and a `Description` that says what it tests, so you can read the audit CSV or look at the model in a viewer and immediately see the intent. All valid models (01–04) pass `ifcopenshell.validate` with zero errors. They are 3–16 KB each.

#### Why five models and not one

Each model exists because the previous ones *could not* cover something without breaking their own assertions:

| Model | Needed because … |
|---|---|
| 01 | Baseline: every way a material can be attached to an element, on a valid IFC4 file. Contains **no** element aggregation, so its results are identical in all three parent modes. |
| 02 | Parent-mode behaviour (`none` / `aggregates` / `aggregates+nests`) changes which elements are kept. Putting assemblies into 01 would make all of 01's counts depend on the mode. 02 also holds a fail-closed case that is only triggered by one dedicated material, so it doesn't block the other tests. |
| 03 | 01 and 02 are IFC4 in metres without spaces. The project's real reference files are **IFC2X3**, which uses different relationship attributes (`IsDefinedBy` instead of `IsTypedBy`, `IfcMaterialList`, `IfcExtendedMaterialProperties`, no `IfcRelDeclares`, mandatory owner history). Space removal and placement repair only run when spaces exist, and only show errors with rotated, offset placements and millimetre units. |
| 04 | IFC4X3 infrastructure has no `IfcBuilding`/`IfcBuildingStorey`. The engine looks for a storey above every space, so this spatial tree (`IfcBridge` → `IfcBridgePart` → `IfcSpace`) takes code paths 01–03 can't reach. It also has IFC4X3-only classes (`IfcBearing`, `IfcAlignment`). |
| 05 | Duplicate GlobalIds abort *before* anything else runs, for every material. Putting them into any other model would make that whole model unusable. |

#### 01 — `01_ifc4_material_resolution.ifc` (IFC4, metres)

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

#### 02 — `02_ifc4_assemblies_and_nesting.ifc` (IFC4, metres)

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

#### 03 — `03_ifc2x3_spaces_and_placements.ifc` (IFC2X3, millimetres)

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

#### 04 — `04_ifc4x3_bridge_facility.ifc` (IFC4X3_ADD2, metres)

`IfcSite` → `IfcBridge` → `IfcBridgePart` (superstructure, substructure) → `IfcSpace` SP-01. Steel girders (profile sets), concrete deck (layer set) aggregating an unassigned reinforcing bar, concrete pier, elastomer `IfcBearing`, an `IfcAlignment` in the site, and a cast-iron hatch inside SP-01.

Expected: `Concrete C35/45` → D-01, P-01, RB-01 (`parent_aggregate`); the alignment is reported as a retained context product; zero schema errors. `Cast iron` → aborts (see Known limitations).

#### 05 — `05_ifc4_duplicate_globalid.ifc` (IFC4, intentionally invalid)

Two walls with the same GlobalId. Both `export_ifc` and the material inventory must refuse the file.

---

## 8. Changelog

Dates are the dates the files were uploaded to GitHub. Earlier versions came in together on a few days.

- **2026-12-31:** Merged the cleanup branch with the test-model and Bonsai branch. `test_reference_models.py` now imports from `validation.py`. `.gitignore` ignores IFC files except `tests/models/*.ifc`.
- **2026-12-05** — Added `tests/bonsai_check.py`: headless Blender/Bonsai check of all test models and nine filter scenarios, with optional before/after images. Output folder is git-ignored.
- **2026-12-04** — Batch engine: kept elements placed relative to a removed element or space (e.g. a door whose wall and opening are filtered out) are re-placed relative to the nearest surviving placement, with an unchanged world position. Removes orphan placements and the resulting IFC2X3 schema errors. New stage B03a2.
- **2026-12-04** — Added five generated test IFC models (`tests/models/`), their generator script, and `tests/test_reference_models.py` (35 tests, 2 expected failures documenting known limitations). Created this file.
- **2026-12-04, cleanup phase 1 (no behaviour change):**
  - merged `validation_v14.py` and `validation_v146.py` into `validation.py`
  - regrouped the 22 version-named test files into 15 topic files, with shared `tests/fakes.py` and `tests/ifc_fixtures.py`
  - replaced the tests that read source text with real GUI and export behaviour tests; one duplicate test removed, and 3 integration tests no longer run twice
  - moved the release notes and the old README to `docs/history/`; the README is now short
  - added the regression-baseline procedure and tagged `v1.6.2`
- **2026-12-04:** Added `.gitignore`. Set up a local `.venv` with IfcOpenShell, so all 118 tests run locally with nothing skipped.
- **2026-12-04:** Removed all comments and docstrings from the code, including the tests. The reasoning they held is now under "Implementation notes by module". The code's AST was checked as unchanged, so behaviour is the same.
- **2026-12-04:** Added `DOCUMENTATION.md`.
- **2026-11-16 — v1.6.2:** Local SSD workspace (`local_workspace.py`). Staging and rename for the final publish. Crash recovery on startup and before each export. Disk-space check. IfcPatch engine moved to the workspace as well.
- **2026-11-09 — v1.6.1:** Material inventory scanner (`material_inventory.py`) and its GUI window. Case-sensitive matching with suggestions.
- **2026-11-09 — v1.5.6 / v1.5.6.1:** Maintenance (m1–m12): CLI splits names like the GUI, central `version.py`, separate selection and engine timing files, placement tolerance in project units. Fix to the integration test for `len(model)`.
- **2026-11-09 — v1.5.5:** Removal of unused IFC4 type declarations. Material properties and shape aspects preserved. `KEEP_SUPPORT` rows in the audit. IFC2X3/IFC4/IFC4X3 integration tests.
- **2026-11-09 — v1.5.4.x:** Spatial integrity: nested spaces, explicit placement reparenting (including IFC2X3 without owner history), shell geometry checks.
- **2026-11-06 — v1.5.3:** Input safety: duplicate GlobalIds, abort when nothing matches, frozen-EXE self-test.
- **2026-11-05 — v1.4 to v1.5.2:** Batch Cleanup engine, performance logging, STEP streaming prune, reachability diagnostics, space and presentation-layer cleanup, geometry and material verification tools, opt-in reports, GUI improvements.
- **2026-11-03 — first versions:** GUI, CLI, material selection and the IfcPatch extraction engine.
