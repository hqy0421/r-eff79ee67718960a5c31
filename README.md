# GlyphSplice

GlyphSplice is a desktop workbench for proofreading a two-master variable type design. Relay Sans is a synthetic specimen drawn from cubic outlines included in this repository. The specimen is laid out from those outlines, advances and kerning values in font units.

## Start

Use Python 3.10 or newer with Tk 8.6. There are no pip packages. On Debian-based environments, install the distribution's `python3-tk` alongside its Python. Run from the repository root.

```sh
python3 -B -m glyphsplice
python3 -B -m glyphsplice /path/to/project.json
python3 -B -m unittest discover -s tests -v
```

## Make a proof

1. Choose **A** and **Light**. Drag a square to move the node. Click a node to show its two control handles. Drag either handle to reshape the adjacent segment. The filled specimen updates when the edit is committed on release.
2. Edit **Advance** or the **A / V** pair in **Metrics**. Move the weight slider to see their interpolated effects. Click a letter in the specimen for its actual origin, advance and pair adjustment.
3. Choose **Aacute** and switch to **Anchors**. Move the `top` diamond or enter its coordinates and apply them. The attached accent follows. The **Components** tab edits named references with one anchor on the owner and one on the source.
4. Double-click the `NODE_ORDER` issue for **Q**. On **Heavy**, select the north node of the outside ring, then choose **Set contour start**. Q now renders between the masters. The **circumflex** source lacks an `origin` in Heavy. Add it at (0, 0) in **Anchors** to restore **Â** in the instance.
5. Use **Save** to save your copy and **Export SVG** to write the displayed specimen. SVG contains outline paths, actual glyph origins and markers for unavailable slots. Project saves retain both editable masters and the specimen text.

The editor supports one linear weight axis, Unicode scalar-to-glyph lookup, explicit hard line breaks and directed glyph-pair kerning. Contour and node identities govern interior correspondence. Endpoints can be proofed independently. The issue list covers contour compatibility, degenerate signed area, missing attachment references and component cycles. GlyphSplice exports vector proofs for inspection.

## Import a partner composite

Partners often deliver an accented composite whose key already exists in your project; importing it by raw key would overwrite the glyph you originally drew. Use **File → Import composite from project…** (or the **Import composite…** header button):

1. Choose the partner's GlyphSplice project. It must share your units per em and your two master names (单位和母版一致); a mismatch is reported at the project layer and the import stops.
2. Choose one composite glyph from the partner. The planner walks the component graph and brings the whole needed closure — the root plus every referenced part in both masters.
3. For every name that collides with a local glyph, decide per row (重名决定):
   - **reuse（沿用）** — keep your local glyph under that name. Imported references bind to the local glyph and the partner's copy of that name is not written;
   - **rename（另起名）** — bring the partner's glyph in under a fresh unique key (the editable suggestion is `<name>-partner`). Every reference inside the imported set is rewritten to the new key, so the renamed root still snaps to the owner/source anchors it truly depends on.
   Non-colliding names are imported unchanged. The selected root defaults to rename; shared parts default to reuse.
4. **Check attachments** validates the resolved decisions on a deep-copied sandbox using the same attachment audit as the editor and resolves the renamed root at 0%, 50% and 100% weight. Missing pieces are explained by layer (缺在哪一层): project units/masters, glyph (a component glyph is absent), master correspondence, anchor (an owner or source anchor is missing, with master and anchor name), outline or component cycle. If a part cannot attach, **Import with decisions** is refused and the current draft is preserved unchanged — switch that collision to rename (or add the missing local anchor) and retry.
5. A committed import is purely additive: the original same-named glyph keeps its object, outlines and behaviour before and after the import, and the character mapping stays with it. An imported copy whose character already maps locally is imported without a character binding so saves still pass the strict loader; select the new key in the Glyph box to proof it. Use **Save** to keep the import.

The UI-free engine is `glyphsplice.design.importing` (`build_plan`, `ImportPlan.validate` / `ImportPlan.apply`, `import_composite`; aliases and a `glyphsplice.design.importer` shim are provided). `tests/test_import.py` covers compatibility gates, closure, every collision decision, anchor-layer blocking with rollback, reference rewriting, anchor-following geometry and save/reload; `checks/import_walkthrough.py` drives the real Tk wizard (run with `xvfb-run -a python3 -B checks/import_walkthrough.py`).

## Press room

Open **Press room** in the main toolbar to set a specimen at several weights on one physical sheet. The page and exported SVG share the same glyph outlines, positions and fit calculation. The tile list reports its actual point size and unresolved slots, and the SVG includes a 20 mm check line. Print at 100% before measuring.

Outline metrics reports the actual cubic bounds at several positions on the weight axis. Characters and pairs lists occurrences in the current editor text and the directed pairs it exercises. Component paths shows which source masters supply an attachment. Ink bands approximates outline coverage using the proof's even–odd fill and can compare resolutions before exporting a reading.

The readiness check evaluates required characters, usable print size, and overhang limits against current specimen settings or a saved press case. Use **Use settings in case** to bind the composed settings to a case. A case saves its settings and observations in a separate local file. It can export a printable handoff. The font masters, original project format and original studio export remain available throughout.
