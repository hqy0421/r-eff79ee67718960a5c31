"""Tk wizard for importing one composite glyph from a sibling project.

The dialog is a thin interactive shell over
:mod:`glyphsplice.design.importing`: pick the partner project (units and
masters are checked), pick one composite glyph, then decide per name collision
whether to reuse the local glyph or bring the incoming one under a new name.
Validation runs on a sandbox; blocked imports render the missing layer and the
live project is never modified.  A successful commit is additive and hands the
new root back to the studio for trial typesetting.
"""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from glyphsplice.design import project as model
from glyphsplice.design.importing import (
    LAYER_LABELS,
    REUSE,
    RENAME,
    DecisionError,
    GlyphImportError,
    ImportRejected,
    build_plan,
    compatibility_blockers,
)

PAPER = "#fffdf7"
INK = "#243436"
TEAL = "#087b70"
ALERT = "#a04040"
MUTE = "#5e7973"


class ImportDialog(tk.Toplevel):
    """Modeless wizard; safe to drive programmatically via its methods."""

    def __init__(self, studio):
        self.studio = studio
        self.target = studio.project
        self.source = None
        self.source_path: Path | None = None
        self.plan = None
        self.report = None
        self.result = None
        self.applied = False
        self.row_vars: dict[str, dict[str, tk.Variable]] = {}

        super().__init__(studio.root)
        self.title("Import composite from another project · 跨工程导入复合字")
        self.geometry("900x760")
        self.minsize(760, 600)
        self.protocol("WM_DELETE_WINDOW", self.close)

        self.path_var = tk.StringVar(self)
        self.compat_var = tk.StringVar(self, "Choose a partner GlyphSplice project.")
        self.root_var = tk.StringVar(self)
        self.status_var = tk.StringVar(self, " ")
        self._build()

    # -- construction -------------------------------------------------------

    def _build(self):
        outer = ttk.Frame(self, padding=(14, 10))
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="Import a partner's composite glyph",
                  style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            outer,
            text=("Pick another project with the same units per em and master names. "
                  "The selected composite and every part it references are planned together. "
                  "For each name clash choose “reuse” (keep your local glyph) or “rename” "
                  "(bring the partner glyph in under a new key); the original same-named "
                  "glyph is never overwritten."),
            wraplength=840, justify="left", foreground=MUTE).pack(anchor="w", pady=(2, 8))

        source_bar = ttk.Frame(outer)
        source_bar.pack(fill="x")
        ttk.Label(source_bar, text="Partner project").pack(side="left")
        path_entry = ttk.Entry(source_bar, textvariable=self.path_var)
        path_entry.pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(source_bar, text="Browse…", command=self.browse).pack(side="left")
        ttk.Button(source_bar, text="Reload", command=self.reload).pack(side="left", padx=(6, 0))

        self.compat_label = ttk.Label(outer, textvariable=self.compat_var, wraplength=840,
                                       justify="left")
        self.compat_label.pack(anchor="w", pady=(6, 2))

        root_bar = ttk.Frame(outer)
        root_bar.pack(fill="x", pady=(4, 6))
        ttk.Label(root_bar, text="Composite glyph").pack(side="left")
        self.root_box = ttk.Combobox(root_bar, textvariable=self.root_var, state="disabled",
                                     width=26, values=())
        self.root_box.pack(side="left", padx=8)
        self.root_box.bind("<<ComboboxSelected>>", lambda _event: self.choose_root())
        self.root_info = ttk.Label(root_bar, text="", foreground=MUTE)
        self.root_info.pack(side="left")

        ttk.Label(outer, text="Parts and name collisions （部件与重名决定）").pack(anchor="w")
        table_holder = ttk.Frame(outer, relief="solid", borderwidth=1)
        table_holder.pack(fill="both", expand=True, pady=(2, 6))
        self.rows_canvas = tk.Canvas(table_holder, background=PAPER, highlightthickness=0,
                                     height=190)
        scroll = ttk.Scrollbar(table_holder, orient="vertical",
                               command=self.rows_canvas.yview)
        self.rows_frame = ttk.Frame(self.rows_canvas)
        self.rows_frame.bind(
            "<Configure>",
            lambda _event: self.rows_canvas.configure(
                scrollregion=self.rows_canvas.bbox("all")))
        self.rows_canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        self.rows_canvas.configure(yscrollcommand=scroll.set)
        self.rows_canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.rows_canvas.bind("<MouseWheel>", self._wheel)

        header = ttk.Frame(self.rows_frame, padding=(8, 4))
        header.grid(row=0, column=0, sticky="ew")
        for column, (title, width) in enumerate((
                ("Source name", 22), ("Role / depth", 16), ("Collision", 26),
                ("Decision", 12), ("New key when renamed", 26))):
            ttk.Label(header, text=title, width=width, font=("TkDefaultFont", 9, "bold"),
                      foreground=INK).grid(row=0, column=column, padx=4, sticky="w")
        ttk.Separator(self.rows_frame).grid(row=1, column=0, sticky="ew", padx=4)
        self.empty_hint = ttk.Label(
            self.rows_frame,
            text="Load a partner project and choose a composite glyph to see its parts.",
            foreground=MUTE, padding=10)
        self.empty_hint.grid(row=2, column=0, sticky="w")

        report_bar = ttk.Frame(outer)
        report_bar.pack(fill="x")
        ttk.Label(report_bar, text="Attachment check and missing layers （缺层说明）").pack(side="left")
        self.validate_btn = ttk.Button(report_bar, text="Check attachments", command=self.validate)
        self.validate_btn.pack(side="right")
        self.import_btn = ttk.Button(report_bar, text="Import with decisions", command=self.apply)
        self.import_btn.pack(side="right", padx=(0, 8))

        report_holder = ttk.Frame(outer, relief="solid", borderwidth=1)
        report_holder.pack(fill="both", expand=False, pady=(2, 6))
        self.report_text = tk.Text(report_holder, height=9, wrap="word", background=PAPER,
                                    relief="flat", padx=8, pady=6, font=("TkTextFont", 10))
        report_scroll = ttk.Scrollbar(report_holder, orient="vertical",
                                      command=self.report_text.yview)
        self.report_text.configure(yscrollcommand=report_scroll.set, state="disabled")
        self.report_text.pack(side="left", fill="both", expand=True)
        report_scroll.pack(side="right", fill="y")

        bottom = ttk.Frame(outer)
        bottom.pack(fill="x")
        ttk.Label(bottom, textvariable=self.status_var, foreground=TEAL,
                  wraplength=700).pack(side="left", fill="x", expand=True)
        ttk.Button(bottom, text="Close", command=self.close).pack(side="right")

    def _wheel(self, event):
        self.rows_canvas.yview_scroll(int(-event.delta / 120), "units")

    # -- source loading ------------------------------------------------------

    def browse(self):
        chosen = filedialog.askopenfilename(
            parent=self, title="Choose the partner GlyphSplice project",
            filetypes=[("GlyphSplice project", "*.json"), ("All files", "*")])
        if chosen:
            self.load_path(Path(chosen))

    def reload(self):
        if self.source_path is not None:
            self.load_path(self.source_path)

    def load_path(self, path: Path) -> bool:
        self.source_path = Path(path)
        self.path_var.set(str(self.source_path))
        try:
            source = model.load(self.source_path)
        except (ValueError, OSError) as error:
            self.source = None
            self.plan = None
            self.report = None
            self.result = None
            self.applied = False
            self.root_box.configure(state="disabled", values=())
            self.import_btn.configure(state="normal")
            self.validate_btn.configure(state="normal")
            self.compat_var.set(f"Cannot read project: {error}")
            self.compat_label.configure(foreground=ALERT)
            self._show_text(f"[project] Could not load {self.source_path.name}:\n{error}")
            self.status_var.set("Source project could not be loaded; current draft is unchanged.")
            return False
        self.source = source
        blockers = compatibility_blockers(self.target, source)
        if blockers:
            self.compat_var.set("Units/master check failed — see the report below; import is blocked.")
            self.compat_label.configure(foreground=ALERT)
            self.root_box.configure(state="disabled", values=())
        else:
            self.compat_var.set(
                f"Matches current project: units {source.units} = {self.target.units}; "
                f"masters {list(source.masters)} = {list(self.target.masters)}.")
            self.compat_label.configure(foreground=TEAL)
            composite = [key for key, glyph in source.glyphs.items()
                         if any(master.components for master in glyph.masters.values())]
            self.root_box.configure(state="readonly", values=composite)
            if composite:
                self.root_var.set(composite[0])
        self.plan = None
        self.report = None
        self.result = None
        self.applied = False
        self.import_btn.configure(state="normal")
        self.validate_btn.configure(state="normal")
        self._build_rows(None)
        self._show_text("\n".join(block.render() for block in blockers)
                        or f"Loaded {source.name}: {len(source.glyphs)} glyphs. "
                          "Choose a composite glyph.")
        self.status_var.set(f"Loaded partner project {self.source_path.name}.")
        if not blockers and self.root_box.cget("values"):
            self.choose_root()
        return True

    # -- collision rows ------------------------------------------------------

    def choose_root(self, _event=None):
        key = self.root_var.get()
        if self.source is None or not key:
            return
        try:
            self.plan = build_plan(self.target, self.source, key)
        except GlyphImportError as error:
            self._show_text(f"[{key}] {error}")
            self.status_var.set(str(error))
            return
        self.result = None
        self._build_rows(self.plan)
        self.validate()

    def _build_rows(self, plan):
        for child in self.rows_frame.grid_slaves():
            child.destroy()
        self.row_vars.clear()
        if plan is None:
            self.empty_hint = ttk.Label(
                self.rows_frame,
                text="Load a partner project and choose a composite glyph to see its parts.",
                foreground=MUTE, padding=10)
            self.empty_hint.grid(row=0, column=0, sticky="w")
            return

        header = ttk.Frame(self.rows_frame, padding=(8, 4))
        header.grid(row=0, column=0, sticky="ew")
        for column, (title, width) in enumerate((
                ("Source name", 22), ("Role / depth", 16), ("Collision", 26),
                ("Decision", 12), ("New key when renamed", 26))):
            ttk.Label(header, text=title, width=width, font=("TkDefaultFont", 9, "bold"),
                      foreground=INK).grid(row=0, column=column, padx=4, sticky="w")
        ttk.Separator(self.rows_frame).grid(row=1, column=0, sticky="ew", padx=4)

        for index, part in enumerate(plan.parts, start=2):
            row = ttk.Frame(self.rows_frame, padding=(8, 3))
            row.grid(row=index, column=0, sticky="ew")
            ttk.Label(row, text=part.key, width=22, anchor="w",
                      font=("TkDefaultFont", 10, "bold" if part.role == "root" else "normal"),
                      foreground=TEAL if part.role == "root" else INK).grid(
                row=0, column=0, padx=4, sticky="w")
            role_text = f"{'ROOT' if part.role == 'root' else 'part'} · depth {part.depth}"
            if part.char is not None:
                role_text += f" · char U+{ord(part.char):04X}"
            ttk.Label(row, text=role_text, width=16, anchor="w",
                      foreground=MUTE).grid(row=0, column=1, padx=4, sticky="w")

            collision = next((item for item in plan.collisions if item.key == part.key), None)
            if collision is None:
                ttk.Label(row, text="new name — will be added", width=26, anchor="w",
                          foreground=TEAL).grid(row=0, column=2, padx=4, sticky="w")
                ttk.Label(row, text="—", width=12, anchor="w").grid(row=0, column=3, padx=4)
                ttk.Label(row, text=f"import as {part.key}", width=26, anchor="w",
                          foreground=MUTE).grid(row=0, column=4, padx=4, sticky="w")
                self.row_vars[part.key] = {"collision": None}
                continue

            clash = (f"exists locally"
                     f"{'' if collision.local_char is None else ' · same char ' + collision.local_char!r}")
            ttk.Label(row, text=clash, width=26, anchor="w",
                      foreground=ALERT).grid(row=0, column=2, padx=4, sticky="w")

            default = plan.default_choice(collision)
            action_var = tk.StringVar(self, value=default.action)
            name_var = tk.StringVar(self, value=collision.suggested)
            combo = ttk.Combobox(row, textvariable=action_var, width=10, state="readonly",
                                 values=(RENAME, REUSE))
            combo.grid(row=0, column=3, padx=4, sticky="w")
            name_entry = ttk.Entry(row, textvariable=name_var, width=24)
            name_entry.grid(row=0, column=4, padx=4, sticky="w")
            name_entry.configure(state="normal" if default.action == RENAME else "disabled")
            combo.bind("<<ComboboxSelected>>",
                       lambda _event, key=part.key: self._decision_changed(key))
            name_entry.bind("<FocusOut>", lambda _event: self.validate())
            name_entry.bind("<Return>", lambda _event: self.validate())
            self.row_vars[part.key] = {"collision": collision, "action": action_var,
                                       "name": name_var, "entry": name_entry}

    def _decision_changed(self, key):
        variables = self.row_vars.get(key)
        if variables is None or "action" not in variables:
            return
        is_rename = variables["action"].get() == RENAME
        variables["entry"].configure(state="normal" if is_rename else "disabled")
        if is_rename and not variables["name"].get().strip():
            variables["name"].set(variables["collision"].suggested)
        self.validate()

    def collect_answers(self) -> dict[str, object]:
        answers: dict[str, object] = {}
        for key, variables in self.row_vars.items():
            collision = variables.get("collision")
            if collision is None:
                continue
            action = variables["action"].get()
            if action == REUSE:
                answers[key] = REUSE
            else:
                new_name = variables["name"].get().strip()
                answers[key] = new_name or RENAME
        return answers

    # -- report / actions ----------------------------------------------------

    def _show_text(self, text: str):
        self.report_text.configure(state="normal")
        self.report_text.delete("1.0", "end")
        self.report_text.insert("1.0", text)
        self.report_text.configure(state="disabled")

    def validate(self):
        if self.plan is None:
            return None
        try:
            report = self.plan.validate(self.collect_answers())
        except DecisionError as error:
            self.report = None
            self._show_text(f"[decision] {error}")
            self.status_var.set(str(error))
            return None
        self.report = report
        self._show_text("\n".join(report.lines()))
        if report.ok:
            self.status_var.set(
                f"Ready: {report.root} will enter as {report.root_key}; "
                f"{len(report.added)} glyph(s) added, {len(report.reused)} reused. "
                "Anchors and master correspondence check out.")
        else:
            layers = ", ".join(
                f"{LAYER_LABELS.get(label, label)}×{count}"
                for label, count in report.layer_summary().items())
            self.status_var.set(
                f"Blocked at {len(report.blockers)} layer diagnostic(s) ({layers}); "
                "the current draft is untouched. Adjust decisions or the source project.")
        return report

    def apply(self):
        if self.plan is None:
            self.status_var.set("Load a partner project and select a composite glyph first.")
            return False
        try:
            outcome = self.plan.apply(self.collect_answers())
        except ImportRejected as error:
            self.report = error.report
            self._show_text("\n".join(error.report.lines()))
            self.status_var.set("Import blocked — see the missing-layer report; current draft kept.")
            self.bell()
            return False
        except DecisionError as error:
            self._show_text(f"[decision] {error}")
            self.status_var.set(str(error))
            return False
        self.result = outcome
        self.applied = True
        self.import_btn.configure(state="disabled")
        self.validate_btn.configure(state="disabled")
        self.studio.after_import(outcome, self.source)
        self._show_text("\n".join(outcome.lines())
                        + "\n\nImport committed. The original same-named glyphs keep their own "
                          "outlines; select the new key in the Glyph box to proof it.")
        self.status_var.set(
            f"Imported {outcome.root_key} from {self.source.name if self.source else 'partner'}: "
            f"{len(outcome.added)} new glyph(s); colliding locals untouched. "
            "Save the project to keep the import.")
        return True

    def close(self):
        self.destroy()


def open_importer(studio):
    prior = getattr(studio, "import_dialog", None)
    if prior is not None and prior.winfo_exists():
        prior.lift()
        prior.focus_set()
        return prior
    dialog = ImportDialog(studio)
    studio.import_dialog = dialog
    return dialog
