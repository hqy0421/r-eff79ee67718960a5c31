"""Tests for cross-project composite import and collision decisions."""

import copy
import json
from pathlib import Path
import tempfile
import unittest

from glyphsplice.design.project import (
    Component, Glyph, Master, SAMPLE, load, save,
)
from glyphsplice.design import importing as imp
from glyphsplice.importing import import_composite
from glyphsplice.instances.renderer import Instance
from glyphsplice.outlines.curves import Contour, Node
from glyphsplice.proofing.placement import layout


LIGHT, HEAVY = "Light", "Heavy"


def square_contour(key="box", size=100.0):
    return Contour(key, (
        Node("p1", (0.0, 0.0)),
        Node("p2", (size, 0.0)),
        Node("p3", (size, size)),
        Node("p4", (0.0, size)),
    ))


def minimal_project(name="Studio", units=1000, masters=(LIGHT, HEAVY), with_a=True):
    """A tiny valid two-master project with one outline glyph."""

    glyphs = {}
    if with_a:
        glyphs["A"] = Glyph("A", "A", {
            label: Master(600.0, [square_contour("body")],
                          {"top": (500.0, 700.0), "base": (0.0, 0.0)}, [])
            for label in masters})
    return imp.Project(name=name, units=units, masters=tuple(masters),
                       glyphs=glyphs, kerning={}, sample_text="A")


def partner_acircumflex(path: Path) -> imp.Project:
    """Relay-derived partner: same units/masters, colliding Acircumflex.

    The partner's circumflex has the Heavy ``origin`` anchor the local sample
    lacks and a redrawn Heavy mark, so the reuse-default path is blocked at the
    anchor layer while the rename-everything path is geometrically identical
    to the partner's own resolution.
    """

    partner = copy.deepcopy(load(SAMPLE))
    partner.name = "Partner Relay Sans"
    cf = partner.glyphs["circumflex"].masters[HEAVY]
    cf.anchors["origin"] = (0.0, 0.0)
    contour = cf.contours[0]
    nodes = []
    for node in contour.nodes:
        if node.key == "p1":
            node = Node(node.key, (node.point[0] + 40, node.point[1]),
                        node.incoming, node.outgoing)
        nodes.append(node)
    cf.contours[0] = Contour(contour.key, tuple(nodes))
    partner.glyphs["Acircumflex"].masters[LIGHT].anchors["top"] = (300.0, 750.0)
    partner.glyphs["Acircumflex"].masters[HEAVY].anchors["top"] = (320.0, 765.0)
    save(partner, path)
    return partner


