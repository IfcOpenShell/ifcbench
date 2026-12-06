# This file was generated with the assistance of an AI coding tool.
"""Author an IfcOpenShellAccepted property set into an IFC file.

    python -m ifcbench.author_acceptance FILE.ifc --element 3281 6910 --code NonManifold \
        --reason "Body is a SurfaceModel of several faceted breps sharing edges"

Needs an interpreter with ifcopenshell (the entities are built with it), but
the file is not rewritten: the new entities are appended as text before the
DATA section's ENDSEC, in the file's own line endings, so the diff is the
additions only. One IfcRelDefinesByProperties per call covers all the given
elements; pass --type to put the set on a type object instead (it then covers
every occurrence of that type).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import ifcopenshell
import ifcopenshell.guid

from .accept import CODES, PSET_NAME


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("file", type=Path)
    ap.add_argument("--element", type=int, nargs="*", default=[], help="express ids of the elements")
    ap.add_argument("--type", type=int, help="express id of a type object to carry the set instead")
    ap.add_argument("--code", required=True, choices=sorted(CODES), help="finding code to accept")
    ap.add_argument("--reason", required=True, help="why this finding is the expected outcome")
    args = ap.parse_args(argv)
    if bool(args.element) == bool(args.type):
        ap.error("give --element ids or --type, not both")

    f = ifcopenshell.open(str(args.file))
    owner = (f.by_type("IfcOwnerHistory") or [None])[0] if f.schema == "IFC2X3" else None
    prop = f.createIfcPropertySingleValue(args.code, None, f.createIfcText(args.reason), None)
    pset = f.createIfcPropertySet(ifcopenshell.guid.new(), owner, PSET_NAME, None, [prop])
    new = [prop, pset]
    if args.element:
        elements = [f[i] for i in args.element]
        rel = f.createIfcRelDefinesByProperties(ifcopenshell.guid.new(), owner, None, None, elements, pset)
        new.append(rel)
        lines = [e.to_string() + ";" for e in new]
    else:
        type_obj = f[args.type]
        if not type_obj.is_a("IfcTypeObject"):
            print(f"#{args.type} is {type_obj.is_a()}, not an IfcTypeObject", file=sys.stderr)
            return 1
        type_obj.HasPropertySets = list(type_obj.HasPropertySets or []) + [pset]
        lines = [e.to_string() + ";" for e in new]
        # the type object itself changes, so its line is replaced below
    raw = args.file.read_bytes()
    eol = b"\r\n" if b"\r\n" in raw[:4096] else b"\n"
    text = raw.decode("utf-8")
    nl = eol.decode()
    # The DATA section's ENDSEC is the last one in the file; some writers put
    # blank lines between it and END-ISO-10303-21.
    marker = nl + "ENDSEC;"
    at = text.rfind(marker)
    if at < 0 or "END-ISO-10303-21;" not in text[at:]:
        print("could not find the DATA section's ENDSEC", file=sys.stderr)
        return 1
    if args.type:
        old = next(l for l in text.split(nl) if l.startswith(f"#{args.type}="))
        text = text.replace(old + nl, type_obj.to_string() + ";" + nl, 1)
        at = text.rfind(marker)
    text = text[:at] + nl + nl.join(lines) + text[at:]
    args.file.write_bytes(text.encode("utf-8"))
    for l in lines:
        print(l)
    return 0


if __name__ == "__main__":
    sys.exit(main())
