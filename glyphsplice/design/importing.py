"""Cross-project composite-glyph import with explicit collision decisions.

The partner often hands over an accented composite glyph whose key already
exists in the working project.  Importing it by raw key would silently replace
the glyph the designer drew.  This module stages the whole operation so the
decision stays with the user and the current draft is never half-written:

1. The source project must match the target in units per em and master names
   ("单位和母版一致"); otherwise the mismatch is reported at the project layer.
2. The chosen source glyph must be a composite (it carries components).
3. The full transitive closure of component glyphs is collected so every
   needed part travels with the root.
4. Every closure name that already exists in the target is a collision.  For
   each collision the caller records a :class:`Choice`: ``reuse`` the local
   glyph (the incoming copy is not written and references bind to the local
   name) or ``rename`` the incoming glyph under a fresh unique key (every
   reference inside the imported set is rewritten to that key).
5. The resolved import is materialised into a deep-copied sandbox and checked
   layer by layer -- project compatibility, missing component glyphs, master
   correspondence, missing owner/source anchors and component cycles -- and
   the renamed root is actually resolved through the same instance renderer
   used by the trial proof.
6. :meth:`ImportPlan.apply` commits only when the report is clean.  Commit is
   purely additive: existing glyph objects are never mutated, so a rejected
   import leaves the current draft byte-for-byte equivalent.

The module is UI-free on purpose; ``glyphsplice.desktop.importer`` builds the
Tk wizard on top of this API and ``tests/test_import.py`` exercises it headless.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import copy
from pathlib import Path
from typing import Mapping, Sequence

from glyphsplice.design.project import Component, Glyph, Project, load as load_project, name as valid_name
from glyphsplice.inspection import audit
from glyphsplice.instances.renderer import Instance, Unavailable

# Diagnostic layers, from the document down to the attachment point.
LAYER_PROJECT = "project"      # units per em / master set mismatch
LAYER_GLYPH = "glyph"          # a component glyph itself is missing
LAYER_MASTER = "master"        # the two masters of an imported glyph do not correspond
LAYER_ANCHOR = "anchor"        # an owner or source anchor required by an edge is absent
LAYER_GRAPH = "graph"          # component cycle
LAYER_OUTLINE = "outline"      # degenerate outline data
LAYER_RESOLUTION = "resolution"  # the trial instance could not resolve the root

LAYER_LABELS = {
    LAYER_PROJECT: "工程层（单位 / 母版）",
    LAYER_GLYPH: "字形层（部件是否存在）",
    LAYER_MASTER: "母版层（两母版对应）",
    LAYER_ANCHOR: "锚点层（挂接锚）",
    LAYER_GRAPH: "部件关系层（循环引用）",
    LAYER_OUTLINE: "轮廓层（笔形）",
    LAYER_RESOLUTION: "试排解析层",
}

REUSE = "reuse"    # 沿用：保留目标工程里的同名字形，引用绑定到它
RENAME = "rename"  # 另起名：把来源字形以新键带入，引用改写

_REUSE_TOKENS = {REUSE, "keep", "local", "沿用", "保留本地"}
_RENAME_TOKENS = {RENAME, "new", "copy", "另起名", "改名", "新名"}


class GlyphImportError(ValueError):
    """The import request itself is invalid (bad file, unknown root, bad name)."""


class DecisionError(GlyphImportError):
    """A collision decision cannot be satisfied (bad or duplicate new name)."""


class ImportRejected(GlyphImportError):
    """The planned import cannot be attached safely; the draft was untouched."""

    def __init__(self, report: "ImportReport"):
        self.report = report
        lines = "\n".join(block.render() for block in report.blockers)
        super().__init__("Composite import blocked; current draft kept.\n" + lines)


@dataclass(frozen=True)
class Blocker:
    """One layer-localised reason the import cannot be committed."""

    layer: str
    code: str
    detail: str
    glyph: str | None = None
    master: str | None = None
    item: str | None = None
    evidence: str = ""

    def render(self) -> str:
        location = []
        if self.glyph is not None:
            location.append(f"glyph={self.glyph}")
        if self.master is not None:
            location.append(f"master={self.master}")
        if self.item is not None:
            location.append(f"item={self.item}")
        where = f"（{', '.join(location)}）" if location else ""
        text = f"[{self.layer}/{self.code}] {self.detail}{where}"
        if self.evidence and self.evidence not in self.detail:
            text += f" ｜ {self.evidence}"
        return text


@dataclass(frozen=True)
class Choice:
    """Decision for one colliding source key."""

    action: str
    new_name: str | None = None

    def __post_init__(self):
        if self.action not in (REUSE, RENAME):
            raise DecisionError(f"Collision choice must be {REUSE!r} or {RENAME!r}.")
        if self.new_name is not None and not isinstance(self.new_name, str):
            raise DecisionError("A renamed glyph needs a string name.")


@dataclass(frozen=True)
class PartInfo:
    """One glyph in the source root's dependency closure."""

    key: str
    role: str  # "root" or "component"
    depth: int
    parents: tuple[str, ...]
    composite: bool
    char: str | None


