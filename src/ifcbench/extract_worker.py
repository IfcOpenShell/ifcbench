# This file was generated with the assistance of an AI coding tool.
"""Copy a handful of products out of an IFC file into a new, minimal file.

Runs inside an env venv (needs ifcopenshell and ifcpatch importable):

    envs/<label>/bin/python -m ifcbench.extract_worker \\
        --model models/foo.ifc --ids 24,31 --out extracts/foo--24.ifc

Prints one JSON line describing what was written: the products copied,
their GUIDs and the representation-item classes under each one, which is
what groups extracts into bug classes later.

ifcpatch's ExtractElements recipe does the heavy lifting (placement chain,
openings, spatial tree, styles). It is driven by a selector query, and the
attribute facet does not resolve GUIDs reliably across schemas, so the
patcher is fed the element list directly instead of a query.
"""

from __future__ import annotations

import argparse
import json
import sys


def representation_items(product) -> list[str]:
    """Classes of every IfcRepresentationItem reachable from the product's
    representations, without crossing into other products."""
    import ifcopenshell

    seen: set[int] = set()
    names: set[str] = set()

    def walk(x):
        if not isinstance(x, ifcopenshell.entity_instance) or x.id() in seen:
            return
        seen.add(x.id())
        if x.is_a("IfcRepresentationItem"):
            names.add(x.is_a())
        for i in range(len(x)):
            value = x[i]
            for y in value if isinstance(value, (list, tuple)) else [value]:
                if isinstance(y, ifcopenshell.entity_instance) and not y.is_a("IfcProduct"):
                    walk(y)

    rep = getattr(product, "Representation", None)
    for r in (rep.Representations if rep else []) or []:
        walk(r)
    return sorted(names)


def extract(ifc_file, products):
    """ExtractElements.patch() with an explicit element list."""
    import ifcopenshell
    from ifcpatch.recipes.ExtractElements import Patcher

    p = Patcher(ifc_file, query="IfcProduct")
    p.contained_ins = {}
    p.aggregates = {}
    p.new = ifcopenshell.file(schema_version=ifc_file.schema_version)
    p.owner_history = None
    p.reuse_identities = {}
    for owner_history in ifc_file.by_type("IfcOwnerHistory"):
        p.owner_history = p.new.add(owner_history)
        break
    p.add_element(ifc_file.by_type("IfcProject")[0])
    for product in products:
        p.add_element(product)
    p.create_spatial_tree()
    return p.new


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--ids", required=True, help="comma-separated express ids of the products to copy")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    import ifcopenshell
    import ifcopenshell.guid

    ifc_file = ifcopenshell.open(args.model)
    products = [ifc_file.by_id(int(i)) for i in args.ids.split(",") if i]
    # ExtractElements rebuilds the spatial tree by GlobalId; give rooted
    # objects without one a fresh id so broken files can still be reduced.
    fixed_guids = 0
    for root in ifc_file.by_type("IfcRoot"):
        if not root.GlobalId:
            root.GlobalId = ifcopenshell.guid.new()
            fixed_guids += 1
    # append_asset needs a project to hang contexts and units on.
    added_project = not ifc_file.by_type("IfcProject")
    if added_project:
        project = ifc_file.create_entity("IfcProject", GlobalId=ifcopenshell.guid.new(), Name="ifcbench extract")
        project.RepresentationContexts = [c for c in ifc_file.by_type("IfcGeometricRepresentationContext")
                                          if not c.is_a("IfcGeometricRepresentationSubContext")] or None
        units = ifc_file.by_type("IfcUnitAssignment")
        project.UnitsInContext = units[0] if units else None
    new = extract(ifc_file, products)
    new.write(args.out)

    copied = {}
    for product in products:
        try:
            new_product = new.by_guid(product.GlobalId)
        except Exception:
            new_product = None
        copied[str(product.id())] = {
            "ifc_type": product.is_a(),
            "guid": product.GlobalId,
            "new_express_id": new_product.id() if new_product is not None else None,
            "items": representation_items(product),
        }
    print(json.dumps({"out": args.out, "schema": ifc_file.schema, "n_entities": len(list(new)),
                      "fixed_guids": fixed_guids, "added_project": added_project, "products": copied}))


if __name__ == "__main__":
    sys.exit(main())
