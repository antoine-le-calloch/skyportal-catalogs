"""Prepare the Fermi 4FGL-DR2 subset used by SkyPortal."""

from io import BytesIO
from math import isfinite
from urllib.request import urlopen

from astropy.io import fits

from ._api import GEOMETRY, run_cli

CATALOG_NAME = "4FGL-DR2"
CATALOG_URL = (
    "https://fermi.gsfc.nasa.gov/ssc/data/access/lat/10yr_catalog/gll_psc_v27.fit"
)
CSV_FIELDS = ("name", *GEOMETRY)
FITS_COLUMNS = (
    "RAJ2000",
    "DEJ2000",
    "Conf_95_SemiMajor",
    "Conf_95_SemiMinor",
    "Conf_95_PosAng",
)


def prepared_rows(snapshot):
    if snapshot is None:
        with urlopen(CATALOG_URL, timeout=60) as response:
            source = BytesIO(response.read())
    else:
        source = snapshot

    rows = []
    with fits.open(source, memmap=False) as hdus:
        for entry in hdus[1].data:
            if not entry["Conf_95_SemiMajor"] < 5 / 60:
                continue
            # Match the historical CSV's short decimal representations of FITS float32s.
            geometry = {
                key: float(str(entry[column]))
                for key, column in zip(GEOMETRY, FITS_COLUMNS)
            }
            if not all(isfinite(value) for value in geometry.values()):
                continue
            rows.append({"name": entry["Source_Name"].strip(), **geometry})
    return rows


if __name__ == "__main__":
    run_cli(CATALOG_NAME, 3637, prepared_rows, CSV_FIELDS, "--catalog-fits")
