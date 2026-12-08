from __future__ import annotations

import argparse
import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from time import perf_counter

from .devices import SdlJoyConService
from .diagnostics import DiagnosticsService
from .engine import MappingEngine
from .editor import MotionRecorderDialog, XboxInputSurface
from .haptics import RumbleBridge
from .imu_walk import shape_heading
from .model import Hand
from .output import NullVirtualGamepad, VGamepadXbox360
from .profile import ProfileService
from .scrolling import ScrollableDevicePage
from .rig_mapper import RigMapper
from .take_lab import TakeLabPage


ROOT = Path(__file__).resolve().parents[2]
MOUSE_OUTPUTS = {"mouse_desktop": "Desktop (cursor lands where you point)", "mouse_game": "PC game (relative moves)"}
MOUSE_BUTTONS = tuple(f"{hand} {button}" for hand in ("right", "left") for button in ("L", "R", "SL", "SR", "ZL", "ZR", "CAPTURE", "HOME"))
AIM_ALWAYS = "always (no button)"
AIM_GATES = (AIM_ALWAYS,) + tuple(f"{hand} {button}" for hand in ("left", "right")
                                  for button in ("ZL", "ZR", "L", "R", "SL", "SR", "CAPTURE", "HOME"))
WALK_DIRECTIONS = {"legs": "my body (legs)", "latched": "latched forward (throttle only)",
                   "hand": "right hand Joy-Con"}


