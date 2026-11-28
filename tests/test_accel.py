"""加速层判据：核心路径零依赖、增强不伪造读数、降级留痕不喧哗。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from somnians import accel


class AccelContract(unittest.TestCase):
    def test_loads_matches_stdlib_on_ordinary_input(self):
        line = '{"id": "R1", "text": "同一句话", "is_deleted": false}'
        self.assertEqual(accel.loads(line), json.loads(line))

    def test_loads_matches_stdlib_on_nested_input(self):
        line = '{"a": {"b": [1, 2, {"c": null}]}, "d": 1.5}'
        self.assertEqual(accel.loads(line), json.loads(line))

    def test_bad_json_still_raises_jsondecodeerror(self):
        # 降级路径必须与核心同形：调用方 catch 的是 JSONDecodeError，不是别的。
        with self.assertRaises(json.JSONDecodeError):
            accel.loads("{not json")

    def test_dumps_is_stdlib_shape(self):
        obj = {"b": 1, "a": "中文"}
        self.assertEqual(accel.dumps(obj, ensure_ascii=False), json.dumps(obj, ensure_ascii=False))

    def test_describe_names_a_backend_and_says_why_when_not_enhanced(self):
        reading = accel.describe()
        self.assertIn("backend", reading)
        self.assertIn("enhanced", reading)
        if reading["enhanced"]:
            self.assertIsNone(reading["why"])
        else:
            # 降级不是错误，但必须留一行原因，⛔ 不许静默。
            self.assertEqual(reading["backend"], "stdlib")
            self.assertTrue(reading["why"])

    def test_enhanced_and_core_read_the_same_truth(self):
        # 装了加速器时，逐条比对两条路径；不一致就该退回，而不是各说各话。
        samples = [
            '{"id": "R1", "text": "a"}',
            '{"id": "R2", "text": "b", "n": 3}',
            '{"id": "R3", "text": "c", "nested": {"k": [1, 2, 3]}}',
        ]
        for line in samples:
            self.assertEqual(accel.loads(line), json.loads(line))


if __name__ == "__main__":
    unittest.main()
