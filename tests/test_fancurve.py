"""Fan curves must never fall: asus-wmi rejects them with -EINVAL."""
import unittest

from rogcontrol import fancurve

DIPPING = [[50, 0], [52, 20], [60, 20], [80, 20], [86, 20], [90, 18], [93, 65], [96, 100]]
VALID = [[30, 10], [40, 20], [50, 30], [60, 40], [70, 50], [80, 60], [90, 80], [100, 100]]


class FanCurveTests(unittest.TestCase):
    def test_dipping_curve_is_flattened(self):
        pwms = fancurve.curve_to_flat(DIPPING)[1::2]
        self.assertEqual(pwms, sorted(pwms))

    def test_valid_curve_is_unchanged(self):
        expected = [v for t, p in VALID for v in (t, fancurve.pct_to_pwm255(p))]
        self.assertEqual(fancurve.curve_to_flat(VALID), expected)

    def test_hardware_holding_the_normalised_curve_matches(self):
        flat = fancurve.curve_to_flat(DIPPING)
        pairs = list(zip(flat[::2], flat[1::2]))
        self.assertTrue(fancurve.curve_matches_hardware(DIPPING, pairs))

    def test_move_point_pushes_neighbours(self):
        points = [[30, 20], [50, 40], [70, 60]]
        self.assertEqual(fancurve.move_point(points, 1, 50, 80), [[30, 20], [50, 80], [70, 80]])
        self.assertEqual(fancurve.move_point(points, 1, 50, 10), [[30, 10], [50, 10], [70, 60]])


if __name__ == '__main__':
    unittest.main()
