"""A new Workspace: the tools say how to prepare it, and the Recipes name everything a plain World needs."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIGURE = "tools/recipe.py configure --recipe ../hakoniwa-urban-mobility/recipes/usecases/urban-car-rc.yaml"
TOOLS = (
    ("urban_studio.py", "status"),
    ("urban_demo_worlds.py", "build", "--showcase"),
    ("urban_assets.py", "list"),
    ("urban_city_authoring.py", "status"),
    ("urban_simulation.py", "plan", "--composition", "recipes/compositions/plain-hexa-rc.yaml"),
    ("urban_mobility.py", "plan", "--composition", "recipes/compositions/plain-hexa-rc.yaml"),
)


class NewWorkspaceTest(unittest.TestCase):
    def test_the_tools_name_the_command_that_prepares_the_foundation(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "yaml.py").write_text(
                "raise ModuleNotFoundError(\"No module named 'yaml'\", name='yaml')\n", encoding="utf-8")
            env = {**os.environ, "PYTHONPATH": folder, "HAKONIWA_WORKSPACE_ACTIVE": "1",
                   "HAKONIWA_WORKSPACE_ROOT": str(ROOT.parent / "hakoniwa-business-pack"),
                   "HAKONIWA_WORK_DIR": folder}
            for tool, *args in TOOLS:
                with self.subTest(tool=tool):
                    result = subprocess.run([sys.executable, str(ROOT / "tools" / tool), *args], cwd=ROOT,
                                            env=env, capture_output=True, text=True, timeout=60)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(CONFIGURE, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def test_the_guides_prepare_the_foundation_before_the_first_urban_command(self):
        for guide in ("README.md", "docs/quickstart-ja.md"):
            text = (ROOT / guide).read_text(encoding="utf-8")
            with self.subTest(guide=guide):
                self.assertIn(CONFIGURE, text)
                self.assertLess(text.index(CONFIGURE),
                                text.index("python ../hakoniwa-urban-mobility/tools/urban_"))

    def test_the_recipes_that_run_on_a_plain_world_name_its_generator_and_glb_writer(self):
        for name in ("urban-car-rc", "urban-drone-rc", "urban-drone-fleet", "urban-drone-px4"):
            with self.subTest(recipe=name):
                recipe = yaml.safe_load((ROOT / f"recipes/usecases/{name}.yaml").read_text(encoding="utf-8"))
                generator = recipe["recipe_local_requirements"]["hakoniwa-fpv-drone"]
                self.assertIn("src/fpv_drone_generator/generators/mujoco.py",
                              [item["path"] for item in generator["required_artifacts"]])
                python = recipe["runtime_dependencies"]["python"]
                self.assertIn("trimesh", [item["name"] for item in python["packages"]])
                self.assertRegex((ROOT / python["requirements"]).read_text(encoding="utf-8"), r"(?m)^trimesh\b")


if __name__ == "__main__":
    unittest.main()
