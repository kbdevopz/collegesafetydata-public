"""Independent recount of published campus crime counts and rates.

Imports nothing from the ETL pipeline.

Stage 1: Reads raw DOE SAS release zips directly according to the published
rules in etl/METHODOLOGY.md and compares every campus-year and nonzero count
cell against frontend/public/data/downloads/ (campus-years.csv and
counts-YYYY.csv).

Stage 2: Independently recomputes 3-year institution rates, NB-P / spread
intervals, national and peer rates, verdicts, and list positions/rank ranges
from the published downloads, metadata.json rateRules, and cited reference
lists, and compares them against frontend/public/data/rates/{y0}-{y1}-{code}.json.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
import zipfile
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyreadstat

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL",
    "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME",
    "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "PR",
    "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VI", "VA", "WA",
    "WV", "WI", "WY",
}

GEO_FILES = [
    ("oncampus", "On-campus"),
    ("residencehall", "Residence halls"),
    ("noncampus", "Non-campus"),
    ("publicproperty", "Public property"),
]

CATEGORY_OFFENSES = {
    "crime": [
        ("MURD", "Murder"),
        ("NEG_M", "Negligent Manslaughter"),
        ("RAPE", "Rape"),
        ("FONDL", "Fondling"),
        ("INCES", "Incest"),
        ("STATR", "Statutory Rape"),
        ("ROBBE", "Robbery"),
        ("AGG_A", "Aggravated Assault"),
        ("BURGLA", "Burglary"),
        ("VEHIC", "Motor Vehicle Theft"),
        ("ARSON", "Arson"),
    ],
    "vawa": [
        ("DOMEST", "Domestic Violence"),
        ("DATING", "Dating Violence"),
        ("STALK", "Stalking"),
    ],
    "arrest": [
        ("WEAPON", "Weapons Arrest"),
        ("DRUG", "Drug Arrest"),
        ("LIQUOR", "Liquor Arrest"),
    ],
    "discipline": [
        ("WEAPON", "Weapons Discipline"),
        ("DRUG", "Drug Discipline"),
        ("LIQUOR", "Liquor Discipline"),
    ],
}

OFFENSE_SLUG_TO_LABEL = {
    "murder": "Murder",
    "negligent_manslaughter": "Negligent Manslaughter",
    "rape": "Rape",
    "fondling": "Fondling",
    "incest": "Incest",
    "statutory_rape": "Statutory Rape",
    "robbery": "Robbery",
    "aggravated_assault": "Aggravated Assault",
    "burglary": "Burglary",
    "motor_vehicle_theft": "Motor Vehicle Theft",
    "arson": "Arson",
    "domestic_violence": "Domestic Violence",
    "dating_violence": "Dating Violence",
    "stalking": "Stalking",
    "weapons_arrest": "Weapons Arrest",
    "drug_arrest": "Drug Arrest",
    "liquor_arrest": "Liquor Arrest",
    "weapons_discipline": "Weapons Discipline",
    "drug_discipline": "Drug Discipline",
    "liquor_discipline": "Liquor Discipline",
}


# ---------------------------------------------------------------------------
# Pure-Python statistical helpers (no scipy dependency)
# ---------------------------------------------------------------------------

def round_half_up_float(val: float, decimals: int) -> float:
    q = Decimal(10) ** (-decimals)
    return float(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


def round_half_up_ratio(num: int, den: int, scale: int, decimals: int) -> float:
    q = Decimal(10) ** (-decimals)
    exact = (Decimal(num) * Decimal(scale)) / Decimal(den)
    return float(exact.quantize(q, rounding=ROUND_HALF_UP))


def norm_ppf(p: float) -> float:
    """Inverse standard normal CDF, refined with erfc to ~1e-15."""
    if not (0.0 < p < 1.0):
        raise ValueError(f"p must be in (0, 1), got {p}")
    # Acklam's rational approximation
    a = [
        -3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
        1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
        6.680131188771972e01, -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
        -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00,
    ]
    d = [
        7.784695709041462e-03, 3.224671290700398e-01,
        2.445134137142996e00, 3.754408661907416e00,
    ]
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        x = (((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / (
            ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
        )
    elif p <= phigh:
        q = p - 0.5
        r = q * q
        x = (((((a[0]*r + a[1])*r + a[2])*r + a[3])*r + a[4])*r + a[5]) * q / (
            (((((b[0]*r + b[1])*r + b[2])*r + b[3])*r + b[4])*r + 1.0)
        )
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        x = -(((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / (
            ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
        )
    # One Newton refinement
    err = 0.5 * math.erfc(-x / math.sqrt(2.0)) - p
    pdf = math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)
    return x - err / pdf


def _reg_gamma_p(a: float, x: float) -> float:
    """Regularized lower incomplete gamma P(a, x)."""
    if x <= 0.0:
        return 0.0
    lg = math.lgamma(a)
    if x < a + 1.0:
        # Series representation
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(500):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        return total * math.exp(-x + a * math.log(x) - lg)
    else:
        # Lentz's continued fraction for Q(a, x), then P = 1 - Q
        fpmin = 1e-300
        b = x + 1.0 - a
        c = 1.0 / fpmin
        d = 1.0 / b
        h = d
        for i in range(1, 500):
            an = -i * (i - a)
            b += 2.0
            d = an * d + b
            if abs(d) < fpmin:
                d = fpmin
            c = b + an / c
            if abs(c) < fpmin:
                c = fpmin
            d = 1.0 / d
            delta = d * c
            h *= delta
            if abs(delta - 1.0) < 1e-15:
                break
        q = math.exp(-x + a * math.log(x) - lg) * h
        return max(0.0, min(1.0, 1.0 - q))


def gamma_ppf(p: float, a: float) -> float:
    """Inverse gamma CDF (shape a > 0, scale 1), accurate to ~1e-12."""
    if not (0.0 < p < 1.0) or a <= 0.0:
        raise ValueError(f"Invalid gamma_ppf(p={p}, a={a})")
    # Initial guess
    if a > 1.0:
        # Wilson-Hilferty approximation
        z = norm_ppf(p)
        t = 1.0 - 1.0 / (9.0 * a) + z / (3.0 * math.sqrt(a))
        x = a * (t ** 3) if t > 0.0 else 1e-6 * a
    else:
        x = (p * math.gamma(a + 1.0)) ** (1.0 / a)
    x = max(x, 1e-15)

    # Bracket and refine with Newton-Raphson safeguarded by bisection
    lo, hi = 0.0, max(x * 2.0, a + 10.0 * math.sqrt(a) + 20.0)
    while _reg_gamma_p(a, hi) < p:
        lo = hi
        hi *= 2.0

    lg = math.lgamma(a)
    for _ in range(100):
        cdf = _reg_gamma_p(a, x)
        diff = cdf - p
        if abs(diff) < 1e-13:
            break
        if diff < 0.0:
            lo = max(lo, x)
        else:
            hi = min(hi, x)
        log_pdf = (a - 1.0) * math.log(x) - x - lg
        if log_pdf > -700.0:
            pdf = math.exp(log_pdf)
            step = diff / pdf
            x_new = x - step
            if lo < x_new < hi:
                x = x_new
            else:
                x = 0.5 * (lo + hi)
        else:
            x = 0.5 * (lo + hi)
        if hi - lo <= 1e-13 * max(1.0, x):
            break
    return x


# ---------------------------------------------------------------------------
# Stage 1: Raw DOE SAS zips -> campus-years.csv & counts-YYYY.csv
# ---------------------------------------------------------------------------

def release_suffix(release_year: int) -> str:
    years = [release_year - 3, release_year - 2, release_year - 1]
    return "".join(f"{y % 100:02d}" for y in years)


def release_calendar_years(release_year: int) -> list[int]:
    return [release_year - 3, release_year - 2, release_year - 1]


def parse_unitid(series: pd.Series, context: str) -> np.ndarray:
    if series.isna().any():
        bad = int(series.isna().sum())
        raise ValueError(f"{context}: {bad} rows have missing UNITID_P")
    vals = pd.to_numeric(series, errors="coerce")
    if vals.isna().any():
        raise ValueError(f"{context}: non-numeric UNITID_P values present")
    rounded = np.rint(vals.to_numpy(dtype=np.float64))
    if not np.allclose(vals.to_numpy(dtype=np.float64), rounded, atol=1e-6):
        raise ValueError(f"{context}: non-integer UNITID_P values present")
    ints = rounded.astype(np.int64)
    if (ints <= 0).any():
        raise ValueError(f"{context}: non-positive UNITID_P values present")
    return ints


def read_sas_from_zip(
    zf: zipfile.ZipFile, member_name: str, tmpdir: Path
) -> pd.DataFrame:
    lookup = {n.lower(): n for n in zf.namelist()}
    actual = lookup.get(member_name.lower())
    if actual is None:
        raise FileNotFoundError(f"{member_name} not found in {zf.filename}")
    extracted = Path(zf.extract(actual, tmpdir))
    df, _ = pyreadstat.read_sas7bdat(str(extracted))
    return df


def load_release(
    raw_dir: Path, release_year: int, target_years: set[int]
) -> tuple[
    dict[int, set[int]],
    dict[tuple[int, int, str, str], int],
    dict[tuple[int, int, str, str], int],
]:
    zpath = raw_dir / f"Crime{release_year}SAS.zip"
    if not zpath.exists():
        raise FileNotFoundError(f"Missing raw DOE zip: {zpath}")

    suffix = release_suffix(release_year)
    cal_years = [y for y in release_calendar_years(release_year) if y in target_years]
    reported: dict[int, set[int]] = {y: set() for y in cal_years}
    counts: dict[tuple[int, int, str, str], int] = {}
    rh_2022_fallback: dict[tuple[int, int, str, str], int] = {}

    if not cal_years:
        return reported, counts, rh_2022_fallback

    with zipfile.ZipFile(zpath, "r") as zf, tempfile.TemporaryDirectory() as td:
        tmpdir = Path(td)

        # Verify known defects in 212223 still exist
        if suffix == "212223":
            on_disc = read_sas_from_zip(
                zf, f"oncampusdiscipline{suffix}.sas7bdat", tmpdir
            )
            rh_disc = read_sas_from_zip(
                zf, f"residencehalldiscipline{suffix}.sas7bdat", tmpdir
            )
            defect_cols = ["WEAPON22", "DRUG22", "LIQUOR22", "WEAPON23", "DRUG23", "LIQUOR23"]
            merged = on_disc[["UNITID_P"] + defect_cols].merge(
                rh_disc[["UNITID_P"] + defect_cols],
                on="UNITID_P",
                suffixes=("_on", "_rh"),
            )
            for col in defect_cols:
                a = merged[f"{col}_on"]
                b = merged[f"{col}_rh"]
                if not ((a == b) | (a.isna() & b.isna())).all():
                    raise RuntimeError(
                        "Known defect check failed: residencehalldiscipline212223 "
                        f"no longer matches oncampusdiscipline212223 on {col}"
                    )

            rh_arr = read_sas_from_zip(
                zf, f"residencehallarrest{suffix}.sas7bdat", tmpdir
            )
            if "LIQUOR22" in {c.upper() for c in rh_arr.columns}:
                raise RuntimeError(
                    "Known defect check failed: residencehallarrest212223 "
                    "now has LIQUOR22 column"
                )

        for geo_slug, geo_label in GEO_FILES:
            for cat_slug, offenses in CATEGORY_OFFENSES.items():
                fname = f"{geo_slug}{cat_slug}{suffix}.sas7bdat"
                df = read_sas_from_zip(zf, fname, tmpdir)
                unitids = parse_unitid(df["UNITID_P"], f"{zpath.name}/{fname}")
                col_map = {c.upper(): c for c in df.columns}

                for y in cal_years:
                    yy = f"{y % 100:02d}"
                    if suffix == "212223" and geo_slug == "residencehall" and cat_slug == "discipline" and y in (2022, 2023):
                        continue

                    for prefix, off_label in offenses:
                        col_upper = f"{prefix}{yy}"
                        if (
                            suffix == "212223"
                            and geo_slug == "residencehall"
                            and cat_slug == "arrest"
                            and y == 2022
                            and prefix == "LIQUOR"
                        ):
                            continue

                        if col_upper not in col_map:
                            raise KeyError(
                                f"Expected column {col_upper} not found in {zpath.name}/{fname}"
                            )
                        series = df[col_map[col_upper]]
                        not_na = series.notna().to_numpy()
                        if not_na.any():
                            reported[y].update(unitids[not_na].tolist())
                            vals = series.to_numpy(dtype=np.float64)[not_na]
                            uids = unitids[not_na]
                            if (vals < 0).any():
                                raise ValueError(
                                    f"Negative count in {zpath.name}/{fname} {col_upper}"
                                )
                            rounded = np.rint(vals)
                            if not np.allclose(vals, rounded, atol=1e-6):
                                raise ValueError(
                                    f"Non-integer count in {zpath.name}/{fname} {col_upper}"
                                )
                            nz = rounded > 0
                            if nz.any():
                                nz_uids = uids[nz].tolist()
                                nz_vals = rounded[nz].astype(np.int64).tolist()
                                for u, v in zip(nz_uids, nz_vals):
                                    counts[(y, u, geo_label, off_label)] = v
                                    if (
                                        suffix == "202122"
                                        and y == 2022
                                        and geo_slug == "residencehall"
                                        and (
                                            cat_slug == "discipline"
                                            or (cat_slug == "arrest" and prefix == "LIQUOR")
                                        )
                                    ):
                                        rh_2022_fallback[(y, u, geo_label, off_label)] = v

    return reported, counts, rh_2022_fallback


def run_stage1(raw_dir: Path, data_dir: Path, years: list[int]) -> list[str]:
    """Stage 1: Raw DOE zips -> campus-years.csv & counts-YYYY.csv."""
    errors: list[str] = []
    target_years = set(years)

    available_releases = sorted(
        int(p.name[len("Crime") : len("Crime") + 4])
        for p in raw_dir.glob("Crime????SAS.zip")
    )
    needed_releases = [
        r for r in available_releases if set(release_calendar_years(r)) & target_years
    ]
    print(f"[Stage 1] Reading {len(needed_releases)} DOE release zips: {needed_releases}")

    per_release_reported: dict[int, dict[int, set[int]]] = {}
    per_release_counts: dict[int, dict[tuple[int, int, str, str], int]] = {}
    rh_2022_fallback: dict[tuple[int, int, str, str], int] = {}

    for r in needed_releases:
        rep, cnts, fb = load_release(raw_dir, r, target_years)
        per_release_reported[r] = rep
        per_release_counts[r] = cnts
        if fb:
            rh_2022_fallback.update(fb)

    chosen_release: dict[tuple[int, int], int] = {}
    recount_counts: dict[tuple[int, int, str, str], int] = {}

    for y in sorted(target_years):
        covering = sorted(
            [r for r in needed_releases if y in release_calendar_years(r)],
            reverse=True,
        )
        seen_u: set[int] = set()
        for r in covering:
            new_u = per_release_reported[r][y] - seen_u
            for u in new_u:
                chosen_release[(y, u)] = r
            seen_u |= new_u

        for r in covering:
            rel_cnts = per_release_counts[r]
            for (cy, u, geo, off), val in rel_cnts.items():
                if cy == y and chosen_release.get((y, u)) == r:
                    recount_counts[(y, u, geo, off)] = val

        if y == 2022:
            for (cy, u, geo, off), val in rh_2022_fallback.items():
                if cy == 2022 and chosen_release.get((2022, u)) == 2024:
                    recount_counts[(2022, u, geo, off)] = val

    dl_dir = data_dir / "downloads"
    cy_df = pd.read_csv(dl_dir / "campus-years.csv", dtype={"doe_release": str})
    pub_cy: dict[tuple[int, int], str] = {
        (int(row.year), int(row.unitid)): str(row.doe_release).zfill(6)
        for row in cy_df.itertuples(index=False)
    }
    rec_cy: dict[tuple[int, int], str] = {
        k: release_suffix(r) for k, r in chosen_release.items()
    }

    only_in_raw_cy = sorted(set(rec_cy) - set(pub_cy))
    only_in_pub_cy = sorted(set(pub_cy) - set(rec_cy))
    diff_rel_cy = sorted(
        (k, rec_cy[k], pub_cy[k])
        for k in (set(rec_cy) & set(pub_cy))
        if rec_cy[k] != pub_cy[k]
    )
    if only_in_raw_cy:
        errors.append(f"campus-years.csv missing {len(only_in_raw_cy)} rows (e.g. {only_in_raw_cy[:5]})")
    if only_in_pub_cy:
        errors.append(f"campus-years.csv has {len(only_in_pub_cy)} extra rows (e.g. {only_in_pub_cy[:5]})")
    if diff_rel_cy:
        errors.append(f"campus-years.csv has {len(diff_rel_cy)} doe_release mismatches (e.g. {diff_rel_cy[:5]})")

    total_pub_cells = 0
    for y in sorted(target_years):
        cdf = pd.read_csv(dl_dir / f"counts-{y}.csv")
        pub_y: dict[tuple[int, int, str, str], int] = {}
        for row in cdf.itertuples(index=False):
            key = (int(row.year), int(row.unitid), str(row.geo), str(row.offense))
            if key in pub_y:
                errors.append(f"counts-{y}.csv duplicate key {key}")
            pub_y[key] = int(row.count)
        total_pub_cells += len(pub_y)

        rec_y = {k: v for k, v in recount_counts.items() if k[0] == y}
        only_raw = sorted(set(rec_y) - set(pub_y))
        only_pub = sorted(set(pub_y) - set(rec_y))
        diff_val = sorted(
            (k, rec_y[k], pub_y[k])
            for k in (set(rec_y) & set(pub_y))
            if rec_y[k] != pub_y[k]
        )
        if only_raw:
            errors.append(f"counts-{y}.csv missing {len(only_raw)} cells (e.g. {only_raw[:5]})")
        if only_pub:
            errors.append(f"counts-{y}.csv has {len(only_pub)} extra cells (e.g. {only_pub[:5]})")
        if diff_val:
            errors.append(f"counts-{y}.csv has {len(diff_val)} count mismatches (e.g. {diff_val[:5]})")

    if not errors:
        print(
            f"[Stage 1] PASS: 0 differences across {len(pub_cy):,} campus-years "
            f"and {total_pub_cells:,} nonzero count cells ({min(years)}-{max(years)})."
        )
    else:
        print(f"[Stage 1] FAIL: {len(errors)} issue group(s):")
        for e in errors:
            print("  -", e)
    return errors


# ---------------------------------------------------------------------------
# Stage 2: Published downloads + reference lists -> Published rate files
# ---------------------------------------------------------------------------

def _nb_p_variance_window(mu: float, c: float, ramp_start: float, ramp_end: float, ramp_cap: float) -> float:
    """Window-total model variance V0(mu) for T=3 years."""
    m = mu / 3.0
    if m <= 0.0:
        return 0.0
    g = min(ramp_cap, max(1.0, m / ramp_start))
    return 3.0 * (m + c * g * (m ** 1.5))


def _compute_interval(
    n_by_year: list[int],
    fte_years: int,
    c: float,
    ramp_start: float,
    ramp_end: float,
    ramp_cap: float,
    ci_level: float,
) -> tuple[float, str, float, float]:
    """Return (phi, phi_from, lo_unrounded, hi_unrounded)."""
    N = sum(n_by_year)
    if N == 0:
        phi = 1.0
        phi_from = "model"
        alpha = 1.0 - ci_level
        hi = phi * gamma_ppf(1.0 - alpha / 2.0, 1.0) / fte_years * 10000.0
        return phi, phi_from, 0.0, hi

    m = N / 3.0
    g = min(ramp_cap, max(1.0, m / ramp_start))
    phi0 = 1.0 + c * g * math.sqrt(m)
    mean_y = N / 3.0
    s2 = sum((x - mean_y) ** 2 for x in n_by_year) / 2.0
    phi_years = 3.0 * s2 / N
    if phi_years > phi0:
        phi = phi_years
        phi_from = "years"
    else:
        phi = phi0
        phi_from = "model"

    alpha = 1.0 - ci_level
    eff = N / phi
    lo = phi * gamma_ppf(alpha / 2.0, eff) / fte_years * 10000.0
    hi = phi * gamma_ppf(1.0 - alpha / 2.0, eff + 1.0) / fte_years * 10000.0
    return phi, phi_from, lo, hi


def _verdict_against(lo: float, hi: float, ref_rate: float) -> str:
    if lo > ref_rate:
        return "above"
    if hi < ref_rate:
        return "below"
    return "nd"


def _find_shared_site_exclusions(
    cy_df: pd.DataFrame,
    counts_by_year: dict[int, pd.DataFrame],
    abroad_ids: set[int],
    linked_pairs: set[tuple[int, int]],
    overrides_df: pd.DataFrame,
    shared_near: dict[str, Any],
) -> tuple[dict[int, set[int]], dict[tuple[int, int], set[int]]]:
    """Per year, find guest/participant campuses excluded from their institution's rate.

    Returns:
      excluded_campuses[year]: set of unitids excluded from their own base_unitid's rate
      guest_campuses[(year, base_unitid)]: set of unitids where base_unitid is guest/participant
    """
    min_nz = int(shared_near["minNonzero"])
    match_num, match_den = int(shared_near["match"][0]), int(shared_near["match"][1])
    min_total = int(shared_near["minTotal"])

    excluded_campuses: dict[int, set[int]] = defaultdict(set)
    guest_campuses: dict[tuple[int, int], set[int]] = defaultdict(set)

    # Index overrides by year
    overrides_by_year: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for row in overrides_df.itertuples(index=False):
        for y in range(int(row.first_year), int(row.last_year) + 1):
            overrides_by_year[y].append((int(row.unitid), int(row.host_unitid)))

    for y, cy_y in cy_df.groupby("year"):
        y = int(y)
        cdf = counts_by_year[y]

        # Build campus metadata for this year
        unit_base: dict[int, int] = {}
        unit_state: dict[int, str] = {}
        counting_units: set[int] = set()
        counting_bases: set[int] = set()
        for row in cy_y.itertuples(index=False):
            u = int(row.unitid)
            b = int(row.base_unitid)
            st = "" if pd.isna(row.state) else str(row.state).strip()
            unit_base[u] = b
            unit_state[u] = st
            if bool(row.counts_in_rankings) and st != "" and u not in abroad_ids:
                counting_units.add(u)
                counting_bases.add(b)

        # Undirected edges between campuses of different base_unitid
        adj: dict[int, set[int]] = defaultdict(set)

        def add_edge(u1: int, u2: int) -> None:
            if u1 == u2:
                return
            b1 = unit_base.get(u1, u1 // 1000)
            b2 = unit_base.get(u2, u2 // 1000)
            if b1 == b2:
                return
            if (u1, u2) in linked_pairs or (u2, u1) in linked_pairs:
                return
            adj[u1].add(u2)
            adj[u2].add(u1)

        # 1. Identical copies (on-campus shadow blocks in counts-YYYY.csv)
        shadows = cdf[(cdf["geo"] == "On-campus") & (cdf["counted_under_unitid"].notna())]
        for u, h in zip(
            shadows["unitid"].astype(int).tolist(),
            shadows["counted_under_unitid"].astype(int).tolist(),
        ):
            add_edge(u, h)

        # 2. Overrides
        for u, h in overrides_by_year.get(y, []):
            if u in unit_base and h in unit_base:
                add_edge(u, h)

        # 3. Near-copies on On-campus counts among counting campuses
        on_df = cdf[(cdf["geo"] == "On-campus") & (cdf["counted_under_unitid"].isna())]
        on_vecs: dict[int, dict[str, int]] = defaultdict(dict)
        for u, off, cnt in zip(
            on_df["unitid"].astype(int).tolist(),
            on_df["offense"].astype(str).tolist(),
            on_df["count"].astype(int).tolist(),
        ):
            if u in counting_units:
                on_vecs[u][off] = cnt

        # Filter to candidates with >= min_nz nonzero cells and total >= min_total
        cands = [
            (u, vec, sum(vec.values()))
            for u, vec in on_vecs.items()
            if len(vec) >= min_nz and sum(vec.values()) >= min_total
        ]
        # Exact-equal across states
        by_exact: dict[tuple[tuple[str, int], ...], list[int]] = defaultdict(list)
        for u, vec, _ in cands:
            by_exact[tuple(sorted(vec.items()))].append(u)
        for us in by_exact.values():
            if len(us) > 1:
                for i in range(len(us)):
                    for j in range(i + 1, len(us)):
                        add_edge(us[i], us[j])

        # Same-state near-copies
        by_state: dict[str, list[tuple[int, dict[str, int], int]]] = defaultdict(list)
        for item in cands:
            st = unit_state.get(item[0], "")
            if st:
                by_state[st].append(item)
        for st, items in by_state.items():
            n_items = len(items)
            for i in range(n_items):
                u1, v1, t1 = items[i]
                b1 = unit_base[u1]
                for j in range(i + 1, n_items):
                    u2, v2, t2 = items[j]
                    if b1 == unit_base[u2]:
                        continue
                    smaller = v1 if t1 <= t2 else v2
                    other = v2 if t1 <= t2 else v1
                    matches = sum(1 for k, val in smaller.items() if other.get(k) == val)
                    if matches * match_den >= len(smaller) * match_num:
                        add_edge(u1, u2)

        # Connected components
        visited: set[int] = set()
        for start in list(adj.keys()):
            if start in visited:
                continue
            comp: set[int] = set()
            stack = [start]
            while stack:
                cur = stack.pop()
                if cur in visited:
                    continue
                visited.add(cur)
                comp.add(cur)
                for nxt in adj[cur]:
                    if nxt not in visited:
                        stack.append(nxt)

            # Parties: institutions with at least one counting campus anywhere that year
            parties = {unit_base[u] for u in comp if u in unit_base and unit_base[u] in counting_bases}
            if len(parties) < 2:
                continue

            main_parties = {
                unit_base[u]
                for u in comp
                if u in unit_base and (u % 1000 == 1) and unit_base[u] in parties
            }
            if len(main_parties) == 1:
                owner = next(iter(main_parties))
                for u in comp:
                    b = unit_base.get(u)
                    if b is not None and b != owner and b in parties:
                        excluded_campuses[y].add(u)
                        guest_campuses[(y, b)].add(u)
            elif len(main_parties) == 0:
                for u in comp:
                    b = unit_base.get(u)
                    if b is not None and b in parties:
                        excluded_campuses[y].add(u)
                        guest_campuses[(y, b)].add(u)
            # >= 2 main parties: handled by institution_rate_rule (shared_pooled / shared_campus)

    return excluded_campuses, guest_campuses


def _lookup_shared_enrollment(
    enroll_rows: dict[int, list[tuple[int, int, int]]],
    unitid: int,
    year: int,
    max_gap: int,
) -> int | None:
    """Lookup shared-site student figure for (unitid, year) per rule 5."""
    rows = enroll_rows.get(unitid)
    if not rows:
        return None
    # Own year first
    own = [s for fy, ly, s in rows if fy <= year <= ly]
    if own:
        return max(own)
    # Within max_gap years: largest students; tie nearer, then earlier
    cands = []
    for fy, ly, s in rows:
        # Distance from year to [fy, ly]
        if year < fy:
            gap = fy - year
            rep_y = fy
        elif year > ly:
            gap = year - ly
            rep_y = ly
        else:
            gap = 0
            rep_y = year
        if gap <= max_gap:
            cands.append((s, -gap, -rep_y))
    if not cands:
        return None
    cands.sort(reverse=True)
    return cands[0][0]


def run_stage2(data_dir: Path, ref_dir: Path, meta: dict[str, Any]) -> list[str]:
    """Stage 2: Published downloads + reference lists -> Published rate files."""
    errors: list[str] = []
    dl_dir = data_dir / "downloads"
    rates_dir = data_dir / "rates"
    rr = meta["rateRules"]

    years = [int(y) for y in meta["years"]]
    cy_df = pd.read_csv(dl_dir / "campus-years.csv")
    counts_by_year: dict[int, pd.DataFrame] = {
        y: pd.read_csv(dl_dir / f"counts-{y}.csv") for y in years
    }

    abroad_ids = set(pd.read_csv(ref_dir / "campuses_abroad.csv")["unitid"].astype(int).tolist())
    overrides_df = pd.read_csv(ref_dir / "shared_campus_overrides.csv")
    id_changes_df = pd.read_csv(ref_dir / "campus_id_changes.csv")
    linked_pairs: set[tuple[int, int]] = set()
    for row in id_changes_df.itertuples(index=False):
        if str(row.decision).strip().lower() == "link":
            linked_pairs.add((int(row.old_unitid), int(row.new_unitid)))

    enroll_df = pd.read_csv(ref_dir / "shared_site_enrollment.csv")
    enroll_rows: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for row in enroll_df.itertuples(index=False):
        enroll_rows[int(row.unitid)].append((int(row.first_year), int(row.last_year), int(row.students)))

    excluded_campuses, guest_campuses = _find_shared_site_exclusions(
        cy_df, counts_by_year, abroad_ids, linked_pairs, overrides_df, rr["sharedNear"]
    )

    # Load published unusual-year flags for list placement check
    flags_raw = json.loads((rates_dir / "flags.json").read_text(encoding="utf-8"))
    flag_list = flags_raw["flags"] if isinstance(flags_raw, dict) and "flags" in flags_raw else flags_raw
    oncampus_flags: dict[tuple[int, int], set[str]] = defaultdict(set)
    for fl in flag_list:
        if fl.get("geo") == "On-campus":
            oncampus_flags[(int(fl["id"]), int(fl["year"]))].add(str(fl["offense"]))

    # Precompute per (base_unitid, year) institution properties from campus-years.csv
    inst_year_info: dict[tuple[int, int], dict[str, Any]] = {}
    campus_to_base: dict[tuple[int, int], int] = {}
    campus_medical: set[tuple[int, int]] = set()
    counting_us_campuses: set[tuple[int, int]] = set()

    # For link campus determination, we need total non-shadow non-RH incidents per campus-year
    campus_total_inc: dict[tuple[int, int], int] = defaultdict(int)
    for y, cdf in counts_by_year.items():
        sub = cdf[(cdf["geo"] != "Residence halls") & (cdf["counted_under_unitid"].isna())]
        for u, cnt in zip(sub["unitid"].astype(int).tolist(), sub["count"].astype(int).tolist()):
            campus_total_inc[(y, u)] += cnt

    for y, cy_y in cy_df.groupby("year"):
        y = int(y)
        by_base: dict[int, list[Any]] = defaultdict(list)
        for row in cy_y.itertuples(index=False):
            u = int(row.unitid)
            b = int(row.base_unitid)
            st = "" if pd.isna(row.state) else str(row.state).strip()
            campus_to_base[(y, u)] = b
            if bool(row.medical_center_campus):
                campus_medical.add((y, u))
            if bool(row.counts_in_rankings) and st != "" and u not in abroad_ids:
                counting_us_campuses.add((y, u))
                by_base[b].append(row)

        for b, rows in by_base.items():
            # Link campus: main campus if counting, else highest total inc, tie lowest unitid
            mains = [r for r in rows if int(r.unitid) % 1000 == 1]
            if mains:
                link = mains[0]
            else:
                link = min(rows, key=lambda r: (-campus_total_inc[(y, int(r.unitid))], int(r.unitid)))

            r0 = rows[0]
            fte = None if pd.isna(r0.institution_rate_fte) else int(round(float(r0.institution_rate_fte)))
            rule = "" if pd.isna(r0.institution_rate_rule) else str(r0.institution_rate_rule).strip()
            unc = False if pd.isna(r0.institution_oncampus_fte_uncertain) else bool(r0.institution_oncampus_fte_uncertain)
            p_prop = None if pd.isna(r0.institution_oncampus_fte_proportional) else int(round(float(r0.institution_oncampus_fte_proportional)))
            p_ptf = None if pd.isna(r0.institution_oncampus_fte_part_time_first) else int(round(float(r0.institution_oncampus_fte_part_time_first)))
            if p_prop is not None and p_ptf is not None:
                smaller_own = min(p_prop, p_ptf)
            else:
                smaller_own = None

            inst_year_info[(b, y)] = {
                "link_unitid": int(link.unitid),
                "link_state": "" if pd.isna(link.state) else str(link.state).strip(),
                "fte": fte,
                "rule": rule,
                "uncertain": unc,
                "smaller_own": smaller_own,
            }

    # Aggregate counts per (base_unitid, year, geo, offense_label)
    # Excluding: abroad, non-counting, shadow blocks, and guest/participant shared-site campuses
    inst_counts: dict[tuple[int, int, str, str], int] = defaultdict(int)
    inst_med_on: dict[tuple[int, int, str], int] = defaultdict(int)
    inst_med_rh: dict[tuple[int, int, str], int] = defaultdict(int)

    for y, cdf in counts_by_year.items():
        excl_y = excluded_campuses.get(y, set())
        sub = cdf[cdf["counted_under_unitid"].isna()]
        for u, geo, off, cnt in zip(
            sub["unitid"].astype(int).tolist(),
            sub["geo"].astype(str).tolist(),
            sub["offense"].astype(str).tolist(),
            sub["count"].astype(int).tolist(),
        ):
            if (y, u) not in counting_us_campuses:
                continue
            b = campus_to_base[(y, u)]
            if u in excl_y:
                continue
            inst_counts[(b, y, geo, off)] += cnt
            if (y, u) in campus_medical:
                if geo == "On-campus":
                    inst_med_on[(b, y, off)] += cnt
                elif geo == "Residence halls":
                    inst_med_rh[(b, y, off)] += cnt

    codes_map: dict[str, list[str]] = rr["codes"]
    windows: list[list[int]] = rr["windows"]
    min_fte = int(rr["minFte"])
    ci_level = float(rr["ciLevel"])
    disp = rr["dispersion"]
    ramp_start = float(disp["ramp"]["start"])
    ramp_end = float(disp["ramp"]["end"])
    ramp_cap = float(disp["ramp"]["cap"])
    med_num, med_den = int(rr["medicalShare"][0]), int(rr["medicalShare"][1])
    ss_num, ss_den = int(rr["sharedSiteShare"][0]), int(rr["sharedSiteShare"][1])
    ss_gap = int(rr["sharedSiteFigureYears"])
    list_codes = set(rr["lists"]["codes"])
    list_min_exp = int(rr["lists"]["minExpected"])
    list_alpha = float(rr["lists"]["alpha"])

    files_checked = 0
    entries_checked = 0

    for y0, y2 in windows:
        win_years = [y0, y0 + 1, y2]
        for code, slug_list in codes_map.items():
            off_labels = [OFFENSE_SLUG_TO_LABEL[s] for s in slug_list]
            rpath = rates_dir / f"{y0}-{y2}-{code}.json"
            pub = json.loads(rpath.read_text(encoding="utf-8"))
            files_checked += 1

            c_val = float(disp["c"][code])
            pub_entries = {int(e["id"]): e for e in pub["entries"]}

            # Identify rated institutions independently
            rated_ids: set[int] = set()
            all_bases_in_y2 = {b for (b, y) in inst_year_info if y == y2}
            for b in all_bases_in_y2:
                if not all((b, y) in inst_year_info for y in win_years):
                    continue
                if inst_year_info[(b, y2)]["link_state"] not in US_STATES:
                    continue
                ok = True
                for y in win_years:
                    info = inst_year_info[(b, y)]
                    if info["fte"] is None or info["fte"] < min_fte or info["rule"] != "":
                        ok = False
                        break
                if ok:
                    rated_ids.add(b)

            missing_rated = sorted(rated_ids - set(pub_entries))
            extra_rated = sorted(set(pub_entries) - rated_ids)
            if missing_rated:
                errors.append(f"{rpath.name}: missing {len(missing_rated)} rated institutions (e.g. {missing_rated[:5]})")
            if extra_rated:
                errors.append(f"{rpath.name}: extra {len(extra_rated)} rated institutions (e.g. {extra_rated[:5]})")

            # Compute per-institution quantities
            recomputed: dict[int, dict[str, Any]] = {}
            for b in sorted(rated_ids & set(pub_entries)):
                n_by_year = [
                    sum(inst_counts[(b, y, "On-campus", off)] for off in off_labels)
                    for y in win_years
                ]
                N = sum(n_by_year)
                n_nc = sum(
                    inst_counts[(b, y, "Non-campus", off)]
                    for y in win_years for off in off_labels
                )
                n_pp = sum(
                    inst_counts[(b, y, "Public property", off)]
                    for y in win_years for off in off_labels
                )
                F = sum(inst_year_info[(b, y)]["fte"] for y in win_years)
                med = sum(
                    inst_med_on[(b, y, off)] - inst_med_rh[(b, y, off)]
                    for y in win_years for off in off_labels
                )

                # Determine why (shared -> online -> medical_campus)
                guest_pairs = [
                    (y, u) for y in win_years for u in sorted(guest_campuses.get((y, b), set()))
                ]
                why: str | None = None
                if guest_pairs:
                    figs = [_lookup_shared_enrollment(enroll_rows, u, y, ss_gap) for y, u in guest_pairs]
                    exempt = all(f is not None for f in figs) and (sum(figs) * ss_den <= F * ss_num)
                    if not exempt:
                        why = "shared"
                if why is None and any(inst_year_info[(b, y)]["uncertain"] for y in win_years):
                    why = "online"
                if why is None and N > 0 and med * med_den >= N * med_num:
                    why = "medical_campus"

                rate_r = round_half_up_ratio(N, F, 10000, 2)
                phi, phi_from, lo_u, hi_u = _compute_interval(
                    n_by_year, F, c_val, ramp_start, ramp_end, ramp_cap, ci_level
                )

                recomputed[b] = {
                    "n": N,
                    "nByYear": n_by_year,
                    "nNoncampus": n_nc,
                    "nPublic": n_pp,
                    "fteYears": F,
                    "rate": rate_r,
                    "phi": round(phi, 6),
                    "phiFrom": phi_from,
                    "lo_u": lo_u,
                    "hi_u": hi_u,
                    "lo": round_half_up_float(lo_u, 2),
                    "hi": round_half_up_float(hi_u, 2),
                    "lo4": round_half_up_float(lo_u, 4),
                    "hi4": round_half_up_float(hi_u, 4),
                    "why": why,
                    "peerType": pub_entries[b]["peerType"],
                    "name": pub_entries[b]["name"],
                }

            # National rate (excluding why == 'online')
            natl_n = sum(r["n"] for r in recomputed.values() if r["why"] != "online")
            natl_f = sum(r["fteYears"] for r in recomputed.values() if r["why"] != "online")
            natl_u = natl_n / natl_f * 10000.0
            natl_2 = round_half_up_ratio(natl_n, natl_f, 10000, 2)
            natl_4 = round_half_up_ratio(natl_n, natl_f, 10000, 4)

            if natl_n != pub["natlN"] or natl_f != pub["natlF"] or natl_2 != pub["natl"] or natl_4 != pub["natl4"]:
                errors.append(
                    f"{rpath.name}: national mismatch rec=({natl_n},{natl_f},{natl_2},{natl_4}) "
                    f"pub=({pub['natlN']},{pub['natlF']},{pub['natl']},{pub['natl4']})"
                )

            # Peer rates (excluding why == 'online')
            peer_u: dict[str, float] = {}
            for ptype, pinfo in pub["peer"].items():
                pn = sum(r["n"] for r in recomputed.values() if r["why"] != "online" and r["peerType"] == ptype)
                pf = sum(r["fteYears"] for r in recomputed.values() if r["why"] != "online" and r["peerType"] == ptype)
                if pf > 0:
                    peer_u[ptype] = pn / pf * 10000.0
                    p2 = round_half_up_ratio(pn, pf, 10000, 2)
                    p4 = round_half_up_ratio(pn, pf, 10000, 4)
                    if pn != pinfo["n"] or pf != pinfo["fteYears"] or p2 != pinfo["rate"] or p4 != pinfo["rate4"]:
                        errors.append(
                            f"{rpath.name}: peer[{ptype}] mismatch rec=({pn},{pf},{p2},{p4}) "
                            f"pub=({pinfo['n']},{pinfo['fteYears']},{pinfo['rate']},{pinfo['rate4']})"
                        )

            # Compare per-entry fields
            for b, rec in recomputed.items():
                pe = pub_entries[b]
                entries_checked += 1
                E_val = round_half_up_float(natl_n / natl_f * rec["fteYears"], 1)
                checks = [
                    ("n", rec["n"], pe["n"]),
                    ("nNoncampus", rec["nNoncampus"], pe["nNoncampus"]),
                    ("nPublic", rec["nPublic"], pe["nPublic"]),
                    ("fteYears", rec["fteYears"], pe["fteYears"]),
                    ("rate", rec["rate"], pe["rate"]),
                    ("phi", rec["phi"], pe["phi"]),
                    ("phiFrom", rec["phiFrom"], pe["phiFrom"]),
                    ("lo", rec["lo"], pe["lo"]),
                    ("hi", rec["hi"], pe["hi"]),
                    ("lo4", rec["lo4"], pe["lo4"]),
                    ("hi4", rec["hi4"], pe["hi4"]),
                    ("E", E_val, pe["E"]),
                    ("why", rec["why"], pe.get("why")),
                ]
                for field, rv, pv in checks:
                    if rv != pv:
                        errors.append(f"{rpath.name} id={b} {field}: rec={rv!r} pub={pv!r}")
                        break

                # Verdict check (for non-online/non-shared, exact direct check; shared -> withheld)
                if rec["why"] == "shared":
                    if pe["verdict"] != "withheld" or pe["peerVerdict"] != "withheld":
                        errors.append(f"{rpath.name} id={b}: expected withheld verdict")
                elif rec["why"] != "online":
                    v = _verdict_against(rec["lo_u"], rec["hi_u"], natl_u)
                    if v != pe["verdict"]:
                        errors.append(f"{rpath.name} id={b} verdict: rec={v} pub={pe['verdict']}")
                    if rec["peerType"] in peer_u:
                        pv = _verdict_against(rec["lo_u"], rec["hi_u"], peer_u[rec["peerType"]])
                        if pv != pe["peerVerdict"]:
                            errors.append(f"{rpath.name} id={b} peerVerdict: rec={pv} pub={pe['peerVerdict']}")

            # List placement, positions, and rank ranges for list codes
            if code in list_codes:
                code_slugs = set(slug_list)
                placed_ids = []
                for b, rec in recomputed.items():
                    if rec["why"] is not None:
                        continue
                    if natl_n * rec["fteYears"] < list_min_exp * natl_f:
                        continue
                    has_flag = any(
                        bool(oncampus_flags.get((b, y), set()) & code_slugs)
                        for y in win_years
                    )
                    if has_flag:
                        continue
                    placed_ids.append(b)

                pub_placed = [int(e["id"]) for e in pub["entries"] if e.get("listed")]
                if set(placed_ids) != set(pub_placed):
                    errors.append(
                        f"{rpath.name}: list membership mismatch "
                        f"(rec={len(placed_ids)} pub={len(pub_placed)})"
                    )
                else:
                    n_list = len(placed_ids)
                    zc = norm_ppf(1.0 - list_alpha / (2.0 * (n_list - 1)))
                    # Precompute N, F, s2 for each placed member
                    N_arr = np.array([recomputed[b]["n"] for b in placed_ids], dtype=np.float64)
                    F_arr = np.array([recomputed[b]["fteYears"] for b in placed_ids], dtype=np.float64)
                    S2_arr = np.array(
                        [
                            sum((x - recomputed[b]["n"] / 3.0) ** 2 for x in recomputed[b]["nByYear"]) / 2.0
                            for b in placed_ids
                        ],
                        dtype=np.float64,
                    )
                    rates_arr = N_arr / F_arr

                    for idx_i, b_i in enumerate(placed_ids):
                        pe = pub_entries[b_i]
                        # Exact point position: 1 + count with strictly higher rate (N_j * F_i > N_i * F_j)
                        ni, fi = recomputed[b_i]["n"], recomputed[b_i]["fteYears"]
                        pos = 1 + sum(
                            1 for b_j in placed_ids
                            if recomputed[b_j]["n"] * fi > ni * recomputed[b_j]["fteYears"]
                        )
                        # Pairwise z tests
                        r_common = (N_arr[idx_i] + N_arr) / (F_arr[idx_i] + F_arr)
                        mu_i = r_common * F_arr[idx_i]
                        mu_j = r_common * F_arr
                        v0_i = np.array([_nb_p_variance_window(float(m), c_val, ramp_start, ramp_end, ramp_cap) for m in mu_i])
                        v0_j = np.array([_nb_p_variance_window(float(m), c_val, ramp_start, ramp_end, ramp_cap) for m in mu_j])
                        v_i = np.maximum(v0_i, 3.0 * S2_arr[idx_i])
                        v_j = np.maximum(v0_j, 3.0 * S2_arr)
                        denom = np.sqrt(v_i / (F_arr[idx_i] ** 2) + v_j / (F_arr ** 2))
                        with np.errstate(divide="ignore", invalid="ignore"):
                            z_ij = np.where(denom > 0, (rates_arr[idx_i] - rates_arr) / denom, 0.0)
                        z_ij[idx_i] = 0.0
                        above_cnt = int(np.sum(-z_ij > zc))
                        below_cnt = int(np.sum(z_ij > zc))
                        rank_lo = min(pos, 1 + above_cnt)
                        rank_hi = max(pos, n_list - below_cnt)
                        if pos != pe["position"] or rank_lo != pe["rankLo"] or rank_hi != pe["rankHi"]:
                            errors.append(
                                f"{rpath.name} id={b_i} rank: rec=({pos},{rank_lo},{rank_hi}) "
                                f"pub=({pe['position']},{pe['rankLo']},{pe['rankHi']})"
                            )

    if not errors:
        print(
            f"[Stage 2] PASS: 0 differences across {files_checked} rate window files "
            f"and {entries_checked:,} institution-window-code entries."
        )
    else:
        print(f"[Stage 2] FAIL: {len(errors)} issue(s) (showing first 20):")
        for e in errors[:20]:
            print("  -", e)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Independent recount of raw DOE counts (Stage 1) and published rates (Stage 2)."
    )
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data" / "raw",
        help="Directory containing CrimeYYYYSAS.zip files",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "frontend" / "public" / "data",
        help="Directory containing published site data (metadata.json, downloads/, rates/)",
    )
    parser.add_argument(
        "--ref-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "reference",
        help="Directory containing cited reference CSVs",
    )
    parser.add_argument(
        "--stage",
        choices=["all", "1", "2"],
        default="all",
        help="Which stage(s) to run (default: all)",
    )
    args = parser.parse_args()

    meta = json.loads((args.data_dir / "metadata.json").read_text(encoding="utf-8"))
    years = [int(y) for y in meta["years"]]

    errors: list[str] = []
    if args.stage in ("all", "1"):
        errors.extend(run_stage1(args.raw_dir, args.data_dir, years))
    if args.stage in ("all", "2"):
        errors.extend(run_stage2(args.data_dir, args.ref_dir, meta))

    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
