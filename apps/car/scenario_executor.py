#!/usr/bin/env python3
"""Execute timed or closed-loop route scenarios for Urban Ackermann vehicles."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import time

import yaml

from urban_car import AckermannClientError, AckermannFleetClient, VehiclePose
from route_geometry import (
    RouteGeometry,
    RoutePoint,
    expand_route_vehicles,
)


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PDU_DEF = ROOT / "work/multi-car-viewer/urban-car-pdudef.json"


class ScenarioError(RuntimeError):
    """The scenario does not satisfy the timed-command contract."""


@dataclass(frozen=True)
class TimedCommand:
    at_sec: float
    duration_sec: float
    speed_m_s: float
    steering_rad: float
    label: str

    @property
    def end_sec(self) -> float:
        return self.at_sec + self.duration_sec


@dataclass(frozen=True)
class Scenario:
    name: str
    rate_hz: float
    start_delay_sec: float
    tail_sec: float
    schedules: dict[str, tuple[TimedCommand, ...]]

    @property
    def duration_sec(self) -> float:
        return max(
            command.end_sec
            for commands in self.schedules.values()
            for command in commands
        ) + self.tail_sec


@dataclass(frozen=True)
class RouteControl:
    speed_m_s: float
    lookahead_m: float
    position_gain: float
    wheelbase_m: float
    max_steering_rad: float


@dataclass(frozen=True)
class RouteVehicle:
    name: str
    offset_m: float
    lateral_offset_m: float = 0.0


DEFAULT_ROAD_WIDTH_M = 6.0


@dataclass(frozen=True)
class RouteScenario:
    name: str
    rate_hz: float
    start_delay_sec: float
    loop_count: int | None
    vehicles: tuple[RouteVehicle, ...]
    points: tuple[RoutePoint, ...]
    control: RouteControl
    # The width of the road along the route: each leg's road_friction holds
    # in a band this wide round it (TireFriction).
    road_width_m: float = DEFAULT_ROAD_WIDTH_M


class RouteCursor:
    """Simulation-time route progress with repeatable waypoint dwell periods."""

    # A stop this close to the cursor is reached. advance() and _next_stop() share it: a cursor
    # that rounding left just short of a stop would otherwise never stop there.
    STOP_TOLERANCE_M = 1e-7

    def __init__(self, geometry: RouteGeometry, speed_m_s: float, loop_count: int | None):
        self.geometry = geometry
        self.speed_m_s = speed_m_s
        self.loop_count = loop_count
        self.distance_m = 0.0
        self.hold_remaining_sec = 0.0
        self.finished = False
        self._last_stop_distance: float | None = None
        self._stops = tuple(
            (geometry.cumulative[index], point.dwell_sec, point.name)
            for index, point in enumerate(geometry.points)
            if point.dwell_sec > 0.0
        )

    @property
    def moving(self) -> bool:
        return not self.finished and self.hold_remaining_sec <= 0.0

    def _next_stop(self) -> tuple[float, float, str] | None:
        epsilon = self.STOP_TOLERANCE_M
        lap = math.floor((self.distance_m + epsilon) / self.geometry.length)
        candidates = []
        for stop_s, dwell, name in self._stops:
            absolute = lap * self.geometry.length + stop_s
            if absolute <= self.distance_m + epsilon:
                absolute += self.geometry.length
            candidates.append((absolute, dwell, name))
        return min(candidates, default=None)

    def advance(self, delta_sec: float) -> str | None:
        if self.finished or delta_sec <= 0.0:
            return None
        if self.hold_remaining_sec > 0.0:
            self.hold_remaining_sec = max(0.0, self.hold_remaining_sec - delta_sec)
            return None
        target_distance = self.distance_m + self.speed_m_s * delta_sec
        end_distance = (math.inf if self.loop_count is None
                        else self.loop_count * self.geometry.length)
        next_stop = self._next_stop()
        if next_stop is not None and next_stop[0] <= min(target_distance, end_distance) + self.STOP_TOLERANCE_M:
            self.distance_m = next_stop[0]
            self.hold_remaining_sec = next_stop[1]
            self._last_stop_distance = next_stop[0]
            return next_stop[2]
        self.distance_m = min(target_distance, end_distance)
        if self.distance_m >= end_distance:
            self.finished = True
        return None


def finite_number(value: object, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise ScenarioError(f"{field} must be a number") from error
    if not math.isfinite(number):
        raise ScenarioError(f"{field} must be finite")
    return number


def load_route_scenario(root: dict) -> RouteScenario:
    name = str(root.get("name", "")).strip()
    if not name:
        raise ScenarioError("scenario name must not be empty")
    rate_hz = finite_number(root.get("rate_hz", 50.0), "rate_hz")
    start_delay_sec = finite_number(
        root.get("start_delay_sec", 1.0), "start_delay_sec"
    )
    if rate_hz <= 0.0 or start_delay_sec < 0.0:
        raise ScenarioError("rate_hz must be positive and start_delay_sec non-negative")
    loop_value = root.get("loop_count", "forever")
    if loop_value == "forever":
        loop_count = None
    elif isinstance(loop_value, int) and not isinstance(loop_value, bool) and loop_value > 0:
        loop_count = loop_value
    else:
        raise ScenarioError("loop_count must be a positive integer or 'forever'")

    vehicle_inputs = root.get("vehicles")
    try:
        expanded_vehicles = expand_route_vehicles(vehicle_inputs)
    except ValueError as error:
        raise ScenarioError(str(error)) from error
    if not expanded_vehicles:
        raise ScenarioError("vehicles must not be empty")
    vehicles = []
    names: set[str] = set()
    for index, item in enumerate(expanded_vehicles):
        vehicle_name = item.name
        offset_m = item.offset_m
        if not vehicle_name or vehicle_name in names:
            raise ScenarioError("vehicle names must be non-empty and unique")
        if not math.isfinite(offset_m):
            raise ScenarioError(f"vehicles[{index}].route_offset_m must be finite")
        if offset_m > 0.0:
            raise ScenarioError("route_offset_m must be zero or negative")
        names.add(vehicle_name)
        vehicles.append(RouteVehicle(
            vehicle_name, offset_m, item.lateral_offset_m
        ))

    route = root.get("route")
    if not isinstance(route, dict) or route.get("closed") is not True:
        raise ScenarioError("route.closed must be true")
    road_width_m = finite_number(route.get("road_width_m", DEFAULT_ROAD_WIDTH_M), "route.road_width_m")
    if road_width_m <= 0.0:
        raise ScenarioError("route.road_width_m must be positive")
    point_inputs = route.get("points")
    if not isinstance(point_inputs, list) or len(point_inputs) < 3:
        raise ScenarioError("route.points must contain at least three points")
    points = []
    point_names: set[str] = set()
    for index, item in enumerate(point_inputs):
        if not isinstance(item, dict):
            raise ScenarioError(f"route.points[{index}] must be an object")
        point_name = str(item.get("name", f"point-{index + 1}")).strip()
        east_m = finite_number(item.get("east_m"), f"route.points[{index}].east_m")
        north_m = finite_number(item.get("north_m"), f"route.points[{index}].north_m")
        dwell_sec = finite_number(item.get("dwell_sec", 0.0),
                                  f"route.points[{index}].dwell_sec")
        if not point_name or point_name in point_names or dwell_sec < 0.0:
            raise ScenarioError("route point names must be unique and dwell non-negative")
        road_friction = None
        if item.get("road_friction") is not None:
            road_friction = finite_number(item["road_friction"], f"route.points[{index}].road_friction")
            if road_friction < 0.0:
                raise ScenarioError(f"route.points[{index}].road_friction must not be negative")
        road_width = None
        if item.get("road_width_m") is not None:
            road_width = finite_number(item["road_width_m"], f"route.points[{index}].road_width_m")
            if road_width <= 0.0:
                raise ScenarioError(f"route.points[{index}].road_width_m must be positive")
        point_names.add(point_name)
        points.append(RoutePoint(point_name, east_m, north_m, dwell_sec, road_friction, road_width))

    control_input = root.get("control")
    if not isinstance(control_input, dict):
        raise ScenarioError("control must be an object")
    control = RouteControl(
        speed_m_s=finite_number(control_input.get("speed_m_s"), "control.speed_m_s"),
        lookahead_m=finite_number(control_input.get("lookahead_m"), "control.lookahead_m"),
        position_gain=finite_number(
            control_input.get("position_gain", 1.0), "control.position_gain"
        ),
        wheelbase_m=finite_number(control_input.get("wheelbase_m"), "control.wheelbase_m"),
        max_steering_rad=math.radians(finite_number(
            control_input.get("max_steering_deg"), "control.max_steering_deg"
        )),
    )
    if any(value <= 0.0 for value in (
        control.speed_m_s, control.lookahead_m, control.position_gain,
        control.wheelbase_m, control.max_steering_rad,
    )):
        raise ScenarioError("route control values must be positive")
    geometry = RouteGeometry(tuple(points))
    if max(-vehicle.offset_m for vehicle in vehicles) >= geometry.length / 2.0:
        raise ScenarioError("vehicle route offsets must be less than half the route length")
    return RouteScenario(
        name=name,
        rate_hz=rate_hz,
        start_delay_sec=start_delay_sec,
        loop_count=loop_count,
        vehicles=tuple(vehicles),
        points=tuple(points),
        control=control,
        road_width_m=road_width_m,
    )


def load_scenario(path: Path) -> Scenario | RouteScenario:
    try:
        root = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ScenarioError(f"failed to load scenario {path}: {error}") from error
    if not isinstance(root, dict):
        raise ScenarioError("scenario root must be an object")
    if root.get("schema_version") in (2, 3):
        return load_route_scenario(root)
    if root.get("schema_version") != 1:
        raise ScenarioError("scenario schema_version must be 1, 2, or 3")
    name = str(root.get("name", "")).strip()
    if not name:
        raise ScenarioError("scenario name must not be empty")
    rate_hz = finite_number(root.get("rate_hz", 50.0), "rate_hz")
    start_delay_sec = finite_number(
        root.get("start_delay_sec", 1.0), "start_delay_sec"
    )
    tail_sec = finite_number(root.get("tail_sec", 0.5), "tail_sec")
    if rate_hz <= 0.0 or start_delay_sec < 0.0 or tail_sec < 0.0:
        raise ScenarioError("rate_hz must be positive; delay values must be non-negative")

    vehicle_inputs = root.get("vehicles")
    if not isinstance(vehicle_inputs, list) or not vehicle_inputs:
        raise ScenarioError("vehicles must be a non-empty array")
    schedules: dict[str, tuple[TimedCommand, ...]] = {}
    for vehicle_index, vehicle in enumerate(vehicle_inputs):
        if not isinstance(vehicle, dict):
            raise ScenarioError(f"vehicles[{vehicle_index}] must be an object")
        robot = str(vehicle.get("name", "")).strip()
        if not robot or robot in schedules:
            raise ScenarioError(f"vehicle names must be non-empty and unique: {robot!r}")
        inputs = vehicle.get("commands")
        if not isinstance(inputs, list) or not inputs:
            raise ScenarioError(f"vehicle {robot} commands must be a non-empty array")
        commands = []
        for command_index, item in enumerate(inputs):
            if not isinstance(item, dict):
                raise ScenarioError(f"{robot}.commands[{command_index}] must be an object")
            field = f"{robot}.commands[{command_index}]"
            at_sec = finite_number(item.get("at_sec"), f"{field}.at_sec")
            duration_sec = finite_number(
                item.get("duration_sec"), f"{field}.duration_sec"
            )
            speed_m_s = finite_number(item.get("speed_m_s"), f"{field}.speed_m_s")
            steering_deg = finite_number(
                item.get("steering_deg", 0.0), f"{field}.steering_deg"
            )
            if at_sec < 0.0 or duration_sec <= 0.0:
                raise ScenarioError(f"{field} requires at_sec >= 0 and duration_sec > 0")
            commands.append(TimedCommand(
                at_sec=at_sec,
                duration_sec=duration_sec,
                speed_m_s=speed_m_s,
                steering_rad=math.radians(steering_deg),
                label=str(item.get("label", f"command-{command_index + 1}")),
            ))
        commands.sort(key=lambda command: command.at_sec)
        for previous, current in zip(commands, commands[1:]):
            if current.at_sec < previous.end_sec:
                raise ScenarioError(
                    f"vehicle {robot} has overlapping commands: "
                    f"{previous.label!r} and {current.label!r}"
                )
        schedules[robot] = tuple(commands)

    return Scenario(name, rate_hz, start_delay_sec, tail_sec, schedules)


def active_command(
    commands: tuple[TimedCommand, ...], elapsed_sec: float
) -> TimedCommand | None:
    for command in commands:
        if command.at_sec <= elapsed_sec < command.end_sec:
            return command
        if command.at_sec > elapsed_sec:
            break
    return None


def execute_timed(scenario: Scenario, pdu_def: Path) -> None:
    robots = tuple(scenario.schedules)
    print(
        f"Scenario: {scenario.name} | vehicles={','.join(robots)} "
        f"duration={scenario.duration_sec:.2f}s rate={scenario.rate_hz:g}Hz"
    )
    with AckermannFleetClient(pdu_def, robots, rate_hz=scenario.rate_hz) as fleet:
        fleet.stop(repeat=1)
        if scenario.start_delay_sec:
            print(f"Starting in {scenario.start_delay_sec:g}s...")
            time.sleep(scenario.start_delay_sec)
        timeline_start = fleet.simulation_time_sec()
        last_simulation_time = timeline_start
        next_tick = time.monotonic()
        previous_labels: dict[str, str | None] = {robot: None for robot in robots}
        period = 1.0 / scenario.rate_hz
        try:
            while True:
                simulation_time = fleet.simulation_time_sec()
                if simulation_time + 1e-6 < last_simulation_time:
                    raise ScenarioError(
                        "Hakoniwa simulation time moved backwards during scenario execution"
                    )
                last_simulation_time = simulation_time
                elapsed = simulation_time - timeline_start
                if elapsed >= scenario.duration_sec:
                    break
                for robot, commands in scenario.schedules.items():
                    command = active_command(commands, elapsed)
                    label = None if command is None else command.label
                    if label != previous_labels[robot]:
                        if command is None:
                            print(f"[{elapsed:7.3f}] {robot}: stop")
                        else:
                            print(
                                f"[{elapsed:7.3f}] {robot}: {command.label} "
                                f"speed={command.speed_m_s:g}m/s "
                                f"steering={math.degrees(command.steering_rad):g}deg"
                            )
                        previous_labels[robot] = label
                    fleet.send(
                        robot,
                        0.0 if command is None else command.speed_m_s,
                        0.0 if command is None else command.steering_rad,
                    )
                next_tick += period
                delay = next_tick - time.monotonic()
                if delay > 0.0:
                    time.sleep(delay)
                else:
                    next_tick = time.monotonic()
        except KeyboardInterrupt:
            print("Scenario interrupted; stopping all vehicles.")
    print("Scenario finished; all vehicles stopped.")


def route_command(
    geometry: RouteGeometry,
    cursor: RouteCursor,
    vehicle: RouteVehicle,
    pose: VehiclePose,
    control: RouteControl,
) -> tuple[float, float]:
    actual_s = geometry.project(pose.east_m, pose.north_m)
    target_s = cursor.distance_m + vehicle.offset_m
    progress_error = geometry.signed_error(target_s, actual_s)
    feed_forward = control.speed_m_s if cursor.moving else 0.0
    speed = max(0.0, min(
        control.speed_m_s * 1.25,
        feed_forward + control.position_gain * progress_error,
    ))
    if speed <= 1e-3:
        return 0.0, 0.0
    # Steer for the lookahead point from where the vehicle is, not from its
    # target: a vehicle held behind (yielding, up to max_route_lead_m) would
    # otherwise aim past the next corner and cut it.
    (target_east, target_north), _ = geometry.formation_sample(
        target_s - progress_error + control.lookahead_m,
        lateral_offset_m=vehicle.lateral_offset_m,
    )
    bearing = math.atan2(target_north - pose.north_m, target_east - pose.east_m)
    heading_error = math.atan2(
        math.sin(bearing - pose.yaw_rad),
        math.cos(bearing - pose.yaw_rad),
    )
    target_distance = max(
        control.lookahead_m,
        math.hypot(target_east - pose.east_m, target_north - pose.north_m),
    )
    steering = math.atan2(
        2.0 * control.wheelbase_m * math.sin(heading_error),
        target_distance,
    )
    steering = max(-control.max_steering_rad,
                   min(control.max_steering_rad, steering))
    return speed, steering


# Simulation seconds between per-vehicle status lines.
STATUS_INTERVAL_SEC = 5.0

# Simulation seconds between route track rows.
TRACK_INTERVAL_SEC = 0.1


class RouteTrack:
    """Each vehicle's pose, speed and command every TRACK_INTERVAL_SEC (CSV), for
    measuring a run afterwards: how slow it got on a slope, how far it ran past
    a stop. The speed is the 3D distance between rows over their time."""

    HEADER = "simulation_sec,vehicle,east_m,north_m,up_m,yaw_deg,speed_m_s,command_m_s,route_s_m\n"

    def __init__(self, path: Path | None):
        self.stream = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.stream = path.open("w", encoding="utf-8")
            self.stream.write(self.HEADER)
        self.last: dict[str, tuple[float, VehiclePose]] = {}

    def record(self, simulation_time: float, name: str, pose: VehiclePose,
               command_m_s: float, route_s_m: float) -> None:
        if self.stream is None:
            return
        previous = self.last.get(name)
        if previous is not None and simulation_time - previous[0] < TRACK_INTERVAL_SEC - 1e-6:
            return
        speed = 0.0
        if previous is not None and simulation_time > previous[0]:
            before = previous[1]
            speed = math.dist((pose.east_m, pose.north_m, pose.up_m),
                              (before.east_m, before.north_m, before.up_m)) / (simulation_time - previous[0])
        self.last[name] = (simulation_time, pose)
        self.stream.write(
            f"{simulation_time:.2f},{name},{pose.east_m:.3f},{pose.north_m:.3f},{pose.up_m:.3f},"
            f"{math.degrees(pose.yaw_rad):.1f},{speed:.3f},{command_m_s:.3f},{route_s_m:.2f}\n")
        self.stream.flush()

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None


def route_lag_m(geometry: RouteGeometry, cursor: "RouteCursor", vehicle: "RouteVehicle", pose: VehiclePose) -> float:
    """How far the vehicle is behind its target on the route (negative: ahead)."""
    target_s = cursor.distance_m + vehicle.offset_m
    return geometry.signed_error(target_s, geometry.project(pose.east_m, pose.north_m))


def max_route_lead_m(control: RouteControl) -> float:
    """How far the target may run ahead of a vehicle before it waits for it.

    The target advances with simulation time. A vehicle that cannot keep the
    scenario speed (a slope, a sharp turn, a contact) would otherwise fall
    behind without bound until the lag wraps past half the loop, reads as
    being far ahead, and the vehicle is commanded to stop for good.
    """
    return max(6.0, 3.0 * control.lookahead_m)


def hold_for_slowest(lags: dict[str, float], max_lead: float) -> str | None:
    """The vehicle the target must wait for, or None when all keep up."""
    if not lags:
        return None
    slowest = max(lags, key=lags.get)
    return slowest if lags[slowest] > max_lead else None


# A vehicle stops while another one is this close in front of it.
YIELD_DISTANCE_M = 5.0
YIELD_CONE_DEG = 40.0


def _ahead(pose: VehiclePose, other: VehiclePose) -> float | None:
    """Distance to other when it is inside pose's forward cone and range, else None."""
    east, north = other.east_m - pose.east_m, other.north_m - pose.north_m
    distance = math.hypot(east, north)
    if distance > YIELD_DISTANCE_M or distance < 1e-6:
        return None
    bearing = math.atan2(north, east)
    offset = math.degrees(abs(math.atan2(math.sin(bearing - pose.yaw_rad), math.cos(bearing - pose.yaw_rad))))
    return distance if offset <= YIELD_CONE_DEG else None


