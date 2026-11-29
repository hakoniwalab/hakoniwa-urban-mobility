#!/usr/bin/env python3
"""Configure and run a recipe-selected one-Drone PLATEAU checkpoint."""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from urllib.parse import urlencode
import xml.etree.ElementTree as ET
from typing import Any

from map_viewer_query import projection_query
import urban_manifest
import hakoniwa_runtime  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
BUSINESS_PACK_ROOT = urban_manifest.business_pack()  # $HAKONIWA_WORKSPACE_ROOT
DEFAULT_DRONE_ROOT = WORKSPACE / "hakoniwa-drone-core"
DEFAULT_VIEWER_ROOT = WORKSPACE / "hakoniwa-threejs-drone"
URBAN_DRONE_RECIPE_ID = "urban-drone-one"
DEFAULT_RECIPE = ROOT / "recipes" / "experiments" / "urban-drone-one.yaml"
URBAN_HEXA_ROOT = ROOT / "config" / "drone" / "hexa"

EAMS_CHASSIS_FRICTION = "0.05 0.001 0.0001"
EAMS_SKID_FRICTION = "0.2 0.005 0.0001"
EAMS_PROPELLER_FRICTION = "0.01 0.001 0.0001"
EAMS_CONTACT_PRIORITY = "1"
EAMS_LANDING_COLLIDER_NAME = "landing_gear_support_contact"
EAMS_LANDING_COLLIDER_POSITION = "0 0 -0.44"
EAMS_LANDING_COLLIDER_SIZE = "0.31 0.29 0.04"
# The viewer's HTTP server and WebBridge (urban.manifest.yaml ports).
VIEWER_HTTP_PORT = urban_manifest.port("viewer-http")
WEB_BRIDGE_PORT = urban_manifest.port("web-bridge")

for path in (
    ROOT / "tools",
    BUSINESS_PACK_ROOT / "tools" / "recipe",
    BUSINESS_PACK_ROOT / "tools",
):
    sys.path.insert(0, str(path))

import drone_fleet_single_host as base
import drone_px4
import drone_fleet_city as city
import multi_car
import urban_fault_injection
import urban_lifecycle


# Urban consumes the v4.2.0 native distribution while the reusable Business
# Pack fleet example intentionally remains pinned to its v4.1.1 profile.
base.PUBLIC_DRONE_RELEASE = "v4.2.0"
base.PUBLIC_DRONE_SOURCE_REVISION = "444ccc0f1213d65c07b2068ec6557ecf2f91a7b8"
base.PUBLIC_DRONE_ARCHIVES = {
    "Darwin": (
        "mac.zip",
        "f64460fceea08c232539066ebec8565f8b3f76d644a798d1d5816f6ce91892e9",
    ),
    "Linux": (
        "lnx.zip",
        "344aac4b6bc1f2d82205c7740b574d0439eb9359363bcd6d69ef427587a865b0",
    ),
    "Windows": (
        "win.zip",
        "43427991efa6ba5c38c72b637d8abaf5c32706b4cc9e76a625d449fcd59390e3",
    ),
}
base.recipe_file = lambda: ROOT / "recipes/usecases/urban-drone-fleet.yaml"


CONTROL_MODE_FILE = "urban-drone-control.json"
SELECTED_RECIPE_FILE = "urban-drone-one-recipe.json"
DRONE_SERVICE_READINESS_TIMEOUT_SEC = 180
# One `hako-cmd ls` probe waits this long for the master lock, which the Drone
# service holds while it loads a City model; the Launcher default of 1 s
# misses the registration.
DRONE_SERVICE_READINESS_PROBE_SEC = 10


@dataclass(frozen=True)
class UrbanDroneRecipe:
    source_path: Path
    source_sha256: str
    recipe_id: str
    fleet_experiment: Path
    city_receipt: Path
    mission: Path
    drone_profile: str
    spawn_pose_enu: dict[str, float]
    launch_area: dict[str, Any]
    control_mode: str
    controller_params: Path | None
    map_layout: str
    collider_overlay_default: bool
    external_runtime: dict[str, Any] | None = None
    # Every Drone's (name, spawn ENU) in fleet order when the recipe has more
    # than one (its drones: section); empty for one Drone, Drone-1 at spawn_pose_enu.
    drone_spawns: tuple[tuple[str, dict[str, float]], ...] = ()

    def spawns(self) -> list[tuple[str, dict[str, float]]]:
        """Every Drone's (name, spawn ENU), Drone-1 first."""
        return list(self.drone_spawns) or [(FIRST_DRONE, self.spawn_pose_enu)]

    @property
    def drone_count(self) -> int:
        return len(self.spawns())


FIRST_DRONE = "Drone-1"


def _spawn_pose(value: object, label: str) -> dict[str, float]:
    pose = _recipe_mapping(value, label)
    try:
        return {key: float(pose[key]) for key in ("east_m", "north_m", "up_m", "yaw_deg")}
    except (KeyError, TypeError, ValueError) as exc:
        raise base.RecipeError(f"{label} is invalid") from exc


def _drone_spawns(value: object, first: dict[str, float]) -> tuple[tuple[str, dict[str, float]], ...]:
    """The recipe's drones: section (name -> spawn_pose_enu), Drone-1..N in order."""
    if value is None:
        return ()
    drones = _recipe_mapping(value, "drones")
    expected = [f"Drone-{index}" for index in range(1, len(drones) + 1)]
    if sorted(drones, key=lambda name: (len(name), name)) != expected:
        raise base.RecipeError(f"drones must be named Drone-1..Drone-{len(drones)}: {list(drones)}")
    spawns = tuple(
        (name, _spawn_pose(_recipe_mapping(drones[name], f"drones.{name}").get("spawn_pose_enu"),
                           f"drones.{name}.spawn_pose_enu"))
        for name in expected
    )
    if spawns[0][1] != first:
        raise base.RecipeError("drones.Drone-1.spawn_pose_enu must equal drone.spawn_pose_enu")
    return spawns if len(spawns) > 1 else ()


def _recipe_path(recipe_path: Path, value: object, label: str) -> Path:
    if not isinstance(value, str) or not value:
        raise base.RecipeError(f"{label} must be a non-empty path")
    path = Path(value).expanduser()
    return (
        (recipe_path.parent / path).resolve()
        if not path.is_absolute()
        else path.resolve()
    )


def _recipe_mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise base.RecipeError(f"{label} must be a mapping")
    return value