class ImportPlanningTests(unittest.TestCase):
    def setUp(self):
        self.target = load(SAMPLE)

    def test_compatibility_gate_localises_units_and_masters(self):
        same = load(SAMPLE)
        self.assertEqual((), imp.compatibility_blockers(self.target, same))

        wrong_units = copy.deepcopy(self.target)
        wrong_units.units = 2000
        blockers = imp.compatibility_blockers(self.target, wrong_units)
        self.assertTrue(any(b.layer == imp.LAYER_PROJECT and b.code == "UNITS_MISMATCH"
                             and b.glyph is None for b in blockers))

        wrong_masters = copy.deepcopy(self.target)
        wrong_masters.masters = ("Regular", "Bold")
        blockers = imp.compatibility_blockers(self.target, wrong_masters)
        self.assertTrue(any(b.code == "MASTERS_MISMATCH" for b in blockers))

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "other-units.json"
            save(wrong_units, path)
            snapshot = copy.deepcopy(self.target)
            with self.assertRaises(imp.ImportRejected) as caught:
                import_composite(self.target, path, "Acircumflex")
            self.assertTrue(any(b.layer == imp.LAYER_PROJECT for b in caught.exception.report.blockers))
            self.assertEqual(self.target, snapshot)

    def test_root_must_exist_and_be_composite(self):
        with self.assertRaisesRegex(imp.GlyphImportError, "no glyph"):
            imp.build_plan(self.target, SAMPLE, "NoSuchGlyph")
        with self.assertRaisesRegex(imp.GlyphImportError, "not a composite"):
            imp.build_plan(self.target, SAMPLE, "A")
        self.assertEqual({"Aacute", "Acircumflex"}, set(imp.composite_keys(self.target)))

    def test_closure_collects_root_and_every_needed_part(self):
        plan = imp.build_plan(self.target, SAMPLE, "Aacute")
        self.assertEqual(["Aacute", "A", "acute"], [part.key for part in plan.parts])
        root = plan.parts[0]
        self.assertEqual("root", root.role)
        self.assertEqual(1, plan.parts[1].depth)
        self.assertEqual(("Aacute",), plan.parts[1].parents)
        self.assertEqual({"Aacute", "A", "acute"}, {c.key for c in plan.collisions})
        self.assertTrue(all(c.suggested and c.suggested not in self.target.glyphs
                           for c in plan.collisions))

    def test_decision_names_are_valid_unique_and_complete(self):
        plan = imp.build_plan(self.target, SAMPLE, "Acircumflex")
        with self.assertRaises(imp.DecisionError):
            plan.validate({"Acircumflex": "A"})  # existing target key
        with self.assertRaises(imp.DecisionError):
            plan.validate({"Acircumflex": imp.Choice(imp.RENAME, "bad\x00name")})
        with self.assertRaises(imp.DecisionError):
            plan.validate({"Acircumflex": "Acircumflex-partner",
                           "A": "Acircumflex-partner",
                           "circumflex": imp.Choice(imp.REUSE)})  # duplicate destination
        with self.assertRaises(imp.DecisionError):
            plan.validate({"UnknownCollision": imp.Choice(imp.REUSE)})

    def test_missing_source_component_is_reported_at_glyph_layer(self):
        target = minimal_project("Mine")
        source = minimal_project("Partner")
        source.glyphs["Agrave"] = Glyph("Agrave", "À", {
            label: Master(620.0, [], {"top": (300.0, 746.0), "base": (0.0, 0.0)}, [
                Component("body", "A", "base", "base"),
                Component("accent", "ghost", "top", "origin"),
            ]) for label in source.masters})
        snapshot = copy.deepcopy(target)
        plan = imp.build_plan(target, source, "Agrave")
        self.assertTrue(any(b.layer == imp.LAYER_GLYPH and b.code == "MISSING_SOURCE_COMPONENT"
                            and b.glyph == "Agrave" for b in plan.structural))
        with self.assertRaises(imp.ImportRejected) as caught:
            plan.apply()
        self.assertTrue(any(b.layer == imp.LAYER_GLYPH for b in caught.exception.report.blockers))
        self.assertEqual(target, snapshot)
        self.assertNotIn("Agrave", target.glyphs)

    def test_unreadable_source_raises_plain_value_error(self):
        with tempfile.TemporaryDirectory() as directory:
            broken = Path(directory) / "broken.json"
            broken.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                import_composite(self.target, broken, "Acircumflex")


