import csv
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs

from simbad import export

BASIC = [
    ("1", "M  31", "10.68", "41.27", "AGN", "-0.001", "2006AJ....131.1163S"),
    ("2", "Vega", "279.23", "38.78", "dS*", "", ""),
    ("4", "Bad position", "400.0", "10.0", "*", "", ""),
    ("5", "No position", "", "", "?", "", ""),
]
IDENT = [
    ("1", "M  31"),
    ("1", "NGC   224"),
    ("1", "UGC 454"),
    ("2", "Vega"),
    ("2", "HD 172167"),
    ("3", "Merged away"),
    ("5", "No position"),
]


class TapHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        query, limit = form["QUERY"][0], int(form["MAXREC"][0])
        if "COUNT(*)" in query and "FROM basic" in query:
            rows = [("n", "hi", "newest"), (len(BASIC), 5, "2026-04-22")]
        elif "COUNT(*)" in query:
            rows = [("n",), (len(IDENT),)]
        else:
            table, start, stop = re.search(
                r"FROM (\w+) WHERE \w+ >= (\d+) AND \w+ < (\d+)", query
            ).groups()
            data, columns = (
                (BASIC, export.BASIC_COLUMNS)
                if table == "basic"
                else (IDENT, export.IDENT_COLUMNS)
            )
            self.server.queries.append((table, int(start), int(stop)))
            matches = [row for row in data if int(start) <= int(row[0]) < int(stop)]
            rows = [columns, *matches[:limit]]
        body = io.StringIO()
        csv.writer(body).writerows(rows)
        payload = body.getvalue().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def read(path):
    with gzip.open(path, "rt", newline="") as stream:
        return list(csv.reader(stream))


class SimbadExportTest(TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), TapHandler)
        self.server.queries = []
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.tap = f"https://127.0.0.1:{self.server.server_port}/tap"
        # The exporter only talks HTTPS; route its requests to the plain mock.
        plain = self.tap.replace("https", "http")
        original = export.Request
        patchers = [
            patch.object(
                export,
                "Request",
                lambda url, **kw: original(url.replace(self.tap, plain), **kw),
            ),
            patch.object(export, "MAX_ROWS", 3),
            patch.object(export, "BASIC_STEP", 3),
            patch.object(export, "IDENT_STEP", 6),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_export_splits_overflowing_ranges_and_matches_tables(self):
        with TemporaryDirectory() as directory:
            newest, basic, ident = export.export(self.tap, Path(directory))

            self.assertEqual(newest, "2026-04-22")
            rows = read(basic)
            self.assertEqual(tuple(rows[0]), export.BASIC_COLUMNS)
            by_oid = {row[0]: row for row in rows[1:]}
            self.assertEqual(sorted(by_oid), ["1", "2", "4", "5"])
            # An out-of-range position is blanked so the name still resolves.
            self.assertEqual(by_oid["4"][2:4], ["", ""])
            self.assertEqual(by_oid["1"][1], "M  31")

            identifiers = read(ident)
            self.assertEqual(tuple(identifiers[0]), export.IDENT_COLUMNS)
            self.assertIn(["1", "NGC   224"], identifiers)
            # oid 3 has no basic row, so its identifier would break the release.
            self.assertNotIn("3", {row[0] for row in identifiers[1:]})
            self.assertEqual(len(identifiers) - 1, len(IDENT) - 1)

            # oids 1-5 hold more identifiers than MAX_ROWS, so the range is
            # halved until each piece fits.
            ident_queries = [q for q in self.server.queries if q[0] == "ident"]
            self.assertIn(("ident", 1, 6), ident_queries)
            self.assertIn(("ident", 1, 2), ident_queries)

    def test_rerun_reuses_ranges_and_reproduces_bytes(self):
        with TemporaryDirectory() as directory:
            _, basic, ident = export.export(self.tap, Path(directory))
            first = len(self.server.queries)
            contents = basic.read_bytes(), ident.read_bytes()

            # Reassembling from fetched ranges must give the same checksums,
            # or a resumed SkyPortal upload would be rejected as a conflict.
            (Path(directory) / "snapshot.json").unlink()
            export.export(self.tap, Path(directory))
            self.assertEqual(len(self.server.queries), first)
            self.assertEqual((basic.read_bytes(), ident.read_bytes()), contents)

    def test_single_object_over_the_limit_fails(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(export, "MAX_ROWS", 1),
            patch.object(export, "BASIC_STEP", 1),
        ):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                export.export(self.tap, Path(directory))
