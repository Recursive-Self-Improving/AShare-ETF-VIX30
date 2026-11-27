import math
import unittest
from datetime import date, datetime, timedelta
from functools import partial

from qvix import estimate, strip_variance
from qvix_grid import black_otm, cent_grid, edge_std, study_strip
from qvix_grid_study import active_terms, score, summary


class GridStudyTests(unittest.TestCase):
    def test_interior_prices_are_side_specific_with_no_gap_fill(self):
        book = {.975: {'C': .09, 'P': .01}, 1.00: {'C': .04}, 1.025: {'P': .06, 'C': .02}}
        grid = cent_grid(book, sorted(book))
        self.assertEqual(sorted(grid), [.975, .985, .995, 1., 1.01, 1.02, 1.025])
        self.assertAlmostEqual(grid[.985]['C'], .07)
        self.assertNotIn('P', grid[.985])
        self.assertNotIn('P', grid[1.01])

    def test_grid_cannot_move_the_real_parity_forward_or_supply_missing_wings(self):
        stamp = datetime(2024, 1, 2, 15)
        expiry = stamp.date() + timedelta(days=30)
        book = {.9: {'P': .002}, 1.: {'P': .02, 'C': .09}, 1.05: {'P': .045, 'C': .035}, 1.1: {'C': .01}}
        method = partial(study_strip, grid=True)
        result = estimate(stamp, {expiry: book}, 0., variance_strip=method)
        dense = cent_grid(book, sorted(book))
        # Native parity: 1.05 + (.035 - .045). Interpolated near-ATM quotes must not reprice F.
        total, _ = strip_variance(dense, sorted(dense), 1.04, 1, strict_floor=True)
        self.assertAlmostEqual(result['qvix_estimate_pct'], 100 * math.sqrt(365 / 30 * total), places=4)
        self.assertNotEqual(result['qvix_estimate_pct'], estimate(stamp, {expiry: dense}, 0.)['qvix_estimate_pct'])
        missing = {1.: book[1.], 1.05: book[1.05]}
        self.assertEqual(estimate(stamp, {expiry: missing}, 0., variance_strip=method)['status'], 'insufficient_chain')

    def test_flat_black_smile_recovers_known_total_variance_on_truncated_strip(self):
        fwd, std = 1., .1
        ks = [i / 100 for i in range(95, 106)]
        book = {k: {'C': black_otm(fwd, k, std, 1), 'P': black_otm(fwd, k, std, -1)} for k in ks}
        native, _ = strip_variance(book, ks, fwd, 1, strict_floor=True)
        tail, _ = study_strip(book, ks, fwd, 1, strict_floor=True, wings=True)
        self.assertLess(native, .0085)
        self.assertAlmostEqual(tail, .01, delta=.00015)
        self.assertIsNone(edge_std(1., 1.05, 1., 1))  # No finite call IV, no fabricated tail.
        self.assertEqual(len(book), len(ks))

    def test_common_dates_and_native_coverage_are_distinct(self):
        rows = [dict(market='588000', period='holdout', groups={'all'}, published=20., native=19., grid01=v)
                for v in (22., None)]
        result = [r for r in summary(rows, [('interior', 'native', 'grid01')])
                  if r['period'] == 'holdout' and r['slice'] == 'all']
        self.assertEqual([(r['valid'], r['paired']) for r in result], [(2, 1), (1, 1)])
        self.assertEqual(float(result[1]['within1_pct']), 0.)
        self.assertEqual(float(result[1]['within2_pct']), 100.)
        stats = score([.5] * 18 + [-2., 20.])
        self.assertEqual((stats['p95_abs'], stats['worst5_mean']), (2., 20.))

    def test_zero_weight_expiry_cannot_label_wings(self):
        day = date(2026, 3, 23)
        d1, d2 = day + timedelta(days=10), day + timedelta(days=30)
        self.assertEqual(active_terms(day, dict(short_expiry=d1, long_expiry=d2)), (d2,))


if __name__ == '__main__':
    unittest.main()
