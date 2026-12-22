#!/usr/bin/env python3
"""Forza Horizon 6 UDP Telemetry -> Discord Rich Presence bridge.

Reads the official 324-byte Forza Horizon 6 "Data Out" UDP packet stream,
infers live driving state, event/lap status, car metadata, speed, and map
position, and pushes updates to Discord (including Discord Phoenix on Windows).

Features:
- 704 built-in FH6 CarOrdinal mappings (via bundled cars.json)
- Cached Forza Wiki (Fandom) auto-image lookup (high-res FH6 background +
  512px official in-game PNG car renders)
- Discord Phoenix Windows named-pipe IPC fallback (ERROR_PIPE_BUSY handling)
- FH6-specific telemetry flair: In Event, Reversing, Airborne, Smashing Objects
- Live event timer & session top-speed tracking
- Clickable Discord Rich Presence button (Forza Wiki car link or custom URL)
- Optional FH6 process detection to auto-clear status when the game closes
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

# Official Forza Horizon 6 "Data Out" packet format (little-endian, 324 bytes).
PACKET_SIZE = 324
PACKET_FORMAT = "<" + "".join([
    "i",   # IsRaceOn (S32)
    "I",   # TimestampMS (U32)
    "3f",  # EngineMaxRpm, EngineIdleRpm, CurrentEngineRpm
    "3f",  # AccelerationX, Y, Z
    "3f",  # VelocityX, Y, Z
    "3f",  # AngularVelocityX, Y, Z
    "3f",  # Yaw, Pitch, Roll
    "4f",  # NormalizedSuspensionTravel FL, FR, RL, RR
    "4f",  # TireSlipRatio FL, FR, RL, RR
    "4f",  # WheelRotationSpeed FL, FR, RL, RR
    "4i",  # WheelOnRumbleStrip FL, FR, RL, RR
    "4i",  # WheelInPuddle FL, FR, RL, RR
    "4f",  # SurfaceRumble FL, FR, RL, RR
    "4f",  # TireSlipAngle FL, FR, RL, RR
    "4f",  # TireCombinedSlip FL, FR, RL, RR
    "4f",  # SuspensionTravelMeters FL, FR, RL, RR
    "i",   # CarOrdinal (S32)
    "i",   # CarClass (S32: 0=D .. 7=X)
    "i",   # CarPerformanceIndex (S32: 100..999)
    "i",   # DrivetrainType (S32: 0=FWD, 1=RWD, 2=AWD)
    "i",   # NumCylinders (S32)
    "I",   # CarGroup (U32)              [FH6 Horizon block: offset 232]
    "f",   # SmashableVelDiff (F32)      [FH6 Horizon block: offset 236]
    "f",   # SmashableMass (F32)         [FH6 Horizon block: offset 240]
    "3f",  # PositionX, PositionY, PositionZ
    "f",   # Speed (m/s)
    "f",   # Power (W)
    "f",   # Torque (Nm)
    "4f",  # TireTemp FL, FR, RL, RR
    "f",   # Boost (PSI)
    "f",   # Fuel (0..1)
    "f",   # DistanceTraveled (m)
    "f",   # BestLap (s)
    "f",   # LastLap (s)
    "f",   # CurrentLap (s)
    "f",   # CurrentRaceTime (s)
    "H",   # LapNumber (U16)
    "B",   # RacePosition (U8)
    "B",   # Accel (U8)
    "B",   # Brake (U8)
    "B",   # Clutch (U8)
    "B",   # HandBrake (U8)
    "B",   # Gear (U8)
    "b",   # Steer (S8)
    "b",   # NormalizedDrivingLine (S8)
    "b",   # NormalizedAIBrakeDifference (S8)
    "x",   # 1-byte trailing struct alignment pad -> 324 bytes total
])

_STRUCT = struct.Struct(PACKET_FORMAT)
if _STRUCT.size != PACKET_SIZE:
    raise RuntimeError(
        f"FH6 packet struct size mismatch: got {_STRUCT.size}, expected {PACKET_SIZE}"
    )

CAR_CLASSES = {0: "D", 1: "C", 2: "B", 3: "A", 4: "S1", 5: "S2", 6: "R", 7: "X"}
DRIVETRAINS = {0: "FWD", 1: "RWD", 2: "AWD"}

MENU_STATES = [
    "In Menus / Paused",
    "Selecting a Car",
    "In Garage / Festival",
    "Tuning / Upgrading",
    "Photo Mode",
]

BRAND_CODES = {
    "ACU": "Acura", "ALF": "Alfa Romeo", "AST": "Aston Martin", "AUD": "Audi",
    "BEN": "Bentley", "BMW": "BMW", "BUG": "Bugatti", "CAD": "Cadillac",
    "CHE": "Chevrolet", "DOD": "Dodge", "FER": "Ferrari", "FIA": "Fiat",
    "FOR": "Ford", "GMC": "GMC", "HON": "Honda", "HYU": "Hyundai",
    "INF": "Infiniti", "JAG": "Jaguar", "JEE": "Jeep", "KIA": "Kia",
    "KOE": "Koenigsegg", "LAM": "Lamborghini", "LAN": "Lancia", "LEX": "Lexus",
    "LOT": "Lotus", "MAS": "Maserati", "MAZ": "Mazda", "MCL": "McLaren",
    "MER": "Mercedes-Benz", "MIT": "Mitsubishi", "NIS": "Nissan", "PAG": "Pagani",
    "PEU": "Peugeot", "PON": "Pontiac", "POR": "Porsche", "REN": "Renault",
    "SHE": "Shelby", "SUB": "Subaru", "TOY": "Toyota", "VAU": "Vauxhall",
    "VOL": "Volvo", "VW": "Volkswagen",
}


def _humanize_code(code: str) -> str:
    parts = [p for p in code.strip().split("_") if p]
    if not parts:
        return code
    year = ""
    if len(parts) >= 2 and parts[-1].isdigit() and len(parts[-1]) in (2, 4):
        raw_y = parts.pop()
        if len(raw_y) == 2:
            year = f"19{raw_y}" if int(raw_y) >= 30 else f"20{raw_y}"
        else:
            year = raw_y
    if parts and parts[0].upper() in BRAND_CODES:
        parts[0] = BRAND_CODES[parts[0].upper()]
    cleaned = " ".join(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", p) for p in parts)
    return f"{year} {cleaned}".strip() if year else cleaned


def _clean_search_query(label: str) -> str:
    text = re.sub(r"\([^)]*\)", "", label).strip()
    text = re.sub(r"\b(19|20)\d{2}\b", "", text)
    return re.sub(r"\s+", " ", text).strip()


def is_fh6_running() -> bool:
    """Best-effort check for whether Forza Horizon 6 is running (Windows)."""
    if not sys.platform.startswith("win"):
        return True
    try:
        out = subprocess.check_output(
            ["tasklist", "/NH", "/FO", "CSV"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=3,
        ).decode("utf-8", errors="ignore").lower()
        return any(name in out for name in ("forzahorizon6", "forzahorizon", "fh6"))
    except Exception:
        return True


def build_forza_wiki_url(car_label: str) -> str:
    cleaned = _clean_search_query(car_label)
    if not cleaned or cleaned.startswith("Car #"):
        return "https://forza.fandom.com/wiki/Forza_Horizon_6/Cars"
    q = urllib.parse.quote(cleaned)
    return f"https://forza.fandom.com/wiki/Special:Search?query={q}"


class AutoImageFetcher:
    """Background, cached HTTPS thumbnail lookup using Forza Wiki (Fandom) first."""

    USER_AGENT = "FH6DiscordRPC/1.2 (https://github.com/local/fh6-discord-rpc)"
    FORZA_API = "https://forza.fandom.com/api.php"

    def __init__(self, cache_path: Path, enabled: bool = True) -> None:
        self.cache_path = cache_path
        self.enabled = enabled
        self._lock = threading.Lock()
        self._cache: dict[str, str] = {}
        self._inflight: set[str] = set()
        self._load()

    def _load(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._cache = {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.cache_path.write_text(
                json.dumps(self._cache, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            pass

    def _fetch_json(self, url: str) -> dict[str, Any] | None:
        req = urllib.request.Request(url, headers={"User-Agent": self.USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    @staticmethod
    def _clean_fandom_url(url: str, width: int | None = 512) -> str:
        if "/revision/latest" in url:
            base = url.split("/revision/latest", 1)[0]
            if width:
                return f"{base}/revision/latest/scale-to-width-down/{width}"
            return f"{base}/revision/latest"
        return url

    def _lookup_forza_file(self, query: str) -> str:
        q = urllib.parse.quote(query)
        search_url = (
            f"{self.FORZA_API}?action=query&list=search&srnamespace=6"
            f"&srsearch={q}&srlimit=5&format=json"
        )
        res = self._fetch_json(search_url)
        hits = ((res or {}).get("query") or {}).get("search") or []
        if not hits:
            return ""
        titles = [str(h.get("title", "")) for h in hits if h.get("title")]
        chosen = next((t for t in titles if t.lower().endswith(".png")), titles[0])
        title_q = urllib.parse.quote(chosen, safe="")
        info_url = (
            f"{self.FORZA_API}?action=query&titles={title_q}"
            f"&prop=imageinfo&iiprop=url&format=json"
        )
        info = self._fetch_json(info_url)
        pages = ((info or {}).get("query") or {}).get("pages") or {}
        for page in pages.values():
            ii = (page or {}).get("imageinfo") or []
            if ii and isinstance(ii[0], dict):
                raw_url = str(ii[0].get("url", ""))
                if raw_url.startswith("https://"):
                    return self._clean_fandom_url(raw_url, width=512)
        return ""

    def _lookup_forza_pageimage(self, query: str, high_res: bool = False) -> str:
        q = urllib.parse.quote(query)
        search_url = (
            f"{self.FORZA_API}?action=query&list=search"
            f"&srsearch={q}&srlimit=1&format=json"
        )
        res = self._fetch_json(search_url)
        hits = ((res or {}).get("query") or {}).get("search") or []
        if not hits:
            return ""
        title = str(hits[0].get("title", "")).strip()
        if not title:
            return ""
        title_q = urllib.parse.quote(title, safe="")
        prop = "original" if high_res else "thumbnail"
        size_param = "" if high_res else "&pithumbsize=512"
        piprop = "original" if high_res else "thumbnail"
        img_url = (
            f"{self.FORZA_API}?action=query&titles={title_q}"
            f"&prop=pageimages&piprop={piprop}{size_param}&format=json"
        )
        info = self._fetch_json(img_url)
        pages = ((info or {}).get("query") or {}).get("pages") or {}
        for page in pages.values():
            src = ((page or {}).get(prop) or {}).get("source") or ""
            if isinstance(src, str) and src.startswith("https://"):
                return self._clean_fandom_url(src, width=1024 if high_res else 512)
        return ""

    def _lookup_wikipedia_thumbnail(self, query: str) -> str:
        q = urllib.parse.quote(query)
        search_url = (
            f"https://en.wikipedia.org/w/api.php?action=query&list=search"
            f"&srsearch={q}&srlimit=1&format=json"
        )
        res = self._fetch_json(search_url)
        hits = ((res or {}).get("query") or {}).get("search") or []
        if not hits:
            return ""
        title = str(hits[0].get("title", "")).strip()
        if not title:
            return ""
        slug = urllib.parse.quote(title.replace(" ", "_"), safe="")
        summary_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"
        summary = self._fetch_json(summary_url)
        if not isinstance(summary, dict):
            return ""
        thumb = (summary.get("thumbnail") or {}).get("source") or ""
        if isinstance(thumb, str) and thumb.startswith("https://"):
            return thumb
        return ""

    def get(self, raw_label: str, hint: str = "") -> str:
        if not self.enabled or not raw_label:
            return ""
        cleaned = _clean_search_query(raw_label)
        if not cleaned or cleaned.startswith("Car #") or cleaned.startswith("Example"):
            return ""
        cache_key = f"forza2:{hint}:{cleaned}".lower()
        with self._lock:
            if cache_key in self._cache:
                return self._cache[cache_key]
            if cache_key in self._inflight:
                return ""
            self._inflight.add(cache_key)

        def _worker() -> None:
            url = ""
            if hint == "car":
                for prefix in ("FH6", "FH5", "FH4"):
                    url = self._lookup_forza_file(f"{prefix} {cleaned}")
                    if url:
                        break
                if not url:
                    url = self._lookup_forza_pageimage(cleaned)
                if not url:
                    url = self._lookup_wikipedia_thumbnail(f"{cleaned} car")
            else:
                url = self._lookup_forza_pageimage(cleaned, high_res=True)
                if not url and hint:
                    url = self._lookup_forza_pageimage(f"Forza Horizon 6 {cleaned}", high_res=True)
                if not url:
                    url = self._lookup_forza_pageimage("Forza Horizon 6", high_res=True)
                if not url:
                    url = self._lookup_wikipedia_thumbnail(cleaned)
            with self._lock:
                self._cache[cache_key] = url
                self._inflight.discard(cache_key)
                self._save()

        threading.Thread(target=_worker, daemon=True).start()
        return ""


@dataclass(frozen=True)
class TelemetryPacket:
    is_race_on: int
    timestamp_ms: int
    engine_max_rpm: float
    engine_idle_rpm: float
    current_engine_rpm: float
    norm_susp_travel: tuple[float, float, float, float]
    tire_slip_angle: tuple[float, float, float, float]
    tire_combined_slip: tuple[float, float, float, float]
    surface_rumble: tuple[float, float, float, float]
    wheel_in_puddle: tuple[int, int, int, int]
    car_ordinal: int
    car_class: int
    car_pi: int
    drivetrain_type: int
    num_cylinders: int
    car_group: int
    smashable_vel_diff: float
    smashable_mass: float
    position_x: float
    position_y: float
    position_z: float
    speed_ms: float
    power_w: float
    torque_nm: float
    boost_psi: float
    distance_traveled: float
    best_lap: float
    last_lap: float
    current_lap: float
    current_race_time: float
    lap_number: int
    race_position: int
    accel: int
    brake: int
    handbrake: int
    gear: int
    steer: int

    @classmethod
    def from_bytes(cls, data: bytes) -> "TelemetryPacket":
        if len(data) < PACKET_SIZE:
            raise ValueError(f"Expected {PACKET_SIZE} bytes, got {len(data)}")
        u = _STRUCT.unpack_from(data, 0)
        return cls(
            is_race_on=u[0],
            timestamp_ms=u[1],
            engine_max_rpm=u[2],
            engine_idle_rpm=u[3],
            current_engine_rpm=u[4],
            norm_susp_travel=(u[17], u[18], u[19], u[20]),
            wheel_in_puddle=(u[33], u[34], u[35], u[36]),
            surface_rumble=(u[37], u[38], u[39], u[40]),
            tire_slip_angle=(u[41], u[42], u[43], u[44]),
            tire_combined_slip=(u[45], u[46], u[47], u[48]),
            car_ordinal=u[53],
            car_class=u[54],
            car_pi=u[55],
            drivetrain_type=u[56],
            num_cylinders=u[57],
            car_group=u[58],
            smashable_vel_diff=u[59],
            smashable_mass=u[60],
            position_x=u[61],
            position_y=u[62],
            position_z=u[63],
            speed_ms=u[64],
            power_w=u[65],
            torque_nm=u[66],
            boost_psi=u[71],
            distance_traveled=u[73],
            best_lap=u[74],
            last_lap=u[75],
            current_lap=u[76],
            current_race_time=u[77],
            lap_number=u[78],
            race_position=u[79],
            accel=u[80],
            brake=u[81],
            handbrake=u[83],
            gear=u[84],
            steer=u[85],
        )

    def speed(self, unit: str = "kmh") -> float:
        if unit == "mph":
            return self.speed_ms * 2.236936
        return self.speed_ms * 3.6

    @property
    def gear_label(self) -> str:
        if self.gear == 0:
            return "R"
        if self.gear == 11:
            return "N"
        return str(self.gear)

    @property
    def class_label(self) -> str:
        return CAR_CLASSES.get(self.car_class, "?")

    @property
    def drivetrain_label(self) -> str:
        return DRIVETRAINS.get(self.drivetrain_type, "?")


class CarDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.cars: dict[int, tuple[str, str]] = {}
        self.unknown_logged: set[int] = set()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            logging.warning("Could not read %s: %s", self.path, exc)
            return
        if not isinstance(raw, dict):
            return
        for key, value in raw.items():
            if key.startswith("_"):
                continue
            if str(key).isdigit():
                ordinal = int(key)
                if isinstance(value, dict):
                    name = str(value.get("name", "")).strip()
                    image = str(value.get("image", "")).strip()
                    if name:
                        self.cars[ordinal] = (name, image)
                elif isinstance(value, str) and value.strip():
                    self.cars[ordinal] = (value.strip(), "")
            elif isinstance(value, (str, int)) and str(value).isdigit():
                ordinal = int(value)
                self.cars[ordinal] = (_humanize_code(str(key)), "")

    def save_car(self, ordinal: int, name: str, target_path: Path | None = None) -> None:
        """Adds or updates a car name in memory and persists it to cars.json."""
        clean_name = name.strip()
        if not clean_name:
            return
        self.cars[ordinal] = (clean_name, self.cars.get(ordinal, ("", ""))[1])
        self.unknown_logged.discard(ordinal)
        out_path = target_path or self.path
        dump: dict[str, Any] = {}
        for k in sorted(self.cars):
            n, img = self.cars[k]
            dump[str(k)] = {"name": n, "image": img} if img else n
        out_path.write_text(json.dumps(dump, indent=2, ensure_ascii=False), encoding="utf-8")

    def resolve(self, pkt: TelemetryPacket) -> tuple[str, str]:
        entry = self.cars.get(pkt.car_ordinal)
        if entry:
            name, image = entry
            return (f"{name} ({pkt.class_label} {pkt.car_pi})", image)
        if pkt.car_ordinal > 0 and pkt.car_ordinal not in self.unknown_logged:
            self.unknown_logged.add(pkt.car_ordinal)
            logging.info(
                "Unknown CarOrdinal %d (class %s %d, %s) — add it to %s",
                pkt.car_ordinal,
                pkt.class_label,
                pkt.car_pi,
                pkt.drivetrain_label,
                self.path,
            )
        return (
            f"Car #{pkt.car_ordinal} ({pkt.class_label} {pkt.car_pi} {pkt.drivetrain_label})",
            "",
        )


class ZoneLookup:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.zones: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            logging.warning("Could not read %s: %s", self.path, exc)
            return
        for entry in raw.get("zones", []):
            if isinstance(entry, dict) and entry.get("name"):
                self.zones.append(entry)

    def resolve(self, x: float, z: float, show_coords: bool = False) -> tuple[str | None, str]:
        for zone in self.zones:
            matched = False
            if {"x", "z", "radius"}.issubset(zone):
                if math.hypot(x - float(zone["x"]), z - float(zone["z"])) <= float(zone["radius"]):
                    matched = True
            elif {"min_x", "max_x", "min_z", "max_z"}.issubset(zone):
                if (
                    float(zone["min_x"]) <= x <= float(zone["max_x"])
                    and float(zone["min_z"]) <= z <= float(zone["max_z"])
                ):
                    matched = True
            if matched:
                return str(zone["name"]), str(zone.get("image", "")).strip()
        if show_coords:
            return f"({x:.0f}, {z:.0f})", ""
        return None, ""


def is_in_event(pkt: TelemetryPacket) -> bool:
    return (
        pkt.race_position > 0
        or pkt.lap_number > 0
        or pkt.best_lap > 0
        or pkt.last_lap > 0
        or pkt.current_lap > 0
    )


def infer_activity(pkt: TelemetryPacket) -> str:
    spd_kmh = pkt.speed("kmh")
    rear_slip = max(abs(pkt.tire_slip_angle[2]), abs(pkt.tire_slip_angle[3]))
    avg_rumble = sum(pkt.surface_rumble) / 4.0

    if is_in_event(pkt):
        if pkt.race_position > 0:
            lap = f" · Lap {pkt.lap_number + 1}" if pkt.best_lap > 0 or pkt.lap_number > 0 else ""
            return f"In Event · P{pkt.race_position}{lap}"
        if pkt.best_lap > 0 or pkt.lap_number > 0:
            return f"In Event · Lap {pkt.lap_number + 1}"
        return "In Event"

    # FH6-specific smashable collision telemetry
    if pkt.smashable_mass > 0.5 or abs(pkt.smashable_vel_diff) > 0.8:
        return "Smashing Objects"

    # All four wheels at full suspension droop while moving -> airborne!
    if spd_kmh > 30.0 and all(s <= 0.01 for s in pkt.norm_susp_travel):
        return "Airborne!"

    if pkt.gear == 0 and spd_kmh > 3.0:
        return "Reversing"
    if spd_kmh < 3.0:
        return "Parked / Idle"
    if rear_slip > 0.7 and spd_kmh > 25.0:
        return "Drifting"
    if any(pkt.wheel_in_puddle):
        return "Splashing Through Puddles"
    if avg_rumble > 0.15 and spd_kmh > 20.0:
        return "Off-Roading"
    if spd_kmh >= 240.0:
        return "Top-Speed Run"
    if spd_kmh >= 150.0:
        return "Speeding"
    return "Cruising"


def format_presence(
    pkt: TelemetryPacket | None,
    cars: CarDatabase,
    zones: ZoneLookup,
    unit: str,
    show_coords: bool,
    start_time: int,
    large_image: str | None = None,
    small_image: str | None = None,
    menu_status: str = "In Menus / Paused",
    menu_image: str | None = None,
    last_car: tuple[str, str] | None = None,
    auto_images: AutoImageFetcher | None = None,
    top_speed: float = 0.0,
    button_url: str | None = None,
    enable_buttons: bool = True,
) -> dict[str, Any]:
    unit_label = "mph" if unit == "mph" else "km/h"

    if pkt is None or pkt.is_race_on == 0:
        state_text = "Forza Horizon 6"
        chosen_small = small_image or ""
        small_text = ""
        car_label_for_btn = ""
        if last_car and menu_status in (
            "Selecting a Car",
            "In Garage / Festival",
            "Tuning / Upgrading",
            "Photo Mode",
        ):
            car_name, car_img = last_car
            car_label_for_btn = car_name
            state_text = (f"Last: {car_name}" if menu_status == "Selecting a Car" else car_name)[:128]
            if not car_img and auto_images:
                car_img = auto_images.get(car_name, hint="car")
            chosen_small = car_img or chosen_small
            small_text = car_name[:128]

        payload: dict[str, Any] = {
            "details": menu_status[:128],
            "state": state_text,
            "start": start_time,
        }
        chosen_large = menu_image or large_image or ""
        if not chosen_large and auto_images:
            chosen_large = auto_images.get("Forza Horizon 6")
        if chosen_large:
            payload["large_image"] = chosen_large
            payload["large_text"] = (
                f"{menu_status} · Peak {top_speed:.0f} {unit_label}" if top_speed > 0 else menu_status
            )[:128]
        if chosen_small:
            payload["small_image"] = chosen_small
            payload["small_text"] = (small_text or menu_status)[:128]
        if enable_buttons:
            btn_target = (button_url or "").strip()
            if btn_target.startswith("https://"):
                payload["buttons"] = [{"label": "Join / Info", "url": btn_target}]
            elif car_label_for_btn:
                payload["buttons"] = [
                    {"label": "View Car on Forza Wiki", "url": build_forza_wiki_url(car_label_for_btn)}
                ]
        return payload

    activity = infer_activity(pkt)
    speed_val = pkt.speed(unit)
    zone_name, zone_image = zones.resolve(pkt.position_x, pkt.position_z, show_coords=show_coords)

    details = f"{activity} · {speed_val:.0f} {unit_label} (G{pkt.gear_label})"
    if zone_name:
        details = f"{activity} @ {zone_name} · {speed_val:.0f} {unit_label}"

    car_text, car_image = cars.resolve(pkt)
    if not car_image and auto_images:
        car_image = auto_images.get(car_text, hint="car")

    if not zone_image and auto_images:
        zone_image = auto_images.get("Forza Horizon 6")

    # During active events, swap elapsed timestamp to live event/race timer!
    effective_start = start_time
    if is_in_event(pkt) and pkt.current_race_time > 1.0:
        effective_start = max(1, int(time.time() - pkt.current_race_time))

    payload = {
        "details": details[:128],
        "state": car_text[:128],
        "start": effective_start,
    }
    chosen_large = zone_image or large_image
    if chosen_large:
        large_tip = zone_name or "Forza Horizon 6"
        if top_speed > 0:
            large_tip = f"{large_tip} · Peak {top_speed:.0f} {unit_label}"
        payload["large_image"] = chosen_large
        payload["large_text"] = large_tip[:128]
    chosen_small = car_image or small_image
    if chosen_small:
        small_tip = f"{car_text} · {speed_val:.0f} {unit_label}"
        if pkt.boost_psi > 15.0:
            small_tip = f"{small_tip} · {pkt.boost_psi:.0f} PSI"
        payload["small_image"] = chosen_small
        payload["small_text"] = small_tip[:128]
    if enable_buttons:
        btn_target = (button_url or "").strip()
        if btn_target.startswith("https://"):
            payload["buttons"] = [{"label": "Join Convoy / Info", "url": btn_target}]
        else:
            payload["buttons"] = [
                {"label": "View Car on Forza Wiki", "url": build_forza_wiki_url(car_text)}
            ]
    return payload


def parse_target(spec: str) -> tuple[str, int]:
    host, sep, port_str = spec.rpartition(":")
    if not sep or not host:
        raise argparse.ArgumentTypeError("Forward address must be host:port (e.g. 127.0.0.1:20441)")
    return host.strip("[]"), int(port_str)


class DirectDiscordIPC:
    """Minimal Discord IPC client for Windows with Discord Phoenix compatibility."""

    ERROR_PIPE_BUSY = 231
    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    INVALID_HANDLE_VALUE = -1

    def __init__(self, client_id: str) -> None:
        self.client_id = str(client_id)
        self._handle: int | None = None
        self._nonce = 0

    def _open_windows_pipe(self, path: str, timeout_ms: int = 2000) -> int | None:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        kernel32.WaitNamedPipeW.restype = wintypes.BOOL

        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while True:
            handle = kernel32.CreateFileW(
                path, self.GENERIC_READ | self.GENERIC_WRITE, 0, None, self.OPEN_EXISTING, 0, None
            )
            if handle != self.INVALID_HANDLE_VALUE and handle not in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                return int(handle)
            if ctypes.get_last_error() != self.ERROR_PIPE_BUSY:
                return None
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0:
                return None
            kernel32.WaitNamedPipeW(path, min(remaining, 500))

    def _write_frame(self, opcode: int, payload: dict[str, Any]) -> None:
        import ctypes
        from ctypes import wintypes

        assert self._handle is not None
        raw = json.dumps(payload).encode("utf-8")
        frame = struct.pack("<II", opcode, len(raw)) + raw
        written = wintypes.DWORD(0)
        ok = ctypes.WinDLL("kernel32", use_last_error=True).WriteFile(
            wintypes.HANDLE(self._handle), frame, len(frame), ctypes.byref(written), None
        )
        if not ok:
            raise OSError(f"WriteFile failed (error {ctypes.get_last_error()})")

    def _read_frame(self) -> tuple[int, dict[str, Any]]:
        import ctypes
        from ctypes import wintypes

        assert self._handle is not None
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        def _read_exact(n: int) -> bytes:
            buf = ctypes.create_string_buffer(n)
            got = 0
            while got < n:
                read = wintypes.DWORD(0)
                ok = kernel32.ReadFile(
                    wintypes.HANDLE(self._handle), ctypes.byref(buf, got), n - got, ctypes.byref(read), None
                )
                if not ok or read.value == 0:
                    raise OSError(f"ReadFile failed (error {ctypes.get_last_error()})")
                got += read.value
            return buf.raw

        opcode, length = struct.unpack("<II", _read_exact(8))
        return opcode, json.loads(_read_exact(length).decode("utf-8"))

    def connect(self) -> None:
        if not sys.platform.startswith("win"):
            raise RuntimeError("DirectDiscordIPC fallback is Windows-only.")
        last_err: Exception | None = None
        for idx in range(10):
            pipe_path = rf"\\.\pipe\discord-ipc-{idx}"
            handle = self._open_windows_pipe(pipe_path)
            if handle is None:
                continue
            self._handle = handle
            try:
                self._write_frame(0, {"v": 1, "client_id": self.client_id})
                _op, resp = self._read_frame()
                if resp.get("evt") == "ERROR":
                    data = resp.get("data") or {}
                    raise RuntimeError(f"Error Code: {data.get('code')} Message: {data.get('message')}")
                return
            except Exception as exc:
                last_err = exc
                self.close()
        if last_err:
            raise last_err
        raise RuntimeError("Could not connect to Discord or Discord Phoenix named pipe.")

    def update(self, **kwargs: Any) -> None:
        self._nonce += 1
        activity: dict[str, Any] = {}
        if "details" in kwargs:
            activity["details"] = kwargs["details"]
        if "state" in kwargs:
            activity["state"] = kwargs["state"]
        if "start" in kwargs:
            activity["timestamps"] = {"start": int(kwargs["start"])}
        assets = {k: kwargs[k] for k in ("large_image", "large_text", "small_image", "small_text") if kwargs.get(k)}
        if assets:
            activity["assets"] = assets
        if kwargs.get("buttons"):
            activity["buttons"] = kwargs["buttons"][:2]
        self._write_frame(
            1,
            {
                "cmd": "SET_ACTIVITY",
                "args": {"pid": os.getpid(), "activity": activity},
                "nonce": str(self._nonce),
            },
        )
        self._read_frame()

    def clear(self) -> None:
        if self._handle is None:
            return
        self._nonce += 1
        self._write_frame(
            1,
            {
                "cmd": "SET_ACTIVITY",
                "args": {"pid": os.getpid(), "activity": None},
                "nonce": str(self._nonce),
            },
        )
        self._read_frame()

    def close(self) -> None:
        if self._handle is None:
            return
        import ctypes
        from ctypes import wintypes

        try:
            ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(self._handle))
        finally:
            self._handle = None


def connect_discord(client_id: str) -> Any:
    """Connects via pypresence, falling back to DirectDiscordIPC for Discord Phoenix on Windows."""
    try:
        from pypresence import Presence
        rpc = Presence(client_id)
        rpc.connect()
        return rpc
    except Exception as pypresence_err:
        if sys.platform.startswith("win"):
            msg = str(pypresence_err).lower()
            if "client id is invalid" in msg or "4000" in msg:
                raise
            direct = DirectDiscordIPC(client_id)
            direct.connect()
            return direct
        raise


def build_synthetic_packet(tick: int) -> bytes:
    speed_ms = 25.0 + 35.0 * (0.5 + 0.5 * math.sin(tick * 0.25))
    is_drift = 1.1 if (tick % 12) in (6, 7) else 0.1
    fields = [
        1, tick * 1000, 8500.0, 900.0, 5400.0 + (tick % 5) * 400.0,
        0.0, 0.0, 2.5, 0.0, 0.0, speed_ms, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.5, 0.5, 0.5, 0.5, 0.0, 0.0, 0.0, 0.0, 100.0, 100.0, 100.0, 100.0,
        0, 0, 0, 0, 0, 0, 0, 0, 0.02, 0.02, 0.02, 0.02,
        0.05, 0.05, is_drift, is_drift, 0.05, 0.05, is_drift, is_drift,
        0.05, 0.05, 0.05, 0.05,
        2473, 4, 898, 2, 10, 10, 0.0, 0.0,
        float(tick * 15), 12.0, float(tick * 10),
        speed_ms, 420000.0, 560.0, 85.0, 85.0, 90.0, 90.0,
        12.5, 0.82, float(tick * 40), 0.0, 0.0, 0.0, float(tick),
        0, 0, 220, 0, 0, 0, 4, 5, 0, 0,
    ]
    return _STRUCT.pack(*fields)


def run(args: argparse.Namespace) -> None:
    cars = CarDatabase(Path(args.cars))
    zones = ZoneLookup(Path(args.zones))
    auto_images = AutoImageFetcher(Path(args.image_cache), enabled=not args.no_auto_images)

    rpc = None
    if not args.dry_run:
        if not args.client_id:
            logging.error("Missing --client-id.")
            sys.exit(2)
        rpc = connect_discord(args.client_id)
        logging.info("Connected to Discord RPC.")

    sock = None
    fwd_sock = None
    if not args.test:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((args.host, args.port))
        sock.settimeout(1.0)
        logging.info("Listening for FH6 Data Out UDP on %s:%d", args.host, args.port)
        if args.forward:
            fwd_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    else:
        logging.info("Running in --test mode with synthetic FH6 packets.")

    latest_packet: TelemetryPacket | None = None
    latest_time = 0.0
    last_car: tuple[str, str] | None = None
    top_speed = 0.0
    lock = threading.Lock()
    stop_event = threading.Event()

    def receiver_loop() -> None:
        nonlocal latest_packet, latest_time, last_car, top_speed
        tick = 0
        while not stop_event.is_set():
            if args.test:
                data = build_synthetic_packet(tick)
                tick += 1
                pkt = TelemetryPacket.from_bytes(data)
                with lock:
                    latest_packet = pkt
                    latest_time = time.monotonic()
                    last_car = cars.resolve(pkt)
                    top_speed = max(top_speed, pkt.speed(args.unit))
                time.sleep(0.5)
                continue
            assert sock is not None
            try:
                data, _ = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if fwd_sock and args.forward:
                try:
                    fwd_sock.sendto(data, args.forward)
                except OSError:
                    pass
            if len(data) < PACKET_SIZE:
                continue
            try:
                pkt = TelemetryPacket.from_bytes(data)
            except ValueError:
                continue
            with lock:
                latest_packet = pkt
                latest_time = time.monotonic()
                if pkt.car_ordinal > 0:
                    last_car = cars.resolve(pkt)
                    top_speed = max(top_speed, pkt.speed(args.unit))

    threading.Thread(target=receiver_loop, daemon=True).start()
    start_time = int(time.time())
    last_sent: dict[str, Any] | None = None
    sent_count = 0

    try:
        while True:
            with lock:
                pkt = latest_packet
                age = time.monotonic() - latest_time if latest_time else float("inf")
                mem_car = last_car
                peak = top_speed

            active_pkt = pkt if (pkt is not None and age <= args.idle_timeout) else None
            payload = format_presence(
                active_pkt, cars=cars, zones=zones, unit=args.unit,
                show_coords=args.show_coords, start_time=start_time,
                large_image=args.large_image, small_image=args.small_image,
                menu_status=args.menu_status, menu_image=args.menu_image,
                last_car=mem_car, auto_images=auto_images, top_speed=peak,
                button_url=args.button_url, enable_buttons=not args.no_buttons,
            )
            comparable = {k: v for k, v in payload.items() if k != "start"}
            if comparable != last_sent:
                if rpc:
                    try:
                        rpc.update(**payload)
                    except Exception as exc:
                        logging.warning("Discord RPC update failed: %s", exc)
                else:
                    print(f"[DRY-RUN] {payload['details']} | {payload['state']}", flush=True)
                last_sent = comparable
                sent_count += 1
                if args.max_updates and sent_count >= args.max_updates:
                    break
            time.sleep(max(1.0, args.interval))
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Forza Horizon 6 -> Discord Rich Presence")
    p.add_argument("--client-id", default="", help="Discord Application Client ID")
    p.add_argument("--host", default="127.0.0.1", help="UDP listen IP")
    p.add_argument("--port", type=int, default=20440, help="UDP listen port")
    p.add_argument("--unit", choices=("kmh", "mph"), default="kmh", help="Speed unit")
    p.add_argument("--interval", type=float, default=5.0, help="Update interval (seconds)")
    p.add_argument("--idle-timeout", type=float, default=3.0, help="Idle timeout (seconds)")
    p.add_argument("--cars", default="cars.json", help="Path to cars.json")
    p.add_argument("--zones", default="zones.json", help="Path to zones.json")
    p.add_argument("--image-cache", default="image_cache.json", help="Path to image cache")
    p.add_argument("--no-auto-images", action="store_true", help="Disable Forza Wiki image lookup")
    p.add_argument("--no-buttons", action="store_true", help="Disable Discord profile button")
    p.add_argument("--button-url", default="", help="Optional custom HTTPS URL for Discord button")
    p.add_argument("--show-coords", action="store_true", help="Show raw coords outside zones")
    p.add_argument("--large-image", default=None, help="Fallback large_image")
    p.add_argument("--small-image", default=None, help="Fallback small_image")
    p.add_argument("--menu-status", default="In Menus / Paused", help="Menu status text")
    p.add_argument("--menu-image", default=None, help="Optional menu large_image")
    p.add_argument("--forward", type=parse_target, default=None, help="Forward UDP to host:port")
    p.add_argument("--test", action="store_true", help="Simulate FH6 packets locally")
    p.add_argument("--dry-run", action="store_true", help="Print status to console only")
    p.add_argument("--max-updates", type=int, default=0, help="Exit after N updates")
    return p


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    run(build_parser().parse_args())
