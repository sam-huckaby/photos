import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]

class ContractTests(unittest.TestCase):
    def test_openapi_covers_every_registered_route(self):
        source = (ROOT / "server/src/api.rs").read_text()
        routes = set(re.findall(r'\.route\(\s*"(/api/v1[^"]+)"', source))
        contract = json.loads((ROOT / "docs/openapi.json").read_text())
        self.assertEqual(routes, set(contract["paths"]))
        self.assertEqual(contract["openapi"], "3.1.0")
    def test_demo_media_is_ignored(self):
        self.assertIn("/demo-media/", (ROOT / ".gitignore").read_text().splitlines())
        self.assertIn("/data/", (ROOT / ".gitignore").read_text().splitlines())

if __name__ == "__main__":
    unittest.main()
