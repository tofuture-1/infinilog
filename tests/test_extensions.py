import json
import tempfile
import unittest
from unittest.mock import patch
from app.plugins.extension_store import Store, BUNDLED, catalog, online_catalog, verify


class Extensions(unittest.TestCase):
    def test_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            entries = catalog((BUNDLED / "catalog.json").read_bytes())
            for k, item in entries.items():
                verify(item, BUNDLED / (k + ".json"))
            item = entries["lagoon"]
            data = (BUNDLED / "lagoon.json").read_bytes()
            store.install(item, data)
            newer = dict(item, version="1.1.0")
            with self.assertRaises(ValueError):
                store.install(newer, b"bad")
            store.install(newer, data)
            store = Store(directory)
            self.assertEqual(store.installed["lagoon"], newer)
            store.rollback("lagoon")
            self.assertEqual(store.installed["lagoon"], item)
            store.remove("lagoon")
            self.assertNotIn("lagoon", Store(directory).installed)
            with self.assertRaises(ValueError):
                store.install(dict(item, id="../other"), data)

    def test_sources(self):
        content = (BUNDLED / "catalog.json").read_bytes()
        with patch("app.plugins.extension_store.read_url", side_effect=[OSError(), content]):
            self.assertIn("lagoon", online_catalog())
        newer = json.loads(content)
        newer[0]["version"] = "1.2.0"
        with patch("app.plugins.extension_store.read_url", side_effect=[json.dumps(newer), content]):
            self.assertEqual(online_catalog()["midnight"]["version"], "1.2.0")

    def test_mirror_conflict(self):
        items = json.loads((BUNDLED / "catalog.json").read_bytes())
        other = dict(items[0], sha256="a"*64)
        with patch("app.plugins.extension_store.read_url", side_effect=[json.dumps(items), json.dumps([other])]):
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                online_catalog()
