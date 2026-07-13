from __future__ import annotations

import argparse
import queue
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from time import perf_counter

from .devices import SdlJoyConService
from .diagnostics import DiagnosticsService
from .engine import MappingEngine
from .editor import MotionRecorderDialog, XboxInputSurface
from .haptics import RumbleBridge
from .model import Hand
from .output import NullVirtualGamepad, VGamepadXbox360
from .profile import ProfileService


ROOT = Path(__file__).resolve().parents[2]


class DesktopUI:
    def __init__(self, root: tk.Tk, profile: dict, profile_path: Path, virtual: bool) -> None:
        self.root, self.profile, self.profile_path = root, profile, profile_path
        self.dirty = False
        root.title("JoyMoCo — Joy-Con Motion Mapper")
        root.geometry("1040x700")
        self.queue, self.latest = queue.SimpleQueue(), {}
        self.capture_state = None
        self.diagnostics = DiagnosticsService()
        self.devices = SdlJoyConService(assignments=profile.get("assignments", {}))
        self.haptics = RumbleBridge(self.devices, profile.get("rumble", {}), self.diagnostics)
        self.output = VGamepadXbox360(self.haptics.game_rumble) if virtual else NullVirtualGamepad()
        self.engine = MappingEngine(profile, self.output, self.diagnostics, self.gesture_recognized)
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
        self.devices_page, self.mapper_page = ttk.Frame(notebook), ttk.Frame(notebook)
        notebook.add(self.devices_page, text="Devices"); notebook.add(self.mapper_page, text="Mapper")
        columns = ("state", "battery", "stick", "gyro", "accel", "orientation", "buttons")
        self.device_tree = ttk.Treeview(self.devices_page, columns=columns, show="tree headings", height=6)
        self.device_tree.heading("#0", text="Source"); self.device_tree.column("#0", width=90, stretch=False)
        specs = (("state", "State", 80), ("battery", "Battery", 65), ("stick", "Stick X / Y", 115),
                 ("gyro", "Gyro °/s X / Y / Z", 185), ("accel", "Accel g X / Y / Z", 170),
                 ("orientation", "Orientation ° X / Y / Z", 190), ("buttons", "Buttons", 180))
        for key, title, width in specs:
            self.device_tree.heading(key, text=title); self.device_tree.column(key, width=width, stretch=key == "buttons")
        self.device_tree.pack(fill="x", padx=8, pady=8)
        self.device_note = tk.StringVar(value="Waiting for a motion-capable controller…")
        ttk.Label(self.devices_page, textvariable=self.device_note, wraplength=980).pack(anchor="w", padx=10, pady=(0, 8))
        assignment_bar = ttk.LabelFrame(self.devices_page, text="Logical device assignment"); assignment_bar.pack(fill="x", padx=8, pady=(0, 8))
        self.assignment_vars = {hand: tk.StringVar(value="Auto") for hand in (Hand.LEFT, Hand.RIGHT)}
        self.assignment_boxes = {}
        self.assignment_display_to_key = {"Auto": "auto"}; self._catalog_signature = None
        for hand in (Hand.LEFT, Hand.RIGHT):
            ttk.Label(assignment_bar, text=f"{hand.value.title()}:").pack(side="left", padx=(8, 3))
            box = ttk.Combobox(assignment_bar, textvariable=self.assignment_vars[hand], state="readonly", width=35, values=("Auto",))
            box.pack(side="left", padx=(0, 12), pady=5); box.bind("<<ComboboxSelected>>", lambda _, h=hand: self.assign_device(h))
            self.assignment_boxes[hand] = box
        controls = ttk.Frame(self.devices_page); controls.pack(fill="x")
        ttk.Button(controls, text="Rumble left", command=lambda: self.haptics.mapper_pulse(Hand.LEFT, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Rumble right", command=lambda: self.haptics.mapper_pulse(Hand.RIGHT, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Rumble both", command=lambda: self.haptics.mapper_pulse(None, .6, 150)).pack(side="left")
        ttk.Button(controls, text="Emergency reset", command=lambda: self.engine.emergency_reset("user")).pack(side="right")
        calibration_bar = ttk.LabelFrame(self.mapper_page, text="Profile and calibration"); calibration_bar.pack(fill="x", padx=6, pady=4)
        self.calibration_status = tk.StringVar(value="Hold the connected controller(s) still before calibrating.")
        ttk.Label(calibration_bar, textvariable=self.calibration_status).pack(side="left", padx=8)
        calibration_controls = ttk.Frame(calibration_bar); calibration_controls.pack(side="right", padx=6, pady=4)
        ttk.Button(calibration_controls, text="Calibrate gyro + neutral", command=self.begin_calibration).pack(side="left", padx=4)
        ttk.Button(calibration_controls, text="Quick recenter", command=self.recenter).pack(side="left", padx=4)
        ttk.Button(calibration_controls, text="Save to profile", command=self.save_calibration).pack(side="left", padx=4)
        self.calibration_until = 0.0; self.calibration_start_at = 0.0
        self.mapper_surface = XboxInputSurface(self.mapper_page, profile, self.profile_changed, self.begin_macro_capture, self.haptics.play_effect)
        self.mapper_surface.pack(fill="both", expand=True, padx=4, pady=4)
        debug_bar = ttk.Frame(self.mapper_page); debug_bar.pack(fill="x", padx=6, pady=(0, 4))
        self.debug_summary = tk.StringVar(value="No gesture activity yet.")
        ttk.Label(debug_bar, textvariable=self.debug_summary).pack(side="left", fill="x", expand=True)
        ttk.Button(debug_bar, text="Export debug log", command=self.export_log).pack(side="right")
        self.devices.start(self.queue.put); root.after(10, self.pump); root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(1500, self.sync_hidhide)

    def sync_hidhide(self) -> None:
        """Refresh HidHide's volatile Joy-Con HID children through the pre-installed elevated task."""
        try:
            result = subprocess.run(["schtasks.exe", "/Run", "/TN", "JoyMoCo-HidHide-Sync"],
                capture_output=True, text=True, timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode:
                self.diagnostics.record("warning", {"hidhide_sync": result.stderr.strip() or result.stdout.strip()})
        except Exception as exc:
            self.diagnostics.record("warning", {"hidhide_sync": str(exc)})
        finally:
            if self.root.winfo_exists(): self.root.after(15000, self.sync_hidhide)

    def pump(self) -> None:
        while not self.queue.empty():
            sample = self.queue.get(); self.latest[sample.hand] = sample
            if self.capture_state and (self.capture_state["controller"] == "both" or sample.hand.value == self.capture_state["controller"]):
                self.capture_state["samples"].append(sample)
            if self.calibration_until: self.engine.calibration.collect(sample)
            try: self.engine.process(sample)
            except Exception as exc: self.engine.emergency_reset(str(exc)); self.status.set(f"ERROR: {exc}")
        if self.capture_state and self.capture_state.get("until") and perf_counter() >= self.capture_state["until"]:
            self._finish_capture()
        now = perf_counter()
        if self.calibration_start_at:
            remaining = self.calibration_start_at - now
            if remaining <= 0:
                self.calibration_start_at = 0.0; self.engine.calibration.begin(); self.calibration_until = now + 2.0
                self.calibration_status.set("CALIBRATING — keep every controller still for 2.0 seconds")
            else: self.calibration_status.set(f"Get into your neutral position… {remaining:.1f} seconds")
        if self.calibration_until:
            remaining = self.calibration_until - perf_counter()
            if remaining <= 0:
                self.engine.calibration.finish(); self.calibration_until = 0
                self.calibration_status.set("Calibration captured. Move each controller and verify axis signs in Devices, then save.")
            else: self.calibration_status.set(f"Keep the connected controller(s) still: {remaining:.1f} seconds remaining")
        present = []
        for hand in Hand:
            s = self.latest.get(hand)
            if not s: continue
            present.append(hand)
            values = ("connected" if s.connected else "offline", "?" if s.battery_percent is None else f"{s.battery_percent:3d}%",
                      f"{s.stick_x:+.3f}  {s.stick_y:+.3f}", self._vector(s.gyro_dps), self._vector(s.acceleration_g),
                      self._vector(s.orientation_deg), " ".join(sorted(s.buttons)) or "—")
            if self.device_tree.exists(hand.value): self.device_tree.item(hand.value, values=values)
            else: self.device_tree.insert("", "end", iid=hand.value, text=hand.value.upper(), values=values)
        for iid in self.device_tree.get_children():
            if Hand(iid) not in present: self.device_tree.delete(iid)
        self._refresh_assignment_controls()
        if present == [Hand.PRIMARY]:
            self.device_note.set("One combined DS4 motion stream is arriving from Apollo/Moonlight. It cannot contain two independent Joy-Con IMUs. Configure the client to expose two separate motion-capable controllers to obtain LEFT and RIGHT streams.")
        elif Hand.LEFT in present and Hand.RIGHT in present:
            self.device_note.set("Two independent motion sources connected: LEFT and RIGHT.")
        elif present: self.device_note.set(f"One motion source connected: {present[0].value.upper()}.")
        else: self.device_note.set("No motion-capable controller detected.")
        recent = list(self.diagnostics.events)[-20:]
        last = recent[-1] if recent else None
        self.debug_summary.set(f"Latency {self.diagnostics.processing_latency_ms:5.2f} ms  |  Layers {', '.join(sorted(self.engine.layers))}  |  Last event: {last or 'none'}")
        self.root.after(33, self.pump)

    @staticmethod
    def _vector(value) -> str:
        return f"{value.x:+08.3f}  {value.y:+08.3f}  {value.z:+08.3f}"

    def _refresh_assignment_controls(self) -> None:
        signature = tuple(sorted((key, value["name"], value["player"]) for key, value in self.devices.device_catalog.items()))
        if signature == self._catalog_signature: return
        self._catalog_signature = signature
        display_to_key = {"Auto": "auto"}
        for key, info in sorted(self.devices.device_catalog.items(), key=lambda item: (item[1]["player"], item[0])):
            player = info["player"] + 1 if info["player"] >= 0 else "?"
            display_to_key[f"{info['name']} · player {player} · {key}"] = key
        self.assignment_display_to_key = display_to_key
        key_to_display = {key: display for display, key in display_to_key.items()}
        for hand, box in self.assignment_boxes.items():
            box.configure(values=tuple(display_to_key))
            configured = self.profile.get("assignments", {}).get(hand.value, "auto")
            self.assignment_vars[hand].set(key_to_display.get(configured, "Auto"))

    def assign_device(self, hand: Hand) -> None:
        selected = self.assignment_vars[hand].get(); key = self.assignment_display_to_key.get(selected, "auto")
        assignments = self.profile.setdefault("assignments", {})
        if key != "auto":
            for other in (Hand.LEFT, Hand.RIGHT):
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

    def save_calibration(self) -> None:
        self.profile["calibration"] = self.engine.calibration_payload()
        self.save_profile()
        self.calibration_status.set(f"Calibration saved atomically to {self.profile_path.name}.")

    def profile_changed(self) -> None:
        self.engine.emergency_reset("profile edited")
        self.engine = MappingEngine(self.profile, self.output, self.diagnostics, self.gesture_recognized)
        self.mapper_surface.refresh()
        self.dirty = True
        self.status.set(f"Profile: {self.profile['name']} (unsaved) | Layer: default")

    def new_profile(self) -> None:
        if not self._discard_allowed(): return
        name = simpledialog.askstring("New profile", "Profile name:", parent=self.root)
        if not name: return
        fresh = {"profile_version": 1, "name": name, "game": {"name": "Any game", "executable": None},
                 "assignments": {"left": "auto", "right": "auto"}, "calibration": {"left": {}, "right": {}},
                 "filtering": {"alpha": .42}, "dead_zones": {"sticks": .12, "gyro_dps": 8},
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
        self.engine.emergency_reset("profile changed"); self.profile.clear(); self.profile.update(loaded)
        self.devices.set_assignments(self.profile.get("assignments", {})); self._catalog_signature = None
        self.engine = MappingEngine(self.profile, self.output, self.diagnostics, self.gesture_recognized)
        self.mapper_surface.refresh()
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
