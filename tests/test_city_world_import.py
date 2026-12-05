"""Importing a City World job made elsewhere (tools/city_world_import.py)."""

import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import city_world_import  # noqa: E402
from city_world_import import WorldImportError  # noqa: E402
import urban_assets  # noqa: E402
from test_city_world_job import make_job  # noqa: E402


def zip_folder(folder: Path, top: str | None = None, extra: dict | None = None) -> bytes:
    """A zip of folder's files, under top/ (or at the zip's top without one)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                name = path.relative_to(folder).as_posix()
                bundle.write(path, f"{top}/{name}" if top else name)
        for name, data in (extra or {}).items():
            bundle.writestr(name, data)
    return buffer.getvalue()


class ImportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.imports = self.base / "imported-cities"
        self.source = self.base / "source"
        self.receipt = make_job(self.source, "curve_r100", relative=True)
        self.job = self.receipt.parents[2]
        (self.job / "job.json").write_text(json.dumps({"title": "カーブ R100"}), encoding="utf-8")

    def upload_zip(self, data: bytes, name: str = "curve_r100.zip") -> str:
        token = city_world_import.begin(self.imports)
        city_world_import.set_name(token, name, self.imports)
        city_world_import.add_zip(token, io.BytesIO(data), len(data), self.imports)
        return token

    def upload_folder(self, folder: Path) -> str:
        token = city_world_import.begin(self.imports)
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                data = path.read_bytes()
                name = f"{folder.name}/{path.relative_to(folder).as_posix()}"
                city_world_import.add_file(token, name, io.BytesIO(data), len(data), self.imports)
        return token

    def finish(self, token: str, asset_id: str = "curve_r100", taken=()):
        return city_world_import.finish(token, asset_id, "カーブ", set(taken), self.imports, workspace=None)

    def edit_receipt(self, change):
        data = json.loads(self.receipt.read_text(encoding="utf-8"))
        change(data)
        self.receipt.write_text(json.dumps(data), encoding="utf-8")

    def incoming(self) -> list[Path]:
        folder = self.imports / city_world_import.INCOMING
        return list(folder.iterdir()) if folder.is_dir() else []

    def test_a_zip_of_the_job_folder_is_copied_whole_and_checked(self):
        token = self.upload_zip(zip_folder(self.job, top="curve_r100"))
        found = city_world_import.describe(token, self.imports)
        self.assertEqual((found["id"], found["title"]), ("curve_r100", "カーブ R100"))
        result = self.finish(token)
        self.assertEqual(result.job, self.imports / "curve_r100")
        self.assertTrue(result.receipt.is_file())
        copied = sorted(path.relative_to(result.job).as_posix() for path in result.job.rglob("*") if path.is_file())
        original = sorted(path.relative_to(self.job).as_posix() for path in self.job.rglob("*") if path.is_file())
        self.assertEqual(copied, original)
        self.assertEqual(self.incoming(), [])
        # Registered from Urban's copy, with a path relative to the manifest.
        manifest = urban_assets.register_city(result.receipt, result.id, self.base / "assets", title=result.title)
        asset = urban_assets.load_manifest(manifest)
        self.assertEqual(asset.resolve(asset.data["receipt"]), result.receipt.resolve())

    def test_a_zip_with_the_files_at_its_top_takes_its_id_from_the_zip_name(self):
        (self.job / "job.json").unlink()
        token = self.upload_zip(zip_folder(self.job), name="Curve R100 v2.zip")
        self.assertEqual(city_world_import.describe(token, self.imports)["id"], "curve-r100-v2")
        self.assertTrue(self.finish(token, "curve-r100-v2").receipt.is_file())

    def test_a_finder_zip_ignores_its_macosx_folder(self):
        data = zip_folder(self.job, top="curve_r100", extra={"__MACOSX/curve_r100/._job.json": b"x"})
        self.assertTrue(self.finish(self.upload_zip(data)).receipt.is_file())

    def test_a_folder_sent_file_by_file_is_imported(self):
        token = self.upload_folder(self.job)
        self.assertEqual(city_world_import.describe(token, self.imports)["files"], sum(1 for path in self.job.rglob("*") if path.is_file()))
        self.assertTrue(self.finish(token).receipt.is_file())

    def test_a_world_that_breaks_the_contract_is_refused_and_removed(self):
        self.edit_receipt(lambda data: data["coordinate_frame"]["coordinate_systems"].update(mjcf="X=East"))
        token = self.upload_zip(zip_folder(self.job, top="curve_r100"))
        with self.assertRaises(WorldImportError) as caught:
            self.finish(token)
        self.assertFalse(caught.exception.keep)
        self.assertTrue(any("coordinate_systems.mjcf" in problem["where"] for problem in caught.exception.problems))
        self.assertFalse((self.imports / "curve_r100").exists())
        self.assertEqual(self.incoming(), [])

    def test_a_world_pointing_outside_its_folder_is_refused(self):
        # Absolute: the file exists on this machine, but not in what was handed over.
        self.edit_receipt(lambda data: data["glb"].update(path=str(self.job / "build/world/model.glb")))
        with self.assertRaises(WorldImportError) as caught:
            self.finish(self.upload_zip(zip_folder(self.job, top="curve_r100")))
        self.assertIn("receipt: glb.path", [problem["where"] for problem in caught.exception.problems])

    def test_an_mjcf_file_leading_out_of_the_folder_is_refused(self):
        mjcf = self.job / "build/world/city-world.xml"
        outside = self.base / "terrain.hf"
        shutil.copy(self.job / "build/components/terrain/terrain.hf", outside)
        mjcf.write_text(mjcf.read_text(encoding="utf-8").replace(
            "../components/terrain/terrain.hf", "../../../../terrain.hf"), encoding="utf-8")
        self.edit_receipt(lambda data: data["mjcf"].pop("sha256"))
        problems = city_world_import.outside_references(self.job)
        self.assertEqual([problem["where"] for problem in problems], ["build/world/city-world.xml: <hfield file>"])

    def test_provenance_paths_are_not_checked(self):
        self.edit_receipt(lambda data: data.update(producer={"tool": "scenario-pro", "recipe": "/elsewhere/r.yaml"}))
        self.assertEqual(city_world_import.outside_references(self.job), [])

    def test_a_taken_id_keeps_the_upload_for_another_id(self):
        token = self.upload_zip(zip_folder(self.job, top="curve_r100"))
        with self.assertRaises(WorldImportError) as caught:
            self.finish(token, taken={"curve_r100"})
        self.assertTrue(caught.exception.keep)
        self.assertTrue(self.finish(token, "curve_r100_b").receipt.is_file())

    def test_an_existing_import_is_not_overwritten(self):
        self.finish(self.upload_zip(zip_folder(self.job, top="curve_r100")))
        with self.assertRaises(WorldImportError) as caught:
            self.finish(self.upload_zip(zip_folder(self.job, top="curve_r100")))
        self.assertTrue(caught.exception.keep)

    def test_bad_ids_are_refused(self):
        token = self.upload_zip(zip_folder(self.job, top="curve_r100"))
        for bad in ("", "../x", "Curve", "-x", "a" * 65, None):
            with self.subTest(bad=bad), self.assertRaises(WorldImportError):
                self.finish(token, bad)

    def test_zip_entries_leading_out_or_links_are_refused(self):
        for name in ("../evil.txt", "/abs/evil.txt", "a/../../evil.txt", "C:/evil.txt"):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as bundle:
                bundle.writestr(name, b"x")
            with self.subTest(name=name), self.assertRaises(WorldImportError):
                self.upload_zip(buffer.getvalue())
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            link = zipfile.ZipInfo("job/link")
            link.external_attr = (0o120777 << 16)
            bundle.writestr(link, "/etc/passwd")
        with self.assertRaises(WorldImportError):
            self.upload_zip(buffer.getvalue())
        self.assertFalse((self.base / "evil.txt").exists())

    def test_folder_file_names_leading_out_are_refused(self):
        token = city_world_import.begin(self.imports)
        for name in ("../evil", "/evil", "a/../../evil", "", city_world_import.STATE_FILE):
            with self.subTest(name=name), self.assertRaises(WorldImportError):
                city_world_import.add_file(token, name, io.BytesIO(b"x"), 1, self.imports)

    def test_size_and_count_limits_count_the_unpacked_size(self):
        data = zip_folder(self.job, top="curve_r100", extra={"curve_r100/big.bin": b"\0" * 4096})
        with mock.patch.object(city_world_import, "MAX_TOTAL_BYTES", 4096 + len(data) // 2):
            with self.assertRaisesRegex(WorldImportError, "大きすぎます"):
                self.upload_zip(data)
        with mock.patch.object(city_world_import, "MAX_FILES", 3):
            with self.assertRaisesRegex(WorldImportError, "多すぎます"):
                self.upload_folder(self.job)

    def test_a_short_upload_is_refused(self):
        token = city_world_import.begin(self.imports)
        with self.assertRaisesRegex(WorldImportError, "途中で切れました"):
            city_world_import.add_file(token, "job/a", io.BytesIO(b"abc"), 10, self.imports)

    def test_an_unknown_token_is_refused(self):
        for token in ("nope", "../../x", "0" * 32):
            with self.subTest(token=token), self.assertRaises(WorldImportError):
                city_world_import.describe(token, self.imports)

    def test_delete_unregisters_and_removes_only_urbans_copy(self):
        result = self.finish(self.upload_zip(zip_folder(self.job, top="curve_r100")))
        assets = self.base / "assets"
        manifest = urban_assets.register_city(result.receipt, result.id, assets)
        city_world_import.delete(result.id, self.imports, assets)
        self.assertFalse(manifest.exists())
        self.assertFalse(result.job.exists())
        self.assertTrue(self.job.is_dir())  # the original
        for bad in ("curve_r100", "..", ".incoming"):
            with self.subTest(bad=bad), self.assertRaises(WorldImportError):
                city_world_import.delete(bad, self.imports, assets)

    def test_cancel_and_stale_uploads_are_removed(self):
        token = city_world_import.begin(self.imports)
        city_world_import.cancel(token, self.imports)
        self.assertEqual(self.incoming(), [])
        city_world_import.begin(self.imports)
        city_world_import.clean_incoming(self.imports, max_age_sec=3600)
        self.assertEqual(len(self.incoming()), 1)
        city_world_import.clean_incoming(self.imports, max_age_sec=-1)
        self.assertEqual(self.incoming(), [])


if __name__ == "__main__":
    unittest.main()
