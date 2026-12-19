import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))

from ring_gate import decide  # noqa: E402


class Gate(unittest.TestCase):
    def check(self, burn, canary, main):
        return decide(burn, canary, main, 1.0, 1.10)[0]

    def test_a_healthy_canary_passes(self):
        self.assertTrue(self.check(0.0, 0.05, 0.05))
        self.assertTrue(self.check(0.99, 0.054, 0.05))

    def test_burn_and_latency_each_hold_it_back(self):
        self.assertFalse(self.check(1.0, 0.05, 0.05))
        self.assertFalse(self.check(0.1, 0.056, 0.05))

    def test_nothing_measured_never_passes(self):
        for burn, canary, main in ((None, 0.05, 0.05), (0.0, None, 0.05), (0.0, 0.05, None), (None, None, None)):
            self.assertFalse(self.check(burn, canary, main))

    def test_a_main_ring_with_no_real_latency_is_no_comparison(self):
        self.assertFalse(self.check(0.0, 0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
