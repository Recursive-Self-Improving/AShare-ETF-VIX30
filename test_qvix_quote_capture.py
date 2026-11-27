import unittest
from datetime import date, datetime, time
from pathlib import Path
from tempfile import TemporaryDirectory

from qvix_quote_capture import HQ, MARKETS, market_report, report


DAY = date(2026, 11, 27)
EXPIRY = date(2027, 1, 27)
ASOF = datetime.combine(DAY, time(15))


def batch(values):
    return {'url': HQ + ','.join(values), 'started': '2026-11-27T15:01:00+08:00',
            'ended': '2026-11-27T15:01:01+08:00',
            'body': '\n'.join(f'var hq_str_{key}="{value}";' for key, value in values.items())}


def fields(etf, strike, cp, last, bid, ask, *, timestamp=ASOF, size=1, volume=10, flag='M'):
    row = [''] * 52
    for i, value in {2: last, 7: strike, 20: ask, 21: size, 22: bid, 23: 1,
                     32: timestamp.isoformat(sep=' '), 34: 'E0' if etf == '159915' else 'E 00',
                     36: etf, 41: volume, 43: flag, 44: .09, 45: cp, 46: EXPIRY}.items():
        row[i] = str(value)
    return row


def source_archive():
    lists, metadata, quotes = {}, {}, {}
    next_id = 10000000
    for etf, underlying in MARKETS.items():
        lists[underlying] = ','.join([''] * 30 + [DAY.isoformat(), '15:35:00'])
        for cp, side in (('C', 'UP'), ('P', 'DOWN')):
            symbols = []
            for k, call, put in [(2800, .25, .05), (2900, .19, .08), (3000, .13, .13),
                                 (3100, .07, .18), (3200, .03, .23), (3300, .02, .30),
                                 (3400, .01, .41)]:
                option = f'CON_OP_{next_id}'
                symbols.append(option)
                # Same strike adjusted contract is present on both feeds.
                flag = 'A' if k == 3400 else 'M'
                strike = 2.9 if flag == 'A' else k / 1000
                width = 6 if etf == '159915' else 5
                code = f'{etf}{cp}2701{flag}{round(strike * 1000):0{width}}'
                metadata[f'CON_SO_{next_id}'] = ','.join([''] * 12 + [code, str(strike)])
                next_id += 1
                last = call if cp == 'C' else put
                # No rounding stale rows into 15:00, including midnight placeholder.
                timestamp = (datetime.combine(DAY, time(0) if cp == 'C' else time(14, 59, 59))
                             if k == 3300 else ASOF)
                if k == 3200 and cp == 'P':
                    # Positive advertised price with no size is a missing quote side.
                    quotes[option] = ','.join(fields(etf, strike, cp, last, last - .01, last,
                                                     size=0, timestamp=timestamp, flag=flag))
                else:
                    quotes[option] = ','.join(fields(etf, strike, cp, last, last + .001, last + .003,
                                                     timestamp=timestamp, flag=flag))
            lists[f'OP_{side}_{etf}2701'] = ','.join(symbols) + ','
            expired = date(2026, 11, 25)
            row = fields(etf, 3.0, cp, .05, .04, .06, timestamp=datetime.combine(expired, time(15)))
            row[46] = str(expired)
            lists[f'OP_{side}_{etf}2611'] = f'CON_OP_{next_id},'
            quotes[f'CON_OP_{next_id}'] = ','.join(row)
            metadata[f'CON_SO_{next_id}'] = ','.join([''] * 12 + [f'{etf}{cp}2611M{3000:0{width}}', '3.0'])
            next_id += 1
    return dict(version=1, trade_date=str(DAY), discovery=[batch(lists)], metadata=[batch(metadata)],
                quotes=[batch(quotes)])