@dataclass(frozen=True)
class Collision:
    """A closure key that already exists in the target project."""

    key: str
    role: str
    incoming_char: str | None
    local_char: str | None
    suggested: str


@dataclass
class ImportReport:
    """Result of validating (or committing) a resolved import plan."""

    root: str
    root_key: str
    mapping: dict[str, str]
    added: tuple[str, ...]
    reused: tuple[str, ...]
    renamed: dict[str, str]
    notices: tuple[str, ...]
    blockers: tuple[Blocker, ...]

    @property
    def ok(self) -> bool:
        return not self.blockers

    def layer_summary(self) -> dict[str, int]:
        summary: dict[str, int] = {}
        for block in self.blockers:
            summary[block.layer] = summary.get(block.layer, 0) + 1
        return summary

    def lines(self) -> list[str]:
        lines = [f"Root {self.root} -> {self.root_key}; "
                 f"{len(self.added)} glyph(s) added, {len(self.reused)} reused locally."]
        for old, new in sorted(self.renamed.items()):
            lines.append(f"  renamed: {old} -> {new}")
        for key in self.reused:
            lines.append(f"  reused local glyph: {key}")
        for notice in self.notices:
            lines.append(f"  note: {notice}")
        for block in self.blockers:
            lines.append(block.render())
        return lines


def as_project(source: Project | str | Path) -> Project:
    """Accept a loaded :class:`Project` or a GlyphSplice project path."""

    if isinstance(source, Project):
        return source
    return load_project(Path(source))


def compatibility_blockers(target: Project, source: Project) -> tuple[Blocker, ...]:
    """Report units/master mismatches at the project layer."""

    blockers: list[Blocker] = []
    if source.units != target.units:
        blockers.append(Blocker(
            LAYER_PROJECT, "UNITS_MISMATCH",
            f"单位（unitsPerEm）不一致：来源工程「{source.name}」是 {source.units}，"
            f"当前工程是 {target.units}。复合字的坐标按各自单位绘制，不能直接带入；"
            "请另选单位一致的工程。",
            evidence=f"source units={source.units}, target units={target.units}"))
    if set(source.masters) != set(target.masters):
        blockers.append(Blocker(
            LAYER_PROJECT, "MASTERS_MISMATCH",
            f"母版不一致：来源工程母版为 {list(source.masters)}，当前工程为 "
            f"{list(target.masters)}。两套母版的笔形与锚点需要一一对应；"
            "请选择母版名称一致的另一工程。",
            evidence=f"source masters={source.masters}, target masters={target.masters}"))
    return tuple(blockers)


def composite_keys(source: Project) -> list[str]:
    """Source glyph keys that own at least one component in any master."""

    return [key for key, glyph in source.glyphs.items()
            if any(master.components for master in glyph.masters.values())]


def _component_graph(source: Project) -> dict[str, tuple[str, ...]]:
    """Ordered, de-duplicated direct component children for every source glyph."""

    graph: dict[str, tuple[str, ...]] = {}
    for key, glyph in source.glyphs.items():
        children: list[str] = []
        for label in source.masters:
            for edge in glyph.masters[label].components:
                if edge.glyph not in children:
                    children.append(edge.glyph)
        graph[key] = tuple(children)
    return graph


