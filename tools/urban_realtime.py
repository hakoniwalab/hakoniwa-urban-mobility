#!/usr/bin/env python3
"""Put the real-time pacer (apps/realtime/realtime_pacer.py) into a Launcher.

Every Urban route runs one pacer asset beside the Conductor owner, so the
simulators run without their own wall-clock sleeps and world time follows
the wall clock on every OS (the Car plant's sleep-based sync and the Drone
service's per-step sleep are coarse on Windows; the Urban Drone routes had
no pacing at all once the Drone Show runner was replaced by the controls).
"""

from __future__ import annotations

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
PACER = ROOT / "apps/realtime/realtime_pacer.py"
PACER_CONFIG = ROOT / "config/realtime/pacer-asset.json"
PACER_ASSET = "urban-realtime-pacer"
# The names they register in Hakoniwa: the defaults of realtime_pacer.py and of
# hakoniwa-pdu-web-bridge (--asset-name).
PACER_HAKO_ASSET = "UrbanRealtimePacer"
WEB_BRIDGE_HAKO_ASSET = "WebBridge"
# One `hako-cmd ls` readiness probe waits this long. On Windows, with a Plant
# and the pacer already running, one probe takes 2-4.4 s, so a 2 s probe never
# succeeds and the Launcher gives up; the Drone service uses 10 s for the same
# reason (drone_one.DRONE_SERVICE_READINESS_PROBE_SEC).
READINESS_PROBE_SEC = 10
# apps/realtime/realtime_pacer.py reports "[pacer] wall=<s>s sim=<s>s rtf=<r> idle=<%>"
# (idle, the headroom, is absent in older logs).
PACER_REPORT = re.compile(r"\[pacer\] wall=([0-9.]+)s sim=([0-9.]+)s rtf=([0-9.]+)(?: idle=([0-9.]+)%)?")


