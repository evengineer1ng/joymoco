"""Take Lab tab: record, review and keep raw motion takes (every IMU report, with timestamps).

Recording and the take format live in takes.py; this is the Tk side. Each finished take is saved straight away
to takes/<profile>/<category>/ and shows up in the library; selecting one plots it.
"""
from __future__ import annotations

import json
import math
import os
import tkinter as tk
from pathlib import Path
from time import perf_counter_ns
from tkinter import messagebox, simpledialog, ttk

from . import aim_calibration, imu_calibration, motion_capture, walk_calibration, walk_direction_setup, walk_straight_test, wheel_calibration

GUIDED = (aim_calibration, wheel_calibration, walk_calibration, walk_direction_setup, walk_straight_test)  # guided sessions: prompts on screen, rumble per step, auto-apply
from .takes import SENSOR_ACCEL, SENSOR_GYRO, TakeLibrary, TakeRecorder, TakeSettings, build_take

CATEGORIES = ("drive", "half wedge", "putt", "chip", "waggle", "address only")
CONTROLLERS = ("right", "left", "primary", "left_leg", "right_leg")
BUTTONS = ("zl", "zr", "sl", "sr", "shoulder", "l", "r", "a", "b", "x", "y", "plus", "minus", "home", "capture", "ls", "rs")
AXIS_COLORS = {"x": "#d9534f", "y": "#2e9e5b", "z": "#3b7dd8"}
MAGNITUDE_COLOR = "#777777"


