# IFC Material Filter

Creates a smaller IFC file that contains only the building elements made of the materials you choose, for example `Concrete` or `Steel`. The original IFC is never changed or overwritten.

Material names must match exactly, including capitalisation. **Advanced options → Material tools → Scan IFC materials...** lists the exact names in a file.

How it works internally, all settings and the changelog: see [DOCUMENTATION.md](DOCUMENTATION.md). Older release notes are in [docs/history/](docs/history/).

## Install

**Windows EXE (no Python needed):** on GitHub, open **Actions → Build Windows portable EXE → Run workflow**. Download the `IFC_Material_Filter_Windows` artifact and run `IFC_Material_Filter.exe` from the ZIP.

**From source (Python 3.12 or 3.13):**

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install ifcopenshell==0.8.5 ifcpatch==0.8.5 "psutil>=6,<8"
```

## Run

```powershell
.venv\Scripts\python app.py
```

1. Choose the input IFC.
2. Enter material names, one per line or separated by `;`.
3. Check the output file name and click **Filter IFC**.

Command line:

```powershell
.venv\Scripts\python cli.py original.ifc filtered.ifc --material "Concrete;Steel"
```

Tests:

```powershell
.venv\Scripts\python -m unittest discover -s tests -v
```

The five small models in `tests/models/` are generated test files; see [Test models](DOCUMENTATION.md#7-test-models) for what each one covers.

Do not commit or upload proprietary IFC models to GitHub.
