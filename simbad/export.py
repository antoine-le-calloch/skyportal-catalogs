"""Export a matched pair of SIMBAD basic and ident tables over TAP."""

import argparse
from array import array
from contextlib import contextmanager
import csv
from http.client import HTTPException
import gzip
import io
import json
import math
from pathlib import Path
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import numpy as np

CDS_TAP = "https://simbad.cds.unistra.fr/simbad/sim-tap"
BASIC_COLUMNS = ("oid", "main_id", "ra", "dec", "otype", "rvz_redshift", "coo_bibcode")
IDENT_COLUMNS = ("oidref", "id")
# CDS and its mirrors cap a TAP result at 2M rows; one extra row flags overflow.
MAX_ROWS = 1_000_000
# oid is unique, so a basic range this wide never exceeds MAX_ROWS.
BASIC_STEP = MAX_ROWS
IDENT_STEP = 100_000
ATTEMPTS = 6
BATCH = 100_000


class TapError(Exception):
    """The service answered with an error document instead of CSV."""


def tap_query(tap, adql, timeout=1800):
    body = urlencode(
        {
            "REQUEST": "doQuery",
            "LANG": "ADQL",
            "FORMAT": "csv",
            "MAXREC": MAX_ROWS + 1,
            "QUERY": adql,
        }
    ).encode()
    request = Request(
        f"{tap}/sync", data=body, headers={"User-Agent": "skyportal-catalogs"}
    )
    response = urlopen(request, timeout=timeout)
    if response.headers.get_content_type() != "text/csv":
        detail = response.read(2000).decode(errors="replace")
        response.close()
        raise TapError(f"TAP query failed: {adql}\n{detail}")
    return response


def with_retries(action, label):
    for attempt in range(ATTEMPTS):
        try:
            return action()
        except (HTTPException, OSError, TapError) as error:
            if attempt == ATTEMPTS - 1:
                raise
            delay = 30 * 2**attempt
            print(f"{label}: {error}; retrying in {delay} s", flush=True)
            time.sleep(delay)


def scalar_row(tap, adql):
    def run():
        with tap_query(tap, adql, timeout=300) as response:
            rows = list(csv.DictReader(io.TextIOWrapper(response, encoding="utf-8")))
        if len(rows) != 1:
            raise ValueError(f"Expected one row from: {adql}")
        return rows[0]

    return with_retries(run, adql)


def fetch_part(tap, table, columns, key, start, stop, path):
    """Write rows with start <= key < stop to path; return False on overflow."""
    adql = (
        f"SELECT {', '.join(columns)} FROM {table} "
        f"WHERE {key} >= {start} AND {key} < {stop}"
    )
    temporary = path.with_suffix(".partial")

    def run():
        count = 0
        with (
            tap_query(tap, adql) as response,
            gzip.open(temporary, "wt", encoding="utf-8", newline="") as output,
        ):
            reader = csv.reader(io.TextIOWrapper(response, encoding="utf-8", newline=""))
            if tuple(next(reader)) != columns:
                raise ValueError(f"Unexpected {table} columns for {start}-{stop}")
            writer = csv.writer(output)
            for row in reader:
                if len(row) != len(columns):
                    raise ValueError(f"Malformed {table} row in {start}-{stop}")
                count += 1
                if count > MAX_ROWS:
                    return False
                writer.writerow(row)
        temporary.replace(path)
        return True

    try:
        return with_retries(run, f"{table} {start}-{stop}")
    finally:
        temporary.unlink(missing_ok=True)


def export_table(tap, table, columns, key, stop, step, parts):
    """Fetch [1, stop) in ranges, halving any range that overflows."""
    pending = [(start, min(start + step, stop)) for start in range(1, stop, step)]
    done = []
    while pending:
        start, end = pending.pop(0)
        path = parts / f"{table}-{start}-{end}.csv.gz"
        marker = path.with_suffix(".split")
        if not path.is_file() and not marker.is_file():
            print(f"Fetching {table} {key} {start:,}-{end:,}", flush=True)
            if not fetch_part(tap, table, columns, key, start, end, path):
                if end - start == 1:
                    raise ValueError(f"{table} {key}={start} exceeds {MAX_ROWS} rows")
                marker.touch()
        if marker.is_file():
            middle = (start + end) // 2
            pending[:0] = [(start, middle), (middle, end)]
        else:
            done.append(path)
    return done


def part_rows(paths):
    for path in paths:
        with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
            yield from csv.reader(stream)


def clean_basic(row, counts):
    oid, main_id, ra, dec, otype, redshift, bibcode = row
    if not main_id.strip():
        counts["no_main_id"] += 1
        return None
    if ra or dec:
        try:
            valid = 0 <= float(ra) < 360 and -90 <= float(dec) <= 90
        except ValueError:
            valid = False
        if not valid:
            # Unusable positions keep the object resolvable by name.
            counts["invalid_position"] += 1
            ra = dec = ""
    if redshift:
        try:
            finite = math.isfinite(float(redshift))
        except ValueError:
            finite = False
        if not finite:
            counts["invalid_redshift"] += 1
            redshift = ""
    return oid, main_id, ra, dec, otype, redshift, bibcode


