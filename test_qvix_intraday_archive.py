import unittest

from qvix_intraday_archive import witnessed


class PublicationDateTests(unittest.TestCase):
    @staticmethod
    def sample(received, last_modified, csv):
        return dict(received=received, last_modified=last_modified, csv='Time,QVIX\n' + csv)

    def test_only_an_appended_tick_gets_a_date_not_the_rest_of_the_file(self):
        a = self.sample('2026-11-19T06:59:10+00:00', 'Thu, 19 Nov 2026 06:59:00 GMT', '14:59:00,21\n15:00:00,\n')
        b = self.sample('2026-11-19T07:01:10+00:00', 'Thu, 19 Nov 2026 07:01:01 GMT', '14:59:00,21\n15:00:57,22\n14:43:00,\n')
        self.assertEqual(list(witnessed([a, b])), [('2026-11-19T15:00:57', 22.)])
        # Replayed next day with identical payload, or revised previous tick: no witnessed update.
        stale = dict(b, received='2026-11-20T07:01:10+00:00')
        revised = dict(b, csv=b['csv'].replace('14:59:00,21', '14:59:00,20'))
        for records in ([a, stale], [a, revised], [b, b], [b]):
            self.assertEqual(list(witnessed(records)), [])

    def test_closing_auction_gap_between_live_witnesses(self):
        first = self.sample('2026-11-19T06:56:52+00:00', 'Thu, 19 Nov 2026 06:56:45 GMT', '14:56:45,19\n')
        pause = dict(first, received='2026-11-19T06:59:50+00:00')
        last = self.sample('2026-11-19T07:01:12+00:00', 'Thu, 19 Nov 2026 07:01:03 GMT', '14:56:45,19\n15:00:57,20\n')
        self.assertEqual(list(witnessed([first, pause, last])), [('2026-11-19T15:00:57', 20.)])


if __name__ == '__main__':
    unittest.main()
