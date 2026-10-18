# This file was generated with the assistance of an AI coding tool.
"""Render one SVG contact sheet for every product in an IFC file.

Runs inside an env venv:

    envs/<label>/bin/python -m ifcbench.preview_worker --model foo.ifc --out foo.svg \\
        --error 24,31 --warn 57

Products whose express id is listed under --error / --warn are filled red /
orange; openings and spaces are drawn as outlines so they do not hide the
elements. Prints one JSON line with the product count and any error.
"""

from __future__ import annotations

import argparse
import json
import sys

GHOST_TYPES = ("IfcOpeningElement", "IfcSpace", "IfcVirtualElement")


def _ids(text: str) -> set[int]:
    return {int(x) for x in text.split(",") if x.strip()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--error", default="", help="comma-separated express ids to draw as errors")
    ap.add_argument("--warn", default="", help="comma-separated express ids to draw as warnings")
    ap.add_argument("--max-tris", type=int, default=2500)
    args = ap.parse_args()

    import ifcopenshell
    import ifcopenshell.geom

    from ifcbench.inspect_shape import render_sheet

    errors, warns = _ids(args.error), _ids(args.warn)
    groups, n_products, failed = [], 0, 0
    f = ifcopenshell.open(args.model)
    it = ifcopenshell.geom.iterator(ifcopenshell.geom.settings(), f, 1)
    if it.initialize():
        while True:
            shape = it.get()
            n_products += 1
            try:
                eid, ifc_type = int(shape.id), str(shape.type)
                verts, faces = list(shape.geometry.verts), list(shape.geometry.faces)
            except Exception:
                failed += 1
                verts, faces, eid, ifc_type = [], [], 0, "?"
            style = "error" if eid in errors else "warn" if eid in warns else "ghost" if ifc_type in GHOST_TYPES else "normal"
            groups.append({"id": eid, "ifc_type": ifc_type, "verts": verts, "faces": faces, "style": style})
            if not it.next():
                break
    n_tris = sum(len(g["faces"]) // 3 for g in groups)
    header = f"{args.model.rsplit('/', 1)[-1]}  products={n_products}  tris={n_tris}"
    with open(args.out, "w") as fh:
        fh.write(render_sheet(groups, header, args.max_tris))
    print(json.dumps({"out": args.out, "products": n_products, "with_geometry": sum(1 for g in groups if g["faces"]),
                      "failed": failed, "tris": n_tris, "highlighted": sorted((errors | warns) & {g["id"] for g in groups})}))


if __name__ == "__main__":
    sys.exit(main())
