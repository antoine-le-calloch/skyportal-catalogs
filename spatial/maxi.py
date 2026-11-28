"""Prepare and import the 3MAXI and MAXI Transients Spatial Catalog."""

from io import BytesIO
from math import hypot
from urllib.parse import urlencode
from urllib.request import urlopen

from astropy.io.votable import parse_single_table
from numpy.ma import is_masked

from ._api import GEOMETRY, run_cli

CATALOG_NAME = "3MAXI and MAXI Transients"
SURVEY_TAP = "https://heasarc.gsfc.nasa.gov/xamin/vo/tap/sync"
SURVEY_REFERENCE = "https://heasarc.gsfc.nasa.gov/W3Browse/maxi/maxigsc7yr.html"
SURVEY_SYSTEMATICS = {
    "high": (0.03, "https://maxi.riken.jp/references/Kawamuro2018.pdf"),
    "low": (0.05, "https://maxi.riken.jp/references/Hori2018.pdf"),
}
TRANSIENTS = (
    # Name, J2000 RA and Dec, 90% statistical semi-axes, PA east of north, ATel.
    ("MAXI J1820+070", 275.112, 7.037, 0.47, 0.38, 28.0, 11399),
    ("MAXI J1535-571", 233.794, -57.179, 0.34, 0.34, 0.0, 10699),
    # The discovery telegram uses its 4–10 keV localization for the designation.
    ("MAXI J0637-430", 99.433, -43.054, 0.30, 0.30, 0.0, 13256),
)
CSV_FIELDS = (
    "name",
    *GEOMETRY,
    "confidence",
    "source",
    "statistical_amaj_deg",
    "statistical_amin_deg",
    "systematic_deg",
    "systematic_source",
)


def survey_table(snapshot):
    if snapshot is None:
        query = (
            "SELECT name, ra, dec, error_radius, catalog, catalog_source_number "
            "FROM maxigsc7yr ORDER BY catalog, catalog_source_number"
        )
        params = urlencode({"REQUEST": "doQuery", "LANG": "ADQL", "QUERY": query})
        with urlopen(f"{SURVEY_TAP}?{params}", timeout=60) as response:
            content = response.read()
    else:
        content = snapshot.read_bytes()

    table = parse_single_table(BytesIO(content)).to_table()
    if len(table) != 907 or str(table["error_radius"].unit) != "arcsec":
        raise ValueError("Unexpected HEASARC row count or error_radius unit")
    return table


def region(
    name, ra, dec, major, minor, angle, systematic, confidence, source, reference
):
    return {
        "name": name,
        "ra": ra,
        "dec": dec,
        "amaj": round(hypot(major, systematic), 9),
        "amin": round(hypot(minor, systematic), 9),
        "phi": angle,
        "confidence": confidence,
        "source": source,
        "statistical_amaj_deg": major,
        "statistical_amin_deg": minor,
        "systematic_deg": systematic,
        "systematic_source": reference,
    }


def prepared_rows(snapshot):
    rows = []
    for name, ra, dec, major, minor, angle, telegram in TRANSIENTS:
        reference = f"https://www.astronomerstelegram.org/?read={telegram}"
        rows.append(
            region(
                name,
                ra,
                dec,
                major,
                minor,
                angle,
                0.10,
                "90% Gaussian approximation",
                reference,
                reference,
            )
        )

    for item in survey_table(snapshot):
        arcseconds = item["error_radius"]
        if is_masked(arcseconds) or arcseconds <= 0:
            continue
        radius = round(float(arcseconds) / 3600, 7)
        systematic, reference = SURVEY_SYSTEMATICS[item["catalog"]]
        rows.append(
            region(
                str(item["name"]),
                float(item["ra"]),
                float(item["dec"]),
                radius,
                radius,
                0.0,
                systematic,
                "survey sigma",
                SURVEY_REFERENCE,
                reference,
            )
        )

    return rows


if __name__ == "__main__":
    run_cli(
        CATALOG_NAME,
        763 + len(TRANSIENTS),
        prepared_rows,
        CSV_FIELDS,
        "--survey-votable",
    )