@contextmanager
def assembled_csv(path):
    """Write gzip text with a fixed header, so reassembly yields identical bytes."""
    temporary = path.with_name(path.name + ".partial")
    try:
        with (
            open(temporary, "wb") as raw,
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped,
            io.TextIOWrapper(zipped, encoding="utf-8", newline="") as stream,
        ):
            yield csv.writer(stream)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_basic(paths, output):
    counts = {"no_main_id": 0, "invalid_position": 0, "invalid_redshift": 0}
    oids = array("q")
    with assembled_csv(output) as writer:
        writer.writerow(BASIC_COLUMNS)
        for row in part_rows(paths):
            row = clean_basic(row, counts)
            if row is not None:
                oids.append(int(row[0]))
                writer.writerow(row)
    oids = np.sort(np.frombuffer(oids, dtype=np.int64))
    if len(oids) and (np.diff(oids) == 0).any():
        raise ValueError("SIMBAD basic export repeats an oid")
    return oids, counts


def write_ident(paths, oids, output):
    counts = {"empty_id": 0, "unknown_oid": 0}
    written = 0

    def flush(rows, writer):
        refs = np.fromiter((int(row[0]) for row in rows), np.int64, len(rows))
        index = np.minimum(np.searchsorted(oids, refs), len(oids) - 1)
        known = oids[index] == refs
        counts["unknown_oid"] += int((~known).sum())
        writer.writerows(row for row, keep in zip(rows, known) if keep)
        return int(known.sum())

    with assembled_csv(output) as writer:
        writer.writerow(IDENT_COLUMNS)
        rows = []
        for row in part_rows(paths):
            if not row[1].strip():
                counts["empty_id"] += 1
                continue
            rows.append(row)
            if len(rows) == BATCH:
                written += flush(rows, writer)
                rows = []
        if rows:
            written += flush(rows, writer)
    return written, counts


def snapshot(tap):
    summary = scalar_row(
        tap,
        "SELECT COUNT(*) AS n, MAX(oid) AS hi, MAX(update_date) AS newest FROM basic",
    )
    idents = int(scalar_row(tap, "SELECT COUNT(*) AS n FROM ident")["n"])
    return int(summary["n"]), idents, int(summary["hi"]), summary["newest"]


def check_count(table, fetched, before, after):
    if fetched == before == after:
        return
    if before == after:
        raise ValueError(f"Fetched {fetched:,} {table} rows; the service reports {before:,}")
    print(
        f"Warning: {table} changed from {before:,} to {after:,} rows during the "
        f"export; fetched {fetched:,}",
        flush=True,
    )


def export(tap, output_dir):
    """Write basic.csv.gz and ident.csv.gz under output_dir; return the snapshot date."""
    parsed = urlsplit(tap)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("The SIMBAD TAP URL must use HTTPS")
    tap = tap.rstrip("/")

    objects, idents, hi, newest = snapshot(tap)
    print(
        f"SIMBAD at {parsed.hostname}: {objects:,} objects, {idents:,} identifiers, "
        f"updated through {newest}",
        flush=True,
    )
    basic_path, ident_path = output_dir / "basic.csv.gz", output_dir / "ident.csv.gz"
    record = output_dir / "snapshot.json"
    current = {"tap": tap, "newest": newest, "objects": objects, "identifiers": idents}
    try:
        if json.loads(record.read_text()) == current:
            print("Reusing the assembled export of this snapshot", flush=True)
            return newest, basic_path, ident_path
    except (OSError, ValueError):
        pass

    # Parts from another service or snapshot date are never mixed into this one.
    parts = output_dir / f"parts-{parsed.hostname}-{newest}"
    parts.mkdir(parents=True, exist_ok=True)
    basic_parts = export_table(
        tap, "basic", BASIC_COLUMNS, "oid", hi + 1, BASIC_STEP, parts
    )
    ident_parts = export_table(
        tap, "ident", IDENT_COLUMNS, "oidref", hi + 1, IDENT_STEP, parts
    )
    objects_after, idents_after, _, _ = snapshot(tap)

    print("Assembling basic.csv.gz", flush=True)
    oids, basic_counts = write_basic(basic_parts, basic_path)
    check_count(
        "basic", len(oids) + basic_counts["no_main_id"], objects, objects_after
    )
    print("Assembling ident.csv.gz", flush=True)
    written, ident_counts = write_ident(ident_parts, oids, ident_path)
    check_count("ident", written + sum(ident_counts.values()), idents, idents_after)

    print(f"Wrote {len(oids):,} objects to {basic_path}", flush=True)
    print(f"Wrote {written:,} identifiers to {ident_path}", flush=True)
    for name, count in {**basic_counts, **ident_counts}.items():
        if count:
            print(f"Dropped or blanked {count:,} rows: {name}", flush=True)
    record.write_text(json.dumps(current))
    return newest, basic_path, ident_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tap", default=CDS_TAP, help="SIMBAD TAP service or mirror")
    parser.add_argument("--output-dir", type=Path, default=Path("data/simbad"))
    args = parser.parse_args()
    try:
        newest, _, _ = export(args.tap, args.output_dir)
    except (OSError, HTTPException, ValueError, TapError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Snapshot updated through {newest}")


if __name__ == "__main__":
    main()
