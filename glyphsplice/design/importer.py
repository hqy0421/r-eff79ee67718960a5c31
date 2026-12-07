"""Compatibility shim: the headless composite import engine lives in
:mod:`glyphsplice.design.importing`.  The Tk wizard is
:mod:`glyphsplice.desktop.importer`."""

from glyphsplice.design.importing import (
    LAYER_ANCHOR,
    LAYER_GLYPH,
    LAYER_GRAPH,
    LAYER_LABELS,
    LAYER_MASTER,
    LAYER_OUTLINE,
    LAYER_PROJECT,
    LAYER_RESOLUTION,
    REUSE,
    RENAME,
    Blocker,
    Choice,
    Collision,
    Decision,
    DecisionError,
    GlyphImportError,
    ImportPlan,
    ImportRejected,
    ImportReport,
    ImportResult,
    PartInfo,
    as_project,
    build_plan,
    compatibility_blockers,
    composite_keys,
    dependency_closure,
    import_composite,
    import_composite_glyph,
    import_glyph,
    plan_import,
    preview_import,
    suggested_name,
)

__all__ = [
    "LAYER_ANCHOR", "LAYER_GLYPH", "LAYER_GRAPH", "LAYER_LABELS", "LAYER_MASTER",
    "LAYER_OUTLINE", "LAYER_PROJECT", "LAYER_RESOLUTION", "REUSE", "RENAME",
    "Blocker", "Choice", "Collision", "Decision", "DecisionError", "GlyphImportError",
    "ImportPlan", "ImportRejected", "ImportReport", "ImportResult", "PartInfo",
    "as_project", "build_plan", "compatibility_blockers", "composite_keys",
    "dependency_closure", "import_composite", "import_composite_glyph", "import_glyph",
    "plan_import", "preview_import", "suggested_name",
]
