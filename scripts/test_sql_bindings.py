"""Catch SQLite's permissive excess-bind behavior in literal runtime queries."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]

class LiteralQueryBindingTests(unittest.TestCase):
    def test_literal_query_bind_counts(self):
        pattern = re.compile(
            r'sqlx::(?:query|query_scalar)(?:\s*::<[^\n]*?>)?\(\s*"((?:\\.|[^"\\])*)"\s*\)'
            r'(.*?)(?:\.execute\(|\.fetch_(?:one|all|optional)\()', re.S)
        checked = 0
        for file in (ROOT / "server/src").glob("*.rs"):
            source = file.read_text()
            for match in pattern.finditer(source):
                checked += 1
                with self.subTest(file=file.name, line=source[:match.start()].count("\n") + 1):
                    self.assertEqual(match.group(1).count("?"), match.group(2).count(".bind("))
        self.assertGreater(checked, 80)

if __name__ == "__main__":
    unittest.main()
