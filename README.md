# SkyPortal Catalogs

Scripts for reproducing catalogs published to SkyPortal. Keep the upstream data
references and transformations alongside each importer so the posted regions can
be traced back to the publications.

## Setup

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

## 3MAXI and MAXI Transients

[The MAXI importer](spatial/maxi.py) prepares **766** Spatial Catalog regions.
It downloads the [HEASARC 3MAXI survey](https://heasarc.gsfc.nasa.gov/W3Browse/maxi/maxigsc7yr.html)
and keeps the 763 detections with a positive statistical radius. The other 144
survey rows have a blank or zero radius.

- The survey circles combine the statistical and systematic terms in
  quadrature on the survey's positional sigma scale. The systematic terms are
  0.03° for the high-latitude subset and 0.05° for the low-latitude subset,
  following the original papers' matching methods.
  [Kawamuro et al., §4.1](https://maxi.riken.jp/references/Kawamuro2018.pdf) ·
  [Hori et al., §4.1](https://maxi.riken.jp/references/Hori2018.pdf)
- The three later discoveries combine the published 0.10° systematic term
  with each 90% statistical semi-axis in quadrature, assuming an independent
  isotropic Gaussian systematic. The resulting 90% regions are approximate.
  [MAXI J1820+070](https://www.astronomerstelegram.org/?read=11399) ·
  [MAXI J1535−571](https://www.astronomerstelegram.org/?read=10699) ·
  [MAXI J0637−430](https://www.astronomerstelegram.org/?read=13256)

The CSV records both input error terms and the combined geometry. Positions
and axes are in degrees and position angles run east of north. Survey circles
use equal axes so that the stored SkyPortal footprint uses the combined radius
as its boundary.

```sh
python -m spatial.maxi prepare --output data/maxi.csv
```

To build from a saved HEASARC TAP VOTable, pass `--survey-votable PATH` to
`prepare`. It needs the columns `name`, `ra`, `dec`, `error_radius`,
`catalog`, and `catalog_source_number` in catalog and source-number order.

The current Fritz catalog is shared with the **MAXI** group, ID 1588.

## Fermi 4FGL-DR2

[The Fermi importer](spatial/fermi.py) reproduces the existing SkyPortal
subset of **3,637** sources. It keeps 95% localization ellipses with a
published semi-major axis under five arcminutes.
[Fermi LAT 10-year FITS catalog](https://fermi.gsfc.nasa.gov/ssc/data/access/lat/10yr_catalog/gll_psc_v27.fit) ·
[SkyPortal's Spatial Catalog recipe](https://github.com/skyportal/skyportal/blob/main/doc/spatial_catalog.md)

```sh
python -m spatial.fermi prepare --output data/4fgl-dr2.csv
```

Pass `--catalog-fits PATH` to prepare an existing copy of the FITS table offline.

## Import and verify

Set `SKYPORTAL_TOKEN` in the environment before calling SkyPortal. The token
needs **Upload data** and access to the destination group for uploads. Pass
the catalog module, CSV, base URL and group ID for your deployment.

```sh
python -m spatial.maxi verify --base-url https://fritz.science --input data/maxi.csv
python -m spatial.fermi verify --base-url https://fritz.science --input data/4fgl-dr2.csv
```

The Spatial Catalog API indexes footprints in the background. The importer
submits bounded batches and compares the stored geometry with the CSV.
For an interrupted import, wait for any pending server job to finish before
rerunning. The script can complete an existing catalog with identical entries
and stops if it finds conflicting geometry. Group selection applies when
creating a catalog.

```sh
python -m spatial.maxi upload --base-url https://fritz.science \
  --input data/maxi.csv --group-id 1588
```

## Galaxy catalog recipes

Download the full FITS tables from the [REGALADE releases](https://github.com/htranin/regalade#data-access)
and the [NASA/IPAC NED-LVS release page](https://ned.ipac.caltech.edu/NED::LVS/).
Use the uncompressed FITS files so the scripts can read each table in chunks.
The NED-LVS input must include the `Diam`, `Diam_ba`, and `Diam_pa` columns
introduced in the April 2026 release.

```sh
python -m galaxy.regalade --catalog-fits data/regalade.fits --output data/regalade.csv
python -m galaxy.ned_lvs --catalog-fits data/NEDLVS.fits --output data/ned-lvs.csv
```

Both recipes use the [original SkyPortal FITS mappings](https://github.com/skyportal/skyportal/blob/4eddea523f7bb46354a838c1cc4071c355c0e9ca/skyportal/handlers/api/galaxy.py).
REGALADE converts log stellar masses to solar masses and derives the axis ratio
from the two axes. NED-LVS prefers the redshift-independent distance and its
uncertainty when available. It halves the published diameter to get the
semi-major axis. Missing values become empty CSV fields. Both recipes preserve
negative redshifts and omit rows with invalid names, coordinates, distances,
or distance and redshift uncertainties.

From a SkyPortal checkout with [PR #7438](https://github.com/skyportal/skyportal/pull/7438)
applied, run its operator CLI with your instance's database configuration.
The import appends rows to the named catalog.

```sh
python -m tools.import_galaxies --catalog-name REGALADE --input /path/to/regalade.csv
python -m tools.import_galaxies --catalog-name NEDLVS --input /path/to/ned-lvs.csv
```

Pass `--group-id` for each group that should have access when creating a catalog.

## Download and upload over HTTPS

These commands require a SkyPortal deployment with the resumable catalog
upload API from [PR #7438](https://github.com/skyportal/skyportal/pull/7438) and
a `SKYPORTAL_TOKEN` with **System admin** access. Run them on your own machine.

```sh
python -m catalog_upload regalade --base-url https://skyportal.example.org
python -m catalog_upload ned-lvs --base-url https://skyportal.example.org
python -m catalog_upload simbad --base-url https://skyportal.example.org \
  --release 2026-11 --basic /path/to/basic.csv.gz --ident /path/to/ident.csv.gz
```

The two Galaxy commands download the full FITS catalog, prepare a compressed
Galaxy CSV, upload it in chunks, and wait for SkyPortal to report the result.
Pass `--catalog-fits` to reuse a local FITS file or choose a different HTTPS
source. The defaults are REGALADE v2 and NASA/IPAC's current NED-LVS release.
Pass `--catalog-name` to set the destination Galaxy catalog name, and
`--group-id` for each group to grant access when creating a catalog.

The SIMBAD command takes a matched pair of prepared `basic` and `ident` CSVs
from the same release. Both inputs can be local files or HTTPS URLs. The
command accepts plain CSV and gzip-compressed CSV.

Downloads and prepared files are cached under `data/uploads` by default.
Keep the same cache and rerun the same command to resume a partial upload or
check an import that is still loading. Use a fresh `--cache-dir` to fetch a
new NED-LVS release. Use an uncompressed FITS source for either Galaxy recipe.