class CollisionDecisionFlowTests(unittest.TestCase):
    def setUp(self):
        self.target = load(SAMPLE)
        self.original_acro = self.target.glyphs["Acircumflex"]
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.partner_path = Path(self.temp.name) / "partner.json"
        self.partner = partner_acircumflex(self.partner_path)
        self.snapshot = copy.deepcopy(self.target)

    def test_defaults_block_on_missing_local_anchor_and_keep_draft(self):
        with self.assertRaises(imp.ImportRejected) as caught:
            import_composite(self.target, self.partner_path, "Acircumflex")
        report = caught.exception.report
        anchors = [b for b in report.blockers
                   if b.layer == imp.LAYER_ANCHOR and b.code == "SOURCE_ANCHOR"]
        self.assertTrue(any(b.glyph == "circumflex" and b.master == HEAVY
                            and b.item == "origin" for b in anchors), report.lines())
        self.assertTrue(any(b.layer == imp.LAYER_RESOLUTION for b in report.blockers))
        # The draft is exactly as before the attempt, including the missing anchor.
        self.assertEqual(self.target, self.snapshot)
        self.assertNotIn("Acircumflex-partner", self.target.glyphs)
        self.assertNotIn("AcircumflexPartner", self.target.glyphs)
        self.assertNotIn("origin",
                         self.target.glyphs["circumflex"].masters[HEAVY].anchors)

    def test_rename_root_and_part_applies_rewrites_and_preserves_originals(self):
        decisions = {
            "Acircumflex": imp.Choice(imp.RENAME, "AcircumflexPartner"),
            "circumflex": imp.Choice(imp.RENAME, "circumflexPartner"),
            "A": imp.Choice(imp.REUSE),
        }
        preview = imp.preview_import(self.target, self.partner_path, "Acircumflex", decisions)
        self.assertTrue(preview.ok, preview.lines())
        outcome = import_composite(self.target, self.partner_path, "Acircumflex", decisions)
        self.assertTrue(outcome.ok)
        self.assertEqual("AcircumflexPartner", outcome.root_key)
        self.assertEqual(("AcircumflexPartner", "circumflexPartner"), outcome.added)
        self.assertEqual({"Acircumflex": "AcircumflexPartner",
                          "circumflex": "circumflexPartner"}, outcome.renamed)
        self.assertEqual(("A",), outcome.reused)

        # Existing same-named glyph keeps object identity and its data.
        self.assertIs(self.target.glyphs["Acircumflex"], self.original_acro)
        self.assertEqual(self.target.glyphs["Acircumflex"], self.snapshot.glyphs["Acircumflex"])
        self.assertEqual(self.target.glyphs["circumflex"], self.snapshot.glyphs["circumflex"])
        self.assertNotIn("origin",
                         self.target.glyphs["circumflex"].masters[HEAVY].anchors)

        root = self.target.glyphs["AcircumflexPartner"]
        self.assertIsNone(root.char)  # U+00C2 stays bound to the original Acircumflex
        for label in self.target.masters:
            edges = root.masters[label].components
            by_key = {edge.key: edge for edge in edges}
            self.assertEqual("A", by_key["body"].glyph)  # reuse binds the local body
            self.assertEqual("circumflexPartner", by_key["accent"].glyph)  # rewrite
            self.assertEqual("top", by_key["accent"].target)
            self.assertEqual("origin", by_key["accent"].source)

        # The renamed root resolves at every weight with geometry identical to
        # the partner's own composite: it really sticks to its dependencies' anchors.
        partner_reloaded = load(self.partner_path)
        for weight in (0.0, 0.5, 1.0):
            got = Instance(self.target, weight).resolve("AcircumflexPartner")
            want = Instance(partner_reloaded, weight).resolve("Acircumflex")
            self.assertEqual(3, len(got.contours))
            self.assertEqual([c.key for c in want.contours], [c.key for c in got.contours])
            for got_contour, want_contour in zip(got.contours, want.contours):
                self.assertEqual(want_contour.nodes, got_contour.nodes)

        # The character proof still typesets the ORIGINAL glyph with its own
        # (pre-existing Heavy-anchor) behaviour before and after import.
        before = layout(Instance(self.snapshot, 0.5), "Â")
        after = layout(Instance(self.target, 0.5), "Â")
        self.assertEqual("Acircumflex", after.placements[0].key)
        self.assertEqual(before.placements[0].problem, after.placements[0].problem)
        self.assertIsNotNone(after.placements[0].problem)
        before_light = Instance(self.snapshot, 0.0).resolve("Acircumflex")
        after_light = Instance(self.target, 0.0).resolve("Acircumflex")
        self.assertEqual(before_light.contours, after_light.contours)

        # Saved project remains strictly loadable with unique characters.
        out = Path(self.temp.name) / "after.json"
        save(self.target, out)
        reloaded = load(out)
        self.assertIn("AcircumflexPartner", reloaded.glyphs)
        raw = json.loads(out.read_text(encoding="utf-8"))
        chars = [entry["char"] for entry in raw["glyphs"] if entry["char"] is not None]
        self.assertEqual(len(chars), len(set(chars)))

    def test_renamed_root_follows_its_own_anchor_moves_in_trial_layout(self):
        decisions = {"Acircumflex": "AcircumflexPartner", "circumflex": "circumflexPartner",
                     "A": imp.REUSE}
        outcome = import_composite(self.target, self.partner_path, "Acircumflex", decisions)
        self.assertTrue(outcome.ok)
        baseline = Instance(self.target, 0.0).resolve("AcircumflexPartner")
        accent_before = next(c for c in baseline.contours if c.key.endswith("/mark")).nodes[0].point
        root_draft = self.target.glyphs["AcircumflexPartner"].masters[LIGHT]
        old_top = root_draft.anchors["top"]
        root_draft.anchors["top"] = (old_top[0] + 100, old_top[1] - 50)
        moved = Instance(self.target, 0.0).resolve("AcircumflexPartner")
        accent_after = next(c for c in moved.contours if c.key.endswith("/mark")).nodes[0].point
        self.assertEqual((accent_before[0] + 100, accent_before[1] - 50), accent_after)

    def test_all_collisions_renamed_rewrites_every_reference(self):
        decisions = {
            "Acircumflex": "AcircumflexX", "A": "APartner", "circumflex": "circumflexX",
        }
        outcome = import_composite(self.target, self.partner_path, "Acircumflex", decisions)
        self.assertTrue(outcome.ok)
        root = self.target.glyphs["AcircumflexX"]
        for label in self.target.masters:
            self.assertEqual({"APartner", "circumflexX"},
                             {edge.glyph for edge in root.masters[label].components})
        shape = Instance(self.target, 0.5).resolve("AcircumflexX")
        self.assertEqual(3, len(shape.contours))
        # Local originals untouched.
        self.assertEqual(self.snapshot.glyphs["A"], self.target.glyphs["A"])
        self.assertEqual(self.snapshot.glyphs["Acircumflex"], self.target.glyphs["Acircumflex"])

    def test_token_decisions_and_top_level_entry_agree(self):
        plan = imp.build_plan(self.target, self.partner_path, "Acircumflex")
        answers = plan.coerce_answers({
            "Acircumflex": "rename", "circumflex": imp.Choice(imp.RENAME),
            "A": "reuse"})
        self.assertEqual(imp.RENAME, answers["Acircumflex"].action)
        self.assertEqual("Acircumflex-partner", answers["Acircumflex"].new_name)
        self.assertEqual(imp.RENAME, answers["circumflex"].action)
        self.assertEqual(imp.REUSE, answers["A"].action)
        self.assertIs(import_composite, imp.import_composite)


