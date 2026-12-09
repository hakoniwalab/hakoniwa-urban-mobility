import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import urban_services  # noqa: E402


class ServiceTableTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()
        self.path = self.work / "config/services.json"
        urban_services.reset(self.work)

    def test_adds_new_services_in_order_and_returns_their_table_path(self):
        first = {"name": "Service/First", "type": "example/First"}
        second = {"name": "Service/Second", "type": "example/Second"}
        self.assertEqual(urban_services.add_services(self.work, [first]), self.path)
        urban_services.add_services(self.work, [second])
        self.assertEqual(json.loads(self.path.read_bytes()), {"pduMetaDataSize": 24, "services": [first, second]})

    def test_identical_entries_and_fields_do_not_replace_the_table(self):
        entry = {"name": "Service/First", "pduSize": {"server": 2, "client": 3}}
        fields = {"pduMetaDataSize": 24, "pdu_config_path": "pdu.json"}
        urban_services.add_services(self.work, [entry, entry], table_fields=fields)
        written = json.loads(self.path.read_bytes())
        self.assertEqual(written["services"], [entry])
        self.assertEqual(written["pdu_config_path"], "pdu.json")
        with mock.patch.object(urban_services.os, "replace") as replace:
            reordered = {"pduSize": {"client": 3, "server": 2}, "name": "Service/First"}
            self.assertEqual(urban_services.add_services(self.work, [reordered], table_fields=fields), self.path)
        replace.assert_not_called()

    def test_conflicting_service_reports_fields_and_leaves_the_table_untouched(self):
        entry = {"name": "Service/First", "type": "example/First"}
        urban_services.add_services(self.work, [entry])
        before = self.path.read_bytes()
        with self.assertRaisesRegex(urban_services.ServiceTableError, "Service/First.*'maxClients'.*'type'"):
            urban_services.add_services(self.work, [
                {"name": "Service/Second"}, {**entry, "type": "example/Other", "maxClients": 1},
            ], table_fields={"pdu_config_path": "pdu.json"})
        self.assertEqual(self.path.read_bytes(), before)

    def test_conflicting_table_fields_are_rejected(self):
        urban_services.add_services(self.work, [], table_fields={"pdu_config_path": "pdu.json"})
        before = self.path.read_bytes()
        for field, value in (("pduMetaDataSize", 32), ("pdu_config_path", "other.json")):
            with self.subTest(field=field), self.assertRaisesRegex(urban_services.ServiceTableError, field):
                urban_services.add_services(self.work, [], table_fields={field: value})
            self.assertEqual(self.path.read_bytes(), before)

    def test_atomic_replace_publishes_the_complete_table(self):
        before = self.path.read_bytes()
        entry = {"name": "Service/First"}
        expected = {"pduMetaDataSize": 24, "services": [entry]}
        replace = os.replace

        def inspect_and_replace(source, target):
            self.assertEqual(source.parent, target.parent)
            self.assertNotEqual(source, target)
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(json.loads(source.read_bytes()), expected)
            replace(source, target)

        with mock.patch.object(urban_services.os, "replace", side_effect=inspect_and_replace) as replaced:
            urban_services.add_services(self.work, [entry])
        replaced.assert_called_once()
        self.assertEqual(json.loads(self.path.read_bytes()), expected)

    def test_replace_failure_preserves_the_old_file_and_cleans_up(self):
        before = self.path.read_bytes()
        with mock.patch.object(urban_services.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                urban_services.add_services(self.work, [{"name": "Service/First"}])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_cli_can_add_from_outside_urban_and_the_run_directory(self):
        command = [sys.executable, str(TOOLS / "urban_services.py"), "--work", str(self.work)]
        result = subprocess.run(command, cwd=self.work.parent, input='{"services":[{"name":"Service/First"}]}',
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip(), str(self.path))
        self.assertEqual(json.loads(self.path.read_bytes())["services"], [{"name": "Service/First"}])
