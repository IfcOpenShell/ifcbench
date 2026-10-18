# ifcbench

Compare IfcOpenShell geometry output across versions, kernels, and iterator
flags. Records per-element metrics (bbox, centroid, V/E/F, area, volume,
manifold/closed/genus, vertex hash) and timing into a SQLite DB. Diffs and
regressions become SQL queries.

## Layout

```
ifcbench/
├── envs.yaml            # how to build each IfcOpenShell environment
├── settings.yaml        # which (kernel x flags) cells to run
├── envs/                # gitignored; one venv per IfcOpenShell version
├── results/             # gitignored; SQLite DB + raw probe JSONL
├── models.json          # manifest of fixtures (sha256, schema, visibility)
├── models/              # gitignored; user-supplied IFC files (nested paths supported)
├── scripts/
│   ├── index_models.py  # scan models/, populate models.json
└── src/ifcbench/
    ├── cli.py
    ├── runner.py        # outer driver — spawns probes, ingests JSONL
    ├── probe.py         # inner — runs in env venv, stdlib only + ifcopenshell
    ├── metrics.py       # geometry metric extractors
    ├── db.py            # SQLite schema + helpers
    └── config.py        # YAML/JSON loaders
```

## Install

```bash
$ pip install -e .
```

## Workflow

To learn about all capabilities, do `ifcbench -h`

### Get test models

Models are mirrored [here](https://cloud.thinkmoult.com/models/index.json). A
batch of models is stored in a JSON file
([example](https://cloud.thinkmoult.com/models/index.json)).

```bash
$ ifcbench get-models --url https://cloud.thinkmoult.com/models/index.json`
```

### Configure environments

Configure `envs.yaml` to declare which testing environments you want to setup.
Each entry in `envs.yaml` produces one venv at `envs/<label>/`:

- `install.pip` — list of pip install specs (PyPI names, URLs, local wheel
  paths, source dirs). Pip handles all uniformly.
- `install.paths` — list of dirs to prepend to `sys.path` (for source-tree
  installs that don't have a clean wheel). Written into a `.pth` file in
  the venv's site-packages so probes pick them up automatically.
- `python` — interpreter to base the venv on (must be ABI-compatible with
  any precompiled wheel).

Then do: `ifcbench setup-envs` to create the environments.

### Configure geometry settings

Edit `settings.yaml` to declare run rows (kernel x settings).

Each entry in `settings.yaml` is a `(kernel, settings, num_threads)` cell.
A "setting" is run against every selected env and every selected model (or a filtered subset).

Two timing modes:

- `num_threads > 1` — throughput. Per-element times are not meaningful;
  total wall time per file is.
- `num_threads = 1` — per-element timing. Slow but attributable.

### Do a test run

Do a run - this will test the geometry of all models using your environment and
settings and store the results in the database.

```bash
ifcbench run --env ifcopenshell-python-313-0.8.5-linux64 --setting opencascade
```

### Analyse results

```bash
$ ifcbench failures 1
$ ifcbench compare 1 2
$ ifcbench compare 1 2 --model foo
```

### Inspect one shape

Export one element's raw mesh, a simple viewable mesh file, and a headless
multi-view preview from a chosen benchmark env + setting:

```bash
$ ifcbench inspect-shape --env ifcopenshell-python-313-0.8.5-linux64 \
    --setting opencascade --model duplex --id 12345
```

Artifacts are written under `results/inspect/.../` by default:

- `mesh.json` — structured raw geometry + metrics
- `mesh.txt` — human-readable V/F/E dump
- `mesh.obj` — simple 3D mesh for external viewers
- `preview.svg` — headless 4-view contact sheet
- `request.json`, `stdout.log`, `stderr.log`, `result.json` — execution diagnostics

`inspect-shape` defaults to `num_threads=1` even if the selected benchmark
setting uses `cpu_count`, because single-element debugging is easier to reason
about and less brittle that way. Override with `--num-threads` if needed.

`ifcbench preview --db results/detect.sqlite --run-id 14 --env ios-dm-local --out-dir results/reports/previews`
renders one SVG sheet per model of a run (isometric plus front/top/side, every
product, elements with findings in red/orange, openings and spaces as outlines)
using the same projection as `inspect-shape`; pass the directory to
`ifcbench report --previews` for a thumbnail column and the full sheet in the
detail panel.

## Detect geometry issues

`ifcbench detect` turns one run (plus an optional sibling run made with
`disable-opening-subtractions`) into a `findings` table, one row per
suspected problem:

| detector              | fires when                                                                 |
|-----------------------|----------------------------------------------------------------------------|
| `crash`               | the probe segfaulted, aborted, timed out, was killed, or could not open the file |
| `no_geometry`         | a product has a Body-like representation but the iterator produced no shape |
| `element_error`       | the iterator produced a shape but reported an error for it                 |
| `mesh_invariant`      | inverted solid, inconsistent face winding, zero area, non-finite or huge bbox (`error`); non-manifold (`warn`); open mesh (`info`) |
| `quantity_mismatch`   | mesh volume/area disagrees with quantities authored in the file (IfcOpenShell's own `--calculate-quantities` values are exact, so the mesh may exceed them by at most 1 % and fall short by at most the tessellation deficit for the run's angular deflection; 5 % either way for vendor `Qto_*`) |
| `missing_subtraction` | an element with openings has the same volume with and without subtraction, or matches the authored GrossVolume instead of NetVolume |

Probes run with a timeout and an address-space limit (`timeout`,
`memory_limit_gb` per setting) so a crashing or runaway file is recorded
instead of taking the run down.

```bash
$ ifcbench run --setting opencascade-detect --setting opencascade-nosub --env <env> --model ifcopenshell-files/
$ ifcbench detect --run-id 1 --nosub-run-id 2
$ ifcbench findings --run-id 1 --severity error
$ ifcbench evaluate --run-id 1 --untagged
```

`evaluate` scores the findings against the IfcOpenShell/files naming
convention (`1077--wall--missingSubtraction.ifc`): per-tag recall, the
tagged files that were missed, and (with `--untagged`) files that fired
without a tag. Symlink or copy that repo into `models/` and re-run
`scripts/index_models.py` to use it as the ground-truth corpus.

## SQLite schema

See `src/ifcbench/db.py`. Per-element row:

- counts: V, E, F, sub-mesh count
- topology: is_closed, is_manifold, euler_char, genus
- integrals: surface_area, volume
- bbox + centroid (vertex-mean and area-weighted)
- `hash_quantised` — 16-byte fingerprint of sorted, rounded vertex set
- `time_ns` — populated when num_threads = 1
- `error_kind` / `error_msg` — failures are first-class rows