def dependency_closure(source: Project, root: str) -> tuple[list[str], dict[str, int],
                                                            dict[str, tuple[str, ...]]]:
    """Return ``(ordered keys, depth by key, parents by key)`` for the root tree.

    The walk follows component references across both masters and terminates on
    cycles via the visited set; cycles are diagnosed again during validation.
    """

    if root not in source.glyphs:
        raise GlyphImportError(f"Source project has no glyph named {root!r}.")
    graph = _component_graph(source)

    order: list[str] = []
    seen: set[str] = set()
    stack = [root]
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        order.append(key)
        for child in reversed(graph.get(key, ())):
            # Missing children are not parts to carry; build_plan reports the
            # dangling edge at the glyph layer from the owner's own edges.
            if child in source.glyphs and child not in seen:
                stack.append(child)

    depth = {root: 0}
    parents: dict[str, list[str]] = {root: []}
    queue = [root]
    head = 0
    while head < len(queue):
        key = queue[head]
        head += 1
        for child in graph.get(key, ()):
            if child not in source.glyphs:
                continue
            parents.setdefault(child, [])
            if key not in parents[child]:
                parents[child].append(key)
            if child not in depth:
                depth[child] = depth[key] + 1
                queue.append(child)
    return order, depth, {key: tuple(value) for key, value in parents.items()}


def suggested_name(target: Project, key: str, taken: Sequence[str] = ()) -> str:
    """A unique, schema-valid default rename such as ``Acute-partner-2``."""

    base = f"{key}-partner"
    candidate = base
    counter = 2
    occupied = set(target.glyphs) | set(taken)
    while candidate in occupied:
        candidate = f"{base}-{counter}"
        counter += 1
    valid_name(candidate)
    return candidate


