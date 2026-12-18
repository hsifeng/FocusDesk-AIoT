"""Offline test of pure report helpers; no webcam, network or real keys."""
import ast
import csv
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
SOURCE = Path(__file__).resolve().parents[1] / "python" / "smart_home_work_v6_7.py"
tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
names = {"classify_head_direction", "circular_reference", "write_session_report"}
constants = {"ARDUINO_ENVIRONMENT_UPLOAD_INTERVAL_SECONDS", "LAPTOP_UPLOAD_INTERVAL_SECONDS"}
body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in names) or (isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in constants)]
scope = dict(math=math, csv=csv, Path=Path, datetime=datetime)
exec(compile(ast.Module(body=body, type_ignores=[]), str(SOURCE), "exec"), scope)

class ReportTests(unittest.TestCase):
    def test_angles(self):
        classify = scope["classify_head_direction"]
        self.assertEqual(classify(0, 22, 20), "可能正在使用手機")
        self.assertEqual(classify(-22, 0, 20), "可能正在使用手機")
        self.assertEqual(classify(2, 3, 20), "朝向螢幕（可能使用筆電）")
        self.assertEqual(classify(float("nan"), 0, 20), "畫面無法判斷")
        self.assertGreater(abs(scope["circular_reference"]([179, -179])), 170)
    def test_empty_and_partial_report(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        end = start + timedelta(seconds=30)
        with tempfile.TemporaryDirectory() as directory:
            path = scope["write_session_report"](Path(directory), start, end, {}, [], [], "Timeout", [], None, False)
            self.assertIn("此時段沒有有效資料", path.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            sample = dict(created_at=start.isoformat(), entry_id=1, field1="80", field3="1")
            path = scope["write_session_report"](Path(directory), start, end, {"可能正在使用手機":10}, [(start.isoformat(),"可能正在使用手機")], [sample], None, [], None, True)
            self.assertIn("data:image/png;base64,", path.read_text(encoding="utf-8"))
            self.assertTrue((path.parent/"activity_timeline.csv").is_file())
if __name__ == "__main__":
    unittest.main()
