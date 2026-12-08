from __future__ import annotations

import copy
from .rumble_mixer import RumbleMixer
from .rumble_library import EXTRA_PRESETS, seed_effects
import tkinter as tk
from statistics import median
from time import time
from collections.abc import Callable
from tkinter import messagebox, simpledialog, ttk


CONTROLLERS = ("left", "right", "primary", "left_leg", "right_leg", "controller")
RUMBLE_SIDES = ("left", "right", "both", "left_leg", "right_leg", "controller")


class SidePicker(ttk.Frame):
    """Multi-select replacement for a single-value 'Play on' combobox: a button that opens a
    checkbox popup and stores the choice back as a '+'-joined string, e.g. 'left+right_leg'."""
    LABELS = (("left", "Left"), ("right", "Right"), ("left_leg", "Left leg"), ("right_leg", "Right leg"), ("controller", "Controller"))

    def __init__(self, parent, variable: tk.StringVar, width: int = 16) -> None:
        super().__init__(parent)
        self.variable = variable
        self.button = ttk.Button(self, command=self._open, width=width)
        self.button.pack(fill="x")
        self.variable.trace_add("write", lambda *_: self._sync_label())
        self._sync_label()

    def _current(self) -> list[str]:
        tokens = [token.strip() for token in self.variable.get().split("+") if token.strip()]
        expanded = [part for token in tokens for part in (("left", "right") if token == "both" else (token,))]
        return [key for key, _ in self.LABELS if key in expanded]

    def _sync_label(self) -> None:
        selected = self._current()
        names = " + ".join(label for key, label in self.LABELS if key in selected)
        self.button.configure(text=f"Play on: {names}" if names else "Play on: none")

    def _open(self) -> None:
        popup = tk.Toplevel(self); popup.title("Play on"); popup.transient(self.winfo_toplevel()); popup.grab_set()
        current = set(self._current())
        checks = {key: tk.BooleanVar(value=key in current) for key, _ in self.LABELS}
        for key, label in self.LABELS:
            ttk.Checkbutton(popup, text=label, variable=checks[key]).pack(anchor="w", padx=14, pady=3)
        def apply() -> None:
            selected = [key for key, _ in self.LABELS if checks[key].get()]
            self.variable.set("+".join(selected) if selected else "left")
            popup.destroy()
        controls = ttk.Frame(popup); controls.pack(fill="x", padx=10, pady=(6, 10))
        ttk.Button(controls, text="OK", command=apply).pack(side="right")
        ttk.Button(controls, text="Cancel", command=popup.destroy).pack(side="right", padx=6)


TEMPLATES = {
    "mappings": {
        "id": "new-mapping", "enabled": True, "layer": "default",
        "source": {"type": "button", "controller": "primary", "button": "a"},
        "output": {"button": "a"},
    },
    "gestures": {
        "id": "new-motion-combination", "type": "staged", "enabled": True,
        "cooldown_ms": 250, "macro": "new-macro",
        "stages": [
            {"name": "prepare", "conditions": [
                {"controller": "primary", "field": "orientation_deg", "axis": "x", "min": 30}
            ]},
            {"name": "act", "timeout_ms": 500, "conditions": [
                {"controller": "primary", "field": "gyro_dps", "axis": "x", "max": -150, "buttons_held": ["shoulder"]}
            ]}
        ],
    },
    "macros": {
        "id": "new-macro", "steps": [
            {"type": "button_press", "button": "a"},
            {"type": "button_release", "button": "a", "delay_ms": 100}
        ],
    },
}


def validate_entry(collection: str, entry: dict) -> None:
    if not isinstance(entry, dict) or not str(entry.get("id", "")).strip():
        raise ValueError("Every entry requires a non-empty id")
    if collection == "mappings":
        if "source" not in entry or "output" not in entry: raise ValueError("A mapping requires source and output")
        if entry["source"].get("controller") not in CONTROLLERS: raise ValueError(f"Source controller must be one of {', '.join(CONTROLLERS)}")
    elif collection == "gestures":
        if entry.get("type") not in {"threshold", "staged"}: raise ValueError("Gesture type must be threshold or staged")
        if entry["type"] == "staged":
            if not entry.get("stages"): raise ValueError("A staged gesture requires at least one stage")
            for stage in entry["stages"]:
                if not stage.get("conditions"): raise ValueError("Every stage requires at least one condition")
                for condition in stage["conditions"]:
                    if condition.get("controller") not in CONTROLLERS: raise ValueError(f"Condition controller must be one of {', '.join(CONTROLLERS)}")
                    if condition.get("field") not in {"gyro_dps", "acceleration_g", "orientation_deg", "stick_x", "stick_y",
                            "stick2_x", "stick2_y", "trigger_left", "trigger_right"}: raise ValueError("Unsupported condition field")
        elif entry.get("controller") not in CONTROLLERS: raise ValueError(f"Threshold controller must be one of {', '.join(CONTROLLERS)}")
    elif collection == "macros" and not isinstance(entry.get("steps"), list):
        raise ValueError("A macro requires a steps array")


class DefinitionDialog(tk.Toplevel):
    XBOX_BUTTONS = ("a", "b", "x", "y", "lb", "rb", "back", "start", "home", "ls", "rs", "dpad_up", "dpad_down", "dpad_left", "dpad_right")

    def __init__(self, parent, collection: str, value: dict, on_accept: Callable[[dict], None]) -> None:
        super().__init__(parent); self.collection, self.value, self.on_accept = collection, value, on_accept
        self.title({"mappings": "Input mapping", "gestures": "Motion condition", "macros": "Xbox action"}[collection]); self.geometry("520x520"); self.transient(parent); self.grab_set()
        self.vars = {}; form = ttk.Frame(self); form.pack(fill="both", expand=True, padx=18, pady=14)
        if collection == "mappings": self._mapping_form(form)
        elif collection == "gestures": self._gesture_form(form)
        else: self._macro_form(form)
        controls = ttk.Frame(self); controls.pack(fill="x", padx=18, pady=14)
        ttk.Button(controls, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(controls, text="Apply", command=self.apply).pack(side="right", padx=8)

    def _row(self, parent, row: int, label: str, key: str, value, choices=None) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=6)
        var = tk.BooleanVar(value=bool(value)) if isinstance(value, bool) else tk.StringVar(value=str(value))
        self.vars[key] = var
        widget = ttk.Checkbutton(parent, variable=var) if isinstance(value, bool) else ttk.Combobox(parent, textvariable=var, values=choices, state="readonly") if choices else ttk.Entry(parent, textvariable=var)
        widget.grid(row=row, column=1, sticky="ew", padx=(12, 0), pady=6); parent.columnconfigure(1, weight=1)

    def _mapping_form(self, form) -> None:
        source, output = self.value.get("source", {}), self.value.get("output", {})
        self._row(form, 0, "Name", "id", self.value.get("id", "new-mapping"))
        self._row(form, 1, "Enabled", "enabled", self.value.get("enabled", True))
        self._row(form, 2, "Controller", "controller", source.get("controller", "right"), CONTROLLERS)
        self._row(form, 3, "Input type", "source_type", source.get("type", "button"), ("button", "stick", "gyro_analog"))
        self._row(form, 4, "Joy-Con button", "source_button", source.get("button", "a"), self.XBOX_BUTTONS + ("shoulder", "zl", "zr", "capture", "plus", "minus"))
        self._row(form, 5, "Sensor axis", "source_axis", source.get("axis", "x"), ("x", "y", "z"))
        self._row(form, 6, "Motion scale", "scale", source.get("scale", .005))
        target = output.get("button", output.get("control", "a"))
        self._row(form, 7, "Xbox output", "target", target, self.XBOX_BUTTONS + ("left_stick", "right_stick"))
        self._row(form, 8, "Xbox stick axis", "target_axis", output.get("axis", "x"), ("x", "y"))

    def _gesture_form(self, form) -> None:
        stages = self.value.get("stages", []); conditions = stages[0].get("conditions", []) if stages else []
        first = conditions[0] if conditions else {"controller": "right", "field": "gyro_dps", "axis": "x", "min": 150}
        controllers = {condition.get("controller") for condition in conditions}
        controller = "both" if controllers == {"left", "right"} else first.get("controller", "right")
        threshold = first.get("min", first.get("max", 150)); direction = "positive" if "min" in first else "negative"
        self._row(form, 0, "Name", "id", self.value.get("id", "new-motion"))
        self._row(form, 1, "Enabled", "enabled", self.value.get("enabled", True))
        self._row(form, 2, "Controller", "controller", controller, CONTROLLERS + ("both",))
        self._row(form, 3, "Sensor", "field", first.get("field", "gyro_dps"), ("gyro_dps", "acceleration_g", "orientation_deg"))
        self._row(form, 4, "Axis", "axis", first.get("axis", "x"), ("x", "y", "z"))
        self._row(form, 5, "Direction", "direction", direction, ("positive", "negative"))
        self._row(form, 6, "Threshold", "threshold", abs(float(threshold)))
        self._row(form, 7, "Button held (optional)", "held", " ".join(first.get("buttons_held", [])))
        self._row(form, 8, "Cooldown ms", "cooldown", self.value.get("cooldown_ms", 250))
        profile = self.master.profile if hasattr(self.master, "profile") else {}
        macro = next((item for item in profile.get("macros", []) if item.get("id") == self.value.get("macro")), {})
        steps = macro.get("steps", []); press = next((s for s in steps if s.get("type") == "button_press"), {})
        release = next((s for s in steps if s.get("type") == "button_release"), {})
        self._row(form, 9, "Send Xbox button", "xbox_button", press.get("button", "a"), self.XBOX_BUTTONS)
        self._row(form, 10, "Press duration ms", "output_ms", release.get("delay_ms", 100))

    def _macro_form(self, form) -> None:
        steps = self.value.get("steps", []); press = next((s for s in steps if s.get("type") == "button_press"), {})
        release = next((s for s in steps if s.get("type") == "button_release"), {})
        self._row(form, 0, "Action name", "id", self.value.get("id", "new-xbox-action"))
        self._row(form, 1, "Xbox button", "button", press.get("button", "a"), self.XBOX_BUTTONS)
        self._row(form, 2, "Press duration ms", "duration", release.get("delay_ms", 100))

    def apply(self) -> None:
        try:
            get = lambda key: self.vars[key].get()
            if self.collection == "mappings":
                source_type, target = get("source_type"), get("target")
                source = {"type": source_type, "controller": get("controller")}
                if source_type == "button": source["button"] = get("source_button")
                elif source_type == "gyro_analog": source.update(axis=get("source_axis"), scale=float(get("scale")))
                output = {"button": target} if target in self.XBOX_BUTTONS else {"control": target}
                if source_type == "gyro_analog": output["axis"] = get("target_axis")
                result = {"id": get("id"), "enabled": bool(get("enabled")), "layer": "default", "source": source, "output": output}
            elif self.collection == "gestures":
                controller = get("controller"); hands = ("left", "right") if controller == "both" else (controller,)
                conditions = []
                for hand in hands:
                    condition = {"controller": hand, "field": get("field"), "axis": get("axis")}
                    condition["min" if get("direction") == "positive" else "max"] = float(get("threshold")) * (1 if get("direction") == "positive" else -1)
                    if get("held").strip(): condition["buttons_held"] = get("held").split()
                    conditions.append(condition)
                macro_id = self.value.get("macro") or f"{get('id')}-xbox-output"
                profile = self.master.profile
                macro = {"id": macro_id, "steps": [{"type": "button_press", "button": get("xbox_button")},
                    {"type": "button_release", "button": get("xbox_button"), "delay_ms": int(float(get("output_ms")))}]}
                existing = next((index for index, item in enumerate(profile.setdefault("macros", [])) if item.get("id") == macro_id), None)
                if existing is None: profile["macros"].append(macro)
                else: profile["macros"][existing] = macro
                result = {"id": get("id"), "type": "staged", "enabled": bool(get("enabled")), "cooldown_ms": int(float(get("cooldown"))), "macro": macro_id, "stages": [{"name": "motion", "conditions": conditions}]}
            else:
                result = {"id": get("id"), "steps": [{"type": "button_press", "button": get("button")}, {"type": "button_release", "button": get("button"), "delay_ms": int(float(get("duration")))}]}
            self.on_accept(result); self.destroy()
        except (ValueError, KeyError) as exc: messagebox.showerror("Invalid values", str(exc), parent=self)