@dataclass
class ImportPlan:
    """A resolved-for-decision import: root, closure parts and collisions."""

    target: Project
    source: Project
    root: str
    parts: tuple[PartInfo, ...]
    collisions: tuple[Collision, ...]
    structural: tuple[Blocker, ...]
    graph: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)

    # -- decision handling -------------------------------------------------

    def collision(self, key: str) -> Collision:
        return next(collision for collision in self.collisions if collision.key == key)

    def default_choice(self, collision: Collision) -> Choice:
        """Headline-safe defaults: the chosen root is renamed; shared parts
        are bound to the local glyph unless validation proves otherwise."""

        if collision.role == "root":
            return Choice(RENAME, collision.suggested)
        return Choice(REUSE)

    def coerce_answers(self, answers: Mapping[str, object] | None) -> dict[str, Choice]:
        answers = dict(answers or {})
        choices: dict[str, Choice] = {}
        for collision in self.collisions:
            raw = answers.pop(collision.key, None)
            if raw is None:
                choice = self.default_choice(collision)
            elif isinstance(raw, Choice):
                choice = raw
            elif isinstance(raw, str):
                token = raw.strip()
                if token in _REUSE_TOKENS:
                    choice = Choice(REUSE)
                elif token in _RENAME_TOKENS:
                    choice = Choice(RENAME, collision.suggested)
                else:
                    # Any other non-empty string is the explicit new key.
                    choice = Choice(RENAME, token)
            elif isinstance(raw, Mapping):
                action = str(raw.get("action", RENAME))
                new_name = raw.get("new_name") or raw.get("name")
                choice = Choice(action, None if new_name is None else str(new_name))
            else:
                raise DecisionError(
                    f"Decision for {collision.key!r} must be a Choice, a token or a name.")
            choices[collision.key] = choice
        if answers:
            raise DecisionError(f"Decisions were given for names that do not collide: "
                                 f"{sorted(answers)}")
        return choices

    def mapping_for(self, choices: Mapping[str, Choice]) -> dict[str, str]:
        """Map every source closure key to the target key it will bind to."""

        mapping: dict[str, str] = {}
        for part in self.parts:
            key = part.key
            if key not in self.target.glyphs:
                mapping[key] = key
                continue
            choice = choices[key]
            if choice.action == REUSE:
                mapping[key] = key
                continue
            new_name = choice.new_name or self.collision(key).suggested
            try:
                valid_name(new_name)
            except ValueError as error:
                raise DecisionError(f"Invalid replacement name for {key!r}: {error}") from error
            if new_name in self.target.glyphs:
                raise DecisionError(
                    f"Replacement name {new_name!r} already exists in the current project; "
                    "pick another name or choose 'reuse' for that collision.")
            mapping[key] = new_name
        destinations: dict[str, str] = {}
        for source_key, destination in mapping.items():
            if destination in destinations:
                raise DecisionError(
                    f"Name collision after decisions: {source_key!r} and "
                    f"{destinations[destination]!r} both map to {destination!r}.")
            destinations[destination] = source_key
        return mapping

    def reuse_keys(self, choices: Mapping[str, Choice]) -> set[str]:
        return {collision.key for collision in self.collisions
                if choices[collision.key].action == REUSE}

    # -- materialisation and validation ------------------------------------

    def _materialize(self, project: Project, mapping: Mapping[str, str],
                     add_keys: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Add deep-copied incoming glyphs to ``project``; never touch existing."""

        used_chars = {glyph.char for glyph in project.glyphs.values() if glyph.char is not None}
        added: list[str] = []
        notices: list[str] = []
        clones: dict[str, Glyph] = {}
        for key in add_keys:
            destination = mapping[key]
            clone = copy.deepcopy(self.source.glyphs[key])
            clone.key = destination
            for label in self.source.masters:
                draft = clone.masters[label]
                draft.components = [
                    Component(edge.key, mapping.get(edge.glyph, edge.glyph),
                              edge.target, edge.source)
                    for edge in draft.components
                ]
            if clone.char is not None and clone.char in used_chars:
                notices.append(
                    f"字符 U+{ord(clone.char):04X}（{clone.char}）已由现有字形占用；"
                    f"导入字形 {destination} 不绑定该字符，仍可在字形选择器与组件引用中按名试排。")
                clone.char = None
            elif clone.char is not None:
                used_chars.add(clone.char)
            clones[destination] = clone
            added.append(destination)
        project.glyphs.update(clones)
        return tuple(added), tuple(notices)

    def _attachment_blockers(self, sandbox: Project, added: set[str]) -> list[Blocker]:
        blockers: list[Blocker] = []
        for key in sorted(added):
            glyph = sandbox.glyphs[key]
            for label in sandbox.masters:
                draft = glyph.masters[label]
                for edge in draft.components:
                    if edge.target not in draft.anchors:
                        blockers.append(Blocker(
                            LAYER_ANCHOR, "TARGET_ANCHOR",
                            f"导入字形 {key} 的 {label} 母版缺少归属锚点 "
                            f"“{edge.target}”，组件 {edge.key}（部件 {edge.glyph}）"
                            "没有可贴附的 owner 锚。",
                            glyph=key, master=label, item=edge.key,
                            evidence=f"Owner has no {edge.target} anchor."))
                    child = sandbox.glyphs.get(edge.glyph)
                    if child is None:
                        blockers.append(Blocker(
                            LAYER_GLYPH, "MISSING_COMPONENT",
                            f"导入字形 {key} 的组件 {edge.key} 依赖部件字形 "
                            f"“{edge.glyph}”，但当前工程里没有这个字形；"
                            "缺在字形层（请把该部件随来源工程一起带入，或改选另一份工程）。",
                            glyph=key, master=label, item=edge.key,
                            evidence=f"No glyph named {edge.glyph}."))
                    elif edge.source not in child.masters[label].anchors:
                        blockers.append(Blocker(
                            LAYER_ANCHOR, "SOURCE_ANCHOR",
                            f"部件 “{edge.glyph}” 在 {label} 母版缺少源锚点 "
                            f"“{edge.source}”：{key} 的组件 {edge.key} 需要把 owner 锚 "
                            f"“{edge.target}” 贴到它上面。缺在母版锚点层；"
                            "可将该重名部件改为“另起名”随伙伴工程带入，或在本地补齐该锚后重试。"
                            "本次不会写入任何改动。",
                            glyph=edge.glyph, master=label, item=edge.source,
                            evidence=f"{edge.glyph} has no {edge.source} anchor."))
                for issue in audit.local_issues(sandbox, glyph, label):
                    if issue.code == "ZERO_AREA":
                        blockers.append(Blocker(
                            LAYER_OUTLINE, issue.code,
                            f"导入字形 {key} 的轮廓 {issue.item} 在 {label} 母版面积近零，"
                            "试排无法形成有效笔形。",
                            glyph=key, master=label, item=issue.item, evidence=issue.detail))
            for issue in audit.correspondence(glyph, sandbox.masters):
                chinese = {
                    "CONTOUR_ORDER": "两个母版的轮廓名称或顺序不一致",
                    "NODE_ORDER": f"轮廓 {issue.item} 的节点名、数量或起点在两母版间不一致",
                    "WINDING": f"轮廓 {issue.item} 的绕向在两母版间改变",
                    "ANCHOR_SET": "两个母版的锚点名称集合不一致",
                    "COMPONENT_ORDER": "两个母版的组件、顺序或挂接引用不一致",
                }.get(issue.code, issue.detail)
                blockers.append(Blocker(
                    LAYER_MASTER, issue.code,
                    f"导入字形 {key} 的母版对应失败：{chinese}。",
                    glyph=key, item=issue.item, evidence=issue.detail))
        return blockers

    def _cycle_blockers(self, sandbox: Project, root_key: str,
                        added: set[str]) -> list[Blocker]:
        blockers: list[Blocker] = []
        for label in sandbox.masters:
            for issue in audit.cycles(sandbox, label):
                names = set(issue.detail.replace("→", " ").split())
                if issue.glyph in added or root_key in added or names & added or root_key in names:
                    blockers.append(Blocker(
                        LAYER_GRAPH, "COMPONENT_CYCLE",
                        f"导入集合在 {label} 母版存在组件循环：{issue.detail}；"
                        "循环中的字无法完成试排解析。",
                        glyph=issue.glyph, master=label, item=issue.item,
                        evidence=issue.detail))
        return blockers

    def _prepare(self, answers: Mapping[str, object] | None):
        choices = self.coerce_answers(answers)
        mapping = self.mapping_for(choices)
        reused = self.reuse_keys(choices)
        add_keys = [part.key for part in self.parts if part.key not in reused]

        sandbox = copy.deepcopy(self.target)
        added, notices = self._materialize(sandbox, mapping, add_keys)
        added_set = set(added)
        root_key = mapping[self.root]

        blockers = list(self.structural)
        blockers.extend(self._attachment_blockers(sandbox, added_set))
        blockers.extend(self._cycle_blockers(sandbox, root_key, added_set))

        # The trial proof itself must resolve the (possibly renamed) root at
        # both endpoints and mid-axis.  Structured checks already localise the
        # cause; this is the end-to-end guarantee that attachment works.
        if root_key in added_set:
            for weight in (0.0, 0.5, 1.0):
                try:
                    Instance(sandbox, weight).resolve(root_key)
                except Unavailable as error:
                    blockers.append(Blocker(
                        LAYER_RESOLUTION, "ROOT_UNRESOLVED",
                        f"改名后的字 {root_key} 在 weight={weight:g} 试排时无法贴到真正依赖的锚：{error}",
                        glyph=root_key, evidence=str(error)))
                    break

        # De-duplicate identical location/code diagnostics while preserving order.
        unique: list[Blocker] = []
        signatures: set[tuple] = set()
        for block in blockers:
            signature = (block.layer, block.code, block.glyph, block.master,
                         block.item, block.detail)
            if signature in signatures:
                continue
            signatures.add(signature)
            unique.append(block)

        renamed = {collision.key: mapping[collision.key] for collision in self.collisions
                   if choices[collision.key].action == RENAME}
        reused_tuple = tuple(collision.key for collision in self.collisions
                             if choices[collision.key].action == REUSE)
        report = ImportReport(
            root=self.root, root_key=root_key, mapping=dict(mapping),
            added=tuple(added), reused=reused_tuple, renamed=renamed,
            notices=tuple(notices), blockers=tuple(unique))
        return report, mapping, add_keys

    def validate(self, answers: Mapping[str, object] | None = None) -> ImportReport:
        """Dry-run the decisions on a sandbox; never mutates the target."""

        report, _, _ = self._prepare(answers)
        return report

    def apply(self, answers: Mapping[str, object] | None = None) -> ImportReport:
        """Validate then commit additively.

        Raises :class:`ImportRejected` with the layered report when the plan is
        not attachable; the live project is not touched in that case.
        """

        report, mapping, add_keys = self._prepare(answers)
        if not report.ok:
            raise ImportRejected(report)
        added, notices = self._materialize(self.target, mapping, add_keys)
        committed = replace(report, added=tuple(added),
                            notices=tuple(dict.fromkeys([*report.notices, *notices])))
        return committed


def build_plan(target: Project, source: Project | str | Path, root: str) -> ImportPlan:
    """Load/validate the source and compute the collision-aware import plan."""

    source = as_project(source)
    if root not in source.glyphs:
        raise GlyphImportError(f"Source project {source.name!r} has no glyph named {root!r}.")
    if root not in composite_keys(source):
        raise GlyphImportError(
            f"{root!r} in {source.name!r} is not a composite glyph "
            "(it has no components). Choose a glyph that references parts.")

    order, depth, parents = dependency_closure(source, root)
    parts = tuple(PartInfo(
        key=key,
        role="root" if key == root else "component",
        depth=depth.get(key, 0),
        parents=parents.get(key, ()),
        composite=key in set(composite_keys(source)),
        char=source.glyphs[key].char,
    ) for key in order)

    collisions = tuple(
        Collision(
            key=key,
            role="root" if key == root else "component",
            incoming_char=source.glyphs[key].char,
            local_char=target.glyphs[key].char,
            suggested=suggested_name(target, key),
        )
        for key in order if key in target.glyphs
    )

    structural = list(compatibility_blockers(target, source))
    seen: set[tuple] = set()
    for part in parts:
        glyph = source.glyphs[part.key]
        for label in source.masters:
            for edge in glyph.masters[label].components:
                if edge.glyph not in source.glyphs:
                    signature = (part.key, label, edge.key, edge.glyph)
                    if signature in seen:
                        continue
                    seen.add(signature)
                    structural.append(Blocker(
                        LAYER_GLYPH, "MISSING_SOURCE_COMPONENT",
                        f"来源工程的 {part.key}（{label} 母版组件 {edge.key}）"
                        f"引用了不存在的部件字形 “{edge.glyph}”；缺在来源工程的字形层，"
                        "这些部件无法随导入带入。",
                        glyph=part.key, master=label, item=edge.key,
                        evidence=f"No glyph named {edge.glyph} in source project"))

    return ImportPlan(target=target, source=source, root=root, parts=parts,
                      collisions=collisions, structural=tuple(structural),
                      graph=_component_graph(source))


def preview_import(target: Project, source: Project | str | Path, root: str,
                   decisions: Mapping[str, object] | None = None) -> ImportReport:
    """Plan and dry-run a decision set; convenience entry point."""

    return build_plan(target, source, root).validate(decisions)


def import_composite(target: Project, source: Project | str | Path, root: str,
                     decisions: Mapping[str, object] | None = None) -> ImportReport:
    """One-call staged import.

    ``decisions`` maps colliding source keys to :class:`Choice` objects, the
    tokens ``"reuse"`` / ``"rename"``, or an explicit new key string.  Missing
    decisions use the plan defaults (root renamed to a unique ``<key>-partner``
    name; colliding parts reused locally).  A failed validation raises
    :class:`ImportRejected` and leaves ``target`` unchanged.
    """

    plan = build_plan(target, source, root)
    return plan.apply(decisions)


# Vocabulary aliases for callers that name the feature after its actor/result.
Decision = Choice
ImportResult = ImportReport
import_glyph = import_composite
import_composite_glyph = import_composite
plan_import = build_plan
