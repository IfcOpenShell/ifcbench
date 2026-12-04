# This file was generated with the assistance of an AI coding tool.
from pathlib import Path

from ifcbench import accept

HEADER = "ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n"
FOOTER = "ENDSEC;\nEND-ISO-10303-21;\n"


def write(tmp_path: Path, body: str, eol: str = "\n") -> Path:
    p = tmp_path / "m.ifc"
    p.write_bytes((HEADER + body + FOOTER).replace("\n", eol).encode())
    return p


def test_split_args_handles_strings_lists_refs_and_typed_values():
    args = accept._split_args("'Non,Manifold',#34,$,(#1,#2),IFCTEXT('a, (b) ''c'''),.TRUE.")
    assert args == ["Non,Manifold", 34, None, [1, 2], ("IFCTEXT", "a, (b) 'c'"), ".TRUE."]


def test_reads_element_level_acceptance_with_crlf(tmp_path):
    p = write(
        tmp_path,
        "#1=IFCPROPERTYSINGLEVALUE('NonManifold',$,IFCTEXT('shared edges'),$);\n"
        "#2=IFCPROPERTYSET('g',$,'IfcOpenShellAccepted',$,(#1));\n"
        "#3=IFCRELDEFINESBYPROPERTIES('g',$,$,$,(#10,#11),#2);\n"
        "#4=IFCPROPERTYSET('g',$,'Pset_Other',$,(#1));\n"
        "#5=IFCRELDEFINESBYPROPERTIES('g',$,$,$,(#12),#4);\n",
        eol="\r\n",
    )
    assert accept.read_acceptances(p) == {10: {"NonManifold": "shared edges"}, 11: {"NonManifold": "shared edges"}}


def test_reads_type_level_acceptance(tmp_path):
    p = write(
        tmp_path,
        "#1=IFCPROPERTYSINGLEVALUE('OpenMesh',$,IFCTEXT('surface model'),$);\n"
        "#2=IFCPROPERTYSET('g',$,'IfcOpenShellAccepted',$,(#1));\n"
        "#7=IFCWINDOWTYPE('g',$,'W1',$,$,(#2),$,$,$,.WINDOW.,.SINGLE_PANEL.,$);\n"
        "#8=IFCRELDEFINESBYTYPE('g',$,$,$,(#20,#21),#7);\n",
    )
    assert accept.read_acceptances(p) == {20: {"OpenMesh": "surface model"}, 21: {"OpenMesh": "surface model"}}


def test_apply_accepts_matching_finding_and_reports_stale_ones(tmp_path):
    p = write(
        tmp_path,
        "#1=IFCPROPERTYSINGLEVALUE('NonManifold',$,IFCTEXT('pinched'),$);\n"
        "#2=IFCPROPERTYSINGLEVALUE('OpenMesh',$,IFCTEXT('never'),$);\n"
        "#3=IFCPROPERTYSET('g',$,'IfcOpenShellAccepted',$,(#1,#2));\n"
        "#4=IFCRELDEFINESBYPROPERTIES('g',$,$,$,(#14),#3);\n",
    )
    rows = [
        (1, 14, "IfcPlate", "mesh_invariant", "warn", None, None, "non-manifold edges"),
        (1, 14, "IfcPlate", "quantity_mismatch", "error", 2.0, 1.0, "mesh volume differs"),
        (1, 48, "IfcPlate", "mesh_invariant", "warn", None, None, "non-manifold edges"),
    ]
    out, n_accepted, n_stale = accept.apply(rows, {1: p})
    assert (n_accepted, n_stale) == (1, 1)
    by_key = {(r[1], r[3]): r for r in out}
    assert by_key[(14, "mesh_invariant")][4] == accept.ACCEPTED
    assert by_key[(14, "mesh_invariant")][7].startswith("accepted NonManifold (pinched): ")
    assert by_key[(14, "quantity_mismatch")][4] == "error"
    assert by_key[(48, "mesh_invariant")][4] == "warn"
    assert by_key[(14, "acceptance")][7].startswith("stale acceptance OpenMesh (never)")
    assert accept.error_type({"detector": "acceptance", "detail": ""}) == "stale-acceptance"


def test_apply_without_file_leaves_rows_alone(tmp_path):
    rows = [(1, 14, "IfcPlate", "mesh_invariant", "warn", None, None, "non-manifold edges")]
    assert accept.apply(rows, {1: tmp_path / "missing.ifc"}) == (rows, 0, 0)