def yield_to(name: str, poses: dict[str, VehiclePose]) -> tuple[str, float] | None:
    """The vehicle `name` must stop for, with its distance, or None.

    Any vehicle in the fleet counts, including Cars driven by other route
    executors, so crossing routes do not collide. When two vehicles are in
    each other's cone (head-on), only the one with the later name yields, so
    they never both wait for ever.
    """
    pose = poses[name]
    blockers = []
    for other_name, other in poses.items():
        if other_name == name:
            continue
        distance = _ahead(pose, other)
        if distance is None:
            continue
        mutual = _ahead(other, pose) is not None
        if mutual and name < other_name:
            continue  # the other vehicle yields to this one
        blockers.append((distance, other_name))
    if not blockers:
        return None
    distance, other_name = min(blockers)
    return other_name, distance


TIRE_FRICTION_PDU = "tire_friction"


# The tires' own friction in the hakoniwa car and cart models; the builder
# gives each vehicle's from its model (load_tires), this is only the fallback.
MODEL_TIRE_FRICTION = 1.6


@dataclass(frozen=True)
class Tire:
    grip: float = 1.0                              # the Composition's tire_grip
    model_friction: float = MODEL_TIRE_FRICTION    # the tires' friction in the model


class TireFriction:
    """The tires' friction by where each vehicle is, sent as it changes.

    A point's road_friction is the road's on the leg from that point to the
    next one: a band round the leg as wide as the point's road_width_m, else
    the route's (round at its ends; at a corner the nearest leg's). A vehicle whose position is in such a band gets
    the road friction times its tire grip; anywhere else (a leg without one,
    or off the road) its tires have the model's friction, sent back when it
    leaves a band. Nothing is sent for a route without road_friction.
    """

    def __init__(self, geometry: RouteGeometry, road_width_m: float = 6.0,
                 tires: dict[str, Tire] | None = None):
        self.geometry = geometry
        # Each leg's width: its point's road_width_m, else the route's.
        self.widths = [road_width_m if point.road_width_m is None else point.road_width_m
                       for point in geometry.points]
        self.tires = dict(tires or {})
        self.values = [point.road_friction for point in geometry.points]
        self.any = any(value is not None for value in self.values)
        self.sent: dict[str, float] = {}

    def value_at(self, east_m: float, north_m: float) -> float | None:
        """The road friction where a vehicle is (None: the model's)."""
        leg = self.geometry.leg_at(east_m, north_m, self.widths)
        return None if leg is None else self.values[leg]

    def update(self, fleet, simulation_time: float, name: str, pose: VehiclePose) -> None:
        if not self.any:
            return
        tire = self.tires.get(name, Tire())
        road = self.value_at(pose.east_m, pose.north_m)
        value = tire.model_friction if road is None else road * tire.grip
        # Until something is sent the tires have the model's friction.
        if self.sent.get(name, tire.model_friction) == value:
            return
        if fleet.send_float64(name, TIRE_FRICTION_PDU, value):
            source = "model" if road is None else f"road {road:g} x grip {tire.grip:g}"
            print(f"[{simulation_time:9.3f}] {name} tire friction {value:g} ({source})", flush=True)
            self.sent[name] = value


