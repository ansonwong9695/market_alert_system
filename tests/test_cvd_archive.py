import gzip
import threading
from decimal import Decimal
from io import BytesIO
from unittest import TestCase

from backend.cvd.contracts import BAR_MS
from backend.cvd.sources.archive import parse_archive


class ArchiveTests(TestCase):
    def test_archive_deduplicates_on_utc_boundaries_and_keeps_direction(self):
        data = BytesIO(gzip.compress(
            b"timestamp,symbol,side,size,price,trdMatchID\n"
            b"899.999,BTCUSDT,Buy,0.2,42,a\n"
            b"900.000,BTCUSDT,Sell,1.35,42,b\n"
            b"899.999,BTCUSDT,Buy,0.2,42,a\n"
        ))
        result = parse_archive(data, "BTC", 0, threading.Event())
        self.assertEqual(result, {0: (Decimal("0.2"), Decimal(0)), BAR_MS: (Decimal(0), Decimal("1.35"))})

    def test_wrong_contract_and_conflict_rejected(self):
        for second in (b"1,BTCUSDT,Sell,1.35,42,a", b"1,BTCUSD,Buy,0.2,42,b"):
            data = BytesIO(gzip.compress(
                b"timestamp,symbol,side,size,price,trdMatchID\n1,BTCUSDT,Buy,0.2,42,a\n" + second + b"\n"
            ))
            with self.assertRaises(ValueError):
                parse_archive(data, "BTC", 0, threading.Event())