class CollectionEditor(ttk.Frame):
    def __init__(self, parent, profile: dict, collection: str, changed: Callable[[], None]) -> None:
        super().__init__(parent); self.profile, self.collection, self.changed = profile, collection, changed
        self.tree = ttk.Treeview(self, columns=("type", "detail", "enabled"), show="headings", selectmode="browse")
        for key, title, width in (("type", "Type", 130), ("detail", "Definition", 520), ("enabled", "Enabled", 75)):
            self.tree.heading(key, text=title); self.tree.column(key, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=8, pady=8); self.tree.bind("<Double-1>", lambda _: self.edit())
        buttons = ttk.Frame(self); buttons.pack(fill="x", padx=8, pady=(0, 8))
        for text, command in (("Add", self.add), ("Edit", self.edit), ("Duplicate", self.duplicate), ("Delete", self.delete)):
            ttk.Button(buttons, text=text, command=command).pack(side="left", padx=2)
        ttk.Label(buttons, text="Double-click an entry to edit it.").pack(side="right")
        self.refresh()

    def _items(self) -> list[dict]: return self.profile.setdefault(self.collection, [])

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for index, entry in enumerate(self._items()):
            kind = entry.get("type", "macro" if self.collection == "macros" else "mapping")
            if self.collection == "gestures": detail = f"{len(entry.get('stages', []))} stage(s) → {entry.get('macro', 'no macro')}"
            elif self.collection == "macros": detail = f"{len(entry.get('steps', []))} step(s)"
            else: detail = f"{entry.get('source', {}).get('controller', '?')} {entry.get('source', {}).get('type', '?')} → {entry.get('output', {})}"
            self.tree.insert("", "end", iid=str(index), values=(f"{entry.get('id', '?')} · {kind}", detail, "yes" if entry.get("enabled", True) else "no"))

    def _selected(self) -> int | None:
        selected = self.tree.selection()
        return int(selected[0]) if selected else None

    def add(self) -> None:
        self._show(copy.deepcopy(TEMPLATES[self.collection]), None)

    def edit(self) -> None:
        index = self._selected()
        if index is not None: self._show(copy.deepcopy(self._items()[index]), index)

    def duplicate(self) -> None:
        index = self._selected()
        if index is None: return
        value = copy.deepcopy(self._items()[index]); value["id"] = value.get("id", "entry") + "-copy"; self._show(value, None)

    def delete(self) -> None:
        index = self._selected()
        if index is None or not messagebox.askyesno("Delete entry", "Delete the selected definition?", parent=self): return
        del self._items()[index]; self.changed(); self.refresh()

    def _show(self, value: dict, index: int | None) -> None:
        def accept(updated: dict) -> None:
            validate_entry(self.collection, updated)
            for other_index, other in enumerate(self._items()):
                if other_index != index and other.get("id") == updated["id"]: raise ValueError(f"Duplicate id: {updated['id']}")
            if index is None: self._items().append(updated)
            else: self._items()[index] = updated
            self.changed(); self.refresh()
        DefinitionDialog(self, self.collection, value, accept)


class UnifiedMapperEditor(ttk.Frame):
    """One user-facing rule list; mappings/macros remain internal profile details."""
    def __init__(self, parent, profile: dict, changed: Callable[[], None], record_motion: Callable) -> None:
        super().__init__(parent); self.profile, self.changed, self.record_motion = profile, changed, record_motion
        self.tree = ttk.Treeview(self, columns=("when", "then", "timing", "enabled"), show="headings", selectmode="browse")
        for key, title, width in (("when", "When this happens", 390), ("then", "Send this Xbox input", 260), ("timing", "Timing", 150), ("enabled", "On", 45)):
            self.tree.heading(key, text=title); self.tree.column(key, width=width, anchor="w", stretch=key in {"when", "then"})
        self.tree.pack(fill="both", expand=True, padx=8, pady=8); self.tree.bind("<Double-1>", lambda _: self.edit())
        controls = ttk.Frame(self); controls.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(controls, text="Record a motion", command=record_motion).pack(side="left", padx=2)
        ttk.Button(controls, text="Map a button or stick", command=self.add_mapping).pack(side="left", padx=2)
        ttk.Button(controls, text="Edit rule", command=self.edit).pack(side="left", padx=(14, 2))
        ttk.Button(controls, text="Duplicate", command=self.duplicate).pack(side="left", padx=2)
        ttk.Button(controls, text="Delete", command=self.delete).pack(side="left", padx=2)
        self.refresh()

    def _rules(self):
        return [("mapping", index, item) for index, item in enumerate(self.profile.get("mappings", []))] + [("gesture", index, item) for index, item in enumerate(self.profile.get("gestures", []))]

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        macros = {macro.get("id"): macro for macro in self.profile.get("macros", [])}
        for kind, index, rule in self._rules():
            if kind == "mapping":
                source, output = rule.get("source", {}), rule.get("output", {})
                detail = source.get("button", source.get("axis", "stick")); when = f"{source.get('controller', '?').title()} {source.get('type', 'input').replace('_', ' ')} {detail}"
                then = output.get("button", output.get("control", "Xbox input")); timing = "while active"
            else:
                conditions = [condition for stage in rule.get("stages", []) for condition in stage.get("conditions", [])]
                when = " + ".join(f"{c.get('controller','?').title()} {c.get('field','sensor').replace('_',' ')} {c.get('axis','').upper()} {'≥ '+str(c['min']) if 'min' in c else '≤ '+str(c.get('max','?'))}" for c in conditions)
                macro = macros.get(rule.get("macro"), {}); steps = macro.get("steps", [])
                press = next((s for s in steps if s.get("type") == "button_press"), {}); release = next((s for s in steps if s.get("type") == "button_release"), {})
                then = f"Xbox {press.get('button', 'action').upper()}"; timing = f"{release.get('delay_ms', '?')} ms · cooldown {rule.get('cooldown_ms', 0)} ms"
            self.tree.insert("", "end", iid=f"{kind}:{index}", values=(when, then, timing, "✓" if rule.get("enabled", True) else ""))

    def _selected(self):
        selected = self.tree.selection()
        if not selected: return None
        kind, raw_index = selected[0].split(":"); return kind, int(raw_index)

    def add_mapping(self) -> None: self._show("mapping", None, copy.deepcopy(TEMPLATES["mappings"]))

    def edit(self) -> None:
        selected = self._selected()
        if not selected: return
        kind, index = selected; collection = "mappings" if kind == "mapping" else "gestures"
        self._show(kind, index, copy.deepcopy(self.profile[collection][index]))

    def duplicate(self) -> None:
        selected = self._selected()
        if not selected: return
        kind, index = selected; collection = "mappings" if kind == "mapping" else "gestures"
        value = copy.deepcopy(self.profile[collection][index]); value["id"] = value.get("id", "rule") + "-copy"; self._show(kind, None, value)

    def delete(self) -> None:
        selected = self._selected()
        if not selected or not messagebox.askyesno("Delete rule", "Delete this mapping rule?", parent=self): return
        kind, index = selected; collection = "mappings" if kind == "mapping" else "gestures"
        removed = self.profile[collection].pop(index)
        if kind == "gesture":
            macro_id = removed.get("macro"); still_used = any(item.get("macro") == macro_id for item in self.profile.get("gestures", []))
            if not still_used: self.profile["macros"] = [macro for macro in self.profile.get("macros", []) if macro.get("id") != macro_id]
        self.changed(); self.refresh()

    def _show(self, kind: str, index: int | None, value: dict) -> None:
        collection = "mappings" if kind == "mapping" else "gestures"
        def accept(updated):
            validate_entry(collection, updated)
            items = self.profile.setdefault(collection, [])
            if any(i != index and item.get("id") == updated["id"] for i, item in enumerate(items)): raise ValueError(f"Duplicate name: {updated['id']}")
            if index is None: items.append(updated)
            else: items[index] = updated
            self.changed(); self.refresh()
        DefinitionDialog(self, collection, value, accept)


