"""The public JSON Schema 2020-12 Asset and Composition contracts."""

import copy
import json
from pathlib import Path
import unittest

import yaml
from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"


def load_schema(name: str) -> dict:
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))


def validator(name: str) -> Draft202012Validator:
    schema = load_schema(name)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class SchemaDocumentTest(unittest.TestCase):
    def test_every_json_schema_is_valid_draft_2020_12(self):
        paths = sorted(SCHEMAS.glob("*.schema.json"))
        self.assertEqual(
            [path.name for path in paths],
            ["city-asset.schema.json", "composition.schema.json", "vehicle-asset.schema.json"],
        )
        for path in paths:
            with self.subTest(schema=path.name):
                schema = load_schema(path.name)
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                Draft202012Validator.check_schema(schema)

    def test_all_repository_assets_match_their_kind_schema(self):
        validators = {
            "vehicle": validator("vehicle-asset.schema.json"),
            "city": validator("city-asset.schema.json"),
            "plain": validator("city-asset.schema.json"),
        }
        paths = sorted((ROOT / "assets").rglob("*.asset.yaml"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(asset=path.relative_to(ROOT)):
                data = load_yaml(path)
                validators[data["kind"]].validate(data)

    def test_all_repository_compositions_match(self):
        paths = sorted((ROOT / "recipes/compositions").rglob("*.yaml"))
        paths += sorted(ROOT.rglob("*.composition.yaml"))
        self.assertTrue(paths)
        composition = validator("composition.schema.json")
        for path in dict.fromkeys(paths):
            with self.subTest(composition=path.relative_to(ROOT)):
                composition.validate(load_yaml(path))

    def test_external_drone_runtime_asset_matches(self):
        validator("vehicle-asset.schema.json").validate({
            "schema": "hakoniwa.asset/v1",
            "id": "provider-drone",
            "kind": "vehicle",
            "category": "drone",
            "version": "0.1.0",
            "title": "Provider Drone",
            "source": {
                "repository": "provider",
                "profile": "external-drone-runtime-v1",
                "external_runtime": {
                    "schema": "hakoniwa.external-drone-runtime/v1",
                    "prepare": {"program": "${repo:provider}/tools/prepare.py", "args": []},
                    "viewer": {
                        "type_config": "${repo:provider}/assets/drone-types.json",
                        "type": "provider_drone",
                        "rotor_count": 4,
                    },
                },
            },
            "simulator": "drone-core",
            "portable": False,
            "spawn": {"ground_clearance_m": 0.2},
            "controls": {
                "api": {"program": "${repo:provider}/tools/control.py", "scope": "vehicle", "args": []},
            },
        })

    def test_external_simulation_and_extension_fields_match(self):
        validator("composition.schema.json").validate({
            "schema": "hakoniwa.composition/v1",
            "id": "extended-run",
            "world": "sample-city",
            "vehicles": [{
                "name": "Car-1",
                "asset": "sample-car",
                "control": "external",
                "spawn": {"east_m": 1.0, "north_m": 2.0, "up_m": 3.0, "yaw_deg": 90.0},
                "tire_friction_input": "ackermann_step",
            }],
            "viewer": {"enabled": False},
            "simulation": {
                "realtime": False,
                "lockstep": True,
                "step_msec": 10,
                "plant_processes": 1,
                "lockstep_pipeline": True,
                "plant_directive": True,
            },
            "extensions": [{
                "program": "${repo:provider}/tools/extend.py",
                "args": ["--work", "${runtime.work}", "--source", "${composition.dir}/source.yaml"],
            }],
        })


class RejectionTest(unittest.TestCase):
    def setUp(self):
        self.asset = load_yaml(ROOT / "assets/golf-cart.asset.yaml")
        self.composition = load_yaml(ROOT / "recipes/compositions/plain-golf-cart-people.yaml")

    def test_vehicle_asset_rejects_an_unknown_field(self):
        broken = copy.deepcopy(self.asset)
        broken["spawn"]["height_m"] = 1.0
        errors = list(validator("vehicle-asset.schema.json").iter_errors(broken))
        self.assertTrue(any(error.validator == "additionalProperties" and
                            list(error.absolute_path) == ["spawn"] for error in errors))

    def test_vehicle_asset_rejects_a_missing_required_field(self):
        broken = copy.deepcopy(self.asset)
        del broken["controls"]
        errors = list(validator("vehicle-asset.schema.json").iter_errors(broken))
        self.assertTrue(any(error.validator == "required" and
                            "'controls' is a required property" in error.message for error in errors))

    def test_composition_rejects_unknown_and_incomplete_fields(self):
        broken = copy.deepcopy(self.composition)
        broken["simulation"] = {"time_scale": 2}
        del broken["vehicles"][0]["spawn"]["yaw_deg"]
        errors = list(validator("composition.schema.json").iter_errors(broken))
        self.assertTrue(any(error.validator == "additionalProperties" and
                            list(error.absolute_path) == ["simulation"] for error in errors))
        self.assertTrue(any(error.validator == "required" and
                            list(error.absolute_path)[-1:] == ["spawn"] for error in errors))

    def test_city_asset_requires_the_integer_receipt_update_time(self):
        city = {
            "schema": "hakoniwa.asset/v1",
            "id": "sample-city",
            "kind": "city",
            "version": 123456789,
            "receipt": "../../jobs/sample-city/build/world/city-world-receipt.json",
        }
        world = validator("city-asset.schema.json")
        world.validate(city)
        city["version"] = "build-1"
        self.assertTrue(list(world.iter_errors(city)))


if __name__ == "__main__":
    unittest.main()
