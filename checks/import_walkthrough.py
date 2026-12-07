"""Drive the real ImportDialog and Studio with a synthetic partner project.

Run under a display, e.g.::

    xvfb-run -a python3 -B checks/import_walkthrough.py

The scenario mirrors the support story: the partner's Acircumflex collides
with the local one and the local ``circumflex`` part lacks its Heavy origin
anchor.  The first default plan is blocked at the anchor layer and leaves the
draft untouched; switching that collision to "rename" makes the imported root
attach to its own anchors and the original glyph keep its outlines.
"""

import copy
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from glyphsplice.design.project import SAMPLE, load, save
from glyphsplice.instances.renderer import Instance
from glyphsplice.proofing.placement import layout
from glyphsplice.desktop.studio import Studio
from glyphsplice.desktop.importer import ImportDialog


def build_partner(path: Path):
    partner = copy.deepcopy(load(SAMPLE))
    partner.name = "Partner Relay Sans"
    cf = partner.glyphs["circumflex"].masters["Heavy"]
    cf.anchors["origin"] = (0.0, 0.0)  # partner delivers the complete master
    contour = cf.contours[0]
    nodes = []
    for node in contour.nodes:
        if node.key == "p1":
            node = type(node)(node.key, (node.point[0] + 40, node.point[1]),
                              node.incoming, node.outgoing)
        nodes.append(node)
    cf.contours[0] = type(contour)(contour.key, tuple(nodes))
    partner.glyphs["Acircumflex"].masters["Light"].anchors["top"] = (300.0, 750.0)
    partner.glyphs["Acircumflex"].masters["Heavy"].anchors["top"] = (320.0, 765.0)
    save(partner, path)
    return partner


def main():
    root = tk.Tk()
    root.report_callback_exception = lambda _, exception, __: (_ for _ in ()).throw(exception)
    try:
        studio = Studio(root, load(SAMPLE), None)
        root.update()

        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            partner_path = directory / "partner-relay.json"
            partner = build_partner(partner_path)
            snapshot = copy.deepcopy(studio.project)

            # Menu wiring opens the real wizard (the second call reuses it).
            dialog = studio.open_import()
            assert isinstance(dialog, ImportDialog)
            root.update()
            assert studio.import_dialog is dialog

            # Browse button path, patched exactly like the other walkthroughs.
            with patch("tkinter.filedialog.askopenfilename", return_value=str(partner_path)):
                dialog.browse()
            root.update()
            assert dialog.source is not None and dialog.source.name == "Partner Relay Sans"
            assert "Matches current project" in dialog.compat_var.get()

            # Pick the colliding composite whose reused part is broken locally.
            dialog.root_var.set("Acircumflex")
            dialog.choose_root()
            root.update()
            assert dialog.plan is not None and dialog.plan.root == "Acircumflex"
            assert {row for row, variables in dialog.row_vars.items()
                    if variables.get("collision")} == {"Acircumflex", "A", "circumflex"}

            # Defaults (root renamed, parts reused) must be blocked at the
            # anchor layer; the report names the missing layer and location.
            blocked = dialog.validate()
            assert blocked is not None and not blocked.ok
            assert any(b.layer == "anchor" and b.code == "SOURCE_ANCHOR"
                       and b.glyph == "circumflex" and b.master == "Heavy"
                       and b.item == "origin" for b in blocked.blockers)
            assert "锚点层" in dialog.report_text.get("1.0", "end")
            assert studio.project == snapshot  # validation never writes

            # The Import button path also refuses and keeps the draft.
            assert dialog.apply() is False
            root.update()
            assert studio.project == snapshot
            assert "AcircumflexPartner" not in studio.project.glyphs

            # User decisions: explicit new keys for root and the broken part;
            # keep the local body A (沿用).
            dialog.row_vars["Acircumflex"]["name"].set("AcircumflexPartner")
            dialog.row_vars["circumflex"]["action"].set("rename")
            dialog.row_vars["circumflex"]["name"].set("circumflexPartner")
            dialog._decision_changed("circumflex")
            root.update()
            ready = dialog.validate()
            assert ready is not None and ready.ok, ready.lines()

            assert dialog.apply() is True
            root.update()
            outcome = dialog.result
            assert outcome is not None and outcome.root_key == "AcircumflexPartner"
            assert studio.glyph_key.get() == "AcircumflexPartner"
            assert "AcircumflexPartner" in studio.project.glyphs
            assert "circumflexPartner" in studio.project.glyphs

            # The original same-named glyph keeps its own outlines/identity.
            assert studio.project.glyphs["Acircumflex"] == snapshot.glyphs["Acircumflex"]
            assert "origin" not in studio.project.glyphs["circumflex"].masters["Heavy"].anchors

            # The renamed glyph really attaches to the anchors it depends on and
            # its geometry matches the partner's own composite at every weight.
            for weight in (0.0, 0.5, 1.0):
                got = Instance(studio.project, weight).resolve("AcircumflexPartner")
                want = Instance(partner, weight).resolve("Acircumflex")
                assert len(got.contours) == len(want.contours) == 3
                for gc, wc in zip(got.contours, want.contours):
                    assert gc.key == wc.key and gc.nodes == wc.nodes

            # Trial typesetting of Â still resolves the ORIGINAL glyph.
            proof = layout(Instance(studio.project, 0.5), "Â")
            assert proof.placements[0].key == "Acircumflex"
            assert proof.placements[0].problem is not None

            # A mismatched partner project is rejected at the project layer and
            # the already-imported draft remains available.
            bad = copy.deepcopy(load(SAMPLE))
            bad.units = 2400
            bad_path = directory / "wrong-units.json"
            save(bad, bad_path)
            assert dialog.load_path(bad_path) is False or dialog.plan is None
            root.update()
            assert "units" in dialog.compat_var.get().lower() or "单位" in dialog.compat_var.get()
            assert "AcircumflexPartner" in studio.project.glyphs
            assert dialog.apply() is False

            # Saving the enriched project and reloading keeps everything valid.
            saved = directory / "studio-after-import.json"
            assert studio._save(saved)
            reloaded = load(saved)
            assert "AcircumflexPartner" in reloaded.glyphs
            assert "circumflexPartner" in reloaded.glyphs

            dialog.close()
            root.update()

        print("Tk import verified: project/unit-master gate, collision decisions, "
              "anchor-layer diagnosis with draft preserved, rename rewriting, "
              "anchor-correct trial attachment, original glyph untouched and "
              "save/reload round trip.")
    finally:
        root.destroy()


if __name__ == "__main__":
    main()