class DesktopUI:
    def __init__(self, root: tk.Tk, profile: dict, profile_path: Path, virtual: bool) -> None:
        self.root, self.profile, self.profile_path = root, profile, profile_path
        self.dirty = False
        root.title("JoyMoCo — Joy-Con Motion Mapper")
        root.geometry("1280x760")
        # Samples are mapped and pushed to the virtual pad on the SDL polling thread the instant they
        # arrive; the Tk thread only refreshes displays. Routing input through a 33 ms UI timer would add
        # 0-33 ms of latency to every press and stall the pad whenever the UI blocks (dialogs, dragging).
        self.latest = {}
        self.ui_events: queue.SimpleQueue = queue.SimpleQueue()
        self._engine_lock = threading.Lock()
        self.capture_state = None
        self.diagnostics = DiagnosticsService()
        self.devices = SdlJoyConService(assignments=profile.get("assignments", {}), rig=profile.get("rig", {}))
        self.haptics = RumbleBridge(self.devices, profile.get("rumble", {}), self.diagnostics)
        self.output = VGamepadXbox360(self.haptics.game_rumble) if virtual else NullVirtualGamepad()
        self.devices.own_xinput_slot = self.output.xinput_slot
        self.engine = MappingEngine(profile, self.output, self.diagnostics, self.gesture_recognized,
            steering_callback=self.steering_toggled)
        self.status = tk.StringVar(value=f"Profile: {profile['name']} | Layer: default")
        profile_bar = ttk.LabelFrame(root, text="Profile"); profile_bar.pack(fill="x", padx=8, pady=(6, 2))
        self.profile_choice = tk.StringVar(); self.profile_box = ttk.Combobox(profile_bar, textvariable=self.profile_choice, state="readonly", width=25)
        self.profile_box.pack(side="left", padx=6, pady=5); self.profile_box.bind("<<ComboboxSelected>>", lambda _: self.load_local_profile())
        for label, command in (("New", self.new_profile), ("Open…", self.open_profile), ("Import…", self.import_profile), ("Save", self.save_profile),
                               ("Save As…", self.save_profile_as), ("Export…", self.export_profile)):
            ttk.Button(profile_bar, text=label, command=command).pack(side="left", padx=2, pady=4)
        ttk.Label(profile_bar, textvariable=self.status).pack(side="right", padx=8)
        self.refresh_profile_list()
        menu = tk.Menu(root); file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="New profile", command=self.new_profile)
        file_menu.add_command(label="Open profile…", command=self.open_profile)
        file_menu.add_command(label="Save", command=self.save_profile)
        file_menu.add_command(label="Save as…", command=self.save_profile_as)
        file_menu.add_separator(); file_menu.add_command(label="Exit", command=self.close)
        menu.add_cascade(label="File", menu=file_menu); root.config(menu=menu)
        notebook = ttk.Notebook(root); notebook.pack(fill="both", expand=True, padx=8, pady=4)
        device_scroll = ScrollableDevicePage(notebook)
        self.devices_page, self.mapper_page = device_scroll.body, ttk.Frame(notebook)
        notebook.add(device_scroll, text="Devices"); notebook.add(self.mapper_page, text="Mapper")
        self.take_lab = TakeLabPage(notebook, root_dir=ROOT, profile=profile, devices=self.devices, haptics=self.haptics)
        notebook.add(self.take_lab, text="Take Lab")
        self.devices.raw_listener = self.take_lab.feed
        self.take_lab.on_profile_edit = self.profile_changed  # rebuilds the engine so new gestures go live at once
        columns = ("state", "battery", "stick", "stick2", "triggers", "gyro", "accel", "orientation", "buttons")
        device_table = ttk.Frame(self.devices_page); device_table.pack(fill="x", padx=8, pady=8)
        self.device_tree = ttk.Treeview(device_table, columns=columns, show="tree headings", height=6)
        self.device_tree.heading("#0", text="Source"); self.device_tree.column("#0", width=90, stretch=False)
        specs = (("state", "State", 80), ("battery", "Battery", 65), ("stick", "Left stick X / Y", 115),
                 ("stick2", "Right stick X / Y", 115), ("triggers", "Triggers L / R", 95),
                 ("gyro", "Gyro °/s X / Y / Z", 185), ("accel", "Accel g X / Y / Z", 170),
                 ("orientation", "Orientation ° X / Y / Z", 190), ("buttons", "Buttons", 180))
        for key, title, width in specs:
            self.device_tree.heading(key, text=title); self.device_tree.column(key, width=width, stretch=key == "buttons")
        self.device_tree.grid(row=0, column=0, sticky="nsew")
        device_table.columnconfigure(0, weight=1)
        table_x = ttk.Scrollbar(device_table, orient="horizontal", command=self.device_tree.xview)
        table_y = ttk.Scrollbar(device_table, orient="vertical", command=self.device_tree.yview)
        table_x.grid(row=1, column=0, sticky="ew"); table_y.grid(row=0, column=1, sticky="ns")
        self.device_tree.configure(xscrollcommand=table_x.set, yscrollcommand=table_y.set)
        self.device_note = tk.StringVar(value="Waiting for a motion-capable controller…")
        ttk.Label(self.devices_page, textvariable=self.device_note, wraplength=980).pack(anchor="w", padx=10, pady=(0, 8))
        assignment_bar = ttk.LabelFrame(self.devices_page, text="Logical device assignment"); assignment_bar.pack(fill="x", padx=8, pady=(0, 8))
        self.assignable_hands = (Hand.LEFT, Hand.RIGHT, Hand.LEFT_LEG, Hand.RIGHT_LEG, Hand.CONTROLLER)
        self.assignment_vars = {hand: tk.StringVar(value="Auto") for hand in self.assignable_hands}
        self.assignment_boxes = {}
        self.assignment_display_to_key = {"Auto": "auto", "None": "none"}; self._catalog_signature = None
        assignment_bar.columnconfigure(1, weight=1); assignment_bar.columnconfigure(3, weight=1)
        for index, hand in enumerate(self.assignable_hands):
            row, column = divmod(index, 2); column *= 2
            ttk.Label(assignment_bar, text=f"{hand.value.replace('_', ' ').title()}:").grid(row=row, column=column, sticky="w", padx=(8, 3))
            box = ttk.Combobox(assignment_bar, textvariable=self.assignment_vars[hand], state="readonly", width=35, height=12, values=("Auto", "None"))
            box.grid(row=row, column=column+1, sticky="ew", padx=(0, 12), pady=5); box.bind("<<ComboboxSelected>>", lambda _, h=hand: self.assign_device(h))
            self.assignment_boxes[hand] = box
        rig_frame = ttk.LabelFrame(self.devices_page, text="Racing rig (raw SDL devices)")
        rig_frame.pack(fill="x", padx=8, pady=(0, 8))
        self.rig_tree = ttk.Treeview(rig_frame, columns=("axes", "buttons", "mapping"), show="tree headings", height=4)
        self.rig_tree.heading("#0", text="Physical device"); self.rig_tree.column("#0", width=420)
        self.rig_tree.heading("axes", text="Axes"); self.rig_tree.column("axes", width=60, anchor="center", stretch=False)
        self.rig_tree.heading("buttons", text="Buttons"); self.rig_tree.column("buttons", width=70, anchor="center", stretch=False)
        self.rig_tree.heading("mapping", text="Automatic mapping"); self.rig_tree.column("mapping", width=430)
        self.rig_tree.pack(fill="x", padx=6, pady=6)
        self.rig_note = tk.StringVar(value="Searching for raw wheel and pedal devices…")
        ttk.Label(rig_frame, textvariable=self.rig_note).pack(anchor="w", padx=8, pady=(0, 6))
        controls = ttk.Frame(self.devices_page); controls.pack(fill="x")
        ttk.Button(controls, text="Rumble left", command=lambda: self.haptics.mapper_pulse(Hand.LEFT, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Rumble right", command=lambda: self.haptics.mapper_pulse(Hand.RIGHT, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Rumble both", command=lambda: self.haptics.mapper_pulse(None, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Rumble left leg", command=lambda: self.haptics.mapper_pulse(Hand.LEFT_LEG, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Rumble right leg", command=lambda: self.haptics.mapper_pulse(Hand.RIGHT_LEG, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Emergency reset", command=lambda: self.engine.emergency_reset("user")).pack(side="right")
        calibration_bar = ttk.LabelFrame(self.mapper_page, text="Profile and calibration"); calibration_bar.pack(fill="x", padx=6, pady=4)
        self.calibration_status = tk.StringVar(value="Hold the connected controller(s) still before calibrating.")
        ttk.Label(calibration_bar, textvariable=self.calibration_status).pack(side="left", padx=8)
        calibration_controls = ttk.Frame(calibration_bar); calibration_controls.pack(side="right", padx=6, pady=4)
        ttk.Button(calibration_controls, text="Calibrate gyro + neutral", command=self.begin_calibration).pack(side="left", padx=4)
        ttk.Button(calibration_controls, text="Quick recenter", command=self.recenter).pack(side="left", padx=4)
        ttk.Button(calibration_controls, text="Save to profile", command=self.save_calibration).pack(side="left", padx=4)
        ttk.Button(calibration_controls, text="Pointer Mode…", command=self.open_pointer_settings).pack(side="left", padx=4)
        ttk.Button(calibration_controls, text="Gyro Steering…", command=self.open_gyro_steering_settings).pack(side="left", padx=4)
        self.calibration_until = 0.0; self.calibration_start_at = 0.0
        head_look_bar = ttk.LabelFrame(self.mapper_page, text="Head Look (NHL Legacy)"); head_look_bar.pack(fill="x", padx=6, pady=(0, 4))
        self.head_look_enabled_var = tk.BooleanVar()
        self.head_look_invert_x_var = tk.BooleanVar()
        self.head_look_invert_y_var = tk.BooleanVar()
        self.head_look_rotation_var = tk.StringVar(value="Normal")
        self.head_look_port_var = tk.StringVar()
        self.head_look_status_var = tk.StringVar(value="no signal")
        ttk.Checkbutton(head_look_bar, text="Enabled", variable=self.head_look_enabled_var,
                        command=self.head_look_changed).pack(side="left", padx=(8, 12), pady=4)
        ttk.Checkbutton(head_look_bar, text="Invert X", variable=self.head_look_invert_x_var,
                        command=self.head_look_changed).pack(side="left", padx=4)
        ttk.Checkbutton(head_look_bar, text="Invert Y", variable=self.head_look_invert_y_var,
                        command=self.head_look_changed).pack(side="left", padx=4)
        ttk.Label(head_look_bar, text="Rotate joystick:").pack(side="left", padx=(12, 3))
        head_look_rotation_box = ttk.Combobox(head_look_bar, textvariable=self.head_look_rotation_var,
            values=("Normal", "Rotate right 90°", "Rotate left 90°", "Rotate 180°"), state="readonly", width=16)
        head_look_rotation_box.pack(side="left")
        head_look_rotation_box.bind("<<ComboboxSelected>>", lambda _: self.head_look_changed())
        ttk.Label(head_look_bar, text="Port").pack(side="left", padx=(12, 3))
        port_entry = ttk.Entry(head_look_bar, textvariable=self.head_look_port_var, width=7)
        port_entry.pack(side="left")
        port_entry.bind("<Return>", lambda _: self.head_look_changed())
        port_entry.bind("<FocusOut>", lambda _: self.head_look_changed())
        ttk.Label(head_look_bar, textvariable=self.head_look_status_var).pack(side="right", padx=8)
        self.refresh_head_look_controls()
        self._build_gyro_aim_bar()
        self._build_mouse_bar()
        self._build_wheel_bar()
        self._build_walk_bar()
        mapping_tabs = ttk.Notebook(self.mapper_page); mapping_tabs.pack(fill="both", expand=True)
        motion_page = ttk.Frame(mapping_tabs)
        rig_scroll = ScrollableDevicePage(mapping_tabs)
        mapping_tabs.add(motion_page, text="Joy-Con / gestures")
        mapping_tabs.add(rig_scroll, text="Rig → Xbox")
        self.rig_mapper = RigMapper(rig_scroll.body, profile, self.profile_changed, lambda: self.devices.rig_catalog)
        self.rig_mapper.pack(fill="both", expand=True)
        if profile.get("rig", {}).get("enabled") and not profile.get("rig", {}).get("merge_with_joycons"):
            mapping_tabs.select(rig_scroll)
        self.mapper_surface = XboxInputSurface(motion_page, profile, self.profile_changed, self.begin_macro_capture, self.haptics.play_effect)
        self.mapper_surface.pack(fill="both", expand=True, padx=4, pady=4)
        debug_bar = ttk.Frame(self.mapper_page); debug_bar.pack(fill="x", padx=6, pady=(0, 4))
        self.debug_summary = tk.StringVar(value="No gesture activity yet.")
        ttk.Label(debug_bar, textvariable=self.debug_summary).pack(side="left", fill="x", expand=True)
        ttk.Button(debug_bar, text="Export debug log", command=self.export_log).pack(side="right")
        self.devices.start(self._on_sample); root.after(10, self.pump); root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(1500, self.sync_hidhide)

    def sync_hidhide(self) -> None:
        """Refresh HidHide's volatile physical/streamed motion-pad children through the elevated task."""
        # schtasks.exe can take well over a second to return (Task Scheduler RPC overhead). Run it off
        # the Tk main thread so it can never stall pump()/input processing or freeze the virtual pad's
        # output to the game while it's in flight.
        def worker() -> None:
            try:
                result = subprocess.run(["schtasks.exe", "/Run", "/TN", "JoyMoCo-HidHide-Sync"],
                    capture_output=True, text=True, timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if result.returncode:
                    self.diagnostics.record("warning", {"hidhide_sync": result.stderr.strip() or result.stdout.strip()})
            except Exception as exc:
                self.diagnostics.record("warning", {"hidhide_sync": str(exc)})
        threading.Thread(target=worker, daemon=True).start()
        if self.root.winfo_exists(): self.root.after(15000, self.sync_hidhide)

    def _on_sample(self, sample) -> None:
        """SDL polling thread: map a sample straight through to the virtual pad."""
        self.latest[sample.hand] = sample
        # The rig (wheel, pedals, button box, pad) travels as the CONTROLLER sample purely to merge into the Xbox
        # output. With the controller slot set to "none" it's not a gesture source, so recordings must not see it
        # (its LB/RB etc. would otherwise become required steps of a Joy-Con gesture that can never fire).
        recordable = not (sample.hand == Hand.CONTROLLER and self.profile.get("assignments", {}).get("controller") == "none")
        if recordable: self.take_lab.feed_sample(sample)
        capture = self.capture_state
        if capture and recordable and (capture["controller"] == "both" or sample.hand.value == capture["controller"]):
            capture["samples"].append(sample)
        with self._engine_lock:
            if self.calibration_until: self.engine.calibration.collect(sample)
            try: self.engine.process(sample)
            except Exception as exc:
                self.engine.emergency_reset(str(exc))
                self.ui_events.put(lambda exc=exc: self.status.set(f"ERROR: {exc}"))

    def _swap_engine(self) -> None:
        with self._engine_lock:
            self.engine.emergency_reset("profile changed")
            self.engine = MappingEngine(self.profile, self.output, self.diagnostics, self.gesture_recognized,
                steering_callback=self.steering_toggled)
            self.engine.aim_toggle_callback = self._aim_toggled_in_hand

    # ---- Gyro Aim bar -------------------------------------------------------------------------------------------
    AIM_OUTPUTS = {"stick": "Stick (game)", "mouse_desktop": "Mouse (desktop test)", "mouse_game": "Mouse (PC game)"}

    def _aim_mapping(self) -> dict | None:
        aims = [m for m in self.profile.get("mappings", []) if m.get("source", {}).get("type") == "gyro_aim"]
        return next((m for m in aims if m["source"].get("output", "stick") == "stick"), aims[0] if aims else None)

    def _mouse_aim_mapping(self) -> dict | None:
        """Dual aim: a second gyro_aim in a mouse mode, on its own button (the Mouse pointer bar edits it)."""
        main = self._aim_mapping()
        return next((m for m in self.profile.get("mappings", []) if m is not main
                     and m.get("source", {}).get("type") == "gyro_aim" and m["source"].get("output") in MOUSE_OUTPUTS), None)

    def _build_mouse_bar(self) -> None:
        bar = ttk.LabelFrame(self.mapper_page, text="Mouse pointer (hold its button: the right Joy-Con points the Windows mouse; "
                                                   "ZR / R click only while held)")
        bar.pack(fill="x", padx=6, pady=(0, 4))
        self.mouse_on_var, self.mouse_mode_var = tk.BooleanVar(), tk.StringVar()
        self.mouse_button_var, self.mouse_sens_var = tk.StringVar(), tk.StringVar()
        self.mouse_widgets = []
        def add(widget, **pack):
            widget.pack(side="left", **pack); self.mouse_widgets.append(widget); return widget
        add(ttk.Checkbutton(bar, text="On", variable=self.mouse_on_var, command=self.mouse_changed), padx=(8, 10), pady=4)
        add(ttk.Label(bar, text="Hold"), padx=(0, 2))
        box = add(ttk.Combobox(bar, textvariable=self.mouse_button_var, values=MOUSE_BUTTONS, state="readonly", width=10))
        box.bind("<<ComboboxSelected>>", lambda _: self.mouse_changed())
        add(ttk.Label(bar, text="Mode"), padx=(10, 2))
        box = add(ttk.Combobox(bar, textvariable=self.mouse_mode_var, state="readonly", width=24,
                               values=(MOUSE_OUTPUTS["mouse_desktop"], MOUSE_OUTPUTS["mouse_game"])))
        box.bind("<<ComboboxSelected>>", lambda _: self.mouse_changed())
        add(ttk.Label(bar, text="Sensitivity"), padx=(10, 2))
        entry = add(ttk.Entry(bar, textvariable=self.mouse_sens_var, width=6))
        entry.bind("<Return>", lambda _: self.mouse_changed()); entry.bind("<FocusOut>", lambda _: self.mouse_changed())
        self.mouse_add_button = ttk.Button(bar, text="Add a mouse pointer button", command=self.mouse_add)
        self.mouse_status_var = tk.StringVar()
        ttk.Label(bar, textvariable=self.mouse_status_var, font=("Consolas", 10)).pack(side="right", padx=8)
        self.refresh_mouse_controls()

    def refresh_mouse_controls(self) -> None:
        mapping = self._mouse_aim_mapping()
        if not mapping:
            for widget in self.mouse_widgets: widget.pack_forget()
            if not self.mouse_add_button.winfo_manager(): self.mouse_add_button.pack(side="left", padx=8, pady=4)
            return
        if self.mouse_add_button.winfo_manager():
            self.mouse_add_button.pack_forget()
        if not self.mouse_widgets[0].winfo_manager():
            for i, widget in enumerate(self.mouse_widgets):
                widget.pack(side="left", padx=((8, 10) if i == 0 else (2, 2)), pady=4 if i == 0 else 0)
        source = mapping["source"]; gate = source.get("gate") or {}
        self.mouse_on_var.set(mapping.get("enabled", True))
        self.mouse_button_var.set(f"{gate.get('controller', 'right')} {str(gate.get('button', 'sl')).upper()}")
        self.mouse_mode_var.set(MOUSE_OUTPUTS.get(source.get("output"), MOUSE_OUTPUTS["mouse_desktop"]))
        self.mouse_sens_var.set(f"{float(source.get('sensitivity', 1.0)):g}")

    def mouse_changed(self) -> None:
        mapping = self._mouse_aim_mapping()
        if not mapping: return
        source = mapping["source"]
        mapping["enabled"] = self.mouse_on_var.get()
        hand, _, button = self.mouse_button_var.get().partition(" ")
        if button: source["gate"] = {"controller": hand, "button": button.lower()}
        source["output"] = next((k for k, v in MOUSE_OUTPUTS.items() if v == self.mouse_mode_var.get()), source.get("output"))
        try: source["sensitivity"] = round(max(0.05, min(20.0, float(self.mouse_sens_var.get()))), 4)
        except ValueError: pass
        self.refresh_mouse_controls(); self._mark_dirty()

    def mouse_add(self) -> None:
        main = self._aim_mapping()
        if not main: self.mouse_status_var.set("needs a gyro_aim mapping first"); return
        skip = {"stick", "stick_curve", "gyro_toggle", "anti_deadzone", "anti_deadzone_pitch", "full_stick_dps",
                "full_stick_dps_pitch", "aim_calibration", "gate", "output", "mouse"}
        source = {k: v for k, v in main["source"].items() if k not in skip}
        source.update(gate={"controller": "right", "button": "sl"}, output="mouse_desktop")
        mappings = self.profile.setdefault("mappings", [])
        mappings.insert(mappings.index(main) + 1, {
            "id": "aim-mouse", "enabled": True, "layer": main.get("layer", "default"),
            "comment": "Dual aim: hold this button to point the Windows mouse with the Joy-Con (ZR / R click only while "
                       "held); the main gyro aim keeps driving the game's right stick.",
            "source": source, "output": {"control": main.get("output", {}).get("control", "right_stick")}})
        self.refresh_mouse_controls(); self._mark_dirty()

    def _mouse_status(self) -> str:
        mapping = self._mouse_aim_mapping()
        if not mapping: return "none: add one to use the PC without switching the aim to Mouse"
        if not mapping.get("enabled", True): return "off"
        state = self.engine.aim_states.get(mapping["id"]); gate = mapping["source"].get("gate") or {}
        if state and state.gyro_active: return "POINTING the Windows mouse"
        return f"idle: hold {gate.get('controller', '?').upper()} {str(gate.get('button', '?')).upper()} to point"

    def _build_gyro_aim_bar(self) -> None:
        self.engine.aim_toggle_callback = self._aim_toggled_in_hand
        bar = ttk.LabelFrame(self.mapper_page, text="Gyro Aim (stick + gyro while aiming)"); bar.pack(fill="x", padx=6, pady=(0, 4))
        self.aim_gyro_var = tk.BooleanVar()
        self.aim_fields = {key: tk.StringVar() for key in ("sensitivity", "anti_deadzone", "full_stick_dps",
                                                            "anti_deadzone_pitch", "full_stick_dps_pitch")}
        self.aim_status_var = tk.StringVar(value="")
        self.aim_probe_job = None
        self.aim_add_button = ttk.Button(bar, text="Add gyro aim", command=self.aim_add)
        ttk.Checkbutton(bar, text="Gyro on", variable=self.aim_gyro_var, command=self.aim_changed).pack(side="left", padx=(8, 10), pady=4)
        self.aim_first_widget = bar.winfo_children()[-1]
        ttk.Label(bar, text="Hold").pack(side="left", padx=(0, 2))
        self.aim_gate_var = tk.StringVar()
        gate_box = ttk.Combobox(bar, textvariable=self.aim_gate_var, values=AIM_GATES, state="readonly", width=18)
        gate_box.pack(side="left", padx=(0, 8)); gate_box.bind("<<ComboboxSelected>>", lambda _: self.aim_changed())
        ttk.Label(bar, text="Output").pack(side="left", padx=(0, 2))
        self.aim_output_var = tk.StringVar()
        output_box = ttk.Combobox(bar, textvariable=self.aim_output_var, values=tuple(self.AIM_OUTPUTS.values()),
                                  state="readonly", width=20)
        output_box.pack(side="left", padx=(0, 8)); output_box.bind("<<ComboboxSelected>>", lambda _: self.aim_changed())
        for key, label in (("sensitivity", "Sensitivity"), ("anti_deadzone", "↔ Anti-DZ"), ("full_stick_dps", "↔ Full-stick °/s"),
                           ("anti_deadzone_pitch", "↕ Anti-DZ"), ("full_stick_dps_pitch", "↕ Full-stick °/s")):
            ttk.Label(bar, text=label).pack(side="left", padx=(6, 2))
            entry = ttk.Entry(bar, textvariable=self.aim_fields[key], width=6); entry.pack(side="left")
            entry.bind("<Return>", lambda _: self.aim_changed()); entry.bind("<FocusOut>", lambda _: self.aim_changed())
        self.aim_probe_axis = "x"
        self.aim_probe_button = ttk.Button(bar, text="Probe ↔ DZ", command=lambda: self.aim_probe_toggle("x"))
        self.aim_probe_button.pack(side="left", padx=(12, 2))
        self.aim_probe_pitch_button = ttk.Button(bar, text="Probe ↕ DZ", command=lambda: self.aim_probe_toggle("y"))
        self.aim_probe_pitch_button.pack(side="left", padx=2)
        ttk.Button(bar, text="Spin 10 s", command=self.aim_spin_test).pack(side="left", padx=2)
        ttk.Label(bar, textvariable=self.aim_status_var).pack(side="right", padx=8)
        self.refresh_aim_controls()

    # ---- Joy-Con Wheel bar --------------------------------------------------------------------------------------
    def _wheel_mapping(self) -> dict | None:
        return next((m for m in self.profile.get("mappings", []) if m.get("source", {}).get("type") == "imu_wheel"), None)

    def _build_wheel_bar(self) -> None:
        bar = ttk.LabelFrame(self.mapper_page, text="Joy-Con Wheel (hold your wheel button to steer)"); bar.pack(fill="x", padx=6, pady=(0, 4))
        self.wheel_enabled_var = tk.BooleanVar(); self.wheel_lock_var = tk.StringVar(); self.wheel_status_var = tk.StringVar()
        ttk.Checkbutton(bar, text="On", variable=self.wheel_enabled_var, command=self.wheel_changed).pack(side="left", padx=(8, 10), pady=4)
        ttk.Label(bar, text="Full lock °").pack(side="left", padx=(6, 2))
        entry = ttk.Entry(bar, textvariable=self.wheel_lock_var, width=6); entry.pack(side="left")
        entry.bind("<Return>", lambda _: self.wheel_changed()); entry.bind("<FocusOut>", lambda _: self.wheel_changed())
        ttk.Label(bar, textvariable=self.wheel_status_var, font=("Consolas", 10)).pack(side="right", padx=8)
        self.refresh_wheel_controls()

    def refresh_wheel_controls(self) -> None:
        mapping = self._wheel_mapping()
        from .imu_wheel import setting
        self.wheel_enabled_var.set(bool(mapping and mapping.get("enabled", True)))
        self.wheel_lock_var.set(f"{float(setting(mapping['source'], 'full_lock_deg')):g}" if mapping else "")

    def wheel_changed(self) -> None:
        mapping = self._wheel_mapping()
        if not mapping: return
        mapping["enabled"] = self.wheel_enabled_var.get()
        try: mapping["source"]["full_lock_deg"] = round(max(10.0, min(360.0, float(self.wheel_lock_var.get()))), 1)
        except ValueError: pass
        self.refresh_wheel_controls(); self._mark_dirty()

    def _wheel_status(self) -> str:
        mapping = self._wheel_mapping()
        if not mapping: return "no imu_wheel mapping in this profile"
        source = mapping["source"]
        if not source.get("hands") or not source.get("gate"): return "not calibrated: Take Lab → Guided wheel calibration"
        if not mapping.get("enabled", True): return "off"
        gate = source["gate"]; state = self.engine.wheel_states.get(mapping["id"])
        if not state or not state.active: return f"idle: hold {gate['controller'].upper()} {gate['button'].upper()} to steer"
        width = 21; pos = round((state.output + 1) / 2 * (width - 1))
        meter = "".join("|" if i == width // 2 and i != pos else "█" if i == pos else "─" for i in range(width))
        return f"STEERING {state.angle:+6.1f}°  [{meter}]  X {state.output:+.2f}  ({len(state.hands)} hand{'s' if len(state.hands) > 1 else ''})"

    # ---- Walk mode bar -------------------------------------------------------------------------------------------
    def _walk_mapping(self) -> dict | None:
        return next((m for m in self.profile.get("mappings", []) if m.get("source", {}).get("type") == "imu_walk"), None)

    def _build_walk_bar(self) -> None:
        bar = ttk.LabelFrame(self.mapper_page, text="Walk mode (pocket Joy-Cons: hold your walk button and walk)")
        bar.pack(fill="x", padx=6, pady=(0, 4))
        top = ttk.Frame(bar); top.pack(fill="x")
        self.walk_enabled_var = tk.BooleanVar(); self.walk_pace_var = tk.DoubleVar(value=1.0)
        self.walk_pace_text = tk.StringVar(); self.walk_status_var = tk.StringVar()
        ttk.Checkbutton(top, text="On", variable=self.walk_enabled_var, command=self.walk_changed).pack(side="left", padx=(8, 10), pady=4)
        ttk.Label(top, text="Pace to max the stick").pack(side="left", padx=(6, 2))
        ttk.Scale(top, from_=0.4, to=1.6, variable=self.walk_pace_var, length=160,
                  command=lambda _: self.walk_changed()).pack(side="left")
        ttk.Label(top, textvariable=self.walk_pace_text, width=22).pack(side="left", padx=(4, 0))
        ttk.Label(top, textvariable=self.walk_status_var, font=("Consolas", 10)).pack(side="right", padx=8)
        # Heading helpers (Take Lab -> Walk straight test scores each one on your own march).
        keep = ttk.Frame(bar); keep.pack(fill="x", pady=(0, 4))
        ttk.Label(keep, text="Keep straight:").pack(side="left", padx=(8, 4))
        self.walk_band_var, self.walk_stride_var, self.walk_rezero_var = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        for text, var in (("Straight band ±8°", self.walk_band_var), ("Turn once per stride", self.walk_stride_var),
                          ("Re-zero when I stand still", self.walk_rezero_var)):
            ttk.Checkbutton(keep, text=text, variable=var, command=self.walk_changed).pack(side="left", padx=4)
        ttk.Label(keep, text="Direction from").pack(side="left", padx=(12, 2))
        self.walk_direction_var = tk.StringVar(value=WALK_DIRECTIONS["legs"])
        box = ttk.Combobox(keep, textvariable=self.walk_direction_var, values=list(WALK_DIRECTIONS.values()),
                           state="readonly", width=30)
        box.pack(side="left"); box.bind("<<ComboboxSelected>>", lambda _: self.walk_changed())
        self.refresh_walk_controls()

    def _walk_pace_label(self, pace: float) -> str:
        return f"{pace:.0%} of your fast walk"

    def refresh_walk_controls(self) -> None:
        mapping = self._walk_mapping()
        from .imu_walk import setting
        self.walk_enabled_var.set(bool(mapping and mapping.get("enabled", True)))
        pace = float(setting(mapping["source"], "pace")) if mapping else 1.0
        self.walk_pace_var.set(pace); self.walk_pace_text.set(self._walk_pace_label(pace) if mapping else "")
        source = mapping["source"] if mapping else {}
        self.walk_band_var.set(float(setting(source, "straight_deadband_deg")) > 0)
        self.walk_stride_var.set(bool(setting(source, "stride_heading")))
        self.walk_rezero_var.set(float(setting(source, "still_rezero_s")) > 0)
        self.walk_direction_var.set(WALK_DIRECTIONS.get(setting(source, "direction"), WALK_DIRECTIONS["legs"]))

    def walk_changed(self) -> None:
        mapping = self._walk_mapping()
        if not mapping: return
        mapping["enabled"] = self.walk_enabled_var.get()
        pace = round(max(0.4, min(1.6, float(self.walk_pace_var.get()))), 2)
        source = mapping["source"]
        source["pace"] = pace
        band = self.walk_band_var.get()
        if band != (float(source.get("straight_deadband_deg", 0)) > 0):
            source["straight_deadband_deg"], source["straight_pull_dps"] = (8.0, 2.0) if band else (0.0, 0.0)
        source["stride_heading"] = self.walk_stride_var.get()
        if self.walk_rezero_var.get() != (float(source.get("still_rezero_s", 0)) > 0):
            source["still_rezero_s"] = 1.0 if self.walk_rezero_var.get() else 0.0
        source["direction"] = next((k for k, v in WALK_DIRECTIONS.items() if v == self.walk_direction_var.get()), "legs")
        self.walk_pace_text.set(self._walk_pace_label(pace)); self._mark_dirty()

    def _walk_status(self) -> str:
        mapping = self._walk_mapping()
        if not mapping: return "not set up: Take Lab → Guided walk setup"
        source = mapping["source"]
        if not source.get("legs") or not source.get("gate"): return "not set up: Take Lab → Guided walk setup"
        if not mapping.get("enabled", True): return "off"
        gate = source["gate"]; state = self.engine.walk_states.get(mapping["id"])
        if not state or not state.active: return f"idle: hold {gate['controller'].upper()} {gate['button'].upper()} to walk"
        bar = "█" * round(state.pace * 10) + "·" * (10 - round(state.pace * 10))
        return f"WALKING  turned {shape_heading(state.heading, source):+5.0f}°  pace [{bar}] {state.pace:.2f}  ({len(state.legs)} leg{'s' if len(state.legs) > 1 else ''})"

    def refresh_aim_controls(self) -> None:
        mapping = self._aim_mapping()
        source = mapping["source"] if mapping else {}
        from .gyro_aim import setting
        self.aim_gyro_var.set(bool(setting(source, "gyro_enabled")) if mapping else False)
        gate = source.get("gate")
        self.aim_gate_var.set("" if not mapping else AIM_ALWAYS if not gate
                              else f"{gate.get('controller', 'left')} {str(gate.get('button', 'zl')).upper()}")
        if mapping and self.aim_add_button.winfo_manager(): self.aim_add_button.pack_forget()
        elif not mapping and not self.aim_add_button.winfo_manager():
            self.aim_add_button.pack(side="left", padx=(8, 4), pady=4, before=self.aim_first_widget)
        self.aim_output_var.set(self.AIM_OUTPUTS.get(setting(source, "output"), self.AIM_OUTPUTS["stick"]) if mapping else "")
        from .gyro_aim import pitch_value
        for key, var in self.aim_fields.items():
            value = pitch_value(source, key[:-6]) if key.endswith("_pitch") else setting(source, key)
            var.set(f"{float(value):g}" if mapping else "")

    def aim_changed(self) -> None:
        mapping = self._aim_mapping()
        if not mapping: self.aim_status_var.set("no gyro aim yet: click Add gyro aim"); return
        source = mapping["source"]
        source["gyro_enabled"] = self.aim_gyro_var.get()
        chosen = next((key for key, label in self.AIM_OUTPUTS.items() if label == self.aim_output_var.get()), None)
        if chosen: source["output"] = chosen
        hand, _, button = self.aim_gate_var.get().partition(" ")
        if self.aim_gate_var.get() == AIM_ALWAYS: source.pop("gate", None)
        elif button: source["gate"] = {"controller": hand, "button": button.lower()}
        limits = {"sensitivity": (0.05, 20.0), "anti_deadzone": (0.0, 0.9), "full_stick_dps": (10.0, 2000.0),
                  "anti_deadzone_pitch": (0.0, 0.9), "full_stick_dps_pitch": (10.0, 2000.0)}
        for key, var in self.aim_fields.items():
            try: source[key] = round(max(limits[key][0], min(limits[key][1], float(var.get()))), 4)
            except ValueError: pass
            var.set(f"{source.get(key):g}" if key in source else var.get())
        self._mark_dirty()

    def aim_add(self) -> None:
        """Give a profile gyro aim from the GUI: the right Joy-Con adds gyro to the right stick while left ZL is held
        (change the button with Hold). It includes the physical stick, so a plain right-stick mapping is switched off."""
        if self._aim_mapping(): return
        mappings = self.profile.setdefault("mappings", [])
        plain = [m for m in mappings if m.get("source", {}).get("type") == "stick"
                 and m.get("output", {}).get("control") == "right_stick" and m.get("enabled", True)]
        stick = {"controller": "right", "deadzone": 0.12}
        if plain:
            old = plain[0]["source"]
            stick.update({k: old[k] for k in ("controller", "stick", "rotation") if k in old})
            for m in plain: m["enabled"] = False
        mappings.append({"id": "aim", "enabled": True, "layer": "default",
            "comment": "Right stick always aims; the right Joy-Con's gyro adds fine aim while the Hold button is held. "
                       "Run Take Lab → Guided aim calibration to fit it to how you point.",
            "source": {"type": "gyro_aim", "controller": "right", "stick": stick,
                       "gate": {"controller": "left", "button": "zl"}, "gyro_enabled": True, "output": "stick"},
            "output": {"control": "right_stick"}})
        self.refresh_aim_controls(); self.refresh_mouse_controls(); self._mark_dirty()
        self.aim_status_var.set("added: hold left ZL to aim, then run Take Lab → Guided aim calibration")

    def _aim_toggled_in_hand(self, enabled: bool) -> None:
        self.ui_events.put(lambda: (self.aim_gyro_var.set(enabled), self._mark_dirty()))

    def _mark_dirty(self) -> None:
        self.dirty = True
        self.status.set(f"Profile: {self.profile['name']} (unsaved) | Layer: default")

    def aim_probe_toggle(self, axis: str = "x") -> None:
        """Ramp the right stick 0.01 every 0.5 s (right for "x", up for "y"). Click again the moment the game camera
        starts to creep: the previous step becomes that direction's Anti-DZ (the game's inner dead zone). Do it while
        aiming (hold ZL)."""
        buttons = {"x": (self.aim_probe_button, "Probe ↔ DZ", "anti_deadzone"),
                   "y": (self.aim_probe_pitch_button, "Probe ↕ DZ", "anti_deadzone_pitch")}
        if self.aim_probe_job is None:
            self.aim_probe_axis = axis
            self.engine.aim_probe = (0.0, 0.0)
            buttons[axis][0].configure(text="Camera moved!")
            def step() -> None:
                current = self.engine.aim_probe or (0.0, 0.0)
                value = round((current[0] if axis == "x" else current[1]) + 0.01, 2)
                if value > 0.6: self.aim_probe_toggle(axis); return
                self.engine.aim_probe = (value, 0.0) if axis == "x" else (0.0, value)
                self.aim_probe_job = self.root.after(500, step)
            self.aim_probe_job = self.root.after(500, step)
        else:
            axis = self.aim_probe_axis
            self.root.after_cancel(self.aim_probe_job); self.aim_probe_job = None
            current = self.engine.aim_probe or (0.0, 0.0)
            value = current[0] if axis == "x" else current[1]
            self.engine.aim_probe = None
            button, label, key = buttons[axis]
            button.configure(text=label)
            if 0.0 < value <= 0.6:
                self.aim_fields[key].set(f"{max(0.0, value - 0.01):.2f}"); self.aim_changed()

    def aim_spin_test(self) -> None:
        """Hold the right stick fully right for 10 s (hold ZL to measure the *aiming* speed). Count the camera's
        full turns; JoyMoCo then sets Full-stick °/s = turns × 36."""
        from tkinter import simpledialog
        self.engine.aim_probe = (1.0, 0.0)
        def done() -> None:
            self.engine.aim_probe = None
            turns = simpledialog.askfloat("Spin test", "How many full 360° turns did the camera make in 10 s?\n(e.g. 2.5)",
                parent=self.root, minvalue=0.1, maxvalue=50.0)
            if turns: self.aim_fields["full_stick_dps"].set(f"{turns * 36:g}"); self.aim_changed()
        self.root.after(10_000, done)

    def _aim_status(self) -> str:
        from .gyro_aim import setting
        mapping = self._aim_mapping()
        if not mapping: return "no gyro aim yet: click Add gyro aim"
        if self.engine.aim_probe is not None:
            return f"PROBE: right stick x {self.engine.aim_probe[0]:+.2f}  y {self.engine.aim_probe[1]:+.2f}"
        state = self.engine.aim_states.get(mapping["id"])
        if not state: return "waiting for Joy-Cons"
        for other in self.profile.get("mappings", []):  # dual aim: a second, mouse-mode gyro_aim on its own button
            o = self.engine.aim_states.get(other.get("id"))
            if other is not mapping and o and o.gyro_active and setting(other["source"], "output") != "stick":
                return "MOUSE  (dual aim: pointing the Windows mouse while its button is held)"
        yaw, pitch = state.last_rates; x, y = state.last_output
        target = "stick" if setting(mapping["source"], "output") == "stick" else "mouse"
        return (f"{'AIMING' if state.gyro_active else 'idle'}  yaw {yaw:+6.1f}  pitch {pitch:+6.1f} °/s  "
                + (f"→ stick {x:+.2f} {y:+.2f}" if target == "stick" else "→ Windows mouse"))

    def pump(self) -> None:
        while not self.ui_events.empty(): self.ui_events.get()()
        if self.capture_state and self.capture_state.get("until") and perf_counter() >= self.capture_state["until"]:
            self._finish_capture()
        now = perf_counter()
        if self.calibration_start_at:
            remaining = self.calibration_start_at - now
            if remaining <= 0:
                with self._engine_lock: self.calibration_start_at = 0.0; self.engine.calibration.begin(); self.calibration_until = now + 2.0
                self.calibration_status.set("CALIBRATING — keep every controller still for 2.0 seconds")
            else: self.calibration_status.set(f"Get into your neutral position… {remaining:.1f} seconds")
        if self.calibration_until:
            remaining = self.calibration_until - perf_counter()
            if remaining <= 0:
                with self._engine_lock: self.engine.calibration.finish(); self.calibration_until = 0
                self.calibration_status.set("Calibration captured. Move each controller and verify axis signs in Devices, then save.")
            else: self.calibration_status.set(f"Keep the connected controller(s) still: {remaining:.1f} seconds remaining")
        present = []
        for hand in Hand:
            s = self.latest.get(hand)
            if not s: continue
            present.append(hand)
            values = ("connected" if s.connected else "offline", "?" if s.battery_percent is None else f"{s.battery_percent:3d}%",
                      f"{s.stick_x:+.3f}  {s.stick_y:+.3f}", f"{s.stick2_x:+.3f}  {s.stick2_y:+.3f}",
                      f"{s.trigger_left:.2f}  {s.trigger_right:.2f}", self._vector(s.gyro_dps), self._vector(s.acceleration_g),
                      self._vector(s.orientation_deg), " ".join(sorted(s.buttons)) or "—")
            if self.device_tree.exists(hand.value): self.device_tree.item(hand.value, values=values)
            else: self.device_tree.insert("", "end", iid=hand.value, text=hand.value.upper(), values=values)
        for iid in self.device_tree.get_children():
            if Hand(iid) not in present: self.device_tree.delete(iid)
        self._refresh_assignment_controls()
        self._refresh_rig_controls()
        self.take_lab.tick()
        if present == [Hand.PRIMARY]:
            self.device_note.set("One combined DS4 motion stream is arriving from Apollo/Moonlight. It cannot contain two independent Joy-Con IMUs. Configure the client to expose two separate motion-capable controllers to obtain LEFT and RIGHT streams.")
        elif len(present) > 1:
            self.device_note.set(f"{len(present)} independent motion sources connected: {', '.join(hand.value.upper() for hand in present)}.")
        elif present: self.device_note.set(f"One motion source connected: {present[0].value.upper()}.")
        else: self.device_note.set("No motion-capable controller detected.")
        last = self.diagnostics.events[-1] if self.diagnostics.events else None
        steering = "ON" if self.engine.gyro_steering_enabled else "off"
        self.debug_summary.set(f"Latency {self.diagnostics.processing_latency_ms:5.2f} ms  |  Gyro steering {steering}  |  Layers {', '.join(sorted(self.engine.layers))}  |  Last event: {last or 'none'}")
        head_look = self.engine.head_look
        if not head_look.enabled:
            self.head_look_status_var.set("disabled")
        elif head_look.is_active():
            self.head_look_status_var.set(f"sending {head_look.last_yaw:+.2f} / {head_look.last_pitch:+.2f}")
        else:
            self.head_look_status_var.set(f"enabled, no {head_look.controller} stick seen")
        self.aim_status_var.set(self._aim_status())
        self.mouse_status_var.set(self._mouse_status())
        self.wheel_status_var.set(self._wheel_status())
        self.walk_status_var.set(self._walk_status())
        self.root.after(33, self.pump)

    @staticmethod
    def _vector(value) -> str:
        return f"{value.x:+08.3f}  {value.y:+08.3f}  {value.z:+08.3f}"

    def _refresh_assignment_controls(self) -> None:
        signature = tuple(sorted((key, value["name"], value["player"]) for key, value in self.devices.device_catalog.items()))
        if signature == self._catalog_signature: return
        self._catalog_signature = signature
        display_to_key = {"Auto": "auto", "None": "none"}
        for key, info in sorted(self.devices.device_catalog.items(), key=lambda item: (item[1]["player"], item[0])):
            player = info["player"] + 1 if info["player"] >= 0 else "?"
            display_to_key[f"{info['name']} · player {player} · {key}"] = key
        self.assignment_display_to_key = display_to_key
        key_to_display = {key: display for display, key in display_to_key.items()}
        for hand, box in self.assignment_boxes.items():
            box.configure(values=tuple(display_to_key))
            configured = self.profile.get("assignments", {}).get(hand.value, "auto")
            self.assignment_vars[hand].set(key_to_display.get(configured, "Auto"))

    def _refresh_rig_controls(self) -> None:
        catalog = self.devices.rig_catalog
        present = set(catalog)
        wheel_key = (next((key for key, info in catalog.items() if "wheel" in info["name"].lower()), None)
                     or next((key for key, info in catalog.items() if "base" in info["name"].lower()), None)
                     or next((key for key, info in catalog.items() if "racing" in info["name"].lower()), None))
        pedal_key = next((key for key, info in catalog.items() if "pedal" in info["name"].lower()), None)
        for key, info in sorted(catalog.items(), key=lambda item: item[1]["name"].lower()):
            name = info["name"]; lowered = name.lower()
            if info.get("gamepad"):
                mapping = "handheld Xbox pad: sticks/triggers/buttons/D-pad merge with the rig (map as gamepad:*)"
            elif key == pedal_key:
                mapping = "axis 0 → accelerator (RT), axis 1 → brake (LT)"
            elif key == wheel_key:
                mapping = "axis 0 → steering (left stick X); buttons → Xbox buttons"
            else:
                mapping = "detected; explicit rig profile mapping required"
            if self.rig_tree.exists(key): self.rig_tree.item(key, text=name, values=(info["axes"], info["buttons"], mapping))
            else: self.rig_tree.insert("", "end", iid=key, text=name, values=(info["axes"], info["buttons"], mapping))
        for iid in self.rig_tree.get_children():
            if iid not in present: self.rig_tree.delete(iid)
        if catalog:
            self.rig_note.set(f"{len(catalog)} physical rig device(s) feed the single virtual CONTROLLER row below/above. "
                              "Named wheel/pedal devices are mapped automatically.")
        else:
            self.rig_note.set("No raw wheel or pedal devices detected. Connect/power the rig, then wait up to one second.")

    def assign_device(self, hand: Hand) -> None:
        selected = self.assignment_vars[hand].get(); key = self.assignment_display_to_key.get(selected, "auto")
        assignments = self.profile.setdefault("assignments", {})
        if key not in {"auto", "none"}:
            for other in self.assignable_hands:
                if other != hand and assignments.get(other.value) == key: assignments[other.value] = "auto"
        assignments[hand.value] = key
        self.devices.set_assignments(assignments)
        self._catalog_signature = None
        self.dirty = True
        self.status.set(f"Profile: {self.profile['name']} (unsaved) | reassigned {hand.value}")

    def export_log(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".json")
        if path: self.diagnostics.export(path)

    def open_motion_recorder(self) -> None:
        MotionRecorderDialog(self.root, self.profile, self.begin_motion_capture, self.profile_changed)

    def begin_motion_capture(self, controller: str, duration: float, callback) -> None:
        if self.capture_state: raise RuntimeError("A motion capture is already active")
        available = {hand.value for hand, sample in self.latest.items() if sample.connected}
        required = {controller} if controller != "both" else {"left", "right"}
        missing = required - available
        if missing: raise RuntimeError(f"Controller(s) not providing live samples: {', '.join(sorted(missing))}")
        self.capture_state = {"controller": controller, "until": perf_counter() + max(.5, min(4.0, duration)), "samples": [], "callback": callback}

    def begin_macro_capture(self, capture_motion: bool, callback) -> None:
        if self.capture_state: raise RuntimeError("A recording is already active")
        if not any(sample.connected for sample in self.latest.values()): raise RuntimeError("No controller is providing live samples")
        self.capture_state = {"controller": "both", "until": perf_counter() + 4.0, "samples": [], "callback": callback,
            "capture_motion": capture_motion}

    def _finish_capture(self) -> None:
        if not self.capture_state: return
        capture, self.capture_state = self.capture_state, None
        self.root.after_idle(lambda c=capture: c["callback"](c["samples"]))

    def begin_calibration(self) -> None:
        if self.calibration_start_at or self.calibration_until: return
        self.calibration_start_at = perf_counter() + 3.0

    def recenter(self) -> None:
        self.engine.recenter(); self.calibration_status.set("Neutral orientation recentered from the latest samples.")

    def open_pointer_settings(self) -> None:
        config = self.profile.get("pointer_mode", {})
        dialog = tk.Toplevel(self.root); dialog.title("Pointer Mode"); dialog.transient(self.root); dialog.grab_set()
        form = ttk.Frame(dialog, padding=12); form.pack(fill="both", expand=True)
        enabled = tk.BooleanVar(value=config.get("enabled", False))
        ttk.Checkbutton(form, text="Enable button-gated IMU pointer", variable=enabled).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
        controllers = tuple(hand.value for hand in Hand if hand != Hand.CONTROLLER)
        known_buttons = ("a", "b", "x", "y", "up", "down", "left", "right", "shoulder", "trigger",
            "minus", "plus", "home", "capture", "ls", "rs", "sl", "sr", "zl", "zr", "lb", "rb", "back", "start")
        bindings = {}
        for row, (key, label) in enumerate((("hold", "Pointer Mode Hold"), ("left", "Left Mouse Click"), ("right", "Right Mouse Click")), 1):
            current = config.get("bindings", {}).get(key, {})
            controller = tk.StringVar(value=current.get("controller", "right")); button = tk.StringVar(value=current.get("button", ""))
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Combobox(form, textvariable=controller, values=controllers, state="readonly", width=12).grid(row=row, column=1, padx=4)
            ttk.Combobox(form, textvariable=button, values=known_buttons, width=12).grid(row=row, column=2, padx=4)
            bindings[key] = (controller, button)
        invert_x = tk.BooleanVar(value=config.get("invert_x", False)); invert_y = tk.BooleanVar(value=config.get("invert_y", False))
        ttk.Checkbutton(form, text="Invert X", variable=invert_x).grid(row=4, column=0, sticky="w", pady=(8, 3))
        ttk.Checkbutton(form, text="Invert Y", variable=invert_y).grid(row=4, column=1, sticky="w", pady=(8, 3))
        axes = config.get("axes", ["z", "y"])
        horizontal_axis = tk.StringVar(value=axes[0]); vertical_axis = tk.StringVar(value=axes[1])
        for row, label, variable in ((5, "Horizontal motion axis", horizontal_axis), (6, "Vertical motion axis", vertical_axis)):
            ttk.Label(form, text=label).grid(row=row, column=0, columnspan=2, sticky="w", pady=3)
            ttk.Combobox(form, textvariable=variable, values=("x", "y", "z"), state="readonly", width=12).grid(row=row, column=2, padx=4)
        ttk.Label(form, text="Use the Devices orientation X/Y/Z readings to identify each motion axis.\n"
            "Invert X reverses cursor left/right; Invert Y reverses up/down.\n"
            "Release and hold the pointer button again to set a fresh center.", wraplength=460).grid(
                row=7, column=0, columnspan=4, sticky="w", pady=(4, 8))
        values = {}
        specs = (("sensitivity_x", "Horizontal sensitivity (px/°)", 20.0), ("sensitivity_y", "Vertical sensitivity (px/°)", 20.0),
            ("deadzone_deg", "Deadzone (°)", .75), ("smoothing", "Smoothing (0–0.95)", .25),
            ("max_velocity", "Maximum velocity (px/s)", 2200.0), ("response_curve", "Response curve", 1.0))
        for row, (key, label, default) in enumerate(specs, 8):
            value = tk.StringVar(value=str(config.get(key, default))); values[key] = value
            ttk.Label(form, text=label).grid(row=row, column=0, columnspan=2, sticky="w", pady=3)
            ttk.Entry(form, textvariable=value, width=12).grid(row=row, column=2, padx=4)
        def apply() -> None:
            try: numeric = {key: float(value.get()) for key, value in values.items()}
            except ValueError: messagebox.showerror("Invalid setting", "Pointer numeric settings must be numbers.", parent=dialog); return
            if enabled.get() and not bindings["hold"][1].get().strip():
                messagebox.showerror("Missing hold binding", "Choose a Pointer Mode Hold button.", parent=dialog); return
            if horizontal_axis.get() == vertical_axis.get():
                messagebox.showerror("Invalid axes", "Choose different horizontal and vertical motion axes.", parent=dialog); return
            self.profile["pointer_mode"] = {"enabled": enabled.get(), "bindings": {
                key: {"controller": controller.get(), "button": button.get().strip()}
                for key, (controller, button) in bindings.items() if button.get().strip()},
                "axes": [horizontal_axis.get(), vertical_axis.get()], "invert_x": invert_x.get(), "invert_y": invert_y.get(), **numeric}
            dialog.destroy(); self.profile_changed()
        buttons = ttk.Frame(form); buttons.grid(row=14, column=0, columnspan=4, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="left", padx=4)
        ttk.Button(buttons, text="Apply", command=apply).pack(side="left")

    def steering_toggled(self, enabled: bool, hand: Hand) -> None:
        if enabled:
            self.haptics.play_effect({"side": hand.value, "steps": [
                {"intensity": .55, "duration_ms": 45, "gap_ms": 45},
                {"intensity": .55, "duration_ms": 45}]})
        else:
            self.haptics.play_effect({"side": hand.value, "intensity": .32, "duration_ms": 110})

    def open_gyro_steering_settings(self) -> None:
        config = self.profile.get("gyro_steering", {})
        dialog = tk.Toplevel(self.root); dialog.title("Gyro Steering"); dialog.transient(self.root); dialog.grab_set()
        form = ttk.Frame(dialog, padding=12); form.pack(fill="both", expand=True)
        enabled = tk.BooleanVar(value=config.get("enabled", False))
        controller = tk.StringVar(value=config.get("controller", "primary"))
        toggle = tk.StringVar(value=config.get("toggle_button", "capture"))
        axis = tk.StringVar(value=config.get("axis", "z")); invert = tk.BooleanVar(value=config.get("invert", False))
        ttk.Checkbutton(form, text="Enable toggleable tilt steering", variable=enabled).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        choices = (("Controller", controller, tuple(hand.value for hand in Hand if hand != Hand.CONTROLLER)),
                   ("Toggle button", toggle, ("capture", "home", "plus", "minus", "ls", "rs")),
                   ("Wheel-roll orientation axis", axis, ("x", "y", "z")))
        for row, (label, variable, options) in enumerate(choices, 1):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Combobox(form, textvariable=variable, values=options, state="readonly", width=16).grid(row=row, column=1, sticky="ew", padx=6)
        ttk.Checkbutton(form, text="Invert steering", variable=invert).grid(row=4, column=0, columnspan=2, sticky="w", pady=5)
        numeric = {}
        specs = (("hold_ms", "Toggle hold (ms)", 500), ("full_lock_deg", "Full lock (degrees)", 45.0),
                 ("deadzone_deg", "Deadzone (degrees)", 3.0), ("response_curve", "Response curve", 1.35),
                 ("smoothing", "Smoothing (0–0.95)", .25))
        for row, (key, label, default) in enumerate(specs, 5):
            variable = tk.StringVar(value=str(config.get(key, default))); numeric[key] = variable
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Entry(form, textvariable=variable, width=12).grid(row=row, column=1, sticky="ew", padx=6)
        ttk.Label(form, text="Hold the toggle button to enable/disable. Enabling captures the current angle as center.",
                  wraplength=420).grid(row=10, column=0, columnspan=2, sticky="w", pady=(8, 0))
        def apply() -> None:
            try: values = {key: float(variable.get()) for key, variable in numeric.items()}
            except ValueError:
                messagebox.showerror("Invalid setting", "Gyro steering numeric settings must be numbers.", parent=dialog); return
            values["hold_ms"] = max(100, int(values["hold_ms"])); values["full_lock_deg"] = max(1.0, values["full_lock_deg"])
            values["deadzone_deg"] = max(0.0, min(values["full_lock_deg"] - .01, values["deadzone_deg"]))
            values["response_curve"] = max(.1, values["response_curve"]); values["smoothing"] = max(0.0, min(.95, values["smoothing"]))
            self.profile["gyro_steering"] = {"enabled": enabled.get(), "controller": controller.get(),
                "toggle_button": toggle.get(), "axis": axis.get(), "invert": invert.get(), **values}
            dialog.destroy(); self.profile_changed()
        buttons = ttk.Frame(form); buttons.grid(row=11, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="left", padx=4)
        ttk.Button(buttons, text="Apply", command=apply).pack(side="left")

    def save_calibration(self) -> None:
        self.profile["calibration"] = self.engine.calibration_payload()
        self.save_profile()
        self.calibration_status.set(f"Calibration saved atomically to {self.profile_path.name}.")

    def profile_changed(self) -> None:
        self.devices.set_rig(self.profile.get("rig", {}))
        self.rig_mapper.refresh()
        self._swap_engine()
        self.mapper_surface.refresh()
        self.refresh_head_look_controls()
        self.refresh_aim_controls(); self.refresh_mouse_controls()
        self.refresh_wheel_controls()
        self.refresh_walk_controls()
        self.dirty = True
        self.status.set(f"Profile: {self.profile['name']} (unsaved) | Layer: default")

    def refresh_head_look_controls(self) -> None:
        """Sync the Head Look checkboxes/port field from self.engine.head_look
        -- called after (re)building the engine, e.g. on profile load/switch,
        so the tactile controls never drift from what's actually publishing."""
        head_look = self.engine.head_look
        self.head_look_enabled_var.set(head_look.enabled)
        self.head_look_invert_x_var.set(head_look.invert_x)
        self.head_look_invert_y_var.set(head_look.invert_y)
        rotations = {"normal": "Normal", "clockwise": "Rotate right 90°", "counterclockwise": "Rotate left 90°", "180": "Rotate 180°"}
        self.head_look_rotation_var.set(rotations.get(head_look.rotation, "Normal"))
        self.head_look_port_var.set(str(head_look.address[1]))

    def head_look_changed(self) -> None:
        """Applies the Head Look controls live (no restart needed) and
        persists the choice into the profile's head_look block."""
        head_look = self.engine.head_look
        head_look.set_enabled(self.head_look_enabled_var.get())
        head_look.invert_x = self.head_look_invert_x_var.get()
        head_look.invert_y = self.head_look_invert_y_var.get()
        rotation_keys = {"Normal": "normal", "Rotate right 90°": "clockwise", "Rotate left 90°": "counterclockwise", "Rotate 180°": "180"}
        head_look.rotation = rotation_keys.get(self.head_look_rotation_var.get(), "normal")
        try:
            port = max(1, min(65535, int(self.head_look_port_var.get())))
        except ValueError:
            port = head_look.address[1]
        self.head_look_port_var.set(str(port))
        head_look.set_port(port)
        config = self.profile.setdefault("head_look", {})
        config.update({
            "enabled": head_look.enabled, "controller": head_look.controller,
            "axis_x": head_look.axis_x, "axis_y": head_look.axis_y,
            "invert_x": head_look.invert_x, "invert_y": head_look.invert_y,
            "rotation": head_look.rotation,
            "host": head_look.address[0], "port": port,
        })
        self.dirty = True
        self.status.set(f"Profile: {self.profile['name']} (unsaved) | Layer: default")

    def new_profile(self) -> None:
        if not self._discard_allowed(): return
        name = simpledialog.askstring("New profile", "Profile name:", parent=self.root)
        if not name: return
        fresh = {"profile_version": 1, "name": name, "game": {"name": "Any game", "executable": None},
                 # Extra slots default off so hardware that happens to be connected (a spare Joy-Con, a
                 # gamepad) can't silently feed a profile that was never authored to use it.
                 "assignments": {"left": "auto", "right": "auto", "left_leg": "none", "right_leg": "none", "controller": "none"},
                 "calibration": {"left": {}, "right": {}},
                 "filtering": {"alpha": .42}, "dead_zones": {"sticks": .12, "gyro_dps": 8},
                 "pointer_mode": {"enabled": False, "bindings": {}, "axes": ["z", "y"],
                     "sensitivity_x": 20.0, "sensitivity_y": 20.0, "deadzone_deg": .75,
                     "smoothing": .25, "max_velocity": 2200.0, "response_curve": 1.0,
                     "invert_x": False, "invert_y": False},
                 "gyro_steering": {"enabled": False, "controller": "primary", "toggle_button": "capture",
                     "hold_ms": 500, "axis": "z", "invert": False, "full_lock_deg": 45.0,
                     "deadzone_deg": 3.0, "response_curve": 1.35, "smoothing": .25},
                 "mappings": [], "gestures": [], "macros": [], "layers": [{"id": "default", "activation": "always"}],
                 "rumble": {"enabled": True, "scale": .7, "game_generated": True, "mapper_feedback": True}}
        self._replace_profile(fresh); self.profile_path = ROOT / "profiles" / ("".join(c if c.isalnum() or c in "-_" else "-" for c in name.lower()) + ".json"); self.dirty = True; self.refresh_profile_list()

    def open_profile(self) -> None:
        if not self._discard_allowed(): return
        path = filedialog.askopenfilename(filetypes=[("JoyMoCo profile", "*.json"), ("All files", "*.*")])
        if not path: return
        try: loaded = ProfileService.load(path)
        except Exception as exc: messagebox.showerror("Cannot open profile", str(exc), parent=self.root); return
        self.profile_path = Path(path); self._replace_profile(loaded); self.dirty = False

    def refresh_profile_list(self) -> None:
        paths = sorted((ROOT / "profiles").glob("*.json")); self._local_profiles = {path.stem: path for path in paths}
        self.profile_box.configure(values=tuple(self._local_profiles))
        resolved = self.profile_path.resolve()
        selected = next((name for name, path in self._local_profiles.items() if path.resolve() == resolved), "")
        self.profile_choice.set(selected)

    def load_local_profile(self) -> None:
        path = self._local_profiles.get(self.profile_choice.get())
        if not path or not self._discard_allowed(): return
        try: loaded = ProfileService.load(path)
        except Exception as exc: messagebox.showerror("Cannot load profile", str(exc), parent=self.root); return
        self.profile_path = path; self._replace_profile(loaded); self.dirty = False

    def import_profile(self) -> None:
        source = filedialog.askopenfilename(title="Import JoyMoCo profile", filetypes=[("JoyMoCo profile", "*.json")])
        if not source: return
        try: loaded = ProfileService.load(source)
        except Exception as exc: messagebox.showerror("Cannot import profile", str(exc), parent=self.root); return
        suggested = "".join(c if c.isalnum() or c in "-_" else "-" for c in loaded.get("name", Path(source).stem).lower())
        name = simpledialog.askstring("Import profile", "Save imported profile as:", initialvalue=suggested, parent=self.root)
        if not name: return
        destination = ROOT / "profiles" / f"{name}.json"; ProfileService.save(loaded, destination)
        self.profile_path = destination; self._replace_profile(loaded); self.dirty = False; self.refresh_profile_list()

    def export_profile(self) -> None:
        path = filedialog.asksaveasfilename(title="Export profile", defaultextension=".json", initialfile=self.profile_path.name,
            filetypes=[("JoyMoCo profile", "*.json")])
        if path: ProfileService.save(self.profile, path)

    def _replace_profile(self, loaded: dict) -> None:
        with self._engine_lock: self.engine.emergency_reset("profile changed"); self.profile.clear(); self.profile.update(loaded)
        self.devices.set_assignments(self.profile.get("assignments", {})); self._catalog_signature = None
        self.devices.set_rig(self.profile.get("rig", {}))
        self.rig_mapper.refresh()
        self._swap_engine()
        self.mapper_surface.refresh()
        self.refresh_head_look_controls()
        self.refresh_aim_controls(); self.refresh_mouse_controls()
        self.refresh_wheel_controls()
        self.refresh_walk_controls()
        self.take_lab.profile_replaced()
        self.status.set(f"Profile: {self.profile['name']} | Layer: default")

    def gesture_recognized(self, definition: dict, event) -> None:
        effect_id = definition.get("feedback_effect", "none")
        if effect_id == "none": return
        effect = next((item for item in self.profile.get("rumble_effects", []) if item.get("id") == effect_id), None)
        if effect:
            routed = dict(effect); routed["side"] = definition.get("feedback_side", effect.get("side", "both"))
            self.haptics.play_effect(routed)

    def save_profile(self) -> None:
        try: ProfileService.save(self.profile, self.profile_path)
        except Exception as exc: messagebox.showerror("Cannot save profile", str(exc), parent=self.root); return
        self.dirty = False; self.status.set(f"{self.profile['name']} · saved"); self.refresh_profile_list()

    def save_profile_as(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JoyMoCo profile", "*.json")])
        if path: self.profile_path = Path(path); self.save_profile(); self.refresh_profile_list()

    def _discard_allowed(self) -> bool:
        return not self.dirty or messagebox.askyesno("Unsaved changes", "Discard unsaved profile changes?", parent=self.root)

    def close(self) -> None:
        if not self._discard_allowed(): return
        self.engine.emergency_reset("application close"); self.output.close(); self.haptics.close(); self.devices.stop(); self.root.destroy()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(); parser.add_argument("--profile", default=str(ROOT / "profiles" / "blank.json")); parser.add_argument("--virtual", action="store_true")
    args = parser.parse_args(argv); profile = ProfileService.load(args.profile)
    root = tk.Tk(); DesktopUI(root, profile, Path(args.profile), args.virtual); root.mainloop(); return 0


if __name__ == "__main__": raise SystemExit(main())