class XboxInputSurface(ttk.Frame):
    TARGETS = (
        ("a", "A"), ("b", "B"), ("x", "X"), ("y", "Y"), ("lb", "Left bumper"), ("rb", "Right bumper"),
        ("back", "Back"), ("start", "Start"), ("home", "Guide / Xbox (Home)"), ("ls", "Left stick click"), ("rs", "Right stick click"),
        ("dpad_up", "D-pad up"), ("dpad_down", "D-pad down"), ("dpad_left", "D-pad left"), ("dpad_right", "D-pad right"),
        ("left_trigger", "Left trigger"), ("right_trigger", "Right trigger"),
        ("left_stick_up", "Left stick up"), ("left_stick_down", "Left stick down"), ("left_stick_left", "Left stick left"), ("left_stick_right", "Left stick right"),
        ("right_stick_up", "Right stick up"), ("right_stick_down", "Right stick down"), ("right_stick_left", "Right stick left"), ("right_stick_right", "Right stick right"),
        ("right_stick_up_left", "Right stick up-left"), ("right_stick_up_right", "Right stick up-right"),
        ("right_stick_down_left", "Right stick down-left"), ("right_stick_down_right", "Right stick down-right"),
        ("x_hold", "Hold X"), ("y_hold", "Hold Y"), ("a_hold", "Hold A"), ("b_hold", "Hold B"),
        ("x_double", "Double-tap X"), ("y_double", "Double-tap Y"), ("a_double", "Double-tap A"), ("b_double", "Double-tap B"),
        ("rt_x", "RT + X"), ("rt_y", "RT + Y"), ("rt_a", "RT + A"), ("rt_b", "RT + B"),
        ("lt_x", "LT + X"), ("lt_y", "LT + Y"), ("lt_a", "LT + A"), ("lt_b", "LT + B"),
        ("lt_rt", "LT + RT"), ("rb_a", "RB + A"), ("rb_b", "RB + B"), ("rb_x", "RB + X"), ("rb_y", "RB + Y"),
        ("right_stick_down_up", "Right stick down → up"), ("right_stick_left_right", "Right stick left → right"),
        ("right_stick_clockwise", "Right stick clockwise"), ("right_stick_counterclockwise", "Right stick counter-clockwise"),
    )
    def __init__(self, parent, profile: dict, changed: Callable[[], None], begin_capture: Callable, test_effect: Callable) -> None:
        super().__init__(parent); self.profile, self.changed, self.begin_capture, self.test_effect = profile, changed, begin_capture, test_effect
        self._seed_default_effects(profile)
        self.motion_vars = {}; self.hustle_vars = {}; self.power_vars = {}; self.feedback_vars = {}; self.feedback_side_vars = {}; self.feedback_boxes = {}; self.status_vars = {}; self.record_buttons = {}
        self._hustle = None; self._power = None; self._dangle = None
        header = ttk.Frame(self); header.pack(fill="x", padx=8, pady=(8, 2))
        left_row = ttk.Frame(header); left_row.pack(fill="x")
        self.left_stick_passthrough = tk.BooleanVar(value=any(item.get("id") == "left-stick-passthrough" for item in profile.get("mappings", [])))
        ttk.Checkbutton(left_row, text="Xbox left stick", variable=self.left_stick_passthrough,
            command=self.set_left_stick_passthrough).pack(side="left", anchor="w", pady=(0, 6))
        self.left_stick_controller = tk.StringVar(value="left")
        self.left_stick_source = tk.StringVar(value="Left stick")
        ttk.Label(left_row, text="Source controller:").pack(side="left", padx=(12, 4))
        source_controller = ttk.Combobox(left_row, textvariable=self.left_stick_controller,
            values=CONTROLLERS, state="readonly", width=12)
        source_controller.pack(side="left")
        source_controller.bind("<<ComboboxSelected>>", lambda _: self.set_left_stick_passthrough())
        source_stick = ttk.Combobox(left_row, textvariable=self.left_stick_source,
            values=("Left stick", "Right stick"), state="readonly", width=12)
        source_stick.pack(side="left", padx=(4, 0))
        source_stick.bind("<<ComboboxSelected>>", lambda _: self.set_left_stick_passthrough())
        ttk.Label(left_row, text="Orientation:").pack(side="left", padx=(18, 4), pady=(0, 6))
        self.left_stick_rotation = tk.StringVar(value="Rotate right 90°")
        rotation_box = ttk.Combobox(left_row, textvariable=self.left_stick_rotation,
            values=("Normal", "Rotate right 90°", "Rotate left 90°", "Rotate 180°"), state="readonly", width=18)
        rotation_box.pack(side="left", pady=(0, 6)); rotation_box.bind("<<ComboboxSelected>>", lambda _: self.set_left_stick_passthrough())
        right_row = ttk.Frame(header); right_row.pack(fill="x")
        self.right_stick_passthrough = tk.BooleanVar(value=any(item.get("id") == "right-stick-passthrough" for item in profile.get("mappings", []))
            or bool((self._aim_mapping() or {}).get("source", {}).get("stick")))
        ttk.Checkbutton(right_row, text="Xbox right stick", variable=self.right_stick_passthrough,
            command=self.set_right_stick_passthrough).pack(side="left", anchor="w", padx=(18, 0), pady=(0, 6))
        self.right_stick_controller = tk.StringVar(value="right")
        self.right_stick_source = tk.StringVar(value="Left stick")
        ttk.Label(right_row, text="Source controller:").pack(side="left", padx=(12, 4))
        source_controller = ttk.Combobox(right_row, textvariable=self.right_stick_controller,
            values=CONTROLLERS, state="readonly", width=12)
        source_controller.pack(side="left")
        source_controller.bind("<<ComboboxSelected>>", lambda _: self.set_right_stick_passthrough())
        source_stick = ttk.Combobox(right_row, textvariable=self.right_stick_source,
            values=("Left stick", "Right stick"), state="readonly", width=12)
        source_stick.pack(side="left", padx=(4, 0))
        source_stick.bind("<<ComboboxSelected>>", lambda _: self.set_right_stick_passthrough())
        ttk.Label(right_row, text="Orientation:").pack(side="left", padx=(18, 4), pady=(0, 6))
        self.right_stick_rotation = tk.StringVar(value="Rotate right 90°")
        right_rotation_box = ttk.Combobox(right_row, textvariable=self.right_stick_rotation,
            values=("Normal", "Rotate right 90°", "Rotate left 90°", "Rotate 180°"), state="readonly", width=18)
        right_rotation_box.pack(side="left", pady=(0, 6)); right_rotation_box.bind("<<ComboboxSelected>>", lambda _: self.set_right_stick_passthrough())
        dangle_header = ttk.Frame(self); dangle_header.pack(fill="x", padx=8, pady=(0, 6))
        self.dangle_enabled = tk.BooleanVar(value=False)
        ttk.Checkbutton(dangle_header, text="Right stick follows motion while a button is held", variable=self.dangle_enabled,
            command=self.toggle_dangle_stick).pack(side="left", anchor="w")
        ttk.Label(dangle_header, text="Orientation:").pack(side="left", padx=(12, 4))
        self.dangle_rotation = tk.StringVar(value="Normal")
        dangle_rotation_box = ttk.Combobox(dangle_header, textvariable=self.dangle_rotation,
            values=("Normal", "Rotate right 90°", "Rotate left 90°", "Rotate 180°"), state="readonly", width=18)
        dangle_rotation_box.pack(side="left"); dangle_rotation_box.bind("<<ComboboxSelected>>", lambda _: self.set_dangle_rotation())
        ttk.Label(dangle_header, text="Deadzone:").pack(side="left", padx=(12, 4))
        self.dangle_bias = tk.DoubleVar(value=1.8)
        dangle_bias_box = ttk.Spinbox(dangle_header, textvariable=self.dangle_bias, from_=1.0, to=4.0, increment=0.1, width=5,
            command=self.set_dangle_bias)
        dangle_bias_box.pack(side="left"); dangle_bias_box.bind("<Return>", lambda _: self.set_dangle_bias())
        dangle_bias_box.bind("<FocusOut>", lambda _: self.set_dangle_bias())
        self.dangle_status = tk.StringVar(value="Not recorded — hold a button and sweep to calibrate.")
        self.status_vars["_dangle_stick"] = self.dangle_status
        ttk.Label(dangle_header, textvariable=self.dangle_status, wraplength=420).pack(side="left", padx=(12, 12))
        dangle_button = ttk.Button(dangle_header, text="Record right-stick follow…", command=self.start_dangle_recording)
        dangle_button.pack(side="right"); self.record_buttons["_dangle_stick"] = dangle_button
        column_header = ttk.Frame(self); column_header.pack(fill="x", padx=8, pady=(0, 2))
        ttk.Label(column_header, text="Xbox input", width=23).pack(side="left"); ttk.Label(column_header, text="Recorded variants", width=50).pack(side="left")
        ttk.Label(column_header, text="Motion?", width=9).pack(side="left"); ttk.Label(column_header, text="Hustle?", width=9).pack(side="left")
        ttk.Label(column_header, text="Power?", width=9).pack(side="left")
        ttk.Label(column_header, text="Recognition rumble", width=18).pack(side="left"); ttk.Label(column_header, text="Play on", width=9).pack(side="left")
        ttk.Button(column_header, text="Haptic mixer…", command=self.open_rumble_bank).pack(side="right")
        canvas = tk.Canvas(self, highlightthickness=0); scrollbar = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        body = ttk.Frame(canvas); body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=body, anchor="nw"); canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=4); scrollbar.pack(side="right", fill="y", pady=4)
        for target, label in self.TARGETS:
            row = ttk.Frame(body); row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=23).pack(side="left")
            status = tk.StringVar(); self.status_vars[target] = status; ttk.Label(row, textvariable=status, width=50).pack(side="left")
            motion = tk.BooleanVar(value=True); self.motion_vars[target] = motion; ttk.Checkbutton(row, variable=motion).pack(side="left", padx=12)
            hustle = tk.BooleanVar(value=False); self.hustle_vars[target] = hustle
            hustle_state = "normal" if target in {"left_trigger", "right_trigger"} else "disabled"
            ttk.Checkbutton(row, variable=hustle, state=hustle_state).pack(side="left", padx=12)
            power = tk.BooleanVar(value=False); self.power_vars[target] = power
            power_state = "normal" if target in {key for key, _ in self.TARGETS[:15]} else "disabled"
            ttk.Checkbutton(row, variable=power, state=power_state).pack(side="left", padx=12)
            feedback = tk.StringVar(value="none"); self.feedback_vars[target] = feedback
            box = ttk.Combobox(row, textvariable=feedback, state="readonly", width=16); box.pack(side="left", padx=(0, 8)); box.bind("<<ComboboxSelected>>", lambda _, t=target: self.set_feedback(t)); self.feedback_boxes[target] = box
            side = tk.StringVar(value="both"); self.feedback_side_vars[target] = side
            SidePicker(row, side, width=16).pack(side="left", padx=(0, 8))
            button = ttk.Button(row, text="Record variant", command=lambda t=target: self.start_recording(t)); button.pack(side="left", padx=4); self.record_buttons[target] = button
            ttk.Button(row, text="Variants…", command=lambda t=target: self.manage_variants(t)).pack(side="left", padx=2)
        self.refresh()

    @staticmethod
    def _seed_default_effects(profile: dict) -> None:
        # A profile switch clears and repopulates the same profile dict without rebuilding this
        # widget, so a freshly created/loaded profile lacking a rumble bank needs reseeding here too,
        # not just once at construction — otherwise its "Recognition rumble" dropdown offers only "none".
        seed_effects(profile, RumbleBankDialog.DEFAULTS)

    def refresh(self) -> None:
        self._seed_default_effects(self.profile)
        passthrough = next((item for item in self.profile.get("mappings", []) if item.get("id") == "left-stick-passthrough"), None)
        self.left_stick_passthrough.set(bool(passthrough and passthrough.get("enabled", True)))
        self.left_stick_controller.set((passthrough or {}).get("source", {}).get("controller", "left"))
        self.left_stick_source.set("Right stick" if (passthrough or {}).get("source", {}).get("stick", "left") == "right" else "Left stick")
        rotations = {"normal": "Normal", "clockwise": "Rotate right 90°", "counterclockwise": "Rotate left 90°", "180": "Rotate 180°"}
        self.left_stick_rotation.set(rotations.get((passthrough or {}).get("source", {}).get("rotation", "clockwise"), "Rotate right 90°"))
        aim = self._aim_mapping()
        if aim:
            # A gyro_aim mapping owns the Xbox right stick: the checkbox shows/edits *its* physical stick instead.
            stick = aim.get("source", {}).get("stick") or {}
            self.right_stick_passthrough.set(bool(stick))
            self.right_stick_controller.set(stick.get("controller", "right"))
            self.right_stick_source.set("Right stick" if stick.get("stick", "left") == "right" else "Left stick")
            self.right_stick_rotation.set(rotations.get(stick.get("rotation", "normal"), "Normal"))
        else:
            right_passthrough = next((item for item in self.profile.get("mappings", []) if item.get("id") == "right-stick-passthrough"), None)
            self.right_stick_passthrough.set(bool(right_passthrough and right_passthrough.get("enabled", True)))
            self.right_stick_controller.set((right_passthrough or {}).get("source", {}).get("controller", "right"))
            self.right_stick_source.set("Right stick" if (right_passthrough or {}).get("source", {}).get("stick", "left") == "right" else "Left stick")
            self.right_stick_rotation.set(rotations.get((right_passthrough or {}).get("source", {}).get("rotation", "clockwise"), "Rotate right 90°"))
        dangle = next((item for item in self.profile.get("mappings", []) if item.get("id") == "right-stick-follow"), None)
        self.dangle_enabled.set(bool(dangle and dangle.get("enabled", True)))
        self.dangle_rotation.set(rotations.get((dangle or {}).get("source", {}).get("rotation", "normal"), "Normal"))
        self.dangle_bias.set((dangle or {}).get("source", {}).get("neutral_bias", 1.8))
        if dangle:
            source = dangle.get("source", {}); gate = source.get("gate", {}); poses = source.get("poses", {})
            self.dangle_status.set(f"Calibrated: {source.get('controller', '?')} orientation "
                f"{len(poses)} poses (axes {str(source.get('axes', '?'))}) while holding {gate.get('button', '?')} on {gate.get('controller', '?')}")
        effects = ("none",) + tuple(effect.get("id") for effect in self.profile.get("rumble_effects", []) if effect.get("id"))
        for box in self.feedback_boxes.values(): box.configure(values=effects)
        gestures = {}
        for gesture in self.profile.get("gestures", []):
            if gesture.get("xbox_target"): gestures.setdefault(gesture["xbox_target"], []).append(gesture)
        for target, _ in self.TARGETS:
            variants = gestures.get(target, [])
            hustle_mapping = next((item for item in self.profile.get("mappings", []) if item.get("id") == f"{target}-hustle-ramp"), None)
            if target in self.hustle_vars: self.hustle_vars[target].set(bool(hustle_mapping))
            if target in self.power_vars: self.power_vars[target].set(any(item.get("power_shot") for item in variants))
            if variants:
                gesture = variants[-1]
                stages = len(gesture.get("stages", [])); motion = bool(gesture.get("capture_motion", False)); self.motion_vars[target].set(motion)
                self.feedback_vars[target].set(gesture.get("feedback_effect", "none") if gesture.get("feedback_effect", "none") in effects else "none")
                self.feedback_side_vars[target].set(gesture.get("feedback_side", "both"))
                names = ", ".join(item.get("variant_name", "Variant") for item in variants[:3]); suffix = "…" if len(variants) > 3 else ""
                self.status_vars[target].set(f"{len(variants)} variant(s): {names}{suffix}")
            elif hustle_mapping:
                source = hustle_mapping.get("source", {}); gate = source.get("gate", {})
                self.status_vars[target].set(f"Hustle ramp: {source.get('controller', '?')} gyro {str(source.get('axis', '?')).upper()} "
                    f"{source.get('floor', 0):.0f}→{source.get('peak', 0):.0f} °/s while {gate.get('controller', '?')} held")
            else: self.status_vars[target].set("Not assigned")

    def start_recording(self, target: str) -> None:
        self._hustle = {"target": target, "stage": 1} if self.hustle_vars.get(target) and self.hustle_vars[target].get() else None
        self._power = {"target": target, "stage": 1} if not self._hustle and self.power_vars.get(target) and self.power_vars[target].get() else None
        self.countdown(target)

    def toggle_dangle_stick(self) -> None:
        mapping = next((item for item in self.profile.get("mappings", []) if item.get("id") == "right-stick-follow"), None)
        if not mapping:
            if self.dangle_enabled.get():
                self.dangle_enabled.set(False); self.dangle_status.set("Record a calibration first before enabling.")
            return
        mapping["enabled"] = self.dangle_enabled.get()
        self.changed()

    def set_dangle_rotation(self) -> None:
        rotation_key = {"Normal": "normal", "Rotate right 90°": "clockwise", "Rotate left 90°": "counterclockwise",
            "Rotate 180°": "180"}.get(self.dangle_rotation.get(), "normal")
        mapping = next((item for item in self.profile.get("mappings", []) if item.get("id") == "right-stick-follow"), None)
        if mapping: mapping["source"]["rotation"] = rotation_key
        self.changed()

    def set_dangle_bias(self) -> None:
        try: bias = max(1.0, min(4.0, float(self.dangle_bias.get())))
        except (tk.TclError, ValueError): return
        self.dangle_bias.set(bias)
        mapping = next((item for item in self.profile.get("mappings", []) if item.get("id") == "right-stick-follow"), None)
        if mapping: mapping["source"]["neutral_bias"] = bias
        self.changed()

    # Order the pose capture stages step through. "neutral" establishes the rest-position baseline every
    # other pose is measured relative to; the rest are the eight directions a dangle stick needs. Plain
    # "up" is deliberately omitted — that's shooting, already covered elsewhere in a hockey profile.
    DANGLE_STAGE_NAMES = ("neutral", "left", "right", "up_left", "up_right", "down", "down_left", "down_right")
    DANGLE_STAGE_LABELS = {"neutral": "keep the controller in its natural resting position (don't tilt)",
        "left": "tilt LEFT and hold", "right": "tilt RIGHT and hold", "up_left": "tilt UP-LEFT and hold",
        "up_right": "tilt UP-RIGHT and hold", "down": "tilt DOWN (slapshot wind-up) and hold",
        "down_left": "tilt DOWN-LEFT and hold", "down_right": "tilt DOWN-RIGHT and hold"}

    def start_dangle_recording(self) -> None:
        self._dangle = {"stage": 1, "captures": {}}
        self.countdown("_dangle_stick")

    def countdown(self, target: str, count: int = 3) -> None:
        if count == 3:
            for button in self.record_buttons.values(): button.configure(state="disabled")
        hustle_stage = self._hustle["stage"] if self._hustle and self._hustle["target"] == target else None
        power_stage = self._power["stage"] if self._power and self._power["target"] == target else None
        dangle_stage = self._dangle["stage"] if self._dangle and target == "_dangle_stick" else None
        if count:
            if hustle_stage: label = f"Get ready for {'MIN' if hustle_stage == 1 else 'MAX'} hustle… {count}"
            elif power_stage: label = f"Get ready for a {'SOFT' if power_stage == 1 else 'HARD'} kick… {count}"
            elif dangle_stage:
                name = self.DANGLE_STAGE_NAMES[dangle_stage - 1]
                label = f"Pose {dangle_stage}/{len(self.DANGLE_STAGE_NAMES)} — get ready to {self.DANGLE_STAGE_LABELS[name]}… {count}"
            else: label = f"Get ready… {count}"
            self.status_vars[target].set(label); self.after(700, lambda: self.countdown(target, count - 1)); return
        if hustle_stage:
            effort = "hold your sprint control and jog at a normal pace" if hustle_stage == 1 else "hold your sprint control and go all-out"
            self.status_vars[target].set(f"RECORDING {'MIN' if hustle_stage == 1 else 'MAX'} HUSTLE — {effort}")
            try: self.begin_capture(True, lambda samples, t=target: self._hustle_captured(t, samples))
            except Exception as exc:
                self.status_vars[target].set(str(exc)); self._hustle = None; self._enable_buttons()
            return
        if power_stage:
            effort = "press Shoot and kick softly" if power_stage == 1 else "press Shoot and kick as hard as you can"
            self.status_vars[target].set(f"RECORDING {'SOFT' if power_stage == 1 else 'HARD'} KICK — {effort}")
            try: self.begin_capture(True, lambda samples, t=target: self._power_captured(t, samples))
            except Exception as exc:
                self.status_vars[target].set(str(exc)); self._power = None; self._enable_buttons()
            return
        if dangle_stage:
            name = self.DANGLE_STAGE_NAMES[dangle_stage - 1]
            self.status_vars[target].set(f"RECORDING POSE {dangle_stage}/{len(self.DANGLE_STAGE_NAMES)} — "
                f"hold your dangle button and {self.DANGLE_STAGE_LABELS[name]}")
            try: self.begin_capture(True, self._dangle_captured)
            except Exception as exc:
                self.status_vars[target].set(str(exc)); self._dangle = None; self._enable_buttons()
            return
        self.status_vars[target].set("RECORDING — perform the macro for 4 seconds")
        try: self.begin_capture(self.motion_vars[target].get(), lambda samples, t=target: self.complete(t, samples))
        except Exception as exc:
            self.status_vars[target].set(str(exc)); self._enable_buttons()

    def _hustle_captured(self, target: str, samples: list) -> None:
        if self._hustle["stage"] == 1:
            self._hustle["min_samples"] = samples; self._hustle["stage"] = 2
            self.after(500, lambda: self.countdown(target))
        else:
            min_samples, self._hustle = self._hustle["min_samples"], None
            self._complete_hustle(target, min_samples, samples)

    def _power_captured(self, target: str, samples: list) -> None:
        if self._power["stage"] == 1:
            self._power["soft_samples"] = samples; self._power["stage"] = 2
            self.after(500, lambda: self.countdown(target))
        else:
            soft_samples, self._power = self._power["soft_samples"], None
            self._complete_power(target, soft_samples, samples)

    def _dangle_captured(self, samples: list) -> None:
        name = self.DANGLE_STAGE_NAMES[self._dangle["stage"] - 1]
        self._dangle["captures"][name] = samples
        if self._dangle["stage"] < len(self.DANGLE_STAGE_NAMES):
            self._dangle["stage"] += 1
            self.after(500, lambda: self.countdown("_dangle_stick"))
        else:
            captures, self._dangle = self._dangle["captures"], None
            self._complete_dangle(captures)

    def _complete_power(self, target: str, soft_samples: list, hard_samples: list) -> None:
        try:
            press_stages = self._button_stages(soft_samples)
            if not press_stages: raise ValueError("no button press was detected in the soft-kick recording")
            press_condition = press_stages[0]["conditions"][0]
            press_hand = press_condition["controller"]
            peak = self._dominant_gyro(hard_samples, exclude=press_hand, baseline=soft_samples)
            if not peak: raise ValueError("no leg motion was detected during the hard-kick recording")
            kick_hand, axis, peak_amplitude = peak
            floor_amplitude = max((abs(sample.gyro_dps.axis(axis)) for sample in soft_samples
                if sample.connected and sample.hand.value == kick_hand), default=0.0)
            if peak_amplitude <= floor_amplitude + 5:
                raise ValueError("hard kick wasn't clearly bigger than the soft kick — try a gentler soft kick and a harder hard kick")
            hard_values = [sample for sample in hard_samples if sample.connected and sample.hand.value == kick_hand]
            signed_extreme = max((sample.gyro_dps.axis(axis) for sample in hard_values), key=abs)
            fire_key = "min" if signed_extreme > 0 else "max"
            fire_threshold = round((floor_amplitude * .6) * (1 if signed_extreme > 0 else -1), 2)
            # A shared, replaced-in-place macro (same output steps for every power-shot variant on this
            # target) but a uniquely-id'd gesture per recording — matching how normal variants accumulate
            # instead of each new attempt silently erasing the last one.
            stamp = int(time() * 1000); macro_id = f"xbox-{target}-power-output"; gesture_id = f"{target}-power-shot-{stamp}"
            motion_condition = {"controller": kick_hand, "field": "gyro_dps", "axis": axis, fire_key: fire_threshold,
                "power_floor": round(floor_amplitude, 2), "power_peak": round(peak_amplitude, 2)}
            stages = [{"name": "press", "conditions": [press_condition]},
                {"name": "kick", "conditions": [motion_condition], "timeout_ms": 1200}]
            macro = {"id": macro_id, "steps": [{"type": "button_press", "button": target},
                {"type": "button_release", "button": target, "power_delay_ms": {"min": 90, "max": 450}}]}
            macros = self.profile.setdefault("macros", []); macros[:] = [item for item in macros if item.get("id") != macro_id]; macros.append(macro)
            existing_names = {item.get("variant_name") for item in self.profile.get("gestures", []) if item.get("xbox_target") == target}
            suggested = "Power shot" if "Power shot" not in existing_names else f"Power shot {len(existing_names) + 1}"
            variant_name = simpledialog.askstring("Name this variant", "Variant name:", initialvalue=suggested, parent=self) or suggested
            gestures = self.profile.setdefault("gestures", [])
            gestures.append({"id": gesture_id, "type": "staged", "enabled": True, "cooldown_ms": 250, "macro": macro_id,
                "xbox_target": target, "variant_name": variant_name, "capture_motion": True, "power_shot": True,
                "feedback_effect": self.feedback_vars[target].get(), "feedback_side": self.feedback_side_vars[target].get(),
                "stages": stages})
            self.changed(); self.refresh()
        except ValueError as exc:
            self.status_vars[target].set(f"Rejected: {exc}")
        finally:
            self._enable_buttons()

    def _complete_hustle(self, target: str, min_samples: list, max_samples: list) -> None:
        try:
            gate = self._detect_trigger_gate(min_samples + max_samples)
            if not gate: raise ValueError("no controller trigger was held throughout both recordings")
            gate_hand, gate_field = gate
            peak = self._dominant_gyro(max_samples, exclude=gate_hand, baseline=min_samples)
            if not peak: raise ValueError("no leg motion was detected during the max-hustle recording")
            hustle_hand, axis, peak_amplitude = peak
            floor_amplitude = max((abs(sample.gyro_dps.axis(axis)) for sample in min_samples
                if sample.connected and sample.hand.value == hustle_hand), default=0.0)
            if peak_amplitude <= floor_amplitude + 5:
                raise ValueError("max hustle wasn't clearly bigger than min hustle — record a slower min and a faster max")
            mapping_id = f"{target}-hustle-ramp"
            mapping = {"id": mapping_id, "enabled": True, "layer": "default",
                "source": {"type": "gyro_analog", "controller": hustle_hand, "field": "gyro_dps", "axis": axis,
                    "floor": round(floor_amplitude, 2), "peak": round(peak_amplitude, 2), "base": 0.5, "max": 1.0,
                    "gate": {"controller": gate_hand, "field": gate_field, "min": 0.2}},
                "output": {"control": target}}
            mappings = self.profile.setdefault("mappings", [])
            mappings[:] = [item for item in mappings if item.get("id") != mapping_id]
            mappings.append(mapping)
            self.changed(); self.refresh()
        except ValueError as exc:
            self.status_vars[target].set(f"Rejected: {exc}")
        finally:
            self._enable_buttons()

    def _complete_dangle(self, captures: dict) -> None:
        try:
            all_samples = [sample for stage_samples in captures.values() for sample in stage_samples]
            gate = self._detect_button_gate(all_samples)
            if not gate: raise ValueError("no held button was detected throughout the poses")
            gate_hand, gate_button = gate
            medians = {}
            for name in self.DANGLE_STAGE_NAMES:
                values = [sample for sample in captures[name] if sample.connected and sample.hand.value == gate_hand]
                if len(values) < 5: raise ValueError(f"not enough samples during the '{name.replace('_', ' ')}' pose")
                medians[name] = {axis: median(sample.orientation_deg.axis(axis) for sample in values) for axis in "xyz"}
            neutral = medians["neutral"]
            directions = self.DANGLE_STAGE_NAMES[1:]
            # Pick whichever 2 raw orientation axes actually separate the 7 poses from each other and
            # from neutral — a "pose closest to" classifier only works on the axes that vary meaningfully.
            spreads = {axis: max(medians[n][axis] - neutral[axis] for n in directions) -
                min(medians[n][axis] - neutral[axis] for n in directions) for axis in "xyz"}
            axis_h, axis_v = sorted(spreads, key=lambda axis: spreads[axis], reverse=True)[:2]
            if spreads[axis_h] < 15 or spreads[axis_v] < 15:
                raise ValueError("poses weren't clearly distinct enough — try bigger, more separated tilts")
            poses = {name: [round(medians[name][axis_h] - neutral[axis_h], 2), round(medians[name][axis_v] - neutral[axis_v], 2)]
                for name in directions}
            mapping = {"id": "right-stick-follow", "enabled": True, "layer": "default",
                "source": {"type": "pose_stick", "controller": gate_hand, "field": "orientation_deg",
                    "axes": [axis_h, axis_v], "poses": poses, "gate": {"controller": gate_hand, "button": gate_button}},
                "output": {"control": "right_stick"}}
            mappings = self.profile.setdefault("mappings", [])
            mappings[:] = [item for item in mappings if item.get("id") != "right-stick-follow"]
            mappings.append(mapping)
            self.dangle_enabled.set(True)
            self.set_dangle_rotation()  # re-apply whatever orientation/deadzone was already selected before recording
            self.set_dangle_bias()      # (both also call changed())
            self.refresh()
        except ValueError as exc:
            self.dangle_status.set(f"Rejected: {exc}")
        finally:
            self._enable_buttons()

    @staticmethod
    def _detect_button_gate(samples: list) -> tuple[str, str] | None:
        # Mirrors _detect_trigger_gate but for a plain held button rather than an analog trigger —
        # the dangle-stick mechanic is gated by holding e.g. SL on the same hand doing the posing.
        for hand in {sample.hand for sample in samples if sample.connected}:
            values = [sample for sample in samples if sample.connected and sample.hand == hand]
            if len(values) < 10: continue
            candidates: set[str] = set()
            for sample in values: candidates |= sample.buttons
            for button in candidates:
                if button == "dpad_down": continue
                held = sum(1 for sample in values if button in sample.buttons)
                if held / len(values) >= .75: return hand.value, button
        return None

    @staticmethod
    def _detect_trigger_gate(samples: list) -> tuple[str, str] | None:
        # A trigger held above half-travel for most (not literally every sample) of the capture is the
        # sprint gate; requiring 100% used to fail almost any real recording, since reaction time at the
        # start of the countdown-triggered capture reliably means a few early samples read low.
        for hand in {sample.hand for sample in samples if sample.connected}:
            values = [sample for sample in samples if sample.connected and sample.hand == hand]
            if len(values) < 10: continue
            for field in ("trigger_left", "trigger_right"):
                held = sum(1 for sample in values if getattr(sample, field) > .5)
                if held / len(values) >= .75: return hand.value, field
        return None

    @staticmethod
    def _dominant_gyro(samples: list, exclude: str, baseline: list | None = None) -> tuple[str, str, float] | None:
        hands = {sample.hand for sample in samples if sample.connected and sample.hand.value != exclude}
        # Prefer a leg slot when one is connected — this mechanic is specifically about leg hustle,
        # so hand/arm swing picked up on the same recording shouldn't outrank it just by being bigger.
        legs = {hand for hand in hands if hand.value in {"left_leg", "right_leg"}}
        best = None
        for hand in legs or hands:
            values = [sample for sample in samples if sample.connected and sample.hand == hand]
            if len(values) < 10: continue
            rest = [sample for sample in baseline if sample.connected and sample.hand == hand] if baseline else []
            for axis in "xyz":
                amplitude = max(abs(sample.gyro_dps.axis(axis)) for sample in values)
                # Rank by how much bigger this take is than the *same limb's* baseline reading, not raw
                # amplitude alone. With two legs connected, a planting/balancing leg can spike higher than
                # the actual kicking leg while barely differing from its own baseline — picking on raw
                # amplitude let that leg win purely on incidental motion instead of the intended one.
                idle = max((abs(sample.gyro_dps.axis(axis)) for sample in rest), default=0.0)
                score = amplitude - idle
                if best is None or score > best[3]: best = (hand.value, axis, amplitude, score)
        return best[:3] if best else None

    def complete(self, target: str, samples: list) -> None:
        try:
            raw_samples = samples
            active_duration_ms = None
            if self.motion_vars[target].get():
                samples, active_duration_ms = self._trim_motion_deadspace(samples)
            stages = self._button_stages(samples)
            had_button_stage = bool(stages)
            hold_until_release = None
            if self.motion_vars[target].get():
                present = {sample.hand.value for sample in samples if sample.connected}
                if not present: raise ValueError("no motion-capable controller was connected during capture")
                conditions, _ = MotionRecorderDialog._analyze(samples, present)
                # A button pressed earlier in the recording must still be held during the swing itself,
                # or a stray later swing (button long released) would fire the action.
                held_throughout = self._buttons_held_throughout(samples)
                for condition in conditions:
                    held = held_throughout.get(condition.get("controller"))
                    if held: condition["buttons_held"] = sorted(held)
                motion_stage = {"name": "recorded motion", "conditions": conditions}
                if stages: motion_stage["timeout_ms"] = max(400, round((active_duration_ms or 1500) * 2))
                stages.append(motion_stage)
                # No button at all — the swing itself is the only gate. gyro_dps (the trigger condition)
                # is an angular *rate*, so it can't double as a "still held" check: it goes back near zero
                # the instant the swing stops, even while the pose is held. Derive a real hold condition
                # from orientation (a position) instead, off the settled tail of the untrimmed capture.
                if not had_button_stage and VariantManagerDialog._supports_hold(target):
                    hold_until_release = self._derive_orientation_hold(raw_samples, conditions)
            if not stages: raise ValueError("no buttons or motion were captured before the stop taps")
            if not hold_until_release and VariantManagerDialog._supports_hold(target):
                # Default to "hold until release" on the first recorded Joy-Con button — the same choice the
                # variant dialog pre-selects — rather than a timed pulse; uncheck it there to go back to timed.
                candidates = VariantManagerDialog._button_candidates({"stages": stages})
                if candidates: hold_until_release = {"controller": candidates[0][0], "button": candidates[0][1]}
            stamp = int(time() * 1000); macro_id = f"xbox-{target}-output"; gesture_id = f"xbox-{target}-recording-{stamp}"
            present = sorted({sample.hand.value for sample in samples if sample.connected})
            suggested = " + ".join(hand.replace("_", " ").title() for hand in present) if present else "Variant"
            existing_names = {item.get("variant_name") for item in self.profile.get("gestures", []) if item.get("xbox_target") == target}
            if suggested in existing_names: suggested = f"{suggested} {len(existing_names) + 1}"
            variant_name = simpledialog.askstring("Name this variant", "Variant name:", initialvalue=suggested, parent=self) or suggested
            macro = {"id": macro_id, "steps": self._output_steps(target)}
            macros = self.profile.setdefault("macros", []); macros[:] = [item for item in macros if item.get("id") != macro_id]; macros.append(macro)
            gestures = self.profile.setdefault("gestures", [])
            gesture = {"id": gesture_id, "type": "staged", "enabled": True, "cooldown_ms": 250, "macro": macro_id,
                "xbox_target": target, "variant_name": variant_name, "capture_motion": self.motion_vars[target].get(), "feedback_effect": self.feedback_vars[target].get(),
                "feedback_side": self.feedback_side_vars[target].get(), "stages": stages}
            if hold_until_release: gesture["hold_until_release"] = hold_until_release
            gestures.append(gesture)
            self.changed(); self.refresh()
        except ValueError as exc: self.status_vars[target].set(f"Rejected: {exc}")
        finally: self._enable_buttons()

    @staticmethod
    def _derive_orientation_hold(raw_samples: list, conditions: list[dict]) -> list[dict] | None:
        if not raw_samples: return None
        tail_start_ns = raw_samples[-1].timestamp_ns - 800_000_000
        hold = []
        for condition in conditions:
            controller, axis = condition.get("controller"), condition.get("axis", "x")
            tail = [s for s in raw_samples if s.connected and s.hand.value == controller and s.timestamp_ns >= tail_start_ns]
            if len(tail) < 5: continue
            settled = median(s.orientation_deg.axis(axis) for s in tail)
            if abs(settled) < 5: continue  # too close to neutral in the tail to reliably tell "still held" apart
            gate = {"controller": controller, "field": "orientation_deg", "axis": axis}
            gate["min" if settled > 0 else "max"] = round(settled * .45, 2)
            hold.append(gate)
        return hold or None

    @staticmethod
    def _button_stages(samples: list) -> list[dict]:
        previous, stages, last_press_ns = {}, [], None
        for sample in samples:
            old = previous.get(sample.hand, frozenset()); pressed = sample.buttons - old; previous[sample.hand] = sample.buttons
            for button in sorted(pressed):
                if button == "dpad_down": continue
                condition = {"controller": sample.hand.value, "button_pressed": button}
                held = sorted(sample.buttons - {button})
                if held: condition["buttons_held"] = held
                stage = {"name": f"press {button}", "conditions": [condition]}
                if last_press_ns is not None:
                    stage["timeout_ms"] = max(150, round((sample.timestamp_ns - last_press_ns) / 1_000_000 * 1.75))
                stages.append(stage); last_press_ns = sample.timestamp_ns
        return stages

    @staticmethod
    def _buttons_held_throughout(samples: list) -> dict[str, set[str]]:
        held: dict[str, frozenset[str]] = {}
        started: set[str] = set()
        for sample in samples:
            if not sample.connected: continue
            key = sample.hand.value
            if key not in started:
                # Recording starts on the countdown, before the player has pressed anything, so the
                # leading frames always read no-buttons — intersecting from sample 0 zeroed this out on
                # nearly every real capture. Wait for the first press on this hand before intersecting.
                if not sample.buttons: continue
                started.add(key)
            held[key] = sample.buttons if key not in held else held[key] & sample.buttons
        return {hand: buttons for hand, buttons in held.items() if buttons}

    @staticmethod
    def _trim_motion_deadspace(samples: list) -> tuple[list, int]:
        live = [sample for sample in samples if sample.connected]
        if len(live) < 20: raise ValueError("not enough live sensor samples")
        start_ns = live[0].timestamp_ns; baseline_end = start_ns + 250_000_000
        baseline = [sample for sample in live if sample.timestamp_ns <= baseline_end] or live[:max(8, len(live) // 12)]
        hands = {sample.hand for sample in live}; centers = {}
        for hand in hands:
            own = [sample for sample in baseline if sample.hand == hand]
            if not own: continue
            centers[hand] = (median(sample.gyro_dps.x for sample in own), median(sample.gyro_dps.y for sample in own),
                median(sample.gyro_dps.z for sample in own), median((sample.acceleration_g.x ** 2 + sample.acceleration_g.y ** 2 + sample.acceleration_g.z ** 2) ** .5 for sample in own))
        active_indices = []
        previous_buttons = {}
        for index, sample in enumerate(live):
            center = centers.get(sample.hand, (0, 0, 0, 1)); gyro_delta = max(abs(sample.gyro_dps.x - center[0]), abs(sample.gyro_dps.y - center[1]), abs(sample.gyro_dps.z - center[2]))
            accel_magnitude = (sample.acceleration_g.x ** 2 + sample.acceleration_g.y ** 2 + sample.acceleration_g.z ** 2) ** .5
            button_edge = sample.buttons != previous_buttons.get(sample.hand, sample.buttons); previous_buttons[sample.hand] = sample.buttons
            if gyro_delta >= 25 or abs(accel_magnitude - center[3]) >= .12 or button_edge: active_indices.append(index)
        if not active_indices: raise ValueError("no active motion found within the 4-second timeout")
        first_ns, last_ns = live[active_indices[0]].timestamp_ns, live[active_indices[-1]].timestamp_ns
        padded_start, padded_end = first_ns - 120_000_000, last_ns + 120_000_000
        trimmed = [sample for sample in live if padded_start <= sample.timestamp_ns <= padded_end]
        return trimmed, max(1, round((last_ns - first_ns) / 1_000_000))

    @staticmethod
    def _output_steps(target: str) -> list[dict]:
        if target in {key for key, _ in XboxInputSurface.TARGETS[:15]}:
            return [{"type": "button_press", "button": target}, {"type": "button_release", "button": target, "delay_ms": 100}]
        if target in {"left_trigger", "right_trigger"}:
            return [{"type": target, "value": 1}, {"type": target, "value": 0, "delay_ms": 100}]
        if target.endswith("_hold"):
            button = target.removesuffix("_hold"); return [{"type": "button_press", "button": button}, {"type": "button_release", "button": button, "delay_ms": 500}]
        if target.endswith("_double"):
            button = target.removesuffix("_double"); return [{"type": "button_press", "button": button}, {"type": "button_release", "button": button, "delay_ms": 55},
                {"type": "button_press", "button": button, "delay_ms": 65}, {"type": "button_release", "button": button, "delay_ms": 55}]
        combo_parts = target.split("_")
        if len(combo_parts) == 2 and combo_parts[0] in {"lt", "rt", "lb", "rb"} and combo_parts[1] in {"a", "b", "x", "y", "lt", "rt"}:
            steps = []
            for part in combo_parts:
                if part in {"lt", "rt"}: steps.append({"type": "left_trigger" if part == "lt" else "right_trigger", "value": 1})
                else: steps.append({"type": "button_press", "button": part})
            for part in reversed(combo_parts):
                if part in {"lt", "rt"}: steps.append({"type": "left_trigger" if part == "lt" else "right_trigger", "value": 0, "delay_ms": 100 if len(steps) == 2 else 0})
                else: steps.append({"type": "button_release", "button": part, "delay_ms": 100 if len(steps) == 2 else 0})
            return steps
        if target == "right_stick_down_up": return [{"type": "right_stick", "x": 0, "y": -1}, {"type": "right_stick", "x": 0, "y": 1, "delay_ms": 180}, {"type": "right_stick", "x": 0, "y": 0, "delay_ms": 100}]
        if target == "right_stick_left_right": return [{"type": "right_stick", "x": -1, "y": 0}, {"type": "right_stick", "x": 1, "y": 0, "delay_ms": 100}, {"type": "right_stick", "x": 0, "y": 0, "delay_ms": 80}]
        if target in {"right_stick_clockwise", "right_stick_counterclockwise"}:
            points = [(0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1)]
            if target.endswith("counterclockwise"): points = [points[0], *reversed(points[1:])]
            return [{"type": "right_stick", "x": x, "y": y, "delay_ms": 0 if index == 0 else 35} for index, (x, y) in enumerate(points)] + [{"type": "right_stick", "x": 0, "y": 0, "delay_ms": 35}]
        diagonal = {"up_left": (-.707, .707), "up_right": (.707, .707), "down_left": (-.707, -.707), "down_right": (.707, -.707)}
        for suffix, vector in diagonal.items():
            if target.endswith(suffix):
                control = target[:-(len(suffix) + 1)]; x, y = vector
                return [{"type": control, "x": x, "y": y}, {"type": control, "x": 0, "y": 0, "delay_ms": 100}]
        control, direction = target.rsplit("_", 1); vectors = {"up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0)}
        x, y = vectors[direction]; return [{"type": control, "x": x, "y": y}, {"type": control, "x": 0, "y": 0, "delay_ms": 100}]

    def _enable_buttons(self) -> None:
        for button in self.record_buttons.values(): button.configure(state="normal")

    def open_rumble_bank(self) -> None:
        RumbleBankDialog(self, self.profile, lambda: (self.changed(), self.refresh()), self.test_effect)

    def set_feedback(self, target: str) -> None:
        pass  # These controls define the next recorded variant; existing variants are edited in Variants.

    def set_left_stick_passthrough(self) -> None:
        mappings = self.profile.setdefault("mappings", []); mappings[:] = [item for item in mappings if item.get("id") != "left-stick-passthrough"]
        rotations = {"Normal": "normal", "Rotate right 90°": "clockwise", "Rotate left 90°": "counterclockwise", "Rotate 180°": "180"}
        if self.left_stick_passthrough.get(): mappings.append({"id": "left-stick-passthrough", "enabled": True, "layer": "default",
            "source": {"type": "stick", "controller": self.left_stick_controller.get(),
                "stick": "right" if self.left_stick_source.get() == "Right stick" else "left", "rotation": rotations.get(self.left_stick_rotation.get(), "clockwise"), "deadzone": .10},
            "output": {"control": "left_stick"}})
        self.changed()

    def _aim_mapping(self) -> dict | None:
        return next((m for m in self.profile.get("mappings", []) if m.get("source", {}).get("type") == "gyro_aim"), None)

    def set_right_stick_passthrough(self) -> None:
        mappings = self.profile.setdefault("mappings", []); mappings[:] = [item for item in mappings if item.get("id") != "right-stick-passthrough"]
        rotations = {"Normal": "normal", "Rotate right 90°": "clockwise", "Rotate left 90°": "counterclockwise", "Rotate 180°": "180"}
        aim = self._aim_mapping()
        if aim:
            # Never add a second right-stick mapping next to gyro_aim: it would overwrite the aim every tick.
            # The physical stick becomes (or stops being) gyro_aim's own stick, which adds to the gyro.
            source = aim.setdefault("source", {})
            if self.right_stick_passthrough.get():
                source["stick"] = {"controller": self.right_stick_controller.get(),
                    "stick": "right" if self.right_stick_source.get() == "Right stick" else "left",
                    "rotation": rotations.get(self.right_stick_rotation.get(), "normal"),
                    "deadzone": (source.get("stick") or {}).get("deadzone", .12)}
            else:
                source.pop("stick", None)
            self.changed(); return
        if self.right_stick_passthrough.get(): mappings.append({"id": "right-stick-passthrough", "enabled": True, "layer": "default",
            "source": {"type": "stick", "controller": self.right_stick_controller.get(),
                "stick": "right" if self.right_stick_source.get() == "Right stick" else "left", "rotation": rotations.get(self.right_stick_rotation.get(), "clockwise"), "deadzone": .10},
            "output": {"control": "right_stick"}})
        self.changed()

    def manage_variants(self, target: str) -> None:
        VariantManagerDialog(self, self.profile, target, lambda: (self.changed(), self.refresh()), self.test_effect)


class VariantManagerDialog(tk.Toplevel):
    def __init__(self, parent, profile: dict, target: str, changed: Callable, test_effect: Callable) -> None:
        super().__init__(parent); self.title(f"{target.replace('_', ' ').title()} variants"); self.geometry("760x450"); self.transient(parent); self.grab_set()
        self.profile, self.target, self.changed, self.test_effect = profile, target, changed, test_effect
        self.tree = ttk.Treeview(self, columns=("name", "trigger", "hold", "effect", "side", "enabled"), show="headings", height=8)
        for key, title, width in (("name", "Variant", 140), ("trigger", "Recorded trigger", 170), ("hold", "Hold until release", 140), ("effect", "Rumble", 105), ("side", "Plays on", 65), ("enabled", "On", 35)):
            self.tree.heading(key, text=title); self.tree.column(key, width=width, anchor="w")
        self.tree.pack(fill="x", padx=12, pady=12); self.tree.bind("<<TreeviewSelect>>", lambda _: self.load())
        form = ttk.Frame(self); form.pack(fill="x", padx=12)
        self.name, self.effect, self.side, self.enabled = tk.StringVar(), tk.StringVar(), tk.StringVar(), tk.BooleanVar()
        self.hold_enabled, self.hold_source = tk.BooleanVar(), tk.StringVar()
        ttk.Label(form, text="Name").grid(row=0, column=0, sticky="w"); ttk.Entry(form, textvariable=self.name).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Label(form, text="Rumble").grid(row=0, column=2, sticky="w"); self.effect_box = ttk.Combobox(form, textvariable=self.effect, state="readonly"); self.effect_box.grid(row=0, column=3, sticky="ew", padx=6)
        ttk.Label(form, text="Play on").grid(row=1, column=0, sticky="w", pady=8); SidePicker(form, self.side, width=20).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Checkbutton(form, text="Enabled", variable=self.enabled).grid(row=1, column=2, sticky="w"); form.columnconfigure(1, weight=1); form.columnconfigure(3, weight=1)
        ttk.Checkbutton(form, text="Hold Xbox action until this Joy-Con button is released", variable=self.hold_enabled).grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 2))
        self.hold_box = ttk.Combobox(form, textvariable=self.hold_source, state="readonly", width=28); self.hold_box.grid(row=2, column=3, sticky="ew", padx=6, pady=(8, 2))
        controls = ttk.Frame(self); controls.pack(fill="x", padx=12, pady=14)
        ttk.Button(controls, text="Delete variant", command=self.delete).pack(side="left"); ttk.Button(controls, text="Test rumble", command=self.test).pack(side="left", padx=6)
        ttk.Button(controls, text="Save changes", command=self.save).pack(side="right"); ttk.Button(controls, text="Close", command=self.destroy).pack(side="right", padx=6)
        self.refresh()

    def variants(self): return [item for item in self.profile.get("gestures", []) if item.get("xbox_target") == self.target]
    def refresh(self):
        self.tree.delete(*self.tree.get_children()); self.effect_box.configure(values=("none",) + tuple(item["id"] for item in self.profile.get("rumble_effects", [])))
        for index, item in enumerate(self.variants()):
            conditions = sum((stage.get("conditions", []) for stage in item.get("stages", [])), [])
            hands_clean = "+".join(sorted({c.get("controller", "?") for c in conditions})); trigger_clean = f"{hands_clean} / {len(item.get('stages', []))} step(s)"
            hold_text = self._hold_text(item.get("hold_until_release"))
            self.tree.insert("", "end", iid=str(index), values=(item.get("variant_name", "Variant"), trigger_clean, hold_text,
                item.get("feedback_effect", "none"), item.get("feedback_side", "both"), "Yes" if item.get("enabled", True) else ""))
            continue
            hands = "+".join(sorted({c.get("controller", "?") for c in conditions})); trigger = f"{hands} · {len(item.get('stages', []))} step(s)"
            self.tree.insert("", "end", iid=str(index), values=(item.get("variant_name", "Variant"), trigger, item.get("feedback_effect", "none"), item.get("feedback_side", "both"), "✓" if item.get("enabled", True) else ""))
    def selected(self):
        value = self.tree.selection(); return int(value[0]) if value else None
    def load(self):
        index = self.selected()
        if index is None: return
        item = self.variants()[index]; self.name.set(item.get("variant_name", "Variant")); self.effect.set(item.get("feedback_effect", "none")); self.side.set(item.get("feedback_side", "both")); self.enabled.set(item.get("enabled", True))
        candidates = self._button_candidates(item); labels = tuple(f"{hand} / {button}" for hand, button in candidates)
        self.hold_box.configure(values=labels); hold = item.get("hold_until_release")
        self.hold_enabled.set(bool(hold))
        if isinstance(hold, list): self.hold_source.set("(auto — hold derived from motion, re-record to change)")
        else: self.hold_source.set(f"{hold['controller']} / {hold['button']}" if hold else (labels[0] if labels else ""))
    def save(self):
        index = self.selected()
        if index is None: return
        item = self.variants()[index]; name = self.name.get().strip() or "Variant"
        if any(other is not item and other.get("variant_name", "Variant").casefold() == name.casefold() for other in self.variants()):
            messagebox.showerror("Duplicate variant", f'An action variant named "{name}" already exists.', parent=self); return
        hold = None
        if self.hold_enabled.get():
            existing = item.get("hold_until_release")
            if isinstance(existing, list) and " / " not in self.hold_source.get():
                # A motion-derived hold has no button to pick from this dropdown at all — leave it exactly
                # as recorded unless the user actually selects a real button pair (converting it over).
                hold = existing
            else:
                if not self._supports_hold(self.target):
                    messagebox.showerror("Can't hold this action",
                        f'"{self.target.replace("_", " ")}" is a one-shot pulse, not something the engine can hold in place — '
                        "\"Hold\" only works for plain buttons and triggers.", parent=self)
                    return
                if " / " not in self.hold_source.get(): messagebox.showerror("No release button", "This recording contains no Joy-Con button to release the held Xbox action.", parent=self); return
                controller, button = self.hold_source.get().split(" / ", 1); hold = {"controller": controller, "button": button}
        item.update(variant_name=name, feedback_effect=self.effect.get(), feedback_side=self.side.get(), enabled=self.enabled.get())
        if hold: item["hold_until_release"] = hold
        else: item.pop("hold_until_release", None)
        self.changed(); self.refresh()
    @staticmethod
    def _hold_text(hold) -> str:
        if not hold: return "Timed"
        if isinstance(hold, list):
            hands = sorted({item.get("controller", "?") for item in hold})
            return f"Motion ({'+'.join(hands)})"
        return f"{hold['controller']} / {hold['button']}"
    @staticmethod
    def _supports_hold(target: str) -> bool:
        # Mirrors MappingEngine._apply_held_output exactly: that's the only code path a held variant
        # actually runs through, so a target it doesn't recognize would silently do nothing while the
        # rumble still fires, since haptics fire independently of whether the output logic worked.
        buttons = {"a", "b", "x", "y", "lb", "rb", "back", "start", "home", "ls", "rs",
            "dpad_up", "dpad_down", "dpad_left", "dpad_right"}
        if target in buttons or target in {"left_trigger", "right_trigger"}: return True
        if target.endswith("_hold") and target.removesuffix("_hold") in {"a", "b", "x", "y"}: return True
        parts = target.split("_")
        if len(parts) == 2 and parts[0] in {"lt", "rt", "lb", "rb"} and parts[1] in {"a", "b", "x", "y", "lt", "rt"}: return True
        if target.startswith("left_stick_") or target.startswith("right_stick_"):
            _, direction = target.split("_stick_", 1)
            return direction in {"up", "down", "left", "right", "up_left", "up_right", "down_left", "down_right"}
        return False

    @staticmethod
    def _button_candidates(item: dict) -> list[tuple[str, str]]:
        found = []
        for stage in item.get("stages", []):
            for condition in stage.get("conditions", []):
                buttons = ([condition["button_pressed"]] if condition.get("button_pressed") else []) + list(condition.get("buttons_held", []))
                for button in buttons:
                    candidate = (condition.get("controller", ""), button)
                    if all(candidate) and candidate not in found: found.append(candidate)
        return found
    def delete(self):
        index = self.selected()
        if index is None: return
        item = self.variants()[index]; self.profile["gestures"].remove(item)
        if not any(other.get("macro") == item.get("macro") for other in self.profile.get("gestures", [])):
            self.profile["macros"] = [macro for macro in self.profile.get("macros", []) if macro.get("id") != item.get("macro")]
        self.changed(); self.refresh()
    def test(self):
        effect = next((item for item in self.profile.get("rumble_effects", []) if item.get("id") == self.effect.get()), None)
        if effect:
            routed = dict(effect); routed["side"] = self.side.get(); self.test_effect(routed)


class RumbleBankDialog(RumbleMixer):
    DEFAULTS = ({'id': 'subtle-tick', 'intensity': 0.18, 'duration_ms': 25, 'pulses': 1, 'gap_ms': 0, 'side': 'both'}, {'id': 'soft-click', 'intensity': 0.28, 'duration_ms': 38, 'pulses': 1, 'gap_ms': 0, 'side': 'both'}, {'id': 'confirm-double', 'intensity': 0.38, 'duration_ms': 38, 'pulses': 2, 'gap_ms': 42, 'side': 'both'}, {'id': 'strong-thump', 'intensity': 0.78, 'duration_ms': 95, 'pulses': 1, 'gap_ms': 0, 'side': 'both'}, {'id': 'warning-buzz', 'intensity': 0.58, 'duration_ms': 55, 'pulses': 3, 'gap_ms': 35, 'side': 'both'}, {'id': 'heartbeat', 'side': 'both', 'steps': [{'intensity': 0.48, 'duration_ms': 55, 'gap_ms': 65}, {'intensity': 0.72, 'duration_ms': 80}]}, {'id': 'success-ramp', 'side': 'both', 'steps': [{'intensity': 0.22, 'duration_ms': 28, 'gap_ms': 30}, {'intensity': 0.42, 'duration_ms': 40, 'gap_ms': 35}, {'intensity': 0.68, 'duration_ms': 65}]}, {'id': 'ready-pulse', 'side': 'both', 'steps': [{'intensity': 0.32, 'duration_ms': 45, 'gap_ms': 80}, {'intensity': 0.52, 'duration_ms': 65}]}) + EXTRA_PRESETS


class MotionRecorderDialog(tk.Toplevel):
    BUTTONS = ("a", "b", "x", "y", "lb", "rb", "back", "start", "home", "ls", "rs", "dpad_up", "dpad_down", "dpad_left", "dpad_right")

    def __init__(self, parent, profile: dict, begin_capture: Callable, changed: Callable[[], None]) -> None:
        super().__init__(parent); self.title("Record motion → Xbox action"); self.geometry("560x390"); self.transient(parent); self.grab_set()
        self.profile, self.begin_capture, self.changed = profile, begin_capture, changed
        self.controller = tk.StringVar(value="right"); self.button = tk.StringVar(value="a")
        self.duration = tk.DoubleVar(value=1.5); self.output_ms = tk.IntVar(value=100); self.cooldown_ms = tk.IntVar(value=250)
        self.status = tk.StringVar(value="Choose the controller(s), then record one clear motion.")
        form = ttk.Frame(self); form.pack(fill="x", padx=16, pady=14)
        rows = (("Controller", ttk.Combobox(form, textvariable=self.controller, values=CONTROLLERS + ("both",), state="readonly")),
                ("Xbox button", ttk.Combobox(form, textvariable=self.button, values=self.BUTTONS, state="readonly")),
                ("Capture seconds", ttk.Spinbox(form, textvariable=self.duration, from_=0.5, to=4.0, increment=.25)),
                ("Xbox press ms", ttk.Spinbox(form, textvariable=self.output_ms, from_=20, to=2000, increment=10)),
                ("Cooldown ms", ttk.Spinbox(form, textvariable=self.cooldown_ms, from_=0, to=5000, increment=25)))
        for row, (label, widget) in enumerate(rows):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=4); widget.grid(row=row, column=1, sticky="ew", padx=(12, 0), pady=4)
        form.columnconfigure(1, weight=1)
        ttk.Label(self, textvariable=self.status, wraplength=520, justify="left").pack(fill="x", padx=16, pady=10)
        self.result = tk.Text(self, height=5, font=("Consolas", 9), state="disabled"); self.result.pack(fill="both", expand=True, padx=16)
        controls = ttk.Frame(self); controls.pack(fill="x", padx=16, pady=14)
        ttk.Button(controls, text="Close", command=self.destroy).pack(side="right")
        self.record_button = ttk.Button(controls, text="Record motion", command=self.countdown); self.record_button.pack(side="right", padx=8)

    def countdown(self) -> None:
        self.record_button.configure(state="disabled"); self._count(3)

    def _count(self, value: int) -> None:
        if value:
            self.status.set(f"Get ready… {value}"); self.after(700, lambda: self._count(value - 1)); return
        self.status.set("RECORDING — perform the motion now")
        try: self.begin_capture(self.controller.get(), float(self.duration.get()), self.capture_complete)
        except Exception as exc: self.status.set(str(exc)); self.record_button.configure(state="normal")

    def capture_complete(self, samples: list) -> None:
        try:
            conditions, report = self._analyze(samples, self.controller.get())
            stamp = int(time() * 1000); gesture_id, macro_id = f"recorded-motion-{stamp}", f"recorded-action-{stamp}"
            self.profile.setdefault("macros", []).append({"id": macro_id, "steps": [
                {"type": "button_press", "button": self.button.get()},
                {"type": "button_release", "button": self.button.get(), "delay_ms": int(self.output_ms.get())}]})
            self.profile.setdefault("gestures", []).append({"id": gesture_id, "type": "staged", "enabled": True,
                "cooldown_ms": int(self.cooldown_ms.get()), "macro": macro_id,
                "stages": [{"name": "recorded-motion", "conditions": conditions}]})
            self.changed(); self.status.set("Motion captured and added to the live profile. Save the profile when satisfied.")
            self._show(report + f"\nGesture: {gesture_id}\nOutput: Xbox {self.button.get().upper()} for {self.output_ms.get()} ms")
        except ValueError as exc:
            self.status.set(f"Capture rejected: {exc}")
            self._show("No gesture was created. Try a clearer, faster motion after confirming live gyro changes on Devices.")
        finally: self.record_button.configure(state="normal")

    def _show(self, text: str) -> None:
        self.result.configure(state="normal"); self.result.delete("1.0", "end"); self.result.insert("1.0", text); self.result.configure(state="disabled")

    @staticmethod
    def _field_value(sample, field: str, axis: str | None):
        source = getattr(sample, field)
        return source.axis(axis) if hasattr(source, "axis") else source

    @staticmethod
    def _hand_condition(samples: list, hand: str) -> tuple[dict, str]:
        values = [sample for sample in samples if sample.hand.value == hand and sample.connected]
        if len(values) < 20: raise ValueError(f"not enough samples from {hand}")
        baseline_count = max(8, len(values) // 6)
        # A plain gamepad (Hand.CONTROLLER) has no gyro, so its motion is read off analog stick/
        # trigger travel instead — otherwise recording always sees flat zeros and rejects the take.
        channels = ([(field, None, .15) for field in
                ("stick_x", "stick_y", "stick2_x", "stick2_y", "trigger_left", "trigger_right")]
            if hand == "controller" else [("gyro_dps", axis, 25.0) for axis in "xyz"])
        candidates = []
        for field, axis, floor in channels:
            series = [MotionRecorderDialog._field_value(sample, field, axis) for sample in values]
            center = median(series[:baseline_count]); noise = median(abs(value - center) for value in series[:baseline_count])
            extreme = max(series, key=lambda value: abs(value - center)); amplitude = extreme - center
            candidates.append((abs(amplitude), field, axis, amplitude, center, noise, floor))
        amplitude_abs, field, axis, amplitude, center, noise, floor = max(candidates)
        required = max(floor, noise * 6.0)
        unit = "°/s" if field == "gyro_dps" else ""
        label = f"gyro {axis.upper()}" if field == "gyro_dps" else field
        if amplitude_abs < required:
            raise ValueError(f"{hand} had no clear motion on {label} (peak {amplitude_abs:.2f}{unit}; need {required:.2f}{unit})")
        threshold = center + amplitude * .55
        condition = {"controller": hand, "field": field}
        if axis is not None: condition["axis"] = axis
        condition["min" if amplitude > 0 else "max"] = round(threshold, 2)
        line = f"{hand.upper()}: {label} {'≥' if amplitude > 0 else '≤'} {threshold:.2f}{unit}  peak={amplitude_abs:.2f} noise={noise:.2f}"
        return condition, line

    @staticmethod
    def _analyze(samples: list, controller) -> tuple[list[dict], str]:
        # An explicit dropdown pick (a plain string, incl. "both") is a deliberate multi-limb combo
        # request — every requested hand must show motion or the take is rejected. An auto-detected set
        # (whatever happened to be connected, from XboxInputSurface's row recorder) is opportunistic —
        # e.g. a controller resting idle in your hands while you record a leg-only kick shouldn't abort
        # the whole capture just because it didn't move too.
        if isinstance(controller, str):
            requested, strict = ({"left", "right"} if controller == "both" else {controller}), True
        else:
            requested, strict = set(controller), False
        conditions, lines, failures = [], [], []
        for hand in sorted(requested):
            try:
                condition, line = MotionRecorderDialog._hand_condition(samples, hand)
            except ValueError as exc:
                if strict: raise
                failures.append(str(exc)); continue
            conditions.append(condition); lines.append(line)
        if not conditions:
            raise ValueError("; ".join(failures) if failures else "no motion detected")
        return conditions, "\n".join(lines)
