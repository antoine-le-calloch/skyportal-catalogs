"""Prepare a Galaxy CSV from the NED Local Volume Sample FITS table."""

import numpy as np

from ._fits import names, numeric, run_cli


def map_chunk(rows):
    independent_dist = numeric(rows["ziDist"])
    use_independent = ~np.isnan(independent_dist) & (independent_dist != 0)
    dist = np.where(use_independent, independent_dist, numeric(rows["DistMpc"]))
    dist_unc = np.where(
        use_independent, numeric(rows["ziDist_unc"]), numeric(rows["DistMpc_unc"])
    )

    return {
        "name": names(rows["objname"]),
        "ra": numeric(rows["ra"]),
        "dec": numeric(rows["dec"]),
        "redshift": numeric(rows["z"]),
        "redshift_error": numeric(rows["z_unc"]),
        "distmpc": np.where(dist == 0, np.nan, dist),
        "distmpc_unc": np.where(dist == 0, np.nan, dist_unc),
        "mstar": numeric(rows["Mstar"]),
        "magk": numeric(rows["m_Ks"]),
        "mag_fuv": numeric(rows["m_FUV"]),
        "mag_nuv": numeric(rows["m_NUV"]),
        "mag_w1": numeric(rows["m_W1"]),
        "mag_w2": numeric(rows["m_W2"]),
        "mag_w3": numeric(rows["m_W3"]),
        "mag_w4": numeric(rows["m_W4"]),
        "sfr_w4": numeric(rows["SFR_W4"]),
        "a": numeric(rows["Diam"]) / 2,
        "b2a": numeric(rows["Diam_ba"]),
        "pa": numeric(rows["Diam_pa"]),
    }


if __name__ == "__main__":
    run_cli("NED-LVS", map_chunk)
