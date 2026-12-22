#!/usr/bin/env python3
"""Tkinter GUI + System Tray for Forza Horizon 6 -> Discord Rich Presence."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from typing import Any

import fh6_discord_rpc as core

BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WORK_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_PATH = WORK_DIR / "config.json"
CARS_PATH = WORK_DIR / "cars.json"
BUNDLED_CARS_PATH = BUNDLE_DIR / "cars.json"
ZONES_PATH = WORK_DIR / "zones.json"
IMAGE_CACHE_PATH = WORK_DIR / "image_cache.json"


def _effective_cars_path() -> Path:
    return CARS_PATH if CARS_PATH.exists() else BUNDLED_CARS_PATH


def load_config() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "client_id": "",
        "port": 20440,
        "unit": "kmh",
        "forward": "",
        "menu_image": "",
        "menu_status": "Selecting a Car",
        "button_url": "",
        "enable_buttons": True,
        "auto_clear_exit": True,
        "show_coords": False,
        "test_mode": False,
        "auto_images": True,
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update(saved)
        except Exception:
            pass
    return defaults


def save_config(cfg: dict[str, Any]) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


def open_in_editor(path: Path) -> None:
    if not path.exists():
        if path.name == "cars.json" and BUNDLED_CARS_PATH.exists():
            path.write_text(BUNDLED_CARS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        elif path.name == "cars.json":
            path.write_text("{}\n", encoding="utf-8")
        else:
            path.write_text('{\n  "zones": []\n}\n', encoding="utf-8")
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:
        messagebox.showerror("Could not open file", f"{path}\n\n{exc}")


class FH6PresenceApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Forza Horizon 6 — Discord Rich Presence")
        self.root.geometry("610x640")
        self.root.resizable(False, False)
        icon_file = BUNDLE_DIR / "fh6_icon.ico"
        if icon_file.exists():
            try:
                self.root.iconbitmap(str(icon_file))
            except Exception:
                pass

        self.cfg = load_config()
        self.stop_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.menu_lock = threading.Lock()
        self.active_menu_status = str(self.cfg.get("menu_status", "Selecting a Car"))
        self.active_cars_db: core.CarDatabase | None = None
        self.pending_unknown_ordinal: int | None = None
        self.tray_icon: Any = None
        self._quitting = False

        self._apply_dark_theme()
        self._build_ui()
        self._setup_tray()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_window)
        self.root.after(150, self._drain_queue)

    def _apply_dark_theme(self) -> None:
        bg = "#1a1a20"
        card = "#24242c"
        inp = "#2d2d38"
        fg = "#f0f0f5"
        muted = "#a0a0b0"
        accent = "#ff4060"
        accent_hover = "#ff5c77"
        border = "#383846"

        self.root.configure(bg=bg)
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure(".", background=bg, foreground=fg, fieldbackground=inp, bordercolor=border, font=("Segoe UI", 9))
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground=fg)
        style.configure("Muted.TLabel", background=card, foreground=muted)
        style.configure("Card.TLabel", background=card, foreground=fg)
        style.configure("CardTitle.TLabel", background=card, foreground=fg, font=("Segoe UI", 10, "bold"))
        style.configure("TCheckbutton", background=bg, foreground=fg, indicatorcolor=inp, focuscolor=bg)
        style.map("TCheckbutton", background=[("active", bg)], indicatorcolor=[("selected", accent)])
        style.configure("TRadiobutton", background=bg, foreground=fg, indicatorcolor=inp, focuscolor=bg)
        style.map("TRadiobutton", background=[("active", bg)], indicatorcolor=[("selected", accent)])

        style.configure("TEntry", fieldbackground=inp, foreground=fg, insertcolor=fg, bordercolor=border, padding=4)
        style.configure("TCombobox", fieldbackground=inp, background=inp, foreground=fg, arrowcolor=fg, bordercolor=border, padding=3)
        style.map("TCombobox", fieldbackground=[("readonly", inp)], foreground=[("readonly", fg)], selectbackground=[("readonly", inp)], selectforeground=[("readonly", fg)])

        style.configure("TButton", background=card, foreground=fg, bordercolor=border, padding=(10, 5))
        style.map("TButton", background=[("active", "#32323e"), ("disabled", "#1f1f26")], foreground=[("disabled", "#666675")])

        style.configure("Accent.TButton", background=accent, foreground="#ffffff", bordercolor=accent, font=("Segoe UI", 9, "bold"), padding=(12, 5))
        style.map("Accent.TButton", background=[("active", accent_hover), ("pressed", "#e03250")])

        style.configure("TLabelframe", background=card, bordercolor=border, relief="solid", borderwidth=1)
        style.configure("TLabelframe.Label", background=card, foreground=accent, font=("Segoe UI", 9, "bold"))

        self._dark_palette = {"bg": bg, "card": card, "inp": inp, "fg": fg, "muted": muted, "border": border}

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 3}
        frame = ttk.Frame(self.root, padding=12)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Discord Application Client ID:").grid(row=0, column=0, sticky="w", **pad)
        self.client_id_var = tk.StringVar(value=str(self.cfg.get("client_id", "")))
        ttk.Entry(frame, textvariable=self.client_id_var, width=38).grid(row=0, column=1, sticky="ew", **pad)

        ttk.Label(frame, text="UDP Port (default 20440):").grid(row=1, column=0, sticky="w", **pad)
        row1 = ttk.Frame(frame)
        row1.grid(row=1, column=1, sticky="w", **pad)
        self.port_var = tk.StringVar(value=str(self.cfg.get("port", 20440)))
        ttk.Entry(row1, textvariable=self.port_var, width=10).pack(side="left", padx=(0, 16))
        self.unit_var = tk.StringVar(value=str(self.cfg.get("unit", "kmh")))
        ttk.Radiobutton(row1, text="km/h", variable=self.unit_var, value="kmh").pack(side="left", padx=(0, 8))
        ttk.Radiobutton(row1, text="mph", variable=self.unit_var, value="mph").pack(side="left")

        ttk.Label(frame, text="Status When in Menus:").grid(row=2, column=0, sticky="w", **pad)
        self.menu_status_var = tk.StringVar(value=self.active_menu_status)
        menu_combo = ttk.Combobox(
            frame, textvariable=self.menu_status_var, values=core.MENU_STATES, state="readonly", width=30
        )
        menu_combo.grid(row=2, column=1, sticky="w", **pad)
        menu_combo.bind("<<ComboboxSelected>>", self._on_menu_status_change)

        ttk.Label(frame, text="Menu / Car Select Image (optional):").grid(row=3, column=0, sticky="w", **pad)
        self.menu_image_var = tk.StringVar(value=str(self.cfg.get("menu_image", "")))
        ttk.Entry(frame, textvariable=self.menu_image_var, width=38).grid(row=3, column=1, sticky="ew", **pad)

        ttk.Label(frame, text="Discord Button URL (optional):").grid(row=4, column=0, sticky="w", **pad)
        self.button_url_var = tk.StringVar(value=str(self.cfg.get("button_url", "")))
        ttk.Entry(frame, textvariable=self.button_url_var, width=38).grid(row=4, column=1, sticky="ew", **pad)

        ttk.Label(frame, text="Forward UDP (optional host:port):").grid(row=5, column=0, sticky="w", **pad)
        self.forward_var = tk.StringVar(value=str(self.cfg.get("forward", "")))
        ttk.Entry(frame, textvariable=self.forward_var, width=30).grid(row=5, column=1, sticky="w", **pad)

        # Checkboxes
        opts = ttk.Frame(frame)
        opts.grid(row=6, column=0, columnspan=2, sticky="w", padx=8, pady=4)
        self.auto_images_var = tk.BooleanVar(value=bool(self.cfg.get("auto_images", True)))
        self.enable_buttons_var = tk.BooleanVar(value=bool(self.cfg.get("enable_buttons", True)))
        self.auto_clear_var = tk.BooleanVar(value=bool(self.cfg.get("auto_clear_exit", True)))
        self.coords_var = tk.BooleanVar(value=bool(self.cfg.get("show_coords", False)))
        self.test_var = tk.BooleanVar(value=bool(self.cfg.get("test_mode", False)))

        ttk.Checkbutton(opts, text="Auto-fetch Forza Wiki car & region renders", variable=self.auto_images_var).pack(anchor="w")
        ttk.Checkbutton(opts, text="Show clickable button (Forza Wiki car page or custom URL)", variable=self.enable_buttons_var).pack(anchor="w")
        ttk.Checkbutton(opts, text="Clear Discord status automatically when FH6 isn't running", variable=self.auto_clear_var).pack(anchor="w")

        opts2 = ttk.Frame(frame)
        opts2.grid(row=7, column=0, columnspan=2, sticky="w", padx=8, pady=2)
        ttk.Checkbutton(opts2, text="Show raw (X, Z) coords outside zones", variable=self.coords_var).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(opts2, text="Test mode (simulate driving)", variable=self.test_var).pack(side="left")

        # Main buttons
        btns = ttk.Frame(frame)
        btns.grid(row=8, column=0, columnspan=2, sticky="ew", padx=8, pady=6)
        self.toggle_btn = ttk.Button(btns, text="Start", style="Accent.TButton", command=self._toggle)
        self.toggle_btn.pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Edit cars.json", command=lambda: open_in_editor(CARS_PATH)).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Edit zones.json", command=lambda: open_in_editor(ZONES_PATH)).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Hide to Tray", command=self._hide_to_tray).pack(side="left")

        # Inline "Name Unknown Car" box
        unk_box = ttk.LabelFrame(frame, text="Quick Save Unknown Car", padding=6)
        unk_box.grid(row=9, column=0, columnspan=2, sticky="ew", padx=8, pady=(2, 6))
        self.unknown_label_var = tk.StringVar(value="No unknown car detected.")
        self.unknown_name_var = tk.StringVar(value="")
        ttk.Label(unk_box, textvariable=self.unknown_label_var, width=24, style="Card.TLabel").pack(side="left", padx=(2, 6))
        self.unknown_entry = ttk.Entry(unk_box, textvariable=self.unknown_name_var, width=26, state="disabled")
        self.unknown_entry.pack(side="left", padx=(0, 6), fill="x", expand=True)
        self.unknown_save_btn = ttk.Button(unk_box, text="Save", command=self._save_unknown_car, state="disabled")
        self.unknown_save_btn.pack(side="left")

        # Live status preview
        status_box = ttk.LabelFrame(frame, text="Live Status Preview", padding=8)
        status_box.grid(row=10, column=0, columnspan=2, sticky="ew", padx=8, pady=(2, 6))
        self.status_details_var = tk.StringVar(value="Stopped")
        self.status_state_var = tk.StringVar(value="Configure FH6 Data Out → 127.0.0.1 : 20440")
        self.status_meta_var = tk.StringVar(value="Peak: 0 km/h   |   Region img: —   |   Car img: —")
        ttk.Label(status_box, textvariable=self.status_details_var, style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(status_box, textvariable=self.status_state_var, style="Card.TLabel").pack(anchor="w")
        ttk.Label(status_box, textvariable=self.status_meta_var, style="Muted.TLabel").pack(anchor="w", pady=(2, 0))

        # Log area
        self.log_text = scrolledtext.ScrolledText(frame, height=7, state="disabled", font=("Consolas", 9), bg="#141419", fg="#d8d8e4", insertbackground="#f0f0f5", relief="flat", highlightthickness=1, highlightbackground="#383846", highlightcolor="#ff4060")
        self.log_text.grid(row=11, column=0, columnspan=2, sticky="nsew", padx=8, pady=(2, 2))

        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(11, weight=1)

    def _setup_tray(self) -> None:
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            return

        img = Image.new("RGBA", (64, 64), (24, 24, 30, 255))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((4, 4, 60, 60), radius=12, fill=(255, 64, 96, 255))
        draw.text((13, 22), "FH6", fill=(255, 255, 255, 255))

        def _set_menu(state: str):
            def _handler(_icon: Any, _item: Any) -> None:
                self.ui_queue.put(("set_menu", state))
            return _handler

        menu = pystray.Menu(
            pystray.MenuItem("Show Window", lambda _i, _m: self.ui_queue.put(("show", None)), default=True),
            pystray.MenuItem(
                "Menu Status",
                pystray.Menu(*[pystray.MenuItem(s, _set_menu(s)) for s in core.MENU_STATES]),
            ),
            pystray.MenuItem("Start / Stop", lambda _i, _m: self.ui_queue.put(("toggle", None))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda _i, _m: self.ui_queue.put(("quit", None))),
        )
        self.tray_icon = pystray.Icon("FH6DiscordRPC", img, "FH6 Discord Rich Presence", menu)
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def _hide_to_tray(self) -> None:
        if self.tray_icon:
            self.root.withdraw()
        else:
            messagebox.showinfo(
                "System Tray Unavailable",
                "Install pystray and Pillow (pip install -r requirements.txt) to enable hiding to the system tray.",
            )

    def _on_close_window(self) -> None:
        if self.tray_icon and self.worker_thread and self.worker_thread.is_alive() and not self._quitting:
            self.root.withdraw()
            return
        self._quit_app()

    def _quit_app(self) -> None:
        self._quitting = True
        self.stop_event.set()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()

    def _save_unknown_car(self) -> None:
        ordinal = self.pending_unknown_ordinal
        name = self.unknown_name_var.get().strip()
        if not ordinal or not name or not self.active_cars_db:
            return
        try:
            self.active_cars_db.save_car(ordinal, name, target_path=CARS_PATH)
            self._log(f"Saved CarOrdinal {ordinal} as '{name}' in cars.json.")
            self.pending_unknown_ordinal = None
            self.unknown_label_var.set("Saved!")
            self.unknown_name_var.set("")
            self.unknown_entry.configure(state="disabled")
            self.unknown_save_btn.configure(state="disabled")
        except Exception as exc:
            messagebox.showerror("Save Failed", str(exc))

    def _on_menu_status_change(self, _event: Any = None) -> None:
        with self.menu_lock:
            self.active_menu_status = self.menu_status_var.get()
        self._log(f"Menu status set to: {self.active_menu_status}")

    def _log(self, msg: str) -> None:
        self.ui_queue.put(("log", msg))

    def _set_status(self, details: str, state: str, meta: str) -> None:
        self.ui_queue.put(("status", (details, state, meta)))

    def _drain_queue(self) -> None:
        try:
            while True:
                kind, value = self.ui_queue.get_nowait()
                if kind == "log":
                    self.log_text.configure(state="normal")
                    self.log_text.insert("end", f"{value}\n")
                    self.log_text.see("end")
                    self.log_text.configure(state="disabled")
                elif kind == "status":
                    details, state, meta = value
                    self.status_details_var.set(details)
                    self.status_state_var.set(state)
                    self.status_meta_var.set(meta)
                elif kind == "unknown":
                    ordinal, cls_label, pi, dt = value
                    self.pending_unknown_ordinal = ordinal
                    self.unknown_label_var.set(f"#{ordinal} ({cls_label} {pi} {dt}):")
                    self.unknown_entry.configure(state="normal")
                    self.unknown_save_btn.configure(state="normal")
                elif kind == "set_menu":
                    self.menu_status_var.set(value)
                    self._on_menu_status_change()
                elif kind == "show":
                    self.root.deiconify()
                    self.root.lift()
                elif kind == "toggle":
                    self._toggle()
                elif kind == "quit":
                    self._quit_app()
                    return
                elif kind == "stopped":
                    self.toggle_btn.configure(text="Start")
        except queue.Empty:
            pass
        self.root.after(150, self._drain_queue)

    def _toggle(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            self.stop_event.set()
            self.toggle_btn.configure(text="Start")
            self._log("Stopping...")
            return

        client_id = self.client_id_var.get().strip()
        try:
            port = int(self.port_var.get().strip())
        except ValueError:
            messagebox.showerror("Invalid Port", "Please enter a valid UDP port number (e.g. 20440).")
            return

        forward_spec = self.forward_var.get().strip()
        forward_target = None
        if forward_spec:
            try:
                forward_target = core.parse_target(forward_spec)
            except Exception:
                messagebox.showerror("Invalid Forward Address", "Use host:port format (e.g. 127.0.0.1:20441).")
                return

        cfg = {
            "client_id": client_id,
            "port": port,
            "unit": self.unit_var.get(),
            "forward": forward_spec,
            "menu_image": self.menu_image_var.get().strip(),
            "menu_status": self.menu_status_var.get(),
            "button_url": self.button_url_var.get().strip(),
            "enable_buttons": bool(self.enable_buttons_var.get()),
            "auto_clear_exit": bool(self.auto_clear_var.get()),
            "show_coords": bool(self.coords_var.get()),
            "test_mode": bool(self.test_var.get()),
            "auto_images": bool(self.auto_images_var.get()),
        }
        save_config(cfg)
        with self.menu_lock:
            self.active_menu_status = cfg["menu_status"]

        self.stop_event.clear()
        self.toggle_btn.configure(text="Stop")
        self.worker_thread = threading.Thread(
            target=self._run_worker,
            args=(cfg, forward_target),
            daemon=True,
        )
        self.worker_thread.start()

    def _run_worker(self, cfg: dict[str, Any], forward_target: tuple[str, int] | None) -> None:
        cars = core.CarDatabase(_effective_cars_path())
        self.active_cars_db = cars
        zones = core.ZoneLookup(ZONES_PATH)
        auto_images = core.AutoImageFetcher(IMAGE_CACHE_PATH, enabled=bool(cfg["auto_images"]))
        self._log(
            f"Loaded {len(cars.cars)} built-in cars, {len(zones.zones)} zones | "
            f"Auto-images: {'ON' if cfg['auto_images'] else 'OFF'}"
        )
        rpc = None
        if cfg["client_id"]:
            try:
                rpc = core.connect_discord(cfg["client_id"])
                self._log("Connected to Discord Rich Presence.")
            except Exception as exc:
                self._log(f"Discord not connected (preview only): {exc}")
                rpc = None
        else:
            self._log("No Client ID entered — running in preview-only mode.")

        sock = None
        fwd_sock = None
        if not cfg["test_mode"]:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.bind(("127.0.0.1", cfg["port"]))
                sock.settimeout(0.5)
                self._log(f"Listening for FH6 UDP telemetry on 127.0.0.1:{cfg['port']}")
            except OSError as exc:
                self._log(f"UDP bind error: {exc}")
                self.ui_queue.put(("stopped", None))
                return
            if forward_target:
                fwd_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._log(f"Forwarding UDP packets to {forward_target[0]}:{forward_target[1]}")
        else:
            self._log("Test mode active (sending simulated FH6 packets).")

        latest_packet: core.TelemetryPacket | None = None
        latest_time = 0.0
        last_car: tuple[str, str] | None = None
        last_sent: dict[str, Any] | None = None
        last_update = 0.0
        last_proc_check = 0.0
        game_running = True
        top_speed = 0.0
        unit_label = "mph" if cfg["unit"] == "mph" else "km/h"
        tick = 0
        start_time = int(time.time())
        logged_unknowns: set[int] = set()

        try:
            while not self.stop_event.is_set():
                if cfg["test_mode"]:
                    data = core.build_synthetic_packet(tick)
                    tick += 1
                    latest_packet = core.TelemetryPacket.from_bytes(data)
                    latest_time = time.monotonic()
                    last_car = cars.resolve(latest_packet)
                    top_speed = max(top_speed, latest_packet.speed(cfg["unit"]))
                    time.sleep(0.5)
                else:
                    assert sock is not None
                    try:
                        data, _ = sock.recvfrom(2048)
                        if fwd_sock and forward_target:
                            try:
                                fwd_sock.sendto(data, forward_target)
                            except OSError:
                                pass
                        if len(data) >= core.PACKET_SIZE:
                            pkt = core.TelemetryPacket.from_bytes(data)
                            latest_packet = pkt
                            latest_time = time.monotonic()
                            if pkt.car_ordinal > 0:
                                last_car = cars.resolve(pkt)
                                top_speed = max(top_speed, pkt.speed(cfg["unit"]))
                            if pkt.car_ordinal > 0 and pkt.car_ordinal not in cars.cars and pkt.car_ordinal not in logged_unknowns:
                                logged_unknowns.add(pkt.car_ordinal)
                                self._log(f"Unknown CarOrdinal {pkt.car_ordinal} — use Quick Save box above.")
                                self.ui_queue.put(("unknown", (pkt.car_ordinal, pkt.class_label, pkt.car_pi, pkt.drivetrain_label)))
                    except socket.timeout:
                        pass

                now = time.monotonic()
                if now - last_update < 5.0:
                    continue
                last_update = now

                if cfg["auto_clear_exit"] and not cfg["test_mode"] and (now - last_proc_check >= 10.0):
                    last_proc_check = now
                    game_running = core.is_fh6_running()

                if cfg["auto_clear_exit"] and not cfg["test_mode"] and not game_running:
                    if last_sent is not None:
                        last_sent = None
                        if rpc:
                            try:
                                rpc.clear()
                            except Exception:
                                pass
                    self._set_status("Waiting for Forza Horizon 6...", "Status cleared while game is closed", f"Peak: {top_speed:.0f} {unit_label}")
                    continue

                age = now - latest_time if latest_time else float("inf")
                active_pkt = latest_packet if (latest_packet is not None and age <= 3.0) else None
                with self.menu_lock:
                    menu_status = self.active_menu_status

                payload = core.format_presence(
                    active_pkt, cars=cars, zones=zones, unit=cfg["unit"],
                    show_coords=cfg["show_coords"], start_time=start_time,
                    large_image=None, small_image=None,
                    menu_status=menu_status, menu_image=cfg["menu_image"] or None,
                    last_car=last_car, auto_images=auto_images,
                    top_speed=top_speed, button_url=cfg["button_url"] or None,
                    enable_buttons=bool(cfg["enable_buttons"]),
                )
                l_tag = "OK" if payload.get("large_image") else "—"
                s_tag = "OK" if payload.get("small_image") else "—"
                self._set_status(
                    payload["details"],
                    payload["state"],
                    f"Peak: {top_speed:.0f} {unit_label}   |   Main img: {l_tag}   |   Car img: {s_tag}",
                )
                comparable = {k: v for k, v in payload.items() if k != "start"}
                if comparable != last_sent:
                    last_sent = comparable
                    if rpc:
                        try:
                            rpc.update(**payload)
                        except Exception as exc:
                            self._log(f"Discord update failed: {exc}")
        finally:
            if sock:
                sock.close()
            if fwd_sock:
                fwd_sock.close()
            if rpc:
                try:
                    rpc.clear()
                    rpc.close()
                except Exception:
                    pass
            self._set_status("Stopped", "Click Start to resume", f"Peak: {top_speed:.0f} {unit_label}")
            self._log("Stopped.")
            self.ui_queue.put(("stopped", None))


def main() -> None:
    root = tk.Tk()
    root.option_add("*TCombobox*Listbox.background", "#2d2d38")
    root.option_add("*TCombobox*Listbox.foreground", "#f0f0f5")
    root.option_add("*TCombobox*Listbox.selectBackground", "#ff4060")
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    FH6PresenceApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