def load_urban_recipe(path: Path) -> UrbanDroneRecipe:
    recipe_path = path.expanduser().resolve()
    data = base.load_simple_yaml(recipe_path)
    if data.get("version") != 1:
        raise base.RecipeError("Urban one-Drone recipe version must be 1")
    recipe_id = data.get("id")
    if not isinstance(recipe_id, str) or not recipe_id:
        raise base.RecipeError("Urban one-Drone recipe id must be a non-empty string")
    fleet = _recipe_mapping(data.get("fleet_experiment"), "fleet_experiment")
    city_world = _recipe_mapping(data.get("city_world"), "city_world")
    drone = _recipe_mapping(data.get("drone"), "drone")
    spawn_pose = _recipe_mapping(
        drone.get("spawn_pose_enu"), "drone.spawn_pose_enu"
    )
    launch_area = _recipe_mapping(drone.get("launch_area"), "drone.launch_area")
    control = _recipe_mapping(data.get("control"), "control")
    mission = _recipe_mapping(data.get("mission"), "mission")
    viewer = _recipe_mapping(data.get("viewer"), "viewer")
    control_mode = control.get("mode")
    if control_mode not in {"fleet-rpc", "ps4-rc"}:
        raise base.RecipeError("control.mode must be fleet-rpc or ps4-rc")
    controller_params_value = control.get("controller_params")
    controller_params = (
        _recipe_path(
            recipe_path,
            controller_params_value,
            "control.controller_params",
        )
        if controller_params_value is not None
        else None
    )
    drone_profile = drone.get("profile")
    external_runtime = drone.get("external_runtime")
    if drone_profile == "external-drone-runtime-v1":
        if not isinstance(external_runtime, dict) or external_runtime.get("schema") != "hakoniwa.external-drone-runtime/v1":
            raise base.RecipeError("external Drone profile requires hakoniwa.external-drone-runtime/v1")
    elif drone_profile not in {"eams-nominal-9kg", drone_px4.PROFILE}:
        raise base.RecipeError(f"drone.profile must be eams-nominal-9kg, {drone_px4.PROFILE}, or external-drone-runtime-v1")
    if drone_px4.is_px4(drone_profile) and control_mode != "fleet-rpc":
        raise base.RecipeError(f"{drone_px4.PROFILE} is flown by a schedule or mission (control.mode fleet-rpc)")
    try:
        spawn_pose_enu = {
            key: float(spawn_pose[key])
            for key in ("east_m", "north_m", "up_m", "yaw_deg")
        }
        search_radius_m = float(launch_area["search_radius_m"])
        offset_m = [float(value) for value in launch_area["offset_m"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise base.RecipeError("drone pose/launch_area values are invalid") from exc
    if len(offset_m) != 3 or search_radius_m <= 0:
        raise base.RecipeError(
            "drone.launch_area requires three offsets and a positive radius"
        )
    if launch_area.get("mode") != "auto":
        raise base.RecipeError("drone.launch_area.mode must be auto")
    map_layout = viewer.get("map_layout", "bottom-left")
    if map_layout not in {"bottom-left", "split"}:
        raise base.RecipeError("viewer.map_layout must be bottom-left or split")
    collider_default = viewer.get("collider_overlay_default", False)
    if not isinstance(collider_default, bool):
        raise base.RecipeError("viewer.collider_overlay_default must be boolean")
    source_bytes = recipe_path.read_bytes()
    result = UrbanDroneRecipe(
        source_path=recipe_path,
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
        recipe_id=recipe_id,
        fleet_experiment=_recipe_path(
            recipe_path, fleet.get("path"), "fleet_experiment.path"
        ),
        city_receipt=_recipe_path(
            recipe_path, city_world.get("receipt"), "city_world.receipt"
        ),
        mission=_recipe_path(recipe_path, mission.get("path"), "mission.path"),
        drone_profile=drone_profile,
        spawn_pose_enu=spawn_pose_enu,
        launch_area={
            "mode": "auto",
            "offset_m": offset_m,
            "search_radius_m": search_radius_m,
        },
        control_mode=control_mode,
        controller_params=controller_params,
        map_layout=map_layout,
        collider_overlay_default=collider_default,
        external_runtime=external_runtime,
        drone_spawns=_drone_spawns(data.get("drones"), spawn_pose_enu),
    )
    if result.drone_count > 1:
        if control_mode != "fleet-rpc":
            raise base.RecipeError("more than one Drone fly by schedule (control.mode fleet-rpc)")
    for label, required in (
        ("fleet_experiment.path", result.fleet_experiment),
        ("city_world.receipt", result.city_receipt),
        ("mission.path", result.mission),
    ):
        if not required.is_file():
            raise base.RecipeError(f"{label} not found: {required}")
    if result.controller_params is not None and not result.controller_params.is_file():
        raise base.RecipeError(
            f"control.controller_params not found: {result.controller_params}"
        )
    return result


def write_selected_recipe(paths: object, recipe: UrbanDroneRecipe) -> Path:
    output = paths.recipe_config / SELECTED_RECIPE_FILE
    output.write_text(json.dumps({
        "schema_version": 1,
        "source": str(recipe.source_path),
        "source_sha256": recipe.source_sha256,
        "id": recipe.recipe_id,
        "fleet_experiment": str(recipe.fleet_experiment),
        "city_receipt": str(recipe.city_receipt),
        "mission": str(recipe.mission),
        "drone_profile": recipe.drone_profile,
        "spawn_pose_enu": recipe.spawn_pose_enu,
        "launch_area": recipe.launch_area,
        "control_mode": recipe.control_mode,
        "controller_params": (
            str(recipe.controller_params)
            if recipe.controller_params is not None
            else None
        ),
        "map_layout": recipe.map_layout,
        "collider_overlay_default": recipe.collider_overlay_default,
        "external_runtime": recipe.external_runtime,
        "drone_spawns": [[name, pose] for name, pose in recipe.drone_spawns],
    }, indent=2) + "\n", encoding="utf-8", newline="\n")
    return output


def configured_drone_count(paths: object | None = None) -> int:
    """How many Drones the configured recipe flies (1 before configure)."""
    try:
        paths = paths or _paths()
        data = json.loads((paths.recipe_config / SELECTED_RECIPE_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, AttributeError, RuntimeError):
        return 1
    return max(1, len(data.get("drone_spawns") or []))


def read_selected_recipe(paths: object) -> UrbanDroneRecipe:
    selected = paths.recipe_config / SELECTED_RECIPE_FILE
    if not selected.is_file():
        return load_urban_recipe(DEFAULT_RECIPE)
    try:
        data = json.loads(selected.read_text(encoding="utf-8"))
        recipe = UrbanDroneRecipe(
            source_path=Path(data["source"]),
            source_sha256=data["source_sha256"],
            recipe_id=data["id"],
            fleet_experiment=Path(data["fleet_experiment"]),
            city_receipt=Path(data["city_receipt"]),
            mission=Path(data["mission"]),
            drone_profile=data["drone_profile"],
            spawn_pose_enu={
                key: float(data["spawn_pose_enu"][key])
                for key in ("east_m", "north_m", "up_m", "yaw_deg")
            },
            launch_area=data["launch_area"],
            control_mode=data["control_mode"],
            controller_params=(
                Path(data["controller_params"])
                if data.get("controller_params")
                else None
            ),
            map_layout=data["map_layout"],
            collider_overlay_default=data["collider_overlay_default"],
            external_runtime=data.get("external_runtime"),
            drone_spawns=tuple(
                (str(name), {key: float(pose[key]) for key in ("east_m", "north_m", "up_m", "yaw_deg")})
                for name, pose in data.get("drone_spawns", [])
            ),
        )
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise base.RecipeError(
            f"invalid configured Urban Drone recipe {selected}: {exc}"
        ) from exc
    return recipe


def patch_launcher(
    path: Path,
    *,
    paths: object,
    drone_root: Path,
    mission_path: Path,
    mujoco_viewer: bool = False,
) -> Path:
    launcher = json.loads(path.read_text(encoding="utf-8"))
    launcher["runtime"] = hakoniwa_runtime.launcher_runtime()
    assets = launcher.get("assets", [])
    drone_service = next(
        (asset for asset in assets if asset.get("name") == "drone-service-1"),
        None,
    )
    if drone_service is None:
        raise base.RecipeError("generated Launcher has no drone-service-1 asset")
    drone_service["readiness"] = {
        "type": "hako_asset",
        "asset_name": "drone",
        "timeout_sec": DRONE_SERVICE_READINESS_TIMEOUT_SEC,
        "command_timeout_sec": DRONE_SERVICE_READINESS_PROBE_SEC,
    }
    mission_asset = next(
        (asset for asset in assets if asset.get("name") == "show-runner"), None
    )
    if mission_asset is None:
        raise base.RecipeError("generated Launcher has no show-runner asset")
    old_name = mission_asset["name"]
    new_name = "urban-drone-mission"
    mission_asset.update(
        {
            "name": new_name,
            "activation_timing": "after_start",
            "args": [
                str(ROOT / "apps" / "drone" / "city_fleet_mission.py"),
                "--drone-root",
                str(drone_root.resolve()),
                "--service-config",
                str(
                    paths.recipe_config
                    / "drone/fleets/services/api-current-service.json"
                ),
                "--city-marker",
                str(paths.recipe_config / "mujoco-city-fleet.json"),
                "--mission",
                str(mission_path),
                "--summary-json",
                str(paths.recipe_validation / "urban-drone-mission.json"),
            ],
            "cwd": str(ROOT),
            "delay_sec": 1,
        }
    )
    for asset in assets:
        dependencies = asset.get("depends_on")
        if isinstance(dependencies, list):
            asset["depends_on"] = [
                new_name if dependency == old_name else dependency
                for dependency in dependencies
            ]
    # Viewer publishers must register before hako-cmd start; they only need the
    # Drone service, not the after-start mission client.
    for asset in assets:
        if asset.get("name") == "visual-state-publisher":
            asset["depends_on"] = ["drone-service-1"]
    if mujoco_viewer:
        service_args = drone_service.setdefault("args", [])
        if "--mujoco-viewer" not in service_args:
            service_args.append("--mujoco-viewer")
    path.write_text(json.dumps(launcher, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def patch_rc_launcher(path: Path, *, paths: object, drone_root: Path) -> Path:
    """Replace the automatic mission with the proven PS4 RadioController client."""
    launcher = json.loads(path.read_text(encoding="utf-8"))
    launcher["runtime"] = hakoniwa_runtime.launcher_runtime()
    assets = launcher.get("assets", [])
    drone_service = next(
        (asset for asset in assets if asset.get("name") == "drone-service-1"),
        None,
    )
    if drone_service is None:
        raise base.RecipeError("generated Launcher has no drone-service-1 asset")
    drone_service["readiness"] = {
        "type": "hako_asset",
        "asset_name": "drone",
        "timeout_sec": DRONE_SERVICE_READINESS_TIMEOUT_SEC,
        "command_timeout_sec": DRONE_SERVICE_READINESS_PROBE_SEC,
    }
    controller = next(
        (asset for asset in assets if asset.get("name") == "show-runner"), None
    )
    if controller is None:
        raise base.RecipeError("generated Launcher has no show-runner asset")
    controller.update(
        {
            "name": "urban-drone-ps4-controller",
            "args": [
                str(drone_root.resolve() / "drone_api/rc/rc-custom.py"),
                str(paths.recipe_config / "pdudef/drone-pdudef-current.json"),
                str(
                    drone_root.resolve()
                    / "drone_api/rc/rc_config/ps4-control.json"
                ),
                "--name",
                "Drone-1",
                "--index",
                "0",
            ],
            "cwd": str(drone_root.resolve() / "drone_api"),
            "depends_on": ["drone-service-1"],
            "activation_timing": "after_start",
            "delay_sec": 1,
        }
    )
    for asset in assets:
        if asset.get("name") == "visual-state-publisher":
            asset["depends_on"] = ["drone-service-1"]
    path.write_text(json.dumps(launcher, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def write_control_mode(paths: object, mode: str) -> Path:
    if mode not in {"fleet-rpc", "ps4-rc"}:
        raise base.RecipeError(f"unsupported Urban Drone control mode: {mode}")
    path = paths.recipe_config / CONTROL_MODE_FILE
    path.write_text(json.dumps({"mode": mode}, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def read_control_mode(paths: object) -> str:
    path = paths.recipe_config / CONTROL_MODE_FILE
    if not path.is_file():
        return "fleet-rpc"
    try:
        mode = json.loads(path.read_text(encoding="utf-8"))["mode"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise base.RecipeError(f"invalid Urban Drone control mode {path}: {exc}") from exc
    if mode not in {"fleet-rpc", "ps4-rc"}:
        raise base.RecipeError(f"unsupported Urban Drone control mode: {mode}")
    return mode


def patch_eams_city_viewer(paths: object) -> tuple[Path, Path]:
    """Prepare normal and optional Collider-overlay Urban Hexa viewers."""
    embedded = (
        paths.recipe_root
        / "web/map-viewer/thirdparty/hakoniwa-threejs-drone"
    )
    scene_path = embedded / "config/drone_config-city-fleet.json"
    viewer_path = embedded / "config/viewer-config-fleets.json"
    type_path = embedded / "config/drone_types-hexa-eams.json"
    model_path = embedded / "assets/models/eams-hexa-frame.glb"
    for required in (scene_path, viewer_path, type_path, model_path):
        if not required.is_file():
            raise base.RecipeError(
                f"Urban Hexa Three.js viewer resource not found: {required}"
            )

    marker_path = paths.recipe_config / "mujoco-city-fleet.json"
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        receipt_path = Path(marker["city_world"]["receipt"]).resolve()
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise base.RecipeError(
            f"invalid MuJoCo City viewer contract {marker_path}: {exc}"
        ) from exc
    world_dir = receipt_path.parent
    if world_dir.name != "world" or world_dir.parent.name != "build":
        raise base.RecipeError(
            f"City World Receipt is outside a Worker job: {receipt_path}"
        )
    collider_source = world_dir.parent.parent / "viewer/city-world-colliders.glb"
    if not collider_source.is_file():
        raise base.RecipeError(
            f"City World Collider GLB not found: {collider_source}"
        )
    collider_destination = embedded / "assets/local_models/city-world-colliders.glb"
    collider_destination.parent.mkdir(parents=True, exist_ok=True)
    collider_destination.unlink(missing_ok=True)
    try:
        os.link(collider_source, collider_destination)
    except OSError:
        shutil.copy2(collider_source, collider_destination)

    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    drones = scene.get("drones")
    if not isinstance(drones, list) or not drones:
        raise base.RecipeError("generated Three.js City scene has no Drone template")
    scene["droneTypesPath"] = "./drone_types-hexa-eams.json"
    for drone in drones:
        drone["type"] = "hexa_eams"
    scene["environments"] = [
        environment
        for environment in scene.get("environments", [])
        if environment.get("name") != "city-world-colliders"
    ]
    scene_path.write_text(json.dumps(scene, indent=2) + "\n", encoding="utf-8", newline="\n")

    collider_scene = copy.deepcopy(scene)
    collider_scene["environments"].append({
        "name": "city-world-colliders",
        "model": "../assets/local_models/city-world-colliders.glb",
        "pos": [0, 0, 0],
        "hpr": [0, 0, 0],
        "render": {
            "mode": "wireframe",
            "color": "#22c55e",
            "opacity": 0.72,
            "depthTest": True,
            "depthWrite": False,
        },
    })
    collider_scene_path = scene_path.with_name(
        "drone_config-city-fleet-colliders.json"
    )
    collider_scene_path.write_text(
        json.dumps(collider_scene, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    viewer = json.loads(viewer_path.read_text(encoding="utf-8"))
    viewer.setdefault("ui", {})["enableAttachedCameras"] = True
    fleets = viewer.setdefault("stateInput", {}).setdefault("fleets", {})
    fleets["motorChannels"] = [0, 1, 2, 3, 4, 5]
    fleets["rotorScale"] = 200.0
    viewer_path.write_text(json.dumps(viewer, indent=2) + "\n", encoding="utf-8", newline="\n")
    collider_viewer = copy.deepcopy(viewer)
    collider_viewer.setdefault("three", {})["sceneConfigPath"] = (
        "./drone_config-city-fleet-colliders.json"
    )
    collider_viewer_path = viewer_path.with_name(
        "viewer-config-fleets-colliders.json"
    )
    collider_viewer_path.write_text(
        json.dumps(collider_viewer, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return scene_path, viewer_path


def patch_external_city_viewer(paths: object, contract: dict[str, Any]) -> tuple[Path, Path]:
    """Apply viewer metadata supplied by an external runtime contract."""
    viewer_contract = _recipe_mapping(contract.get("viewer"), "external_runtime.viewer")
    source_type = Path(str(viewer_contract.get("type_config", ""))).resolve()
    type_name = viewer_contract.get("type")
    rotor_count = viewer_contract.get("rotor_count")
    if not source_type.is_file() or not isinstance(type_name, str) or not isinstance(rotor_count, int) or rotor_count < 1:
        raise base.RecipeError("external runtime viewer contract is incomplete")
    embedded = paths.recipe_root / "web/map-viewer/thirdparty/hakoniwa-threejs-drone"
    scene_path = embedded / "config/drone_config-city-fleet.json"
    viewer_path = embedded / "config/viewer-config-fleets.json"
    if not scene_path.is_file() or not viewer_path.is_file():
        raise base.RecipeError("generated Three.js City viewer is incomplete")
    target_type = embedded / "config/external-drone-types.json"
    shutil.copy2(source_type, target_type)
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    scene["droneTypesPath"] = "./external-drone-types.json"
    for drone in scene.get("drones", []):
        drone["type"] = type_name
    scene_path.write_text(json.dumps(scene, indent=2) + "\n", encoding="utf-8", newline="\n")
    viewer = json.loads(viewer_path.read_text(encoding="utf-8"))
    viewer.setdefault("stateInput", {}).setdefault("fleets", {})["motorChannels"] = list(range(rotor_count))
    viewer_path.write_text(json.dumps(viewer, indent=2) + "\n", encoding="utf-8", newline="\n")
    return scene_path, viewer_path


def prepare_external_runtime(marker: dict[str, Any], recipe: UrbanDroneRecipe, paths: object, drone_root: Path) -> Path:
    """Run the provider-owned preparer and compile its City model generically."""
    contract = _recipe_mapping(recipe.external_runtime, "drone.external_runtime")
    prepare = _recipe_mapping(contract.get("prepare"), "external_runtime.prepare")
    program = Path(str(prepare.get("program", ""))).resolve()
    args = prepare.get("args", [])
    if not program.is_file() or not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise base.RecipeError("external runtime prepare command is invalid")
    output = paths.recipe_config / "drone/external-runtime"
    result_path = output / "runtime.json"
    spawn_path = output / "spawn.json"
    output.mkdir(parents=True, exist_ok=True)
    spawn_path.write_text(
        json.dumps({name: pose for name, pose in recipe.spawns()}, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    command = ([sys.executable, str(program)] if program.suffix == ".py" else [str(program)])
    subprocess.run(command + args + [
        "--output", str(output), "--city-mjcf", str(Path(marker["city_world"]["mjcf"])),
        "--spawn-json", str(spawn_path), "--result", str(result_path),
    ], cwd=program.parent, check=True)
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
        runtime_xml = Path(result["city_model_xml"]).resolve()
        config_dir = Path(result["config_dir"]).resolve()
        body_xml = Path(result["body_xml"]).resolve()
        service_config = Path(result["service_config"]).resolve()
        service_executable = Path(result["service_executable"]).resolve()
        runtime_root = Path(result["drone_root"]).resolve()
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise base.RecipeError(f"invalid external runtime result {result_path}: {exc}") from exc
    for required in (runtime_xml, config_dir, body_xml, service_config, service_executable, runtime_root):
        if not required.exists():
            raise base.RecipeError(f"external runtime result does not exist: {required}")
    runtime_mjb = runtime_xml.with_suffix(".mjb")
    compose_drone_city_model(
        body_xml,
        Path(marker["city_world"]["mjcf"]),
        runtime_xml,
        _top_level_body_names(body_xml),
    )
    compiled = city.compile_mujoco_xml(runtime_xml, runtime_mjb, city.find_mujoco_library(drone_root))
    for config_path in sorted(config_dir.glob("drone_config_*.json")):
        config = json.loads(config_path.read_text(encoding="utf-8"))
        select_compiled_mujoco_model(config, runtime_mjb)
        config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8", newline="\n")
    marker["runtime_model"] = {"format": "mjb", "path": str(runtime_mjb), "mirror_model": str(body_xml), "compiled_validation": compiled}
    marker["external_runtime"] = {
        "config_dir": str(config_dir), "service_config": str(service_config),
        "service_executable": str(service_executable), "drone_root": str(runtime_root),
    }
    (paths.recipe_config / "mujoco-city-fleet.json").write_text(
        json.dumps(marker, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    return runtime_mjb


def patch_external_launcher(path: Path, paths: object) -> Path:
    marker = json.loads((paths.recipe_config / "mujoco-city-fleet.json").read_text(encoding="utf-8"))
    runtime = marker["external_runtime"]
    launcher = json.loads(path.read_text(encoding="utf-8"))
    service = next((asset for asset in launcher.get("assets", []) if asset.get("name") == "drone-service-1"), None)
    if service is None:
        raise base.RecipeError("generated Launcher has no drone-service-1 asset")
    service["command"] = runtime["service_executable"]
    arguments = service.setdefault("args", [])
    if arguments:
        arguments[0] = runtime["config_dir"]
    else:
        arguments.append(runtime["config_dir"])
    path.write_text(json.dumps(launcher, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def map_origin_query(paths: object | None = None) -> str:
    """Use the configured City World's origin and any projection in its receipt."""
    paths = paths or _paths()
    try:
        marker = json.loads((paths.recipe_config / "mujoco-city-fleet.json").read_text(encoding="utf-8"))
        city_world = marker["city_world"]
        origin = city_world["origin"]
        query = {"originLat": float(origin["latitude"]), "originLon": float(origin["longitude"])}
    except (OSError, KeyError, TypeError, ValueError):
        return ""
    if receipt := city_world.get("receipt"):
        try:
            frame = json.loads(Path(receipt).read_text(encoding="utf-8"))["coordinate_frame"]
            query.update(projection_query(frame))
        except (OSError, KeyError, TypeError, ValueError):
            pass  # Keep the origin saved by configure even when the receipt is unavailable.
    return "&" + urlencode(query)


def open_viewer(
    *, show_colliders: bool = False, map_layout: str = "bottom-left"
) -> int:
    paths = _paths()
    collider_config = paths.recipe_root / (
        "web/map-viewer/thirdparty/hakoniwa-threejs-drone/"
        "config/viewer-config-fleets-colliders.json"
    )
    if show_colliders and not collider_config.is_file():
        raise base.RecipeError(
            "Collider viewer is not configured; run configure before open-viewer"
        )
    url = base.viewer_url(configured_drone_count(paths), map_viewer=True, http_port=VIEWER_HTTP_PORT,
                          websocket_port=WEB_BRIDGE_PORT)
    url += map_origin_query(paths)
    if map_layout == "bottom-left":
        url += "&layout=three-main"
    if show_colliders:
        url = url.replace(
            "viewerConfigName=viewer-config-fleets.json",
            "viewerConfigName=viewer-config-fleets-colliders.json",
        )
    urban_lifecycle.require_viewer_ready(
        urban_lifecycle.LifecycleSpec(
            recipe_id=URBAN_DRONE_RECIPE_ID,
            recipe_root=paths.recipe_root,
            launcher=paths.recipe_config / "launcher.json",
            session=paths.recipe_root / "runtime/launcher-session.json",
            viewer_url=url,
        )
    )
    return 0 if base.open_browser(url) else 1


def urban_launcher_writer(
    recipe: UrbanDroneRecipe, *, mujoco_viewer: bool = False
):
    """Return an explicit Urban launcher hook without mutating the base module."""

    def write(paths, drone_root, viewer_root, experiment, system_name):
        path = base.write_launcher(
            paths, drone_root, viewer_root, experiment, system_name,
            http_port=VIEWER_HTTP_PORT, websocket_port=WEB_BRIDGE_PORT,
        )
        external_runtime = getattr(recipe, "external_runtime", None)
        if external_runtime is not None:
            patch_external_city_viewer(paths, external_runtime)
        else:
            patch_eams_city_viewer(paths)
        if recipe.control_mode == "ps4-rc":
            path = patch_rc_launcher(path, paths=paths, drone_root=drone_root)
        else:
            path = patch_launcher(
                path,
                paths=paths,
                drone_root=drone_root,
                mission_path=recipe.mission,
                mujoco_viewer=mujoco_viewer,
            )
        if drone_px4.is_px4(getattr(recipe, "drone_profile", None)):
            marker = json.loads((paths.recipe_config / "mujoco-city-fleet.json").read_text(encoding="utf-8"))
            path = drone_px4.patch_launcher(
                path, recipe_root=paths.recipe_root, drone_root=drone_root, marker=marker
            )
        if external_runtime is not None:
            path = patch_external_launcher(path, paths)
        path = apply_composition_controls(path, paths)
        return apply_fault_injection(path, paths)

    return write


FAULT_BRIDGE_DIR = "web-bridge-fleets"


def apply_fault_injection(path: Path, paths: object) -> Path:
    """Route the Viewer's rotor fault / wind panel to the Drone.

    The fleet WebBridge config is shared by every Recipe in the Foundation, so
    the Recipe gets its own copy with the browser -> shared memory route
    (tools/urban_fault_injection.py). A Launcher without a WebBridge (no
    visualization) is left as is.
    """
    launcher = json.loads(path.read_text(encoding="utf-8"))
    bridge = next(
        (asset for asset in launcher.get("assets", []) if asset.get("name") == "web-bridge-fleets"),
        None,
    )
    if bridge is None:
        return path
    args = bridge["args"]
    index = args.index("--config-root") + 1
    source = Path(args[index])
    target = paths.recipe_config / FAULT_BRIDGE_DIR
    if source.resolve() != target.resolve():
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)
    robot_names, disturb_type = urban_fault_injection.disturbance_targets(
        paths.recipe_config / "pdudef/drone-pdudef-current.json"
    )
    # The panel drives the first Drone; every Drone's route lets the schedule's wind reach it.
    robot_name = robot_names[0]
    urban_fault_injection.add_to_bridge(target, robot_names, disturb_type)
    args[index] = str(target)
    path.write_text(json.dumps(launcher, indent=2) + "\n", encoding="utf-8", newline="\n")

    rotors = urban_fault_injection.rotor_count(URBAN_HEXA_ROOT / "drone_config_0.json")
    viewer_config = paths.recipe_root / "web/map-viewer/thirdparty/hakoniwa-threejs-drone/config"
    for name in ("viewer-config-fleets.json", "viewer-config-fleets-colliders.json"):
        viewer_path = viewer_config / name
        if not viewer_path.is_file():
            continue
        urban_fault_injection.add_to_viewer(viewer_path, robot_name, rotors)
        pdudef = json.loads(viewer_path.read_text(encoding="utf-8"))["pdu"]["pduDefPath"]
        for name in robot_names:
            urban_fault_injection.add_to_pdudef(viewer_path.parent / pdudef, name, disturb_type)
    return path


def apply_composition_controls(path: Path, paths: object) -> Path:
    """Apply the Composition's manifest controls and real-time pacer.

    tools/urban_simulation.py writes the controls file for a Drone
    Composition ({"processes", "pacer", "drone_services"}; an older file is
    the bare process list); a recipe configured directly with this tool has
    none.
    """
    import urban_controls

    return urban_controls.apply_controls_file(path, getattr(paths, "recipe_config", None))


def _paths(recipe_id: str = URBAN_DRONE_RECIPE_ID):
    foundation = base.load_foundation_module()
    return foundation.resolve_workspace(BUSINESS_PACK_ROOT, recipe_id)


def _parameter_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, value = line.split(None, 1)
        values[key] = value
    return values


def select_compiled_mujoco_model(
    type_config: dict[str, Any], runtime_mjb: Path
) -> None:
    """Select the configure-time compiled model for Drone Core runtime use."""
    if runtime_mjb.suffix.lower() != ".mjb" or not runtime_mjb.is_file():
        raise base.RecipeError(f"validated MuJoCo MJB not found: {runtime_mjb}")
    type_config["components"]["droneDynamics"]["mujoco"]["modelPath"] = str(
        runtime_mjb
    )


def materialize_eams_controller_params(
    drone_root: Path, output: Path, *, rc_mode: bool = False
) -> Path:
    """Materialize Urban-owned Hexa tuning over the selected Core baseline."""
    base_path = (
        URBAN_HEXA_ROOT / "controller-params.txt"
        if rc_mode
        else drone_root / "config/controller/param-api-mixer-mujoco.txt"
    )
    tuning_path = URBAN_HEXA_ROOT / "controller-tuning.txt"
    if not base_path.is_file() or not tuning_path.is_file():
        raise base.RecipeError(
            f"Urban Hexa controller inputs are incomplete: {URBAN_HEXA_ROOT}"
        )
    tuned = _parameter_values(tuning_path)
    if rc_mode:
        tuned.update({
            "ANGLE_CONTROL_ENABLE": "0",
            "ANGLE_RATE_CONTROL_ENABLE": "0",
            "ALT_SPD_CONTROL_ENABLE": "0",
            # Start in Hovering, as the Hexa tuning file
            # (config/drone/hexa/controller-tuning.txt) already selects. The
            # public Drone Core v4.2.0 takeoff sequence (START_IN_HOVERING 0)
            # targets CTRLMODE_TAKEOFF_ACTION_TARGET_ALTITUDE_M as a WORLD
            # altitude, so on a City whose ground is above z=0 (Sapporo:
            # 2.5 m) the drone is already "above" the 0.23 m target and
            # never lifts (stays in [STATE] Ascending with no thrust).
            # Hovering holds the current altitude wherever the spawn is.
            "CTRLMODE_START_IN_HOVERING": "1",
            "CTRLMODE_STARTUP_SETTLE_TIME_SEC": "0.5",
            "CTRLMODE_TAKEOFF_IDLE_THROTTLE_RATE": "0.2",
            "CTRLMODE_TAKEOFF_TRIGGER_THROTTLE_VALUE": "0.1",
            "CTRLMODE_TAKEOFF_TRIGGER_HOLD_SEC": "0.1",
            "CTRLMODE_TAKEOFF_ACTION_TARGET_ALTITUDE_M": "0.23",
            "CTRLMODE_TAKEOFF_ACTION_MAX_SPEED_M_S": "0.1",
            "CTRLMODE_TAKEOFF_COMPLETION_ALTITUDE_ERROR_M": "0.03",
            "CTRLMODE_TAKEOFF_COMPLETION_STABLE_DURATION_SEC": "1.0",
            "CTRLMODE_TAKEOFF_COMPLETION_STABLE_ANGLE_DEG": "1.0",
            "CTRLMODE_LANDING_TRIGGER_ALTITUDE_M": "0.2",
            "CTRLMODE_LANDING_TRIGGER_THROTTLE_VALUE": "0.3",
            "CTRLMODE_LANDING_TRIGGER_HOLD_SEC": "0.1",
            "CTRLMODE_LANDING_ACTION_TARGET_SPEED_M_S": "0.1",
            "CTRLMODE_LANDING_COMPLETION_ALTITUDE_M": "0.05",
            "CTRLMODE_LANDING_COMPLETION_STABLE_ANGLE_DEG": "1.0",
            "CTRLMODE_LANDING_COMPLETION_STABLE_DURATION_SEC": "1.0",
        })
    else:
        # API flight: gains for long gotos and turns (config/drone/hexa/controller-api-tuning.txt).
        api_tuning = URBAN_HEXA_ROOT / "controller-api-tuning.txt"
        if api_tuning.is_file():
            tuned.update(_parameter_values(api_tuning))
    baseline = "Urban Hexa RC" if rc_mode else "Urban Hexa Fleet RPC"
    lines: list[str] = [f"# {baseline} nominal 9 kg parameter set."]
    seen: set[str] = set()
    for raw_line in base_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            lines.append(raw_line)
            continue
        key = line.split(None, 1)[0]
        # Some legacy parameter files contain the same mode selector twice.
        # Emit each key once so the generated runtime contract is unambiguous.
        if key in seen:
            continue
        if key in tuned:
            lines.append(f"{key} {tuned[key]}")
        else:
            lines.append(raw_line)
        seen.add(key)
    for key, value in tuned.items():
        if key not in seen:
            lines.append(f"{key} {value}")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return output


def apply_eams_city_contact_policy(hexa_body: ET.Element, *, landing_box: bool = True) -> dict[str, Any]:
    contact_friction = {
        "frame_chassis_contact": EAMS_CHASSIS_FRICTION,
        "landing_gear_left_skid_contact": EAMS_SKID_FRICTION,
        "landing_gear_right_skid_contact": EAMS_SKID_FRICTION,
    }
    for name, friction in contact_friction.items():
        geom = hexa_body.find(f".//geom[@name='{name}']")
        if geom is None:
            raise base.RecipeError(f"Urban Hexa model has no contact geom: {name}")
        geom.set("friction", friction)
        geom.set("priority", EAMS_CONTACT_PRIORITY)
    propeller_names = [f"prop{index}_geom" for index in range(1, 7)]
    for name in propeller_names:
        geom = hexa_body.find(f".//geom[@name='{name}']")
        if geom is None:
            raise base.RecipeError(f"Urban Hexa model has no propeller geom: {name}")
        geom.set("contype", "1")
        geom.set("conaffinity", "1")
        geom.set("condim", "1")
        geom.set("friction", EAMS_PROPELLER_FRICTION)
        geom.set("priority", EAMS_CONTACT_PRIORITY)
    if not landing_box:
        # PX4 SITL (tools/drone_px4.py): the box made the IMU chatter at rest.
        return {
            "propeller_collision_geoms": 6,
            "contact_priority": int(EAMS_CONTACT_PRIORITY),
            "landing_collider": None,
        }
    ET.SubElement(hexa_body, "geom", {
        "name": EAMS_LANDING_COLLIDER_NAME,
        "type": "box",
        "pos": EAMS_LANDING_COLLIDER_POSITION,
        "size": EAMS_LANDING_COLLIDER_SIZE,
        "rgba": "0 0 0 0",
        "mass": "0",
        "group": "2",
        "contype": "1",
        "conaffinity": "1",
        "condim": "3",
        "friction": EAMS_SKID_FRICTION,
        "priority": EAMS_CONTACT_PRIORITY,
        "margin": "0.005",
    })
    return {
        "propeller_collision_geoms": 6,
        "contact_priority": int(EAMS_CONTACT_PRIORITY),
        "landing_collider": EAMS_LANDING_COLLIDER_NAME,
    }


def _body_prefix(index: int) -> str:
    return f"d{index}_"


def compose_drone_city_model(
    drone_model: Path,
    city_model: Path,
    output: Path,
    drone_body_names: list[str],
) -> None:
    """Fuse the City alone, then attach an untouched Drone model to it."""
    fused_city = output.with_name(f"{output.stem}-fused-city.xml")
    subprocess.run(
        [str(multi_car.foundation_python()), str(ROOT / "tools/fuse_static_city.py"),
         str(city_model), str(fused_city)],
        cwd=ROOT,
        check=True,
    )
    compose_tool = WORKSPACE / "hakoniwa-mbody-registry/tools/compose_mujoco_world.py"
    subprocess.run(
        [sys.executable, str(compose_tool), str(drone_model), str(fused_city),
         "--output", str(output), "--no-validate"],
        cwd=ROOT,
        check=True,
    )

    tree = ET.parse(output)
    root = tree.getroot()
    compiler = root.find("compiler")
    if compiler is not None:
        compiler.attrib.pop("fusestatic", None)

    option = root.find("option")
    if option is None:
        option = ET.Element("option")
        root.insert(1, option)
    flag = option.find("flag")
    if os.environ.get("URBAN_MUJOCO_SLEEP") != "0":
        if flag is None:
            flag = ET.SubElement(option, "flag")
        flag.set("sleep", "enable")
    elif flag is not None:
        flag.attrib.pop("sleep", None)
        if not flag.attrib and not list(flag) and not (flag.text or "").strip():
            option.remove(flag)

    worldbody = root.find("worldbody")
    if worldbody is None:
        raise base.RecipeError(f"composed Drone City model has no worldbody: {output}")
    bodies = {body.get("name"): body for body in worldbody.findall("./body")}
    missing = [name for name in drone_body_names if name not in bodies]
    if missing:
        raise base.RecipeError(
            f"composed Drone City model has no Drone root bodies {missing}: {output}"
        )
    for name in drone_body_names:
        bodies[name].set("sleep", "never")

    ET.indent(tree, space="  ")
    with open(output, "wb") as stream:
        tree.write(stream, encoding="utf-8", xml_declaration=True)


def _top_level_body_names(model_path: Path) -> list[str]:
    worldbody = ET.parse(model_path).getroot().find("worldbody")
    if worldbody is None:
        raise base.RecipeError(f"Drone body model has no worldbody: {model_path}")
    names = [body.get("name") for body in worldbody.findall("./body")]
    if not names or any(not name for name in names):
        raise base.RecipeError(f"Drone body model has unnamed or no root bodies: {model_path}")
    return names


def _prefixed(body: ET.Element, prefix: str) -> ET.Element:
    """A copy of a body whose every name (bodies, joints, geoms, sites) starts with prefix."""
    result = copy.deepcopy(body)
    for element in result.iter():
        name = element.get("name")
        if name:
            element.set("name", prefix + name)
    return result


def materialize_eams_city_model(
    marker: dict,
    drone_root: Path,
    *,
    paths=None,
    rc_mode: bool = False,
    runtime_config_dir: Path | None = None,
    px4: bool = False,
) -> Path:
    """Compose the Urban-owned six-rotor model with the configured City."""
    paths = paths or _paths()
    model_source = URBAN_HEXA_ROOT / "drone.xml"
    config_source = URBAN_HEXA_ROOT / "drone_config_0.json"
    if px4:
        drone_px4.ensure_built()
        model_source, config_source = drone_px4.hexa_sources()
    if not model_source.is_file() or not config_source.is_file():
        raise base.RecipeError(f"Urban Hexa package is incomplete: {URBAN_HEXA_ROOT}")
    process_dir = paths.recipe_config / "drone/mujoco-city-fleet/process-01"
    body_only = process_dir / "hexa-body.xml"
    runtime_xml = process_dir / "hexa-city.xml"
    runtime_mjb = runtime_xml.with_suffix(".mjb")
    tree = ET.parse(model_source)
    worldbody = tree.getroot().find("worldbody")
    hexa_body = worldbody.find("./body[@name='drone_base']") if worldbody is not None else None
    if hexa_body is None:
        raise base.RecipeError(f"Urban Hexa model has no drone_base: {model_source}")
    for item in list(worldbody):
        if item is not hexa_body:
            worldbody.remove(item)
    hexa_body.set("pos", "0 0 0")
    contact_policy = apply_eams_city_contact_policy(hexa_body, landing_box=not px4)
    ET.indent(tree, space="  ")
    # One Drone's body: the Car world's mirror model, and the World's Drone
    # when it flies alone.
    with open(body_only, "wb") as stream:
        tree.write(stream, encoding="utf-8", xml_declaration=True)

    fleet_path = Path(marker["fleet_config"])
    fleet_config = json.loads(fleet_path.read_text(encoding="utf-8"))
    drones = fleet_config.get("drones")
    if not isinstance(drones, list) or not drones:
        raise base.RecipeError("the Fleet config has no Drone")
    world_bodies = body_only
    if len(drones) > 1:
        # Several Drones in one World: a copy of the body per Drone, every name
        # prefixed d<i>_ (as the fleet show's models). They collide with each
        # other as with the City.
        worldbody.remove(hexa_body)
        for index in range(1, len(drones) + 1):
            worldbody.append(_prefixed(hexa_body, _body_prefix(index)))
        ET.indent(tree, space="  ")
        world_bodies = process_dir / "hexa-fleet-body.xml"
        with open(world_bodies, "wb") as stream:
            tree.write(stream, encoding="utf-8", xml_declaration=True)
    drone_body_names = [
        f"{_body_prefix(index)}drone_base" if len(drones) > 1 else "drone_base"
        for index in range(1, len(drones) + 1)
    ]
    compose_drone_city_model(
        world_bodies, Path(marker["city_world"]["mjcf"]), runtime_xml,
        drone_body_names,
    )
    compiled = city.compile_mujoco_xml(
        runtime_xml, runtime_mjb, city.find_mujoco_library(drone_root)
    )

    hexa_config = json.loads(config_source.read_text(encoding="utf-8"))
    type_path = Path(marker["type_config"])
    type_config = json.loads(type_path.read_text(encoding="utf-8"))
    for name in ("droneDynamics", "battery", "rotor", "thruster", "sensors"):
        type_config["components"][name] = copy.deepcopy(hexa_config["components"][name])
    select_compiled_mujoco_model(type_config, runtime_mjb)
    type_config["simulation"]["timeStep"] = hexa_config["simulation"]["timeStep"]
    if px4:
        drone_px4.apply_type_config(type_config, hexa_config)
    target_dir = runtime_config_dir or process_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    runtime_type_path = target_dir / "drone_config_0.json"
    parameter_path = materialize_eams_controller_params(
        drone_root, target_dir / "controller-params.txt", rc_mode=rc_mode
    )
    controller = type_config["controller"]
    controller["paramFilePath"] = parameter_path.name
    if rc_mode:
        type_config["controller"] = copy.deepcopy(hexa_config["controller"])
        controller = type_config["controller"]
        controller.pop("apiServiceMode", None)
        controller.pop("backendConfig", None)
        controller.update({
            "serviceMode": "rc",
            "moduleDirectory": "../drone_control/cmake-build/workspace/RadioController",
            "moduleName": "RadioController",
            "backendType": "adapter-hakoniwa",
            "paramFilePath": parameter_path.name,
        })
    runtime_type_path.write_text(json.dumps(type_config, indent=2) + "\n", encoding="utf-8", newline="\n")

    for index, drone in enumerate(drones, 1):
        prefix = _body_prefix(index) if len(drones) > 1 else ""
        drone["mujoco"] = {
            "modelName": f"{prefix}drone_base",
            "propNames": [f"{prefix}prop{rotor}" for rotor in range(1, 7)],
        }
        fleet_config["types"][drone["type"]] = str(runtime_type_path)
    fleet_path.write_text(json.dumps(fleet_config, indent=2) + "\n", encoding="utf-8", newline="\n")

    marker["runtime_model"] = {
        "format": "mjb",
        "path": str(runtime_mjb),
        "vehicle": "Urban EAMS nominal 9 kg Hexa-X",
        "rotor_count": 6,
        "distribution_release": base.PUBLIC_DRONE_RELEASE,
        "mirror_model": str(body_only),
        "contact_policy": contact_policy,
        "compiled_validation": compiled,
    }
    marker["type_config"] = str(runtime_type_path)
    marker_path = paths.recipe_config / "mujoco-city-fleet.json"
    marker_path.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8", newline="\n")
    return runtime_mjb


def _normalize_degrees(value: float) -> float:
    return (value + 180.0) % 360.0 - 180.0


def _runtime_spawn(spawn_pose_enu: dict[str, float]) -> dict[str, Any]:
    try:
        east_m = float(spawn_pose_enu["east_m"])
        north_m = float(spawn_pose_enu["north_m"])
        up_m = float(spawn_pose_enu["up_m"])
        yaw_enu_deg = float(spawn_pose_enu["yaw_deg"])
    except (KeyError, TypeError, ValueError) as exc:
        raise base.RecipeError("drone.spawn_pose_enu is invalid") from exc
    if not all(math.isfinite(value) for value in (
        east_m, north_m, up_m, yaw_enu_deg
    )):
        raise base.RecipeError("drone.spawn_pose_enu must contain finite values")
    yaw_ned_deg = _normalize_degrees(90.0 - yaw_enu_deg)
    return {
        "frame": "ENU",
        "east_m": east_m,
        "north_m": north_m,
        "up_m": up_m,
        "yaw_deg": yaw_enu_deg,
        "fleet_frame": "NED",
        "fleet_position_meter": [north_m, east_m, -up_m],
        "fleet_yaw_degree": yaw_ned_deg,
    }


def set_runtime_spawn(
    marker: dict,
    spawn_pose_enu: dict[str, float] | list[tuple[str, dict[str, float]]],
) -> Path:
    """Apply ENU poses to the Drone Core Fleet config (which uses NED).

    spawn_pose_enu is one Drone's pose (Drone-1) or every Drone's (name, pose)
    in fleet order. The marker keeps Drone-1's as runtime_spawn and every
    Drone's under runtime_spawns (apps/drone/drone_schedule.py reads them).
    """
    spawns = [(FIRST_DRONE, spawn_pose_enu)] if isinstance(spawn_pose_enu, dict) else list(spawn_pose_enu)
    fleet_path = Path(marker["fleet_config"])
    fleet_config = json.loads(fleet_path.read_text(encoding="utf-8"))
    drones = fleet_config.get("drones")
    if not isinstance(drones, list) or len(drones) != len(spawns):
        raise base.RecipeError(f"the Fleet config does not hold {len(spawns)} Drone(s)")
    runtime_spawns = {}
    for drone, (name, pose) in zip(drones, spawns):
        if drone.get("name") != name:
            raise base.RecipeError(f"the Fleet config names {drone.get('name')} where the recipe has {name}")
        runtime = _runtime_spawn(pose)
        drone["position_meter"] = runtime["fleet_position_meter"]
        drone["angle_degree"] = [0.0, 0.0, runtime["fleet_yaw_degree"]]
        runtime_spawns[name] = runtime
    fleet_path.write_text(json.dumps(fleet_config, indent=2) + "\n", encoding="utf-8", newline="\n")
    marker["flight_plan"]["runtime_spawn"] = runtime_spawns[spawns[0][0]]
    marker["flight_plan"]["runtime_spawns"] = runtime_spawns
    return fleet_path


def refresh_runtime_spawn(paths: object, recipe: UrbanDroneRecipe) -> Path:
    """Refresh only the generated Fleet config; no City/MJCF rebuild is needed."""
    marker_path = paths.recipe_config / "mujoco-city-fleet.json"
    if not marker_path.is_file():
        raise base.RecipeError("Urban Drone is not configured; run configure first")
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    fleet_path = set_runtime_spawn(marker, recipe.spawns())
    marker_path.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8", newline="\n")
    return fleet_path


def refresh_runtime_controller_params(
    paths: object,
    recipe: UrbanDroneRecipe,
    *,
    runtime_config_dir: Path | None = None,
) -> Path | None:
    """Apply an optional Urban-owned RC override immediately before launch."""
    if recipe.control_mode != "ps4-rc" or recipe.controller_params is None:
        return None
    source = recipe.controller_params
    if not source.is_file():
        raise base.RecipeError(f"controller parameters not found: {source}")
    # Parse before copying so a malformed tuning edit cannot replace the last
    # usable runtime file and fail later inside the native Drone service.
    try:
        params = _parameter_values(source)
    except (OSError, ValueError) as exc:
        raise base.RecipeError(f"invalid controller parameters {source}: {exc}") from exc
    if not params:
        raise base.RecipeError(f"controller parameters are empty: {source}")
    target = (runtime_config_dir or paths.recipe_root / "rc") / "controller-params.txt"
    if not target.parent.is_dir():
        raise base.RecipeError("Urban Drone is not configured; run configure first")
    shutil.copyfile(source, target)
    return target


def load_runtime_recipe(configured: UrbanDroneRecipe) -> UrbanDroneRecipe:
    """Accept pose-only source edits and reject edits that need regeneration."""
    if not configured.source_path.is_file():
        return configured
    current = load_urban_recipe(configured.source_path)
    rebuild_fields = (
        "recipe_id",
        "fleet_experiment",
        "city_receipt",
        "mission",
        "drone_profile",
        "launch_area",
        "control_mode",
        "map_layout",
        "collider_overlay_default",
    )
    changed = [
        field
        for field in rebuild_fields
        if getattr(current, field) != getattr(configured, field)
    ]
    if [name for name, _ in current.spawns()] != [name for name, _ in configured.spawns()]:
        changed.append("drones")
    if changed:
        raise base.RecipeError(
            "recipe settings requiring regeneration changed "
            f"({', '.join(changed)}); run configure"
        )
    return replace(
        configured,
        source_sha256=current.source_sha256,
        spawn_pose_enu=current.spawn_pose_enu,
        drone_spawns=current.drone_spawns,
        controller_params=current.controller_params,
    )


def configure(
    drone_root: Path,
    *,
    recipe: UrbanDroneRecipe,
    workspace=None,
    runtime_config_dir: Path | None = None,
) -> int:
    paths = workspace or _paths()
    # Composition controls belong to the previous configuration; the caller
    # that configures from a Composition writes them again afterwards.
    import urban_controls

    config = getattr(paths, "recipe_config", None)
    if config is not None:
        (config / urban_controls.CONTROLS_FILE).unlink(missing_ok=True)
    rc = base.configure(
        recipe.fleet_experiment,
        drone_root,
        drone_count_override=recipe.drone_count,
        workspace=paths,
        write_guide=False,
    )
    if rc != 0:
        return rc
    if recipe.control_mode == "ps4-rc" and runtime_config_dir is None:
        runtime_config_dir = paths.recipe_root / "rc"
    marker = city.configure_single_host_fleet(
        drone_root=drone_root,
        city_world_path=recipe.city_receipt,
        drone_count=recipe.drone_count,
        process_count=1,
        recipe_config=paths.recipe_config,
        altitude_mode="route-clearance",
        launch_area=recipe.launch_area,
    )
    set_runtime_spawn(marker, recipe.spawns())
    if recipe.external_runtime is not None:
        runtime_model = prepare_external_runtime(marker, recipe, paths, drone_root)
    else:
        runtime_model = materialize_eams_city_model(
            marker, drone_root, paths=paths,
            rc_mode=recipe.control_mode == "ps4-rc",
            runtime_config_dir=runtime_config_dir,
            px4=drone_px4.is_px4(recipe.drone_profile),
        )
    write_control_mode(paths, recipe.control_mode)
    write_selected_recipe(paths, recipe)
    spawn = recipe.spawn_pose_enu
    print("Urban one-Drone checkpoint configured")
    print(f"Recipe     : {recipe.source_path}")
    print(f"City World : {recipe.city_receipt}")
    print(
        "Spawn ENU  : "
        f"({spawn['east_m']:.3f}, {spawn['north_m']:.3f}, "
        f"{spawn['up_m']:.3f}), yaw={spawn['yaw_deg']:.3f} deg"
    )
    print(
        "Flight Z  : "
        f"{marker['flight_plan']['resolved_flight_altitude_m']:.3f} m"
    )
    print(f"Initial Z : {spawn['up_m']:.3f} m (free-fall to PLATEAU DEM)")
    print(f"Fleet      : {marker['fleet_config']}")
    print(f"Runtime MJB: {runtime_model}")
    print("Vehicle    : Urban EAMS nominal 9 kg Hexa-X (6 rotors)")
    print(
        f"Controller : "
        f"{'PS4 RC' if recipe.control_mode == 'ps4-rc' else 'Fleet RPC'}"
    )
    print("Browser    : EAMS Hexa GLB (6 animated propellers)")
    print("Next       : python tools/drone_one.py doctor")
    return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument(
        "command",
        choices=[
            "prepare-native", "configure", "doctor", "start", "status",
            "open-viewer", "stop",
        ],
    )
    result.add_argument("--drone-root", type=Path, default=DEFAULT_DRONE_ROOT)
    result.add_argument("--viewer-root", type=Path, default=DEFAULT_VIEWER_ROOT)
    result.add_argument(
        "--recipe",
        type=Path,
        help="configure recipe; defaults to urban-drone-one.yaml",
    )
    result.add_argument(
        "--mujoco-viewer",
        action="store_true",
        help="open the native MuJoCo viewer while running doctor/start",
    )
    result.add_argument(
        "--rc",
        action="store_true",
        help="compatibility override: configure with PS4 RadioController",
    )
    collider_group = result.add_mutually_exclusive_group()
    collider_group.add_argument(
        "--colliders",
        dest="colliders",
        action="store_true",
        help="show green MJCF Collider wireframes with open-viewer",
    )
    collider_group.add_argument(
        "--no-colliders",
        dest="colliders",
        action="store_false",
        help="hide MJCF Collider wireframes with open-viewer",
    )
    result.set_defaults(colliders=None)
    return result


def main() -> int:
    argument_parser = parser()
    args = argument_parser.parse_args()
    if args.colliders is not None and args.command != "open-viewer":
        argument_parser.error(
            "--colliders/--no-colliders are available only with open-viewer"
        )
    if args.rc and args.command != "configure":
        argument_parser.error("--rc is available only with configure")
    if args.recipe is not None and args.command != "configure":
        argument_parser.error("--recipe is available only with configure")
    drone_root = args.drone_root.expanduser().resolve()
    viewer_root = args.viewer_root.expanduser().resolve()
    if args.command == "prepare-native":
        paths = _paths()
        return base.prepare_native_distribution(
            drone_root,
            platform.system(),
            cache_root=paths.recipe_root / "downloads",
            evidence_path=paths.recipe_validation / "native-distribution.json",
        )
    if args.command == "configure":
        recipe = load_urban_recipe(args.recipe or DEFAULT_RECIPE)
        if args.rc:
            recipe = replace(recipe, control_mode="ps4-rc")
        return configure(drone_root, recipe=recipe)
    paths = _paths()
    recipe = read_selected_recipe(paths)
    if args.command == "doctor":
        return base.doctor(
            recipe.fleet_experiment,
            drone_root,
            viewer_root,
            drone_count_override=recipe.drone_count,
            workspace=paths,
            launcher_writer=urban_launcher_writer(
                recipe, mujoco_viewer=args.mujoco_viewer
            ),
        )
    if args.command == "start":
        recipe = load_runtime_recipe(recipe)
        urban_lifecycle.preflight_start(
            urban_lifecycle.LifecycleSpec(
                recipe_id=URBAN_DRONE_RECIPE_ID,
                recipe_root=paths.recipe_root,
                launcher=paths.recipe_config / "launcher.json",
                session=paths.recipe_root / "runtime/launcher-session.json",
                viewer_url=base.viewer_url(recipe.drone_count, map_viewer=True, http_port=VIEWER_HTTP_PORT,
                                           websocket_port=WEB_BRIDGE_PORT) + map_origin_query(paths),
            )
        )
        fleet_path = refresh_runtime_spawn(paths, recipe)
        parameter_path = refresh_runtime_controller_params(paths, recipe)
        pose = recipe.spawn_pose_enu
        print(
            "Runtime spawn ENU: "
            f"east={pose['east_m']:.3f}, north={pose['north_m']:.3f}, "
            f"up={pose['up_m']:.3f}, yaw={pose['yaw_deg']:.3f} deg"
        )
        print(f"Fleet config     : {fleet_path}")
        if parameter_path is not None:
            print(f"Controller params: {parameter_path}")
        return base.start(
            recipe.fleet_experiment,
            drone_root,
            viewer_root,
            drone_count_override=recipe.drone_count,
            workspace=paths,
            launcher_writer=urban_launcher_writer(
                recipe, mujoco_viewer=args.mujoco_viewer
            ),
        )
    if args.command == "status":
        return base.control(
            recipe.fleet_experiment,
            drone_root,
            "status",
            drone_count_override=recipe.drone_count,
            workspace=paths,
        )
    if args.command == "stop":
        rc = base.control(
            recipe.fleet_experiment,
            drone_root,
            "terminate",
            drone_count_override=recipe.drone_count,
            workspace=paths,
        )
        if rc == 0:
            urban_lifecycle.verify_stopped(
                urban_lifecycle.LifecycleSpec(
                    recipe_id=URBAN_DRONE_RECIPE_ID,
                    recipe_root=paths.recipe_root,
                    launcher=paths.recipe_config / "launcher.json",
                    session=paths.recipe_root / "runtime/launcher-session.json",
                    viewer_url=base.viewer_url(recipe.drone_count, map_viewer=True, http_port=VIEWER_HTTP_PORT,
                                               websocket_port=WEB_BRIDGE_PORT) + map_origin_query(paths),
                )
            )
        return rc
    show_colliders = (
        recipe.collider_overlay_default
        if args.colliders is None
        else args.colliders
    )
    return open_viewer(
        show_colliders=show_colliders,
        map_layout=recipe.map_layout,
    )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (base.RecipeError, city.FleetMujocoError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