class TakeLabPage(ttk.Frame):
    def __init__(self, parent, *, root_dir: Path, profile: dict, devices, haptics=None) -> None:
        super().__init__(parent)
        self.profile, self.devices, self.haptics = profile, devices, haptics
        self.library = TakeLibrary(Path(root_dir) / "takes")
        self.settings_path = self.library.root / "lab-settings.json"
        self.recorder = TakeRecorder(self._load_settings())
        self.view = "live"            # live | take
        self.shown_take: dict | None = None
        self._last_state = "idle"
        self._last_draw_ns = 0
        self._rate_window: dict[str, tuple[int, int]] = {}
        self.calibration: dict | None = None   # the guided calibration in progress
        self.guided: dict | None = None        # the guided aim/wheel calibration in progress
        self.on_profile_edit = None            # app hook: the profile was changed here (marks it unsaved)
        self._build()
        self.refresh_library()

    # -- settings ----------------------------------------------------------------------------------------

    def _load_settings(self) -> TakeSettings:
        settings = TakeSettings()
        try:
            with open(self.settings_path, encoding="utf-8") as handle: saved = json.load(handle)
        except (OSError, ValueError):
            return settings
        for key, value in saved.items():
            if hasattr(settings, key):
                setattr(settings, key, tuple(value) if key == "controllers" else value)
        return settings

    def _save_settings(self) -> None:
        s = self.recorder.settings
        data = {"controllers": list(s.controllers), "mode": s.mode, "trigger_controller": s.trigger_controller,
                "trigger_button": s.trigger_button, "duration_s": s.duration_s, "countdown_s": s.countdown_s,
                "pre_roll_s": s.pre_roll_s, "post_roll_s": s.post_roll_s, "max_s": s.max_s,
                "category": self.category.get(), "label": self.label.get()}
        try:
            self.library.root.mkdir(parents=True, exist_ok=True)
            with open(self.settings_path, "w", encoding="utf-8") as handle: json.dump(data, handle, indent=1)
        except OSError:
            pass

    def _apply_settings(self) -> bool:
        s = self.recorder.settings
        try:
            numbers = {key: float(var.get()) for key, var in self.numbers.items()}
        except ValueError:
            messagebox.showerror("Take Lab", "Durations must be numbers (seconds).", parent=self); return False
        controllers = tuple(hand for hand, var in self.controller_vars.items() if var.get())
        if not controllers:
            messagebox.showerror("Take Lab", "Choose at least one controller to record.", parent=self); return False
        s.controllers = controllers
        s.mode = self.mode.get()
        s.trigger_controller, s.trigger_button = self.trigger_controller.get(), self.trigger_button.get().strip()
        s.duration_s = max(.5, min(30.0, numbers["duration_s"]))
        s.countdown_s = max(0.0, min(10.0, numbers["countdown_s"]))
        s.pre_roll_s = max(0.0, min(3.0, numbers["pre_roll_s"]))
        s.post_roll_s = max(0.0, min(3.0, numbers["post_roll_s"]))
        s.max_s = max(1.0, min(30.0, numbers["max_s"]))
        self._save_settings()
        return True

    # -- layout ------------------------------------------------------------------------------------------

    def _build(self) -> None:
        s = self.recorder.settings
        saved = {}
        try:
            with open(self.settings_path, encoding="utf-8") as handle: saved = json.load(handle)
        except (OSError, ValueError):
            pass
        top = ttk.Frame(self); top.pack(fill="x", padx=6, pady=4)

        what = ttk.LabelFrame(top, text="Take"); what.pack(side="left", fill="y", padx=(0, 6))
        self.category = tk.StringVar(value=saved.get("category", CATEGORIES[0]))
        self.label = tk.StringVar(value=saved.get("label", ""))
        self.notes = tk.StringVar()
        ttk.Label(what, text="Category").grid(row=0, column=0, sticky="w", padx=4, pady=2)
        ttk.Combobox(what, textvariable=self.category, values=CATEGORIES, width=16).grid(row=0, column=1, padx=4, pady=2)
        ttk.Label(what, text="Label").grid(row=1, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(what, textvariable=self.label, width=18).grid(row=1, column=1, padx=4, pady=2)
        ttk.Label(what, text="Notes").grid(row=2, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(what, textvariable=self.notes, width=18).grid(row=2, column=1, padx=4, pady=2)

        how = ttk.LabelFrame(top, text="Recording"); how.pack(side="left", fill="y", padx=(0, 6))
        self.controller_vars = {hand: tk.BooleanVar(value=hand in s.controllers) for hand in ("right", "left")}
        row = ttk.Frame(how); row.grid(row=0, column=0, columnspan=4, sticky="w", padx=4, pady=2)
        ttk.Label(row, text="Record:").pack(side="left")
        for hand, var in self.controller_vars.items():
            ttk.Checkbutton(row, text=hand.title(), variable=var).pack(side="left", padx=4)
        self.mode = tk.StringVar(value=s.mode)
        ttk.Radiobutton(how, text="While holding", value="hold", variable=self.mode).grid(row=1, column=0, sticky="w", padx=4)
        self.trigger_controller = tk.StringVar(value=s.trigger_controller)
        self.trigger_button = tk.StringVar(value=s.trigger_button)
        ttk.Combobox(how, textvariable=self.trigger_controller, values=CONTROLLERS, state="readonly", width=9).grid(row=1, column=1, padx=2)
        ttk.Combobox(how, textvariable=self.trigger_button, values=BUTTONS, width=9).grid(row=1, column=2, padx=2)
        ttk.Radiobutton(how, text="Timed (s)", value="timed", variable=self.mode).grid(row=2, column=0, sticky="w", padx=4)
        self.numbers = {key: tk.StringVar(value=str(getattr(s, key)))
                        for key in ("duration_s", "countdown_s", "pre_roll_s", "post_roll_s", "max_s")}
        ttk.Entry(how, textvariable=self.numbers["duration_s"], width=6).grid(row=2, column=1, sticky="w", padx=2)
        ttk.Label(how, text="countdown").grid(row=2, column=2, sticky="e")
        ttk.Entry(how, textvariable=self.numbers["countdown_s"], width=5).grid(row=2, column=3, padx=2)
        ttk.Label(how, text="pre-roll").grid(row=3, column=0, sticky="e")
        ttk.Entry(how, textvariable=self.numbers["pre_roll_s"], width=6).grid(row=3, column=1, sticky="w", padx=2)
        ttk.Label(how, text="post-roll").grid(row=3, column=2, sticky="e")
        ttk.Entry(how, textvariable=self.numbers["post_roll_s"], width=5).grid(row=3, column=3, padx=2)
        ttk.Label(how, text="longest hold").grid(row=4, column=0, sticky="e")
        ttk.Entry(how, textvariable=self.numbers["max_s"], width=6).grid(row=4, column=1, sticky="w", padx=2, pady=(0, 4))

        go = ttk.LabelFrame(top, text="Control"); go.pack(side="left", fill="both", expand=True)
        buttons = ttk.Frame(go); buttons.pack(fill="x", padx=4, pady=4)
        self.arm_button = ttk.Button(buttons, text="Arm / Record", command=self.arm); self.arm_button.pack(side="left", padx=2)
        ttk.Button(buttons, text="Stop", command=self.stop).pack(side="left", padx=2)
        ttk.Button(buttons, text="Cancel", command=self.cancel).pack(side="left", padx=2)
        self.keep_armed = tk.BooleanVar(value=True)
        ttk.Checkbutton(buttons, text="Stay armed after each take", variable=self.keep_armed).pack(side="left", padx=8)
        self.state_text = tk.StringVar(value="Idle.")
        ttk.Label(go, textvariable=self.state_text, font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=6)
        self.stream_text = tk.StringVar(value="Raw stream: waiting for sensor reports…")
        ttk.Label(go, textvariable=self.stream_text, wraplength=520).pack(anchor="w", padx=6, pady=(2, 4))
        ttk.Label(go, text="Hold mode: the take starts when the button goes down (with the pre-roll before it) and ends "
                  "after the post-roll once it is released. Each take saves automatically.", wraplength=520,
                  foreground="#555").pack(anchor="w", padx=6, pady=(0, 4))
        cal = ttk.Frame(go); cal.pack(fill="x", padx=4, pady=(0, 4))
        ttk.Label(cal, text="IMU calibration:").pack(side="left", padx=(2, 4))
        self.cal_hand = tk.StringVar(value="right")
        ttk.Combobox(cal, textvariable=self.cal_hand, values=("right", "left"), state="readonly", width=7).pack(side="left")
        self.cal_button = ttk.Button(cal, text="Start guided calibration", command=self.start_calibration)
        self.cal_button.pack(side="left", padx=4)
        self.cal_status = tk.StringVar(value="")
        ttk.Label(go, textvariable=self.cal_status, wraplength=520, foreground="#555").pack(anchor="w", padx=6, pady=(0, 4))
        guided = ttk.Frame(go); guided.pack(fill="x", padx=4, pady=(0, 4))
        ttk.Label(guided, text="Guided:").pack(side="left", padx=(2, 4))
        self.guided_buttons = {}
        for module in GUIDED:
            button = ttk.Button(guided, text=f"{module.TITLE} (~{module.TOTAL_S:.0f} s)",
                                command=lambda m=module: self.start_guided(m))
            button.pack(side="left", padx=4); self.guided_buttons[module.NAME] = button
        ttk.Label(guided, text="just follow the prompts (rumble = next step)", foreground="#555").pack(side="left", padx=4)
        motions = ttk.Frame(go); motions.pack(fill="x", padx=4, pady=(0, 4))
        ttk.Label(motions, text="Motions:").pack(side="left", padx=(2, 4))
        for card in motion_capture.CARDS:
            module = motion_capture.MotionSession(card)
            button = ttk.Button(motions, text=f"{card.title} (~{module.TOTAL_S:.0f} s)", command=lambda m=module: self.start_guided(m))
            button.pack(side="left", padx=4); self.guided_buttons[module.NAME] = button
        ttk.Label(motions, text="hold the gate button throughout; strong buzz = do it now", foreground="#555").pack(side="left", padx=4)
        self.guide_text = tk.StringVar(value="")
        ttk.Label(go, textvariable=self.guide_text, font=("Segoe UI", 20, "bold"), wraplength=900,
                  foreground="#1f5fbf").pack(anchor="w", padx=6, pady=(2, 6))
        self._show_calibration_status()

        body = ttk.PanedWindow(self, orient="horizontal"); body.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        left = ttk.Frame(body); right = ttk.Frame(body)
        body.add(left, weight=1); body.add(right, weight=3)
        columns = ("created", "category", "label", "rate", "peak", "axis", "flags")
        self.tree = ttk.Treeview(left, columns=columns, show="headings", height=14, selectmode="browse")
        for key, title, width in (("created", "Recorded", 118), ("category", "Category", 72), ("label", "Label", 80),
                                  ("rate", "Hz", 44), ("peak", "Peak °/s", 58), ("axis", "Axis", 34), ("flags", "Flags", 80)):
            self.tree.heading(key, text=title); self.tree.column(key, width=width, stretch=key in {"label", "flags"})
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew"); scroll.grid(row=0, column=1, sticky="ns")
        left.rowconfigure(0, weight=1); left.columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.show_selected())
        tools = ttk.Frame(left); tools.grid(row=1, column=0, columnspan=2, sticky="ew", pady=4)
        ttk.Button(tools, text="Live view", command=self.show_live).pack(side="left", padx=2)
        ttk.Button(tools, text="Edit…", command=self.edit_selected).pack(side="left", padx=2)
        ttk.Button(tools, text="Delete", command=self.delete_selected).pack(side="left", padx=2)
        ttk.Button(tools, text="Open folder", command=self.open_folder).pack(side="left", padx=2)
        ttk.Button(tools, text="Refresh", command=self.refresh_library).pack(side="left", padx=2)

        plot_bar = ttk.Frame(right); plot_bar.pack(fill="x")
        self.plot_hand = tk.StringVar(value=s.controllers[0] if s.controllers else "right")
        ttk.Label(plot_bar, text="Controller").pack(side="left", padx=(4, 2))
        box = ttk.Combobox(plot_bar, textvariable=self.plot_hand, values=("right", "left"), state="readonly", width=8)
        box.pack(side="left"); box.bind("<<ComboboxSelected>>", lambda _: self.redraw())
        self.plot_title = tk.StringVar(value="Live — last 3 s")
        ttk.Label(plot_bar, textvariable=self.plot_title).pack(side="left", padx=8)
        legend = ttk.Frame(plot_bar); legend.pack(side="right", padx=4)
        for name, color in (("X", AXIS_COLORS["x"]), ("Y", AXIS_COLORS["y"]), ("Z", AXIS_COLORS["z"]), ("|ω| / |a|", MAGNITUDE_COLOR)):
            tk.Label(legend, text=f"■ {name}", fg=color).pack(side="left", padx=3)
        self.canvas = tk.Canvas(right, background="white", highlightthickness=1, highlightbackground="#ccc", height=360)
        self.canvas.pack(fill="both", expand=True, pady=(2, 2))
        self.canvas.bind("<Configure>", lambda _: self.redraw())
        self.stats_text = tk.StringVar(value="")
        ttk.Label(right, textvariable=self.stats_text, justify="left", font=("Consolas", 9), wraplength=700).pack(anchor="w", padx=4)

    # -- control -----------------------------------------------------------------------------------------

    def arm(self) -> None:
        if self.calibration or self.guided: return
        if not self._apply_settings(): return
        self.show_live()
        self.recorder.arm(perf_counter_ns())

    def stop(self) -> None:
        self.recorder.stop(perf_counter_ns())

    def cancel(self) -> None:
        if self.guided:
            self.guided["recorder"].cancel(); self.guided = None
            for button in self.guided_buttons.values(): button.state(["!disabled"])
            self.guide_text.set("Guided calibration cancelled.")
        if self.calibration:
            self.calibration["recorder"].cancel(); self.calibration = None
            self.cal_button.state(["!disabled"])
        self.recorder.cancel(); self.state_text.set("Cancelled.")

    # raw readings and polled samples arrive here (SDL thread) and go to whichever recorders are running
    def feed(self, reading) -> None:
        self.recorder.feed(reading)
        for session in (self.calibration, self.guided):
            if session: session["recorder"].feed(reading)

    def feed_sample(self, sample) -> None:
        self.recorder.feed_sample(sample)
        for session in (self.calibration, self.guided):
            if session: session["recorder"].feed_sample(sample)

    # -- guided IMU calibration --------------------------------------------------------------------------

    def _calibration_path(self) -> Path:
        return self.library.folder(self.profile.get("name", "")) / "imu-calibration.json"

    def load_calibration(self) -> dict:
        try:
            with open(self._calibration_path(), encoding="utf-8") as handle: return json.load(handle)
        except (OSError, ValueError):
            return {}

    def _show_calibration_status(self) -> None:
        saved = self.load_calibration()
        if not saved:
            self.cal_status.set("Not calibrated yet: about 45 s per Joy-Con, lying on a table. Later takes record the "
                                "calibration in force so they can be corrected."); return
        parts = []
        for hand, rec in sorted(saved.items()):
            k = rec.get("gyro_scale", {})
            parts.append(f"{hand.upper()} {rec.get('created', '')[:10]}: gyro x{k.get('x', 1):.3f}/{k.get('y', 1):.3f}/"
                         f"{k.get('z', 1):.3f}, accel x{rec.get('accel_scale') or 1:.3f}, fit {rec.get('rms_error_after_deg', '?')}°")
        self.cal_status.set("Calibrated: " + " · ".join(parts))

    def start_calibration(self) -> None:
        if self.calibration or self.recorder.state != "idle": return
        hand = self.cal_hand.get()
        settings = TakeSettings(controllers=(hand,), mode="timed", duration_s=imu_calibration.RECORD_S,
                                countdown_s=0.0, pre_roll_s=0.0, post_roll_s=0.0)
        self.calibration = {"hand": hand, "start_ns": perf_counter_ns(), "recorder": TakeRecorder(settings),
                            "step": None, "armed": False}
        self.cal_button.state(["disabled"])
        self.plot_hand.set(hand); self.show_live()

    def _calibration_tick(self, now: int) -> None:
        session = self.calibration
        elapsed = (now - session["start_ns"]) / 1e9
        index, key, text, left = imu_calibration.step_at(elapsed)
        if index != session["step"]:
            session["step"] = index
            self.bell()
            # a light tap when it is time to pick it up and turn; never during a still step
            if key == "turn": self._pulse(.3, 50, session["hand"])
        if not session["armed"] and elapsed >= imu_calibration.PLACE_S:
            session["recorder"].arm(now, countdown=False); session["armed"] = True
        finished = session["recorder"].tick(now)
        if index >= 0:
            turns = sum(1 for k, _, _ in imu_calibration.CAL_STEPS[:index + 1] if k == "turn")
            self.state_text.set(f"CALIBRATING {session['hand'].upper()}: {text.replace('{HAND}', session['hand'].upper())}"
                                f"  ({left:.1f} s)  [turn {turns}/6]")
        if finished: self._finish_calibration(session, finished)

    def _finish_calibration(self, session: dict, recording: dict) -> None:
        self.calibration = None
        self.cal_button.state(["!disabled"])
        hand = session["hand"]
        take = build_take(recording, label=f"{hand} calibration", category="calibration",
                          profile=self.profile.get("name", ""), controllers=self._controller_info((hand,)),
                          calibration=self.profile.get("calibration", {}),
                          source="sdl-sensor-events" if recording["raw"] else "polled-only")
        result = imu_calibration.fit(take, hand)
        take["calibration_fit"] = result
        try:
            path = self.library.save(take)
        except OSError as exc:
            messagebox.showerror("Take Lab", f"Could not save the calibration take: {exc}", parent=self); return
        self._pulse(.35, 40, hand)
        self.refresh_library(select=path)
        self.show_take(take)
        if not result["ok"]:
            self.state_text.set(f"Calibration of {hand.upper()} not accepted (details under the plot). Try again.")
            messagebox.showwarning("IMU calibration", "The calibration was not accepted:\n\n- " +
                                   "\n- ".join(result["problems"]), parent=self)
            return
        saved = self.load_calibration()
        saved[hand] = imu_calibration.calibration_record(result, path.name)
        try:
            target = self._calibration_path(); target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as handle: json.dump(saved, handle, indent=1)
            os.replace(tmp, target)
        except OSError as exc:
            messagebox.showerror("Take Lab", f"Could not save the calibration: {exc}", parent=self); return
        k = result["gyro_scale"]
        self.state_text.set(f"{hand.upper()} calibrated: gyro x{k['x']:.3f} / x{k['y']:.3f} / x{k['z']:.3f}, accel "
                            f"x{result['accel_scale']:.3f}; turns now agree with gravity to "
                            f"{result['rms_error_after_deg']:.1f}° (were {result['rms_error_before_deg']:.1f}°)")
        self._show_calibration_status()

    # -- guided aim / wheel calibration ------------------------------------------------------------------

    def _mapping_for(self, module) -> dict | None:
        return next((m for m in self.profile.get("mappings", []) if m.get("source", {}).get("type") == module.MAPPING_TYPE), None)

    def start_guided(self, module) -> None:
        if self.guided or self.calibration or self.recorder.state != "idle": return
        if module.MAPPING_TYPE and not self._mapping_for(module):
            self.guide_text.set(f"This profile has no {module.MAPPING_TYPE} mapping to calibrate."
                                + (" Add one with Add gyro aim on the Mapper's Gyro Aim bar." if module.MAPPING_TYPE == "gyro_aim" else "")); return
        settings = TakeSettings(controllers=tuple(module.CONTROLLERS), mode="timed", duration_s=module.TOTAL_S,
                                countdown_s=0.0, pre_roll_s=0.0, post_roll_s=0.0)
        recorder = TakeRecorder(settings)
        now = perf_counter_ns()
        recorder.arm(now, countdown=False)
        self.guided = {"module": module, "start_ns": now, "recorder": recorder, "step": None}
        for button in self.guided_buttons.values(): button.state(["disabled"])
        self.plot_hand.set(module.CONTROLLERS[-1]); self.show_live()

    def _guided_tick(self, now: int) -> None:
        session = self.guided; module = session["module"]
        index, key, text, left = module.step_at((now - session["start_ns"]) / 1e9)
        if index != session["step"]:
            session["step"] = index
            if index >= 0:  # feel the step change on every hand being calibrated
                strength, ms = module.pulse(key) if hasattr(module, "pulse") else (
                    (.35 if key not in {"still", "hold_right", "hold_left"} else .2), 60)
                for hand in module.CONTROLLERS: self._pulse(strength, ms, hand)
        if index >= 0:
            self.guide_text.set(f"{text}   ({left:.1f} s)")
            self.state_text.set(f"{module.TITLE.upper()}  step {index + 1}/{len(module.STEPS)}")
        finished = session["recorder"].tick(now)
        if finished: self._finish_guided(finished)

    def _finish_guided(self, recording: dict) -> None:
        module = self.guided["module"]; self.guided = None
        for button in self.guided_buttons.values(): button.state(["!disabled"])
        label = module.NAME if module.MAPPING_TYPE is None else f"{module.NAME} calibration"
        take = build_take(recording, label=label, category=label, profile=self.profile.get("name", ""),
                          controllers=self._controller_info(tuple(module.CONTROLLERS)),
                          calibration=self.profile.get("calibration", {}),
                          source="sdl-sensor-events" if recording["raw"] else "polled-only")
        result = module.analyze(take, self.profile) if module.MAPPING_TYPE is None else module.analyze(take)
        take[f"{module.NAME}_calibration"] = result
        try: path = self.library.save(take)
        except OSError as exc:
            messagebox.showerror("Take Lab", f"Could not save the {label} take: {exc}", parent=self); return
        for hand in module.CONTROLLERS: self._pulse(.5, 80, hand)
        self.refresh_library(select=path)
        self.show_take(take)
        if not result["ok"]:
            self.guide_text.set("Not accepted, try again: " + "; ".join(result["problems"]))
            self.state_text.set(f"{module.TITLE} not accepted.")
            return
        notes = []
        if module.MAPPING_TYPE is None:
            notes = module.apply_profile(self.profile, result, path.name)
            if self.on_profile_edit: self.on_profile_edit()
        elif (mapping := self._mapping_for(module)):
            module.apply(mapping["source"], result, path.name)
            if self.on_profile_edit: self.on_profile_edit()
        text = module.summary(result) + "".join(f"  Note: {n}." for n in notes)
        gate = result.get("gate")
        if gate:  # holding a gate that's also an ordinary binding would press that Xbox button the whole time
            clash = [m.get("output", {}).get("button") or m.get("output", {}).get("control") for m in self.profile.get("mappings", [])
                     if m.get("enabled", True) and m.get("source", {}).get("type") == "button" and m["source"].get("controller") == gate["controller"]
                     and m["source"].get("button") == gate["button"]]
            if clash: text += f"  ⚠ {gate['controller']} {gate['button'].upper()} is also bound to Xbox {', '.join(clash).upper()}."
        self.guide_text.set(text)
        self.state_text.set(f"{module.TITLE} applied. Saved {path.name}")

    def _controller_info(self, hands) -> dict:
        controllers = {}
        catalog = getattr(self.devices, "device_catalog", {})
        for hand, key in getattr(self.devices, "active_keys", {}).items():
            if hand.value in hands:
                info = catalog.get(key, {})
                controllers[hand.value] = {"serial": key, "name": info.get("name"), "sdl_type": info.get("type")}
        return controllers

    def tick(self) -> None:
        """Called from the app's UI pump (~30 Hz)."""
        now = perf_counter_ns()
        if self.guided:
            self._guided_tick(now)
            self._update_stream_text(now)
            if self.view == "live" and now - self._last_draw_ns > 66_000_000:
                self._last_draw_ns = now; self.redraw()
            return
        if self.calibration:
            self._calibration_tick(now)
            self._update_stream_text(now)
            if self.view == "live" and now - self._last_draw_ns > 66_000_000:
                self._last_draw_ns = now; self.redraw()
            return
        finished = self.recorder.tick(now)
        state = self.recorder.state
        if state != self._last_state:
            if state == "recording": self._pulse(.5, 60)
            self._last_state = state
        if finished: self._save(finished)
        s = self.recorder.settings
        if state == "waiting":
            self.state_text.set(f"Armed — hold {s.trigger_controller.upper()} {s.trigger_button.upper()} to record.")
        elif state == "countdown":
            self.state_text.set(f"Get set… {self.recorder.countdown_left(now):.1f}")
        elif state == "recording":
            self.state_text.set(f"● RECORDING  {self.recorder.recording_for(now):.1f} s")
        self._update_stream_text(now)
        if self.view == "live" and now - self._last_draw_ns > 66_000_000:
            self._last_draw_ns = now; self.redraw()

    def _update_stream_text(self, now: int) -> None:
        status = getattr(self.devices, "raw_status", None)
        if status is None:
            self.stream_text.set("Raw stream: not available from this device service."); return
        parts = []
        for hand in ("right", "left"):
            recent = self.recorder.recent(hand, 1.0)
            gyro = [r for r in recent if r.sensor == SENSOR_GYRO]
            if len(gyro) > 1:
                span = (gyro[-1].host_ns - gyro[0].host_ns) / 1e9
                clock = "controller timestamps" if gyro[-1].hw_ns else "arrival times"
                if span > 0: parts.append(f"{hand.upper()} {(len(gyro) - 1) / span:.0f} gyro reports/s ({clock})")
        if parts:
            self.stream_text.set("Raw stream: " + " · ".join(parts))
        elif status["sensor"] == 0:
            self.stream_text.set(f"Raw stream: no SDL sensor events seen yet ({status['events']} other events). "
                                 "Takes would only contain the polled samples.")
        else:
            self.stream_text.set(f"Raw stream: {status['sensor']} sensor events, {status['unmatched']} from unassigned "
                                 "controllers. Check the Devices tab assignments.")

    def _pulse(self, strength: float, ms: int, hand: str | None = None) -> None:
        if not self.haptics: return
        from .model import Hand
        try: self.haptics.mapper_pulse(Hand(hand or self.recorder.settings.trigger_controller), strength, ms, cue=True)
        except Exception: pass

    def _save(self, recording: dict) -> None:
        controllers = self._controller_info(self.recorder.settings.controllers)
        source = "sdl-sensor-events" if recording["raw"] else "polled-only"
        take = build_take(recording, label=self.label.get().strip() or self.category.get(),
                          category=self.category.get().strip() or "uncategorized", notes=self.notes.get().strip(),
                          profile=self.profile.get("name", ""), controllers=controllers,
                          calibration=self.profile.get("calibration", {}), source=source)
        imu_cal = {hand: rec for hand, rec in self.load_calibration().items() if hand in take["imu"] or hand in controllers}
        if imu_cal: take["imu_calibration"] = imu_cal      # the scale/bias in force, for correcting this take later
        try:
            path = self.library.save(take)
        except OSError as exc:
            messagebox.showerror("Take Lab", f"Could not save the take: {exc}", parent=self); return
        self._pulse(.35, 40)
        stats = take["stats"].get(self.plot_hand.get()) or next(iter(take["stats"].values()), {})
        summary = f"Saved {path.name}"
        if stats.get("gyro_peak_magnitude_dps") is not None:
            summary += f" — peak {stats['gyro_peak_magnitude_dps']:.0f} °/s on {stats.get('gyro_dominant_axis', '?').upper()}"
        if source == "polled-only": summary += " (no raw sensor events: polled samples only)"
        self.state_text.set(summary)
        self.refresh_library(select=path)
        if self.keep_armed.get() and self.recorder.settings.mode == "hold":
            self.recorder.arm(perf_counter_ns())
        else:
            self.show_take(take)

    # -- library -----------------------------------------------------------------------------------------

    def refresh_library(self, select: Path | None = None) -> None:
        self.entries = {str(e["path"]): e for e in self.library.list(self.profile.get("name", ""))}
        self.tree.delete(*self.tree.get_children())
        for key, entry in self.entries.items():
            stats = entry["stats"].get(self.plot_hand.get()) or next(iter(entry["stats"].values()), {})
            flags = []
            if stats.get("gaps"): flags.append(f"{stats['gaps']} gaps")
            if stats.get("repeated_reports"): flags.append(f"{stats['repeated_reports']} repeats")
            if stats.get("gyro_flat_tops"): flags.append("flat-top " + ",".join(stats["gyro_flat_tops"]))
            if not entry["stats"]: flags.append("polled only")
            self.tree.insert("", "end", iid=key, values=(entry["created"].replace("T", " ")[:19], entry["category"],
                entry["label"], stats.get("rate_hz", ""), stats.get("gyro_peak_magnitude_dps", ""),
                stats.get("gyro_dominant_axis", "").upper(), ", ".join(flags)))
        if select and str(select) in self.entries:
            self.tree.selection_set(str(select)); self.tree.see(str(select))

    def _selected_path(self) -> Path | None:
        selection = self.tree.selection()
        return Path(selection[0]) if selection else None

    def show_selected(self) -> None:
        path = self._selected_path()
        if not path: return
        if self.recorder.state in {"recording", "countdown"}: return   # don't steal the live view mid-take
        try: take = self.library.load(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Take Lab", str(exc), parent=self); return
        self.show_take(take)

    def show_take(self, take: dict) -> None:
        self.view, self.shown_take = "take", take
        self.plot_title.set(f"{take.get('category', '')} · {take.get('label', '')} · {take.get('created', '')[:19]}")
        self.redraw()

    def show_live(self) -> None:
        self.view, self.shown_take = "live", None
        self.plot_title.set("Live — last 3 s"); self.redraw()

    def edit_selected(self) -> None:
        path = self._selected_path()
        if not path: return
        entry = self.entries.get(str(path), {})
        category = simpledialog.askstring("Edit take", "Category:", initialvalue=entry.get("category", ""), parent=self)
        if category is None: return
        label = simpledialog.askstring("Edit take", "Label:", initialvalue=entry.get("label", ""), parent=self)
        if label is None: return
        notes = simpledialog.askstring("Edit take", "Notes:", initialvalue=entry.get("notes", ""), parent=self)
        if notes is None: return
        TakeLibrary.update(path, category=category.strip(), label=label.strip(), notes=notes.strip())
        self.refresh_library(select=path)

    def delete_selected(self) -> None:
        path = self._selected_path()
        if not path: return
        if not messagebox.askyesno("Delete take", f"Delete {path.name}?", parent=self): return
        TakeLibrary.delete(path); self.show_live(); self.refresh_library()

    def open_folder(self) -> None:
        folder = self.library.folder(self.profile.get("name", ""))
        folder.mkdir(parents=True, exist_ok=True)
        try: os.startfile(folder)  # type: ignore[attr-defined]
        except (AttributeError, OSError): messagebox.showinfo("Take Lab", str(folder), parent=self)

    def profile_replaced(self) -> None:
        self.show_live(); self.refresh_library(); self._show_calibration_status()

    # -- plotting ----------------------------------------------------------------------------------------

    def redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        width, height = max(200, c.winfo_width()), max(160, c.winfo_height())
        hand = self.plot_hand.get()
        if self.view == "take" and self.shown_take:
            gyro, accel, markers = self._take_series(self.shown_take, hand)
            self.stats_text.set(self._stats_lines(self.shown_take, hand))
        else:
            gyro, accel, markers = self._live_series(hand)
            self.stats_text.set("")
        split = int(height * .64)
        self._panel(0, 0, width, split, gyro, "gyro °/s", markers)
        self._panel(0, split, width, height - split, accel, "accel g", markers)
        if not gyro["t"]:
            c.create_text(width / 2, split / 2, text="No gyro data" if self.view == "take" else
                          "Waiting for raw sensor reports from this controller…", fill="#888")

    @staticmethod
    def _take_series(take: dict, hand: str):
        imu = take.get("imu", {}).get(hand, {})
        def series(name):
            s = imu.get(name) or {"t_ms": [], "x": [], "y": [], "z": []}
            return {"t": [t / 1000 for t in s["t_ms"]], "x": s["x"], "y": s["y"], "z": s["z"]}
        markers = {k: v / 1000 for k, v in take.get("markers_ms", {}).items() if v is not None}
        return series("gyro_dps"), series("accel_g"), markers

    def _live_series(self, hand: str):
        recent = self.recorder.recent(hand, 3.0)
        t0 = recent[-1].host_ns - 3_000_000_000 if recent else 0
        def series(kind):
            rows = [r for r in recent if r.sensor == kind]
            return {"t": [(r.host_ns - t0) / 1e9 for r in rows], "x": [r.x for r in rows], "y": [r.y for r in rows],
                    "z": [r.z for r in rows]}
        return series(SENSOR_GYRO), series(SENSOR_ACCEL), {}

    def _panel(self, x0, y0, w, h, data, unit, markers) -> None:
        c = self.canvas
        pad_l, pad_r, pad_t, pad_b = 52, 10, 8, 18
        left, right, top, bottom = x0 + pad_l, x0 + w - pad_r, y0 + pad_t, y0 + h - pad_b
        c.create_rectangle(left, top, right, bottom, outline="#ddd")
        t = data["t"]
        if not t: return
        mags = [math.sqrt(a * a + b * b + d * d) for a, b, d in zip(data["x"], data["y"], data["z"])]
        peak = max([abs(v) for axis in "xyz" for v in data[axis]] + mags + [1e-6])
        span = _nice(peak)
        t_min, t_max = min(t), max(t)
        if t_max - t_min < 1e-6: t_max = t_min + 1
        def px(tt): return left + (tt - t_min) / (t_max - t_min) * (right - left)
        def py(v): return (top + bottom) / 2 - v / span * (bottom - top) / 2
        for frac in (-1, -.5, 0, .5, 1):
            yy = py(frac * span)
            c.create_line(left, yy, right, yy, fill="#eee" if frac else "#bbb")
            c.create_text(left - 4, yy, text=f"{frac * span:g}", anchor="e", fill="#666", font=("Segoe UI", 8))
        c.create_text(x0 + 4, top, text=unit, anchor="nw", fill="#444", font=("Segoe UI", 8))
        step = _nice((t_max - t_min) / 6)
        tick = math.ceil(t_min / step) * step
        while tick <= t_max:
            c.create_line(px(tick), bottom, px(tick), bottom + 3, fill="#999")
            c.create_text(px(tick), bottom + 4, text=f"{tick:g}s", anchor="n", fill="#666", font=("Segoe UI", 8))
            tick += step
        for name, value in markers.items():
            if name == "start" or not (t_min <= value <= t_max): continue
            color = {"trigger_down": "#2e9e5b", "trigger_up": "#d9534f", "end": "#999"}.get(name, "#999")
            c.create_line(px(value), top, px(value), bottom, fill=color, dash=(3, 3))
            c.create_text(px(value) + 2, top + 2, text=name.replace("_", " "), anchor="nw", fill=color, font=("Segoe UI", 8))
        stride = max(1, len(t) // max(1, int(right - left)))   # at most ~1 point per pixel
        def line(values, color, dash=None):
            points = []
            for i in range(0, len(t), stride): points += [px(t[i]), py(values[i])]
            if len(points) >= 4: c.create_line(*points, fill=color, width=1.4, dash=dash)
        line(mags, MAGNITUDE_COLOR, (4, 2))
        for axis in "xyz": line(data[axis], AXIS_COLORS[axis])

    @staticmethod
    def _stats_lines(take: dict, hand: str) -> str:
        stats = take.get("stats", {}).get(hand)
        if not stats:
            return f"No raw IMU stream for {hand.upper()} in this take (source: {take.get('source')})."
        peaks = stats.get("gyro_peak_dps", {})
        lines = [
            f"{stats.get('samples', 0)} gyro / {stats.get('accel_samples', 0)} accel reports over "
            f"{stats.get('duration_ms', 0) / 1000:.2f} s · {stats.get('rate_hz', '?')} Hz, {'controller timestamps' if stats.get('clock') == 'device' else 'arrival times'} "
            f"(median {stats.get('dt_ms_median', '?')} ms, longest {stats.get('dt_ms_max', '?')} ms, {stats.get('gaps', 0)} gaps, "
            f"{stats.get('repeated_reports', 0)} repeated reports)",
            f"gyro peak X {peaks.get('x', 0):+.0f}  Y {peaks.get('y', 0):+.0f}  Z {peaks.get('z', 0):+.0f} °/s · "
            f"|ω| {stats.get('gyro_peak_magnitude_dps', 0):.0f} °/s at {stats.get('gyro_peak_at_ms', 0) / 1000:.2f} s · "
            f"dominant {stats.get('gyro_dominant_axis', '?').upper()}",
            f"accel at rest {stats.get('accel_rest_g', '?')} g · peak {stats.get('accel_peak_g', '?')} g",
        ]
        if stats.get("gyro_flat_tops"):
            lines.append("possible gyro saturation: " + ", ".join(f"{a.upper()} held {v['dps']:+.0f} for {v['samples']} reports"
                                                               for a, v in stats["gyro_flat_tops"].items()))
        fit = take.get("calibration_fit")
        if fit and fit.get("hand") == hand:
            if fit.get("gyro_scale"):
                k, b = fit["gyro_scale"], fit["gyro_bias_dps"]
                lines.append(f"calibration fit: gyro x{k['x']:.3f} / x{k['y']:.3f} / x{k['z']:.3f}, bias "
                             f"{b['x']:+.2f} / {b['y']:+.2f} / {b['z']:+.2f} °/s, accel x{fit['accel_scale']:.3f}; "
                             f"turns vs gravity {fit['rms_error_before_deg']}° -> {fit['rms_error_after_deg']}° RMS; "
                             f"axes turned {fit['axis_turned_deg']}")
            lines.append("calibration " + ("accepted" if fit["ok"] else "NOT accepted: " + "; ".join(fit["problems"])))
        if take.get("notes"): lines.append(f"notes: {take['notes']}")
        return "\n".join(lines)


def _nice(value: float) -> float:
    """A round number >= value (1, 2, 2.5, 5 x 10^n)."""
    if value <= 0: return 1.0
    exponent = math.floor(math.log10(value))
    for m in (1, 2, 2.5, 5, 10):
        if m * 10 ** exponent >= value: return m * 10 ** exponent
    return 10 ** (exponent + 1)