def latest_rtf(log: Path) -> dict | None:
    """The last real-time report in a pacer log, or None before the first one."""
    try:
        with Path(log).open("rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - 16384))
            tail = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    reports = PACER_REPORT.findall(tail)
    if not reports:
        return None
    wall, sim, rtf, idle = reports[-1]
    return {
        "wall_sec": float(wall), "sim_sec": float(sim), "rtf": float(rtf),
        "idle_percent": float(idle) if idle else None,
        "updated": Path(log).stat().st_mtime,
    }
# Pacers other tools write; the Urban pacer replaces them.
LEGACY_PACERS = {"fpv-realtime-pacer"}
DELTA_MSEC = 10
# The max_delay of each Conductor owner (asset name -> ms).
CONDUCTOR_MAX_DELAY_MSEC = {
    # The Car plant's own Conductor (--conductor-max-delay-msec, tools/multi_car.py):
    # world time stays within 20 ms of the slowest asset. It must be at least
    # every asset's own step: the pacer's 10 ms and the WebBridge's 20 ms.
    "urban-car-fleet-plant": 20,
    "drone-service-1": 20,          # Drone Core built-in Conductor
    "fpv-drone-service": 20,
}
# Without a pacer (Composition simulation.realtime: false) the Car plant steps like
# CARLA's synchronous tick with substepping: one 10 ms Hakoniwa step of 5 MuJoCo steps
# (the car model's 2 ms timestep), inputs taken once and the state published once per
# step, and its Conductor keeps every asset within that step (max_delay 10 ms; every
# asset must step at most this). With a 2 ms Hakoniwa step the processes handed off
# 17,500 times in 35 s: lockstep spent 70 % of its wall time waiting (Windows, 2026-10-17).
P0_STEP_MSEC = 10
P0_PHYSICS_SUBSTEPS = 5
# Drone services sleep this long per step unless told otherwise.
DRONE_SLEEP_ARG = "--real-sleep-msec"


class RealtimeError(RuntimeError):
    pass


def wait_for_registration(asset_name: str) -> dict:
    """The Launcher readiness of a before_start asset: go on once it has registered.

    Hakoniwa refuses a registration after hako-cmd start ("ERROR: Can not register
    asset"), so a fixed wait is not enough: a process slower than it, such as the first
    start of a new build, ends with an error and the Launcher stops the run."""
    return {
        "type": "hako_asset",
        "asset_name": asset_name,
        "timeout_sec": 60,
        "poll_interval_sec": 0.2,
        "command_timeout_sec": READINESS_PROBE_SEC,
    }


def pacer_asset(python: str, conductor: str) -> dict:
    """Return the pacer Launcher asset for a Conductor owner."""
    if conductor not in CONDUCTOR_MAX_DELAY_MSEC:
        raise RealtimeError(f"unknown Conductor owner for the pacer: {conductor}")
    max_delay = CONDUCTOR_MAX_DELAY_MSEC[conductor]
    # The pacer's step must not exceed the Conductor's max_delay (deadlock-freedom).
    delta = min(DELTA_MSEC, max_delay)
    return {
        "name": PACER_ASSET,
        # The pacer must register before hako-cmd start so the Conductor
        # includes it in every world-time advance decision.
        "activation_timing": "before_start",
        "command": python,
        "args": [
            "-u", str(PACER), str(PACER_CONFIG),
            "--delta-msec", str(delta), "--max-delay-msec", str(max_delay),
        ],
        "cwd": str(ROOT),
        "depends_on": [conductor],
        "delay_sec": 1,
        "readiness": wait_for_registration(PACER_HAKO_ASSET),
    }


def _set_arg(args: list, flag: str, value: str) -> list:
    if flag in args:
        index = args.index(flag)
        return [*args[:index + 1], value, *args[index + 2:]]
    return [*args, flag, value]


# In paced runs, assets still sleep while waiting for world time. Without that sleep, each
# waiting asset kept one core busy (2026-11-15). The Conductor yields on every OS. It advances
# world time once per loop, and a 200 µs sleep on Windows takes a 15.6 ms timer tick. Yielding
# raised Windows RTF from 0.62 to 1.000 (2026-12-10) and costs about one core for the Conductor thread.
IDLE_SLEEP_ENV = {
    "HAKO_CONDUCTOR_IDLE_SLEEP_USEC": "0",
    "HAKO_ASSET_IDLE_SLEEP_USEC": "200",
}


def _set_idle_sleep(launcher: dict, enabled: bool) -> None:
    env = launcher.setdefault("defaults", {}).setdefault("env", {}).setdefault("set", {})
    for name, value in IDLE_SLEEP_ENV.items():
        if enabled:
            env[name] = value
        else:
            env.pop(name, None)


WEB_BRIDGE_EXECUTABLE = "hakoniwa-pdu-web-bridge"
WEB_BRIDGE_NO_SLEEP_ARG = "--disable-real-sleep"


def apply_pacer(launcher: dict, pacer: dict, *, drone_services: tuple[str, ...] = ()) -> dict:
    """Insert the pacer right after its Conductor owner, in place.

    Any other pacer is removed, and the named Drone services stop sleeping
    per step (--real-sleep-msec 0), since the pacer now paces them. WebBridge
    assets stop sleeping too: by default a WebBridge sleeps its 20 ms step in
    wall time on top of its work, so its asset time falls behind wall time and
    the Conductor holds the whole simulation to about 0.83x real time.
    Assets still sleep while waiting for world time, and the Conductor yields
    when world time cannot advance (IDLE_SLEEP_ENV).
    """
    conductor = pacer["depends_on"][0]
    assets = [
        asset for asset in launcher.get("assets", [])
        if asset.get("name") not in LEGACY_PACERS | {PACER_ASSET}
    ]
    names = [asset.get("name") for asset in assets]
    if conductor not in names:
        raise RealtimeError(f"the Launcher has no Conductor owner {conductor} for the pacer")
    for asset in assets:
        if asset.get("name") in drone_services:
            asset["args"] = _set_arg(list(asset.get("args", [])), DRONE_SLEEP_ARG, "0")
        is_web_bridge = Path(str(asset.get("command", ""))).stem == WEB_BRIDGE_EXECUTABLE
        if is_web_bridge and WEB_BRIDGE_NO_SLEEP_ARG not in asset.get("args", []):
            asset["args"] = [*asset.get("args", []), WEB_BRIDGE_NO_SLEEP_ARG]
    position = names.index(conductor) + 1
    launcher["assets"] = assets[:position] + [pacer] + assets[position:]
    _set_idle_sleep(launcher, True)
    return launcher


def remove_pacer(launcher: dict) -> dict:
    """Run without real-time pacing (Composition simulation.realtime: false), in place.

    Every Hakoniwa asset steps in lockstep with the Conductor without sleeping, so
    with no pacer the run goes as fast as its slowest asset computes.
    """
    launcher["assets"] = [
        asset for asset in launcher.get("assets", [])
        if asset.get("name") not in LEGACY_PACERS | {PACER_ASSET}
    ]
    _set_idle_sleep(launcher, False)
    return launcher


def lockstep(launcher: dict, conductor: str, step_msec: float = P0_STEP_MSEC,
             substeps: int = P0_PHYSICS_SUBSTEPS, max_delay_steps: int = 1) -> dict:
    """The run without a pacer, in place: the Car plant steps step_msec per Hakoniwa step
    (substeps MuJoCo steps), and its Conductor keeps every asset within one such step. One
    value sets all three that must agree under lockstep: the plant's step, the max_delay and
    (hakoniwa-scenario-pro's link follows the max_delay) the program's step. Only the Car plant's
    own Conductor takes the setting. max_delay_steps 2 (simulation.lockstep_pipeline) lets the
    program work one step ahead of the plants; the link keeps its own step."""
    for asset in launcher.get("assets", []):
        if asset.get("name") == conductor and "--conductor-max-delay-msec" in asset.get("args", []):
            asset["args"] = _set_arg(asset["args"], "--conductor-max-delay-msec",
                                     f"{step_msec * max_delay_steps:g}")
        # Every plant process (plant_processes) steps the same Hakoniwa step.
        if str(asset.get("name", "")).startswith(conductor) and "--manifest" in asset.get("args", []):
            asset["args"] = _set_arg(asset["args"], "--physics-substeps", str(substeps))
    return launcher


def lockstep_input(launcher: dict, conductor: str, robot: str, pdu: str) -> dict:
    """The plant steps only when a new command has arrived on robot/pdu (Composition
    simulation.lockstep), in place: --lockstep-input of the Urban Car plant."""
    value = f"{robot}/{pdu}"
    for asset in launcher.get("assets", []):
        if asset.get("name") == conductor:
            args = asset.get("args", [])
            pairs = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--lockstep-input"]
            if value not in pairs:  # repeatable: one flag per input
                asset["args"] = [*args, "--lockstep-input", value]
    return launcher
