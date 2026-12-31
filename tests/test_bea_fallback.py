"""The BEA trade workbook fetch (public_data.bea_trade_xlsx): retries, the saved last-good copy, and the daily probe."""
import io
import os
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

from gdpnow import public_data as P

PAGE = b'<a href="/sites/default/files/2026-12/trad1026-time-series.xlsx">'


class Resp:
    def __init__(self, b):
        self.b = b

    def read(self):
        return self.b


def not_found(url):
    return urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO())


class BeaTradeFetch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.good = os.path.join(self.dir, 'last_good.xlsx')
        self.patches = [mock.patch.object(P, 'BEA_LAST_GOOD', self.good), mock.patch.object(P.time, 'sleep', lambda s: None),
                        mock.patch.object(P, '_record', lambda *a, **k: None), mock.patch.object(P, 'FALLBACK_NOTES', [])]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def opener(self, file_answers):
        """urlopen stand-in: the release page always answers; the workbook answers from `file_answers` (an exception or bytes)."""
        it = iter(file_answers)

        def fake(req, timeout=None):
            if req.full_url.endswith('.xlsx'):
                a = next(it, not_found(req.full_url))
                if isinstance(a, Exception):
                    raise a
                return Resp(a)
            return Resp(PAGE)
        return mock.patch.object(P.urllib.request, 'urlopen', fake)

    def test_retries_then_saves_last_good(self):
        with self.opener([not_found('u')] * 4 + [b'NEW']):
            self.assertEqual(P.bea_trade_xlsx(), b'NEW')
        self.assertEqual(open(self.good, 'rb').read(), b'NEW')
        self.assertEqual(P.FALLBACK_NOTES, [])

    def test_outage_uses_last_good_and_says_so(self):
        open(self.good, 'wb').write(b'OLD')
        with self.opener([]):                                       # every attempt 404
            self.assertEqual(P.bea_trade_xlsx(), b'OLD')
        self.assertEqual(len(P.FALLBACK_NOTES), 1)
        self.assertIn('one release behind', P.FALLBACK_NOTES[0])

    def test_outage_without_a_copy_raises(self):
        with self.opener([]):
            with self.assertRaises(urllib.error.HTTPError):
                P.bea_trade_xlsx()

    def test_a_copy_older_than_the_limit_is_not_used(self):
        open(self.good, 'wb').write(b'OLD')
        old = time.time() - (P.BEA_STALE_DAYS + 1) * 86400
        os.utime(self.good, (old, old))
        with self.opener([]):
            with self.assertRaises(P.BeaTradeUnreachable):
                P.bea_trade_xlsx()

    def test_probe_reads_an_outage_as_a_change_not_as_no_change(self):
        open(self.good, 'wb').write(b'OLD')
        with self.opener([]):
            self.assertEqual(P.replay('BEA_TRADE', '', None), 'unreachable')
        self.assertEqual(P.FALLBACK_NOTES, [])                     # the probe does not publish a note

    def test_probe_digest_when_reachable(self):
        with self.opener([b'NEW']):
            self.assertEqual(P.replay('BEA_TRADE', '', None), P.digest_bytes(b'NEW'))


if __name__ == '__main__':
    unittest.main()