class QuoteCaptureTests(unittest.TestCase):
    def test_same_timestamp_and_strike_grid_for_all_methods(self):
        with TemporaryDirectory() as tmp:
            rates = Path(tmp) / 'rates.csv'
            rates.write_text(f'trade_date,shibor_1m_pct\n{DAY},1.4\n', encoding='utf-8')
            result = report(source_archive(), time(15), rates)
        self.assertTrue(result['all_markets_estimable'])
        for market in result['markets'].values():
            self.assertEqual(market['excluded']['nonstandard_or_unconfirmed'], 2)
            self.assertEqual(market['excluded']['expired'], 2)
            self.assertEqual(set(market['coverage']), {str(EXPIRY)})
            self.assertEqual(market['source_second_counts']['00:00:00'], 1)
            self.assertEqual(market['coverage'][str(EXPIRY)], dict(standard=12, exact_second=10,
                                  last=10, mid=9, sse_mark=10, common_contracts=9, paired_contracts=8))
            self.assertEqual(market['price_difference_yuan_per_unit'][str(EXPIRY)]['last_minus_mid'],
                             dict(mean=-.002, mean_abs=.002, max_abs=.002))
            self.assertEqual(market['qvix_difference_pp']['sse_mark_minus_mid'], 0)
            self.assertLess(market['qvix_difference_pp']['last_minus_mid'], 0)

    def test_unpaired_otm_contracts_contribute_on_the_common_price_grid(self):
        quotes = [(2.9, 'P', .025), (3., 'C', .11), (3., 'P', .09), (3.1, 'C', .03)]
        rows = [('2701', k, cp, fields('510050', k, cp, mark, mark, mark)) for k, cp, mark in quotes]
        result = market_report('510050', rows, {('510050', '2701'): EXPIRY}, {}, ASOF, 0.)
        total = 2 * .1 * (.025 / 2.9**2 + .1 / 3.**2 + .03 / 3.1**2) - (.02 / 3.)**2
        expected = 100 * (365 * total / (EXPIRY - DAY).days)**.5
        for row in result['estimates'].values():
            self.assertAlmostEqual(row['qvix_estimate_pct'], expected, places=4)

    def test_unpriceable_front_is_not_replaced_by_later_expiry(self):
        near = date(2026, 12, 23)
        rows = [('2701', strike, cp, fields('510050', strike, cp, last, last, last + .002))
                for strike, call, put in [(2.8, .25, .05), (2.9, .19, .08), (3., .13, .13), (3.1, .07, .18)]
                for cp, last in [('C', call), ('P', put)]]
        market = market_report('510050', rows, {('510050', '2612'): near, ('510050', '2701'): EXPIRY},
                               {}, ASOF, 1.4)
        self.assertEqual(market['estimates']['last']['status'], 'insufficient_chain')
        self.assertEqual(market['estimates']['last']['short_expiry'], near)
        self.assertNotIn('qvix_estimate_pct', market['estimates']['last'])

    def test_no_trade_or_halt_inputs_not_filled_for_common_grid(self):
        rows = [('2701', 3.0, 'C', fields('510050', 3.0, 'C', .05, .04, .06, volume=0)),
                ('2701', 3.0, 'P', fields('510050', 3.0, 'P', .05, .04, .06))]
        rows[1][3][34] = 'unknown'
        market = market_report('510050', rows, {('510050', '2701'): EXPIRY}, {}, ASOF, 1.4)
        self.assertEqual(market['coverage'][str(EXPIRY)], dict(standard=2, exact_second=2, last=1,
                                  mid=2, sse_mark=1, common_contracts=0, paired_contracts=0))

    def test_trade_date_and_placeholder_time_not_inferred(self):
        archive = source_archive()
        with self.assertRaisesRegex(ValueError, '00:00:00 不是收盘'):
            report(archive, time(0), None)
        archive['trade_date'] = '2026-11-28'
        with self.assertRaisesRegex(ValueError, '标的行情不属于 2026-11-28'):
            report(archive, time(15), None)


if __name__ == '__main__':
    unittest.main()
