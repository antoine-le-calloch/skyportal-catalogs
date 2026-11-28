"""Upload and verify prepared ellipse catalogs through the SkyPortal API."""

import argparse
import csv
import json
from math import isfinite
import os
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

API_PATH = "/api/spatial_catalog"
GEOMETRY = ("ra", "dec", "amaj", "amin", "phi")
BATCH_SIZE = 80


def entry_name(row):
    return row["name"].strip().replace(" ", "-")


def validate_rows(rows, expected_count):
    if len(rows) != expected_count:
        raise ValueError(f"Expected {expected_count} regions, found {len(rows)}")
    if len({entry_name(row) for row in rows}) != len(rows):
        raise ValueError("Duplicate SkyPortal entry names")
    for row in rows:
        ra, dec, major, minor, angle = (row[key] for key in GEOMETRY)
        if not (
            all(isfinite(row[key]) for key in GEOMETRY)
            and 0 <= ra < 360
            and -90 <= dec <= 90
            and 0 < minor <= major < 180
            and -180 <= angle <= 180
        ):
            raise ValueError(f"Invalid geometry for {row['name']}")


def read_csv(path, expected_count):
    with path.open(newline="", encoding="utf-8") as source:
        rows = [
            {"name": row["name"], **{key: float(row[key]) for key in GEOMETRY}}
            for row in csv.DictReader(source)
        ]
    validate_rows(rows, expected_count)
    return rows


class SkyPortal:
    def __init__(self, base_url, token, catalog_name):
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Supply an HTTPS SkyPortal base URL without credentials")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.catalog_name = catalog_name

    def request(self, path, payload=None):
        body = (
            None if payload is None else json.dumps(payload, allow_nan=False).encode()
        )
        request = Request(self.base_url + path, data=body)
        request.add_unredirected_header("Authorization", f"token {self.token}")
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
        except HTTPError as error:
            raise ValueError(
                f"SkyPortal HTTP {error.code}: {error.read(500).decode(errors='replace')}"
            ) from None
        if result.get("status") != "success":
            raise ValueError(f"SkyPortal: {result.get('message', 'unknown error')}")
        return result.get("data")

    def catalog(self):
        return next(
            (
                item
                for item in self.request(API_PATH)
                if item["catalog_name"] == self.catalog_name
            ),
            None,
        )

    def entry_names(self, catalog, rows):
        detail = self.request(f"{API_PATH}/{catalog['id']}")
        expected = {
            entry_name(row): {key: row[key] for key in GEOMETRY} for row in rows
        }
        for entry in detail["entries"]:
            name = entry["entry_name"]
            data = entry["data"]
            if name not in expected or any(
                data.get(key) != value for key, value in expected[name].items()
            ):
                raise ValueError(f"Existing entry differs from the input: {name}")
        return {entry["entry_name"] for entry in detail["entries"]}

    def wait_for_entries(self, catalog_id, count):
        deadline = monotonic() + 180
        while monotonic() < deadline:
            current = self.catalog()
            if current is None or current["id"] != catalog_id:
                raise ValueError("The catalog changed during import")
            if current["entries_count"] == count:
                return current
            if current["entries_count"] > count:
                raise ValueError("Unexpected additional entries during import")
            sleep(4)
        raise ValueError(
            f"Batch has not reached {count} entries; check SkyPortal before retrying"
        )


def upload(portal, rows, group_id):
    current = portal.catalog()
    existing = portal.entry_names(current, rows) if current else set()
    if current and len(existing) != current["entries_count"]:
        raise ValueError(
            "Catalog count changed during preflight; wait for any running import"
        )
    pending = [row for row in rows if entry_name(row) not in existing]
    count = len(existing)
    for start in range(0, len(pending), BATCH_SIZE):
        batch = pending[start : start + BATCH_SIZE]
        payload = {
            "catalog_name": portal.catalog_name,
            "catalog_data": {
                key: [row[key] for row in batch] for key in ("name", *GEOMETRY)
            },
        }
        if current is None:
            payload["group_ids"] = [group_id]
        catalog_id = portal.request(API_PATH, payload)["id"]
        if current and catalog_id != current["id"]:
            raise ValueError("The catalog changed during import")
        count += len(batch)
        current = portal.wait_for_entries(catalog_id, count)
        print(f"Catalog #{catalog_id}: {count}/{len(rows)} entries", flush=True)
        if count < len(rows):
            # Entry metadata can appear before the background worker commits its tiles.
            sleep(8)
    verify(portal, rows)


def verify(portal, rows):
    current = portal.catalog()
    if current is None:
        raise ValueError("The catalog is absent or inaccessible")
    entries = portal.entry_names(current, rows)
    if len(entries) != len(rows):
        raise ValueError(f"Expected {len(rows)} entries, found {len(entries)}")
    print(f"Verified {len(entries)} stored regions in catalog #{current['id']}")


def run_cli(catalog_name, expected_count, prepare_rows, csv_fields, snapshot_flag):
    parser = argparse.ArgumentParser(description=f"Prepare and import {catalog_name}")
    actions = parser.add_subparsers(dest="action", required=True)
    prepare = actions.add_parser(
        "prepare", help="Build a CSV without a SkyPortal token"
    )
    prepare.add_argument("--output", required=True, type=Path)
    prepare.add_argument(
        snapshot_flag, dest="snapshot", type=Path, help="Local upstream snapshot"
    )
    send = actions.add_parser(
        "upload", help="Create or complete the catalog via the API"
    )
    send.add_argument(
        "--group-id", required=True, type=int, help="Group for a new catalog"
    )
    check = actions.add_parser(
        "verify", help="Compare stored regions with the input CSV"
    )
    for command in (send, check):
        command.add_argument("--base-url", required=True)
        command.add_argument("--input", required=True, type=Path)

    args = parser.parse_args()
    try:
        if args.action == "prepare":
            rows = prepare_rows(args.snapshot)
            validate_rows(rows, expected_count)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, csv_fields)
                writer.writeheader()
                writer.writerows(rows)
            print(f"Wrote {len(rows)} regions to {args.output}")
            return

        token = os.environ.get("SKYPORTAL_TOKEN")
        if not token:
            parser.error("Set SKYPORTAL_TOKEN for authenticated API calls")
        rows = read_csv(args.input, expected_count)
        portal = SkyPortal(args.base_url, token, catalog_name)
        if args.action == "upload":
            if args.group_id <= 0:
                parser.error("--group-id must be a positive integer")
            upload(portal, rows, args.group_id)
        else:
            verify(portal, rows)
    except (OSError, URLError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