def execute_route(scenario: RouteScenario, pdu_def: Path, tires: dict[str, Tire] | None = None,
                  track_path: Path | None = None) -> None:
    robots = tuple(vehicle.name for vehicle in scenario.vehicles)
    geometry = RouteGeometry(scenario.points)
    cursor = RouteCursor(geometry, scenario.control.speed_m_s, scenario.loop_count)
    loops = "forever" if scenario.loop_count is None else str(scenario.loop_count)
    print(
        f"Route scenario: {scenario.name} | vehicles={','.join(robots)} "
        f"route={geometry.length:.1f}m loops={loops} rate={scenario.rate_hz:g}Hz"
    )
    with AckermannFleetClient(pdu_def, robots, rate_hz=scenario.rate_hz) as fleet:
        fleet.stop(repeat=1)
        if scenario.start_delay_sec:
            print(f"Starting in {scenario.start_delay_sec:g}s...")
            time.sleep(scenario.start_delay_sec)
        fleet.vehicle_poses()  # waits for the plant's first state, so that the route starts from now
        last_simulation_time = fleet.simulation_time_sec()
        next_tick = time.monotonic()
        period = 1.0 / scenario.rate_hz
        previous_lap = 0
        max_lead = max_route_lead_m(scenario.control)
        friction = TireFriction(geometry, scenario.road_width_m, tires)
        waiting_for: str | None = None
        yielding: dict[str, tuple[str, float] | None] = {}
        next_status = last_simulation_time
        commands: dict[str, float] = {}
        track = RouteTrack(track_path)
        try:
            while not cursor.finished:
                simulation_time = fleet.simulation_time_sec()
                if simulation_time + 1e-6 < last_simulation_time:
                    raise ScenarioError(
                        "Hakoniwa simulation time moved backwards during route execution"
                    )
                delta_sec = max(0.0, simulation_time - last_simulation_time)
                last_simulation_time = simulation_time

                poses = fleet.vehicle_poses()
                missing = [robot for robot in robots if robot not in poses]
                if missing:
                    raise ScenarioError(
                        "vehicle state PDU is missing: " + ", ".join(missing)
                    )
                # Hold the target while a vehicle is too far behind it.
                lags = {
                    vehicle.name: route_lag_m(geometry, cursor, vehicle, poses[vehicle.name])
                    for vehicle in scenario.vehicles
                }
                slowest = hold_for_slowest(lags, max_lead)
                if slowest is not None:
                    if waiting_for != slowest:
                        print(
                            f"[{simulation_time:9.3f}] waiting for {slowest}: "
                            f"{lags[slowest]:.1f} m behind its target",
                            flush=True,
                        )
                    delta_sec = 0.0
                elif waiting_for is not None:
                    print(f"[{simulation_time:9.3f}] {waiting_for} caught up; resuming", flush=True)
                waiting_for = slowest
                stop_name = cursor.advance(delta_sec)
                lap = int(cursor.distance_m // geometry.length)
                if lap != previous_lap:
                    previous_lap = lap
                    print(f"[{simulation_time:9.3f}] convoy lap {lap + 1}", flush=True)
                if simulation_time >= next_status:
                    next_status = simulation_time + STATUS_INTERVAL_SEC
                    for vehicle in scenario.vehicles:
                        pose = poses[vehicle.name]
                        actual_s = geometry.project(pose.east_m, pose.north_m)
                        print(
                            f"[{simulation_time:9.3f}] status {vehicle.name} route={scenario.name} "
                            f"lap={lap + 1} s={actual_s:.1f}/{geometry.length:.1f}m "
                            f"pos=({pose.east_m:.2f}E,{pose.north_m:.2f}N,{pose.up_m:.2f}U) "
                            f"yaw={math.degrees(pose.yaw_rad):.0f}deg "
                            f"cmd={commands.get(vehicle.name, 0.0):.2f}m/s lag={lags[vehicle.name]:.1f}m",
                            flush=True,
                        )
                if stop_name is not None:
                    positions = ", ".join(
                        f"{robot}=({poses[robot].east_m:.2f}E,"
                        f"{poses[robot].north_m:.2f}N)"
                        for robot in robots
                    )
                    print(
                        f"[{simulation_time:9.3f}] convoy stop: {stop_name} "
                        f"for {cursor.hold_remaining_sec:g}s | {positions}"
                    )
                for vehicle in scenario.vehicles:
                    friction.update(fleet, simulation_time, vehicle.name, poses[vehicle.name])
                    speed, steering = route_command(
                        geometry, cursor, vehicle, poses[vehicle.name], scenario.control
                    )
                    blocker = yield_to(vehicle.name, poses)
                    if blocker is not None:
                        speed = 0.0
                    # Log only when the vehicle starts or stops yielding.
                    if (blocker is None) != (yielding.get(vehicle.name) is None):
                        if blocker is not None:
                            message = f"{vehicle.name} stops for {blocker[0]} {blocker[1]:.1f} m ahead"
                        else:
                            message = f"{vehicle.name} moves on; the way ahead is clear"
                        print(f"[{simulation_time:9.3f}] {message}", flush=True)
                    yielding[vehicle.name] = blocker
                    commands[vehicle.name] = speed
                    fleet.send(vehicle.name, speed, steering)
                    pose = poses[vehicle.name]
                    track.record(simulation_time, vehicle.name, pose, speed,
                                 geometry.project(pose.east_m, pose.north_m))

                next_tick += period
                delay = next_tick - time.monotonic()
                if delay > 0.0:
                    time.sleep(delay)
                else:
                    next_tick = time.monotonic()
        except KeyboardInterrupt:
            print("Route scenario interrupted; stopping all vehicles.")
        finally:
            track.close()
    print("Route scenario finished; all vehicles stopped.")


def load_tires(path: Path | None) -> dict[str, Tire]:
    """{vehicle name: Tire} from the builder's JSON (tools/multi_car.py); empty without one."""
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(item, dict) for item in data.values()):
        raise ScenarioError(f"{path}: tires must map each vehicle name to {{tire_grip, model_friction}}")
    tires = {}
    for name, item in data.items():
        grip = finite_number(item.get("tire_grip", 1.0), f"{path}: tire_grip of {name}")
        model = finite_number(item.get("model_friction", MODEL_TIRE_FRICTION), f"{path}: model_friction of {name}")
        if grip <= 0.0 or model < 0.0:
            raise ScenarioError(f"{path}: tire_grip of {name} must be positive, model_friction not negative")
        tires[str(name)] = Tire(grip, model)
    return tires


