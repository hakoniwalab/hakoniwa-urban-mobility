from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import urban_assets  # noqa: E402


class CityRegistrationLifecycleTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.user = self.work / "user-assets"
        self.jobs = self.work / "city-world-web-ui/runtime/jobs"

    def make_receipt(self, root: Path, city_id: str) -> Path:
        receipt = root / city_id / "build/world/city-world-receipt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text("{}", encoding="utf-8")
        return receipt

    def test_unregister_removes_only_the_manifest(self):
        receipt = self.make_receipt(self.jobs, "hokkaido-01100-lat43.067-lon141.350")
        manifest = urban_assets.register_city(receipt, directory=self.user)

        removed = urban_assets.unregister_city("hokkaido-01100-lat43.067-lon141.350", directory=self.user)

        self.assertEqual(removed, manifest.resolve())
        self.assertFalse(manifest.exists())
        self.assertTrue(receipt.is_file())
        with self.assertRaisesRegex(urban_assets.AssetError, "not found"):
            urban_assets.unregister_city("hokkaido-01100-lat43.067-lon141.350", directory=self.user)

    def test_prune_unregisters_cities_whose_web_ui_job_was_deleted(self):
        deleted = self.make_receipt(self.jobs, "hokkaido-01100-lat43.067-lon141.350")
        kept = self.make_receipt(self.jobs, "hokkaido-01100-lat43.067-lon141.351")
        urban_assets.register_city(deleted, directory=self.user)
        urban_assets.register_city(kept, directory=self.user)
        deleted.unlink()

        removed = urban_assets.prune_missing_cities(self.jobs, directory=self.user)

        self.assertEqual(removed, ["hokkaido-01100-lat43.067-lon141.350"])
        remaining = [path.name for path in (self.user / "cities").iterdir()]
        self.assertEqual(remaining, ["hokkaido-01100-lat43.067-lon141.351.asset.yaml"])
        self.assertEqual(urban_assets.prune_missing_cities(self.jobs, directory=self.user), [])

    def test_prune_keeps_cities_registered_from_elsewhere(self):
        external = self.make_receipt(self.work / "external", "osaka")
        manifest = urban_assets.register_city(external, directory=self.user)
        external.unlink()

        self.assertEqual(urban_assets.prune_missing_cities(self.jobs, directory=self.user), [])
        self.assertTrue(manifest.exists())
        self.assertFalse(urban_assets.city_receipt_available(urban_assets.load_manifest(manifest)))

    def test_receipt_availability_follows_the_file(self):
        receipt = self.make_receipt(self.jobs, "tokyo")
        asset = urban_assets.load_manifest(urban_assets.register_city(receipt, directory=self.user))
        self.assertTrue(urban_assets.city_receipt_available(asset))
        receipt.unlink()
        self.assertFalse(urban_assets.city_receipt_available(asset))

    def test_legacy_manifest_resolves_an_absolute_receipt(self):
        receipt = self.make_receipt(self.jobs, "tokyo").resolve()
        manifest = self.user / "cities/tokyo.asset.yaml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(yaml.safe_dump({
            "schema": urban_assets.ASSET_SCHEMA, "id": "tokyo", "kind": "city", "receipt": str(receipt),
        }), encoding="utf-8")
        asset = urban_assets.load_manifest(manifest)
        self.assertEqual(asset.resolve(asset.data["receipt"]), receipt)
        self.assertTrue(urban_assets.city_receipt_available(asset))
        self.assertEqual(urban_assets.listing_entry(asset)["receipt"], str(receipt))

    def test_prune_without_registered_cities_is_a_no_op(self):
        self.assertEqual(urban_assets.prune_missing_cities(self.jobs, directory=self.user), [])



class VehicleDimensionsTest(unittest.TestCase):
    def test_the_golf_cart_declares_its_outer_size(self):
        cart = urban_assets.catalog()["golf-cart"]
        self.assertEqual(cart.data["dimensions"], {"width_m": 1.22, "length_m": 2.05})

    def test_dimensions_must_be_positive_numbers(self):
        cart = urban_assets.catalog()["golf-cart"]
        for dimensions in ({"width_m": 1.2}, {"width_m": 0, "length_m": 2.0}, {"width_m": True, "length_m": 2.0}, "1x2"):
            with self.subTest(dimensions=dimensions):
                asset = urban_assets.Asset(id="cart", kind="vehicle", path=cart.path,
                                           data={**cart.data, "dimensions": dimensions})
                with self.assertRaisesRegex(urban_assets.AssetError, "dimensions"):
                    urban_assets.validate(asset)



class ListJsonTest(unittest.TestCase):
    def test_list_json_names_a_citys_receipt_for_tools(self):
        import contextlib
        import io
        import json
        from unittest import mock

        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "job/build/world/city-world-receipt.json"
            city = urban_assets.Asset("sapporo", "city", Path(directory) / "sapporo.asset.yaml",
                                      {"title": "札幌", "receipt": str(receipt)})
            car = urban_assets.Asset("golf-cart", "vehicle", Path(directory) / "golf-cart.asset.yaml",
                                     {"category": "car"})
            out = io.StringIO()
            with mock.patch.object(urban_assets, "catalog", return_value={"sapporo": city, "golf-cart": car}), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(urban_assets.main(["list", "--json"]), 0)
        listed = {entry["id"]: entry for entry in json.loads(out.getvalue())}
        self.assertEqual((listed["sapporo"]["title"], listed["sapporo"]["receipt"]), ("札幌", str(receipt.resolve())))
        self.assertEqual((listed["golf-cart"]["category"], listed["golf-cart"]["title"]), ("car", "golf-cart"))
        self.assertNotIn("receipt", listed["golf-cart"])

if __name__ == "__main__":
    unittest.main()
