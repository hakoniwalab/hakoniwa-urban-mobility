from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools/multi_car.py"
SPEC = importlib.util.spec_from_file_location("multi_car", TOOL_PATH)
assert SPEC is not None and SPEC.loader is not None
multi_car = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(multi_car)

CLIENT_PATH = ROOT / "apps/car/urban_car.py"
CLIENT_SPEC = importlib.util.spec_from_file_location("urban_car", CLIENT_PATH)
assert CLIENT_SPEC is not None and CLIENT_SPEC.loader is not None
urban_car = importlib.util.module_from_spec(CLIENT_SPEC)
CLIENT_SPEC.loader.exec_module(urban_car)


class FakeTransport:
    def __init__(self):
        self.sent = []
        self.connected = False

    def connect(self):
        self.connected = True

    def close(self):
        self.connected = False

    def channel_id(self, robot, pdu):
        return (
            0
            if robot in {"Car-1", "Car-2"} and pdu == "ackermann_cmd"
            else -1
        )

    def send(self, robot, pdu, payload):
        self.sent.append((robot, pdu, payload))
        return True

    def simulation_time_sec(self):
        return 1.0

    def read(self, robot, pdu):
        return bytearray(4096)

    read_written = read


class ControlModeTest(unittest.TestCase):
    def test_foundation_paths_follow_business_pack_workdir_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            selected_workdir = Path(directory) / "alternate-work"
            with patch.dict(
                os.environ,
                {"HAKONIWA_WORK_DIR": str(selected_workdir)},
            ):
                os.environ.pop("HAKONIWA_FOUNDATION_PREFIX", None)
                self.assertEqual(
                    multi_car.foundation_install(),
                    selected_workdir.resolve() / "foundation/install",
                )
                self.assertEqual(
                    multi_car.paths()["core_config"],
                    selected_workdir.resolve()
                    / "foundation/config/cpp_core_config.json",
                )
                self.assertEqual(
                    multi_car.paths()["web_bridge"],
                    selected_workdir.resolve()
                    / "foundation/install/bin/hakoniwa-pdu-web-bridge",
                )
                self.assertEqual(
                    multi_car.recipe_workspace("urban-car-one"),
                    selected_workdir.resolve() / "recipes/urban-car-one",
                )

    def test_urban_car_one_recipe_selects_one_browser_visible_golf_cart(self):
        resolved = multi_car.resolve_config(
            ROOT / "recipes/experiments/urban-car-one.yaml"
        )

        self.assertEqual(resolved["recipe_id"], "urban-car-one")
        self.assertEqual(
            [(item["name"], item["type"], item["control_mode"])
             for item in resolved["vehicles"]],
            [("Car-1", "golf_cart", "ps5")],
        )
        self.assertIsNone(resolved["vehicle_generation"])
        self.assertEqual(
            resolved["vehicles"][0]["spawn_height"],
            {"mode": "terrain_relative", "value_m": 0.45},
        )
        self.assertEqual(
            resolved["vehicles"][0]["spawn_enu"],
            {
                "frame": "city_origin_local_enu",
                "east_m": 0.0,
                "north_m": 0.0,
                "ground_clearance_m": 0.45,
                "yaw_deg": 0.0,
            },
        )
        self.assertEqual(resolved["mirrors"], [])
        self.assertTrue(resolved["visualization"]["enabled"])
        self.assertEqual(
            resolved["visualization"]["front_camera"]["position"],
            [1.25, 0.0, 1.25],
        )
        self.assertFalse(resolved["native_mujoco_viewer"])
        self.assertEqual(
            resolved["work"],
            multi_car.urban_manifest.work_dir() / "recipes/urban-car-one",
        )

    def test_headless_launcher_disables_native_mujoco_viewer(self):
        launcher = self.launcher(["ps5"], native_mujoco_viewer=False)
        self.assertIn("--no-viewer", launcher["assets"][0]["args"])

    def test_checked_in_recipe_generates_ten_external_vehicles(self):
        resolved = multi_car.resolve_config(
            ROOT / "recipes/multi-car-viewer.yaml"
        )
        self.assertEqual(
            [(item["name"], item["type"], item["control_mode"])
             for item in resolved["vehicles"]],
            [
                (f"Car-{index}", "golf_cart", "external_python")
                for index in range(1, 11)
            ],
        )
        self.assertEqual(
            [item["prefix"] for item in resolved["vehicles"]],
            [f"car_{index}_" for index in range(1, 11)],
        )
        self.assertEqual(resolved["vehicle_generation"]["vehicle_count"], 10)
        self.assertAlmostEqual(
            resolved["vehicle_generation"]["max_route_offset_m"], 40.5
        )
        self.assertAlmostEqual(resolved["vehicles"][0]["spawn_enu"]["east_m"], 35.0)
        self.assertAlmostEqual(resolved["vehicles"][1]["spawn_enu"]["east_m"], 39.5)
        self.assertAlmostEqual(resolved["vehicles"][1]["spawn_enu"]["yaw_deg"], 180.0)

    def test_shizuoka_recipe_generates_five_lateral_formation_vehicles(self):
        resolved = multi_car.resolve_config(
            ROOT / "recipes/experiments/urban-car-five-formation.yaml"
        )
        self.assertEqual(resolved["recipe_id"], "urban-car-five-formation")
        self.assertEqual(
            [vehicle["name"] for vehicle in resolved["vehicles"]],
            [f"Car-{index}" for index in range(1, 6)],
        )
        self.assertTrue(resolved["vehicle_generation"]["auto_start_scenario"])
        self.assertTrue(all(
            vehicle["control_mode"] == "external_python"
            for vehicle in resolved["vehicles"]
        ))
        self.assertNotEqual(
            resolved["vehicles"][1]["spawn_enu"]["north_m"],
            resolved["vehicles"][2]["spawn_enu"]["north_m"],
        )

    def launcher(
        self,
        modes: list[str],
        *,
        native_mujoco_viewer: bool = True,
        vehicle_generation: dict | None = None,
    ) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            source = {
                "plant": ROOT / "build/bin/urban-car-hakoniwa-asset",
                "core_config": ROOT / "core.json",
                "ps5_sender": ROOT / "apps/car/ps5_ackermann_sender.py",
                "ps5_mapping": ROOT / "config/car/ps5-controller-macos.json",
                "scenario_executor": ROOT / "apps/car/scenario_executor.py",
            }
            with (
                patch.object(multi_car, "paths", return_value=source),
                patch.object(
                    multi_car,
                    "foundation_python",
                    return_value=Path("/foundation/python/bin/python3"),
                ),
                patch.object(
                    multi_car,
                    "foundation_install",
                    return_value=Path("/foundation/install"),
                ),
                patch.object(
                    multi_car.hakoniwa_runtime,
                    "launcher_kind",
                    return_value="cleanup",
                ),
            ):
                path = multi_car.materialize_launcher(
                    {
                        "manifest": work / "manifest.json",
                        "pdu_def": work / "pdudef.json",
                    },
                    work,
                    2,
                    [
                        {
                            "name": f"Car-{index}",
                            "prefix": f"car_{index}_",
                            "control_mode": mode,
                        }
                        for index, mode in enumerate(modes, start=1)
                    ],
                    native_mujoco_viewer=native_mujoco_viewer,
                    vehicle_generation=vehicle_generation,
                )
            return json.loads(path.read_text(encoding="utf-8"))

    def test_external_mode_launches_only_the_plant(self):
        launcher = self.launcher(["external_python", "external_python"])
        self.assertEqual(
            [asset["name"] for asset in launcher["assets"]],
            ["urban-car-fleet-plant"],
        )

    def test_mixed_mode_adds_only_the_selected_launcher_sender(self):
        launcher = self.launcher(["ps5", "external_python"])
        self.assertEqual(
            [asset["name"] for asset in launcher["assets"]],
            ["urban-car-fleet-plant", "urban-car-1-ps5-controller"],
        )
        self.assertEqual(
            launcher["assets"][1]["depends_on"], ["urban-car-fleet-plant"]
        )
        robot_index = launcher["assets"][1]["args"].index("--robot") + 1
        self.assertEqual(launcher["assets"][1]["args"][robot_index], "Car-1")

    def test_auto_started_scenario_uses_one_executor_and_no_ps5_sender(self):
        scenario = ROOT / "recipes/scenarios/shizuoka-five-car-formation-loop.yaml"
        launcher = self.launcher(
            ["external_python"] * 5,
            vehicle_generation={
                "scenario": scenario,
                "auto_start_scenario": True,
            },
        )
        self.assertEqual(
            [asset["name"] for asset in launcher["assets"]],
            ["urban-car-fleet-plant", "urban-car-scenario-executor"],
        )
        self.assertEqual(
            launcher["assets"][1]["depends_on"], ["urban-car-fleet-plant"]
        )
        self.assertIn(str(scenario), launcher["assets"][1]["args"])

    def test_vehicle_instances_are_namespaced(self):
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "model.xml"
            model.write_text(
                "<mujoco><worldbody><body name=\"vehicle\">"
                "<freejoint name=\"base_freejoint\"/>"
                "<body name=\"wheel\"><joint name=\"wheel_joint\"/></body>"
                "</body></worldbody><actuator>"
                "<velocity name=\"wheel_motor\" joint=\"wheel_joint\"/>"
                "</actuator><contact><exclude body1=\"vehicle\" body2=\"wheel\"/>"
                "</contact></mujoco>",
                encoding="utf-8",
            )
            definition = {
                "mjcf": model,
                "interface": {"base_freejoint": "base_freejoint"},
            }
            vehicles = [
                {"type": "test", "type_definition": definition,
                 "prefix": "car_1_", "spawn_mjcf": (1, 2, 3, 0, 0, 0.1)},
                {"type": "test", "type_definition": definition,
                 "prefix": "car_2_", "spawn_mjcf": (4, 5, 6, 0, 0, 0.2)},
            ]
            fleet = Path(directory) / "fleet.xml"
            multi_car.materialize_vehicle_fleet_model(fleet, vehicles)
            text = fleet.read_text(encoding="utf-8")
            for prefix in ("car_1_", "car_2_"):
                self.assertIn(f'name="{prefix}vehicle"', text)
                self.assertIn(f'name="{prefix}base_freejoint"', text)
                self.assertIn(f'name="{prefix}wheel_motor"', text)
                self.assertIn(f'joint="{prefix}wheel_joint"', text)
            root = multi_car.ET.parse(fleet).getroot()
            # No spawn pose in the model: only the fixed parking row (6 m apart, 50 m up).
            self.assertEqual(root.find("./worldbody/body[@name='car_1_vehicle']").get("pos"), "0 0 50")
            self.assertEqual(root.find("./worldbody/body[@name='car_2_vehicle']").get("pos"), "6 0 50")

    def test_runtime_initial_pose_uses_mujoco_terrain_triangle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            terrain = root / "terrain"
            terrain.mkdir()
            samples = [10.0, 10.0, 10.0, 14.0]
            (terrain / "terrain.hf").write_bytes(
                struct.pack("<ii4f", 2, 2, *samples)
            )
            (terrain / "terrain-receipt.json").write_text(
                json.dumps({"hfield": {"path": str(terrain / "terrain.hf")}}),
                encoding="utf-8",
            )
            (terrain / "terrain.xml").write_text("<mujoco/>", encoding="utf-8")
            receipt = {
                "coordinate_frame": {
                    "origin": {"altitude_offset_m": 10.0},
                    "half_extent_m": {"north_south": 1.0, "east_west": 1.0},
                },
                "components": {"terrain_xml": str(terrain / "terrain.xml")},
            }
            resolved = {
                "vehicles": [{
                    "name": "Car-1",
                    "prefix": "car_1_",
                    "type_definition": {"interface": {"base_freejoint": "base_freejoint"}},
                    "spawn_mjcf": (0.0, 0.0, 0.45, 0.0, 0.0, 0.25),
                    "spawn_height": {"mode": "terrain_relative", "value_m": 0.45},
                }],
            }
            poses = multi_car.initial_body_poses(resolved, receipt)
            self.assertEqual(len(poses), 1)
            # MuJoCo's BL--TR diagonal gives 2.0 m at the cell center.
            self.assertAlmostEqual(poses[0]["terrain_height_m"], 2.0)
            self.assertAlmostEqual(poses[0]["position_m"][2], 2.45)
            self.assertEqual(poses[0]["mjcf_freejoint"], "car_1_base_freejoint")

    def test_drone_mirror_uses_standard_quad_geometry(self):
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "model.xml"
            model.write_text(
                "<mujoco><compiler angle=\"radian\"/><worldbody>"
                "<body name=\"vehicle\"><freejoint name=\"base_freejoint\"/>"
                "</body></worldbody><actuator/></mujoco>",
                encoding="utf-8",
            )
            vehicles = [{
                "type": "test",
                "type_definition": {
                    "mjcf": model,
                    "interface": {"base_freejoint": "base_freejoint"},
                },
                "prefix": "car_1_",
                "spawn_mjcf": (0, 0, 0, 0, 0, 0),
            }]
            mirrors = [{
                "prefix": "mirror_drone_1_",
                "initial_position_mjcf": (5.0, -45.0, 7.0),
            }]
            fleet = Path(directory) / "fleet.xml"
            multi_car.materialize_vehicle_fleet_model(fleet, vehicles, mirrors)

            root = multi_car.ET.parse(fleet).getroot()
            body = root.find("./worldbody/body[@name='mirror_drone_1_body']")
            self.assertIsNotNone(body)
            assert body is not None
            self.assertEqual(body.get("pos"), "5.0 -45.0 7.0")
            self.assertEqual(
                body.find("./geom[@name='mirror_drone_1_base']").get("size"),
                "0.07 0.07 0.015",
            )
            self.assertEqual(
                [
                    body.find(
                        f".//geom[@name='mirror_drone_1_propeller_geom{index}']"
                    ).get("rgba")
                    for index in range(1, 5)
                ],
                [
                    "0.3 0.7 0.9 1",
                    "0.4 0.9 0.5 1",
                    "1 0.6 0.7 1",
                    "1 0.4 0 1",
                ],
            )
            self.assertEqual(
                len([
                    item for item in body.findall("./body")
                    if item.get("name", "").startswith("mirror_drone_1_leg")
                ]),
                4,
            )
            self.assertEqual(
                len([
                    item for item in body.findall("./body")
                    if item.get("name", "").startswith("mirror_drone_1_skid")
                ]),
                2,
            )

    def test_joint_states_name_the_bodys_own_joints(self):
        # A body whose steering joints are named otherwise (Hunter: *_steering_joint):
        # the viewer animates the joints its view model names, so those names go out.
        [vehicle, *_] = multi_car.resolve_config(ROOT / "recipes/multi-car-viewer.yaml")["vehicles"]
        definition = copy.deepcopy(vehicle["type_definition"])
        definition["interface"]["joints"]["steering_left"] = "front_left_steering_joint"
        definition["interface"]["joints"]["steering_right"] = "front_right_steering_joint"
        with tempfile.TemporaryDirectory() as directory:
            _, joints = multi_car._materialize_vehicle_configs(
                Path(directory), {**vehicle, "type_definition": definition})
        self.assertEqual(sorted(joint["name"] for joint in joints), sorted(f"{vehicle['name']}/{name}" for name in (
            "front_left_steering_joint", "front_right_steering_joint", "rear_left_wheel_joint", "rear_right_wheel_joint")))

    def test_a_car_on_a_route_with_tire_friction_gets_a_friction_component(self):
        [vehicle, *_] = multi_car.resolve_config(ROOT / "recipes/multi-car-viewer.yaml")["vehicles"]
        with tempfile.TemporaryDirectory() as directory:
            components, _ = multi_car._materialize_vehicle_configs(Path(directory), vehicle)
            self.assertNotIn("geom_friction", [item["type"] for item in components])
            components, _ = multi_car._materialize_vehicle_configs(Path(directory), {**vehicle, "tire_friction": True})
            [friction] = [item for item in components if item["type"] == "geom_friction"]
            self.assertEqual((friction["kind"], friction["pdu_robot"]), ("controller", vehicle["name"]))
            config = json.loads(Path(friction["config"]).read_text(encoding="utf-8"))
        # Priority is the model's (below), not the runtime's.
        self.assertEqual(config["spec"], {"geoms": [vehicle["prefix"] + geom for geom in multi_car.TIRE_GEOMS]})
        self.assertEqual(config["input"], {"pdu_name": "tire_friction", "message_type": "std_msgs/Float64"})

    def test_the_tires_of_a_friction_car_win_by_geom_priority_in_the_fleet_model(self):
        import xml.etree.ElementTree as ET

        resolved = multi_car.resolve_config(ROOT / "recipes/multi-car-viewer.yaml")
        first, *others = resolved["vehicles"]
        vehicles = [{**first, "tire_friction": True}, *others]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fleet.xml"
            multi_car.materialize_vehicle_fleet_model(output, vehicles)
            priorities = {geom.get("name"): geom.get("priority") for geom in ET.parse(output).getroot().iter("geom")}
        for geom in multi_car.TIRE_GEOMS:
            self.assertEqual(priorities[first["prefix"] + geom], "1")
            self.assertEqual(priorities[first["prefix"] + geom + "_visual"], None)
            for other in others:
                # The other Cars keep their model's own tire priority (the
                # registry vehicles carry priority 1 since hakoniwa-scenario-pro M4-3).
                self.assertIn(priorities[other["prefix"] + geom], (None, "1"))

    def test_the_executor_restores_the_models_tire_friction(self):
        # A leg without road_friction gets the tire friction of the vehicle's model.
        [vehicle, *_] = multi_car.resolve_config(ROOT / "recipes/multi-car-viewer.yaml")["vehicles"]
        self.assertEqual(multi_car._model_tire_friction(vehicle["type_definition"]["mjcf"]), 1.6)
        with tempfile.TemporaryDirectory() as directory:
            plain = Path(directory) / "plain.xml"
            plain.write_text("<mujoco><worldbody><geom name='front_left_tire' size='1'/></worldbody></mujoco>",
                             encoding="utf-8")
            self.assertEqual(multi_car._model_tire_friction(plain), 1.0)  # MuJoCo's default

    def test_a_vehicles_tire_grip_defaults_to_one_and_must_be_positive(self):
        import yaml

        recipe = ROOT / "recipes/experiments/urban-car-one.yaml"
        config = yaml.safe_load(recipe.read_text(encoding="utf-8"))
        self.assertTrue(all(vehicle["tire_grip"] == 1.0 for vehicle in multi_car.resolve_config(recipe)["vehicles"]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "grip.yaml"
            config["inputs"]["ackermann_vehicles"]["vehicles"][0]["tire_grip"] = -1
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with self.assertRaisesRegex(multi_car.RecipeError, "tire_grip must be positive"):
                multi_car.resolve_config(path)

    def test_a_vehicle_with_tire_friction_input_gets_the_friction_component(self):
        import yaml

        recipe = ROOT / "recipes/experiments/urban-car-one.yaml"
        config = yaml.safe_load(recipe.read_text(encoding="utf-8"))
        self.assertFalse(any(vehicle.get("tire_friction") for vehicle in multi_car.resolve_config(recipe)["vehicles"]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wet.yaml"
            config["inputs"]["ackermann_vehicles"]["vehicles"][0]["tire_friction"] = True
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            resolved = multi_car.resolve_config(path)
            self.assertIs(resolved["vehicles"][0]["tire_friction"], True)
            self.assertTrue(multi_car.needs_plant_directive(resolved))
            config["inputs"]["ackermann_vehicles"]["vehicles"][0]["tire_friction"] = "yes"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with self.assertRaisesRegex(multi_car.RecipeError, "invalid vehicle entry"):
                multi_car.resolve_config(path)

    def test_a_vehicle_takes_its_types_front_camera(self):
        shared = {"position": [1.25, 0.0, 1.25]}
        own = {"position": [1.15, 0.0, 0.80]}
        self.assertEqual(multi_car.vehicle_camera({"type_definition": {"front_camera": own}}, {"front_camera": shared}), own)
        self.assertEqual(multi_car.vehicle_camera({"type_definition": {"front_camera": None}}, {"front_camera": shared}), shared)
        self.assertIsNone(multi_car.vehicle_camera({"type_definition": {}}, {}))

    def test_rpc_tire_friction_omits_only_that_cars_friction_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            vehicles = multi_car.resolve_config(ROOT / "recipes/multi-car-viewer.yaml")["vehicles"][:2]
            vehicles[0]["tire_friction"] = "ackermann_step"
            vehicles[1]["tire_friction"] = True
            files = multi_car.materialize_runtime(work / "fleet.mjb", work, vehicles)
            manifest = json.loads(files["manifest"].read_text(encoding="utf-8"))
            friction = {item["pdu_robot"]: json.loads(Path(item["config"]).read_text(encoding="utf-8"))
                        for item in manifest["components"] if item["type"] == "geom_friction"}
            self.assertEqual(friction["Car-1"]["input"], {"source": "ackermann_step"})
            self.assertEqual(len(friction["Car-1"]["spec"]["geoms"]), 4)
            self.assertEqual(friction["Car-2"]["input"], {
                "pdu_name": "tire_friction", "message_type": "std_msgs/Float64"})

            definition = json.loads(files["pdu_def"].read_text(encoding="utf-8"))
            types = {item["id"]: json.loads(Path(item["path"]).read_text(encoding="utf-8"))
                     for item in definition["paths"]}
            robots = {item["name"]: item["pdutypes_id"] for item in definition["robots"]}
            comm = json.loads(files["comm"].read_text(encoding="utf-8"))
            for vehicle, has_friction in (("Car-1", False), ("Car-2", True)):
                channels = {item["name"] for item in types[robots[vehicle]]}
                self.assertEqual("tire_friction" in channels, has_friction)
                [robot] = [item for item in comm["io"]["robots"] if item["name"] == vehicle]
                receives = {item["name"] for item in robot["pdu"]}
                self.assertEqual("tire_friction" in receives, has_friction)

    def test_runtime_materializes_independent_commands_and_fleet_state(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            vehicles = multi_car.resolve_config(
                ROOT / "recipes/multi-car-viewer.yaml"
            )["vehicles"]
            for vehicle in vehicles:
                vehicle["type_definition"]["seats"] = {
                    "driver": [0.3, 0.4, 0.5]
                }
            files = multi_car.materialize_runtime(
                work / "fleet.mjb", work, vehicles
            )
            manifest = json.loads(files["manifest"].read_text(encoding="utf-8"))
            runtime = json.loads(files["runtime"].read_text(encoding="utf-8"))
            pdu_def = json.loads(files["pdu_def"].read_text(encoding="utf-8"))
            self.assertEqual(
                [item["name"] for item in pdu_def["robots"]],
                [*[f"Car-{index}" for index in range(1, 11)], "UrbanFleet"],
            )
            self.assertEqual(
                [item["pdu_robot"] for item in manifest["components"]
                 if item["kind"] == "controller"],
                [f"Car-{index}" for index in range(1, 11)],
            )
            self.assertEqual(
                [item["pdu_robot"] for item in manifest["components"]
                 if item["kind"] == "state_output"],
                ["UrbanFleet", "UrbanFleet"],
            )
            # Every car can take a tire friction (only a friction route sends one).
            command_types = json.loads(files["command_pdu_types"].read_text(encoding="utf-8"))
            self.assertIn(("tire_friction", "std_msgs/Float64"),
                          [(item["name"], item["type"]) for item in command_types])
            state_pdu_types = json.loads(
                files["state_pdu_types"].read_text(encoding="utf-8")
            )
            self.assertEqual(
                [item["pdu_size"] for item in state_pdu_types],
                [16384, 16384],
            )
            self.assertEqual(len(runtime["person_vehicles"]), 10)
            self.assertEqual(runtime["person_vehicles"][0], {
                "name": "Car-1",
                "mjcf_freejoint": "car_1_base_freejoint",
                "seats": {"driver": [0.3, 0.4, 0.5]},
            })


class AckermannClientTest(unittest.TestCase):
    def test_acceleration_mode_integrates_speed_and_limits_steering_slew(self):
        with tempfile.TemporaryDirectory() as directory:
            pdu_def = Path(directory) / "pdudef.json"
            pdu_def.write_text("{}\n", encoding="utf-8")
            transport = FakeTransport()
            encoded = []

            def encode(command):
                encoded.append((command.speed, command.steering_angle))
                return bytearray(48)

            with (
                patch.object(urban_car, "HakoniwaPollingTransport", return_value=transport),
                patch.object(urban_car, "py_to_pdu_AckermannDrive", side_effect=encode),
            ):
                client = urban_car.AckermannClient(pdu_def, "Car-1").connect()
                self.assertEqual(
                    client.send_acceleration(2.5, 0.6, 0.1, max_speed_m_s=45.0),
                    (0.25, 0.05),
                )
                self.assertEqual(
                    client.send_acceleration(2.5, -0.6, 0.1, max_speed_m_s=45.0),
                    (0.5, 0.0),
                )
                for _ in range(30):
                    stopped = client.send_acceleration(
                        -5.0, 0.0, 0.1, max_speed_m_s=45.0
                    )
                self.assertEqual(stopped[0], 0.0)
                self.assertEqual(
                    client.send_acceleration(
                        -5.0, 0.0, 0.1, max_speed_m_s=45.0,
                        allow_reverse=True,
                    )[0],
                    -0.5,
                )
                client.close(stop=False)

            self.assertEqual(encoded[:2], [(0.25, 0.05), (0.5, 0.0)])
            self.assertTrue(all(speed >= 0.0 for speed, _ in encoded[2:-1]))
            self.assertEqual(encoded[-1][0], -0.5)

    def test_client_publishes_to_the_selected_robot_and_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as directory:
            pdu_def = Path(directory) / "pdudef.json"
            pdu_def.write_text("{}\n", encoding="utf-8")
            transport = FakeTransport()
            encoded = []

            def encode(command):
                encoded.append((command.speed, command.steering_angle))
                return bytearray(48)

            with (
                patch.object(
                    urban_car,
                    "HakoniwaPollingTransport",
                    return_value=transport,
                ),
                patch.object(urban_car, "py_to_pdu_AckermannDrive", side_effect=encode),
            ):
                client = urban_car.AckermannClient(pdu_def, "Car-1").connect()
                client.send(1.25, 0.2)
                client.close(stop=True)

            self.assertEqual(encoded[0], (1.25, 0.2))
            self.assertEqual(encoded[-3:], [(0.0, 0.0)] * 3)
            self.assertEqual(len(transport.sent), 4)
            self.assertFalse(transport.connected)
            self.assertFalse(client.connected)

    def test_fleet_client_publishes_independent_commands_and_stops_all(self):
        with tempfile.TemporaryDirectory() as directory:
            pdu_def = Path(directory) / "pdudef.json"
            pdu_def.write_text("{}\n", encoding="utf-8")
            transport = FakeTransport()

            def encode(command):
                return bytearray(
                    f"{command.speed},{command.steering_angle}".encode("ascii")
                )

            with (
                patch.object(
                    urban_car,
                    "HakoniwaPollingTransport",
                    return_value=transport,
                ),
                patch.object(
                    urban_car,
                    "py_to_pdu_AckermannDrive",
                    side_effect=encode,
                ),
            ):
                client = urban_car.AckermannFleetClient(
                    pdu_def, ["Car-1", "Car-2"]
                ).connect()
                client.send("Car-1", 1.0, 0.1)
                client.send("Car-2", 0.8, -0.2)
                client.close(stop=True)

            sent_robots = [robot for robot, _pdu, _payload in transport.sent]
            self.assertEqual(sent_robots[:2], ["Car-1", "Car-2"])
            self.assertEqual(sent_robots[2:], ["Car-1", "Car-2"] * 3)
            self.assertFalse(client.connected)

    def test_fleet_client_retries_transient_receive_event_backpressure(self):
        with tempfile.TemporaryDirectory() as directory:
            pdu_def = Path(directory) / "pdudef.json"
            pdu_def.write_text("{}\n", encoding="utf-8")
            transport = FakeTransport()
            attempts = 0

            def send_with_backpressure(robot, pdu, payload):
                nonlocal attempts
                attempts += 1
                transport.sent.append((robot, pdu, payload))
                return attempts >= 3

            transport.send = send_with_backpressure
            with (
                patch.object(
                    urban_car,
                    "HakoniwaPollingTransport",
                    return_value=transport,
                ),
                patch.object(
                    urban_car,
                    "py_to_pdu_AckermannDrive",
                    return_value=bytearray(48),
                ),
            ):
                client = urban_car.AckermannFleetClient(
                    pdu_def,
                    ["Car-1"],
                    publish_timeout_sec=0.1,
                ).connect()
                client.send("Car-1", 1.0)
                client.close(stop=False)

            self.assertEqual(attempts, 3)

    def test_fleet_pose_converts_mujoco_frame_and_quaternion_to_enu(self):
        with tempfile.TemporaryDirectory() as directory:
            pdu_def = Path(directory) / "pdudef.json"
            pdu_def.write_text("{}\n", encoding="utf-8")
            transport = FakeTransport()
            transform = SimpleNamespace(
                translation=SimpleNamespace(x=-7.0, y=-35.0, z=4.6),
                rotation=SimpleNamespace(
                    x=0.0, y=0.0,
                    z=2.0 ** -0.5, w=2.0 ** -0.5,
                ),
            )
            state = SimpleNamespace(
                joint_names=["Car-1"],
                transforms=[transform],
            )
            with (
                patch.object(
                    urban_car,
                    "HakoniwaPollingTransport",
                    return_value=transport,
                ),
                patch.object(
                    urban_car,
                    "pdu_to_py_MultiDOFJointState",
                    return_value=state,
                ),
            ):
                client = urban_car.AckermannFleetClient(
                    pdu_def, ["Car-1"]
                ).connect()
                pose = client.vehicle_poses()["Car-1"]
                client.close(stop=False)

            self.assertAlmostEqual(pose.east_m, 35.0)
            self.assertAlmostEqual(pose.north_m, -7.0)
            self.assertAlmostEqual(pose.up_m, 4.6)
            self.assertAlmostEqual(abs(pose.yaw_rad), math.pi)


if __name__ == "__main__":
    unittest.main()