class UniqueCompositeTests(unittest.TestCase):
    def test_non_colliding_composite_imports_under_original_names_and_typesets(self):
        target = minimal_project("Mine")
        partner = minimal_project("Partner")
        partner.glyphs["grave"] = Glyph("grave", None, {
            label: Master(0.0, [square_contour("mark", 80.0)],
                          {"origin": (0.0, 0.0)}, [])
            for label in partner.masters})
        partner.glyphs["Agrave"] = Glyph("Agrave", "À", {
            label: Master(620.0, [], {"top": (300.0, 746.0), "base": (0.0, 0.0)}, [
                Component("body", "A", "base", "base"),
                Component("accent", "grave", "top", "origin"),
            ]) for label in partner.masters})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "partner.json"
            save(partner, path)
            outcome = import_composite(target, path, "Agrave")
            self.assertTrue(outcome.ok)
            self.assertEqual(("Agrave", "grave"), outcome.added)
            proof = layout(Instance(target, 0.5), "À")
            placement = proof.placements[0]
            self.assertEqual("Agrave", placement.key)
            self.assertIsNone(placement.problem)
            # Minimal fixture: local A contributes one square contour, grave one.
            self.assertEqual(2, len(placement.shape.contours))

    def test_rename_destination_clashing_with_brought_part_name_is_rejected(self):
        target = minimal_project("Mine")  # has A only
        partner = minimal_project("Partner")
        partner.glyphs["grave"] = Glyph("grave", None, {
            label: Master(0.0, [square_contour("mark")], {"origin": (0.0, 0.0)}, [])
            for label in partner.masters})
        partner.glyphs["Agrave"] = Glyph("Agrave", "À", {
            label: Master(620.0, [], {"top": (300.0, 746.0), "base": (0.0, 0.0)}, [
                Component("body", "A", "base", "base"),
                Component("accent", "grave", "top", "origin"),
            ]) for label in partner.masters})
        # The target already owns its own Agrave (the collision root) but not grave.
        target.glyphs["Agrave"] = copy.deepcopy(partner.glyphs["Agrave"])
        snapshot = copy.deepcopy(target)
        plan = imp.build_plan(target, partner, "Agrave")
        self.assertEqual({"Agrave", "A"}, {c.key for c in plan.collisions})
        # Renaming the root to "grave" duplicates the destination of the
        # non-colliding part imported under its own name.
        with self.assertRaises(imp.DecisionError):
            plan.validate({"Agrave": "grave", "A": imp.REUSE})
        self.assertEqual(target, snapshot)
        self.assertNotIn("grave", target.glyphs)


if __name__ == "__main__":
    unittest.main()