def execute(scenario: Scenario | RouteScenario, pdu_def: Path, tires: dict[str, Tire] | None = None,
            track_path: Path | None = None) -> None:
    if isinstance(scenario, RouteScenario):
        execute_route(scenario, pdu_def, tires, track_path)
    else:
        execute_timed(scenario, pdu_def)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("scenario", type=Path)
    result.add_argument("--pdu-def", type=Path, default=DEFAULT_PDU_DEF)
    result.add_argument(
        "--tires", type=Path,
        help="JSON {vehicle name: {tire_grip, model_friction}} from the builder (tools/multi_car.py)",
    )
    result.add_argument(
        "--track", type=Path,
        help="write each vehicle's pose, speed and command every 0.1 s (simulation) of a route scenario to this CSV",
    )
    result.add_argument(
        "--dry-run", action="store_true",
        help="validate and summarize the scenario without connecting to Hakoniwa",
    )
    return result


def main() -> int:
    args = parser().parse_args()
    scenario_path = args.scenario.expanduser().resolve()
    scenario = load_scenario(scenario_path)
    tires = load_tires(args.tires.expanduser().resolve() if args.tires else None)
    if args.dry_run:
        if isinstance(scenario, RouteScenario):
            geometry = RouteGeometry(scenario.points)
            loops = "forever" if scenario.loop_count is None else str(scenario.loop_count)
            print(
                f"Valid route scenario: {scenario.name} | "
                f"vehicles={','.join(vehicle.name for vehicle in scenario.vehicles)} "
                f"route={geometry.length:.2f}m loops={loops} "
                f"rate={scenario.rate_hz:g}Hz"
            )
        else:
            print(
                f"Valid scenario: {scenario.name} | "
                f"vehicles={','.join(scenario.schedules)} "
                f"duration={scenario.duration_sec:.2f}s rate={scenario.rate_hz:g}Hz"
            )
        return 0
    execute(scenario, args.pdu_def.expanduser().resolve(), tires,
            args.track.expanduser().resolve() if args.track else None)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AckermannClientError, ScenarioError, ValueError) as error:
        print(f"error: {error}")
        raise SystemExit(2)
