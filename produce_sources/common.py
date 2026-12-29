"""HTTP, validation and canonical CSV publishing for produce sources.

Extractors remain importable without fetching data. Source dates, dimensions and
units are retained; revisions replace the same observation key, never the history.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from extractors.utils import get_datasets_dir, save_dataset

LOGGER = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


class _RedactQueryKeys(logging.Filter):
    def filter(self, record):
        # urllib3 retry messages include the requested URL before get() can
        # sanitize a final exception. Census keys must stay out of those logs.
        record.msg=re.sub(r'(?i)([?&](?:key|api_key|apikey|token)=)[^&\s\'\"]+',r'\1[REDACTED]',record.getMessage())
        record.args=()
        return True


logging.getLogger('urllib3.connectionpool').addFilter(_RedactQueryKeys())


def session() -> requests.Session:
    result = requests.Session()
    result.headers.update({"User-Agent": "agricultural-market-research", "Accept": "*/*"})
    # POST is used only for the idempotent BLS timeseries query.
    retry = Retry(total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504], allowed_methods=['GET','POST'])
    result.mount("https://", HTTPAdapter(max_retries=retry))
    return result


def get(url: str, *, params=None, auth=None, timeout=90) -> requests.Response:
    """Raise a sanitized error: request URLs may contain environment API keys."""
    try:
        response = session().get(url, params=params, auth=auth, timeout=timeout)
    except requests.RequestException as exc:
        raise RuntimeError(f"Source unavailable at {url.split('?')[0]} ({type(exc).__name__})") from None
    if not response.ok:
        raise RuntimeError(f"Source returned HTTP {response.status_code} at {url.split('?')[0]}")
    return response


def post_json(url, body, timeout=90):
    try:
        response = session().post(url, json=body, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f'Source query failed at {url.split("?")[0]} ({type(exc).__name__})') from None


def publish(df: pd.DataFrame, stem: str, *, keys: list[str], numeric: list[str],
            merge: bool = True, source: str = "", note: str = "",
            allow_future: bool = False, status: str = 'available',
            retain_unpriced: bool = False) -> pd.DataFrame:
    """Validate and save a panel without erasing observations outside the pull.

    Keys must identify observations, including all quoted specifications. Values
    and publication/retrieval timestamps must not form part of revision keys.
    """
    if df.empty:
        raise ValueError(f"{stem}: empty source; refusing to overwrite history")
    df = df.copy()
    missing = set(["DATE", *keys, *numeric]) - set(df.columns)
    if missing:
        raise ValueError(f"{stem}: missing columns {sorted(missing)}")
    df["DATE"] = pd.to_datetime(df["DATE"], errors="coerce").dt.strftime("%Y-%m-%d")
    if df["DATE"].isna().any():
        raise ValueError(f"{stem}: unparseable observation dates")
    if not allow_future and (df["DATE"] > datetime.now(timezone.utc).strftime("%Y-%m-%d")).any():
        raise ValueError(f"{stem}: future actual observations; check source periods")
    for column in numeric:
        df[column] = pd.to_numeric(df[column], errors="coerce")
    if not df[numeric].notna().any(axis=None):
        raise ValueError(f"{stem}: no numeric observations")
    if not retain_unpriced:
        df = df[df[numeric].notna().any(axis=1)].copy()
    df["RETRIEVED_AT"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if source and "SOURCE" not in df:
        df["SOURCE"] = source
    path = get_datasets_dir() / f"{stem}.csv"
    if merge and path.exists():
        old = pd.read_csv(path, dtype={key: str for key in keys if key != "DATE"})
        if set(keys) - set(old.columns):
            raise ValueError(f"{stem}: existing history has incompatible observation keys")
        # Stable key types avoid string/integer splits across CSV round trips.
        for key in keys:
            if key != "DATE":
                old[key] = old[key].fillna("").astype(str)
                df[key] = df[key].fillna("").astype(str)
        df = pd.concat([old, df], ignore_index=True)
    for key in keys:
        if key != "DATE":
            df[key] = df[key].fillna("").astype(str)
    df = df.drop_duplicates(keys, keep="last").sort_values(keys, kind="stable").reset_index(drop=True)
    save_dataset(df, f"{stem}.csv", index=False)
    LOGGER.info("%s: %d rows, %s to %s", stem, len(df), df.DATE.min(), df.DATE.max())
    status = pd.DataFrame([{"DATASET": stem, "STATUS": status, "ROWS": len(df),
                            "FIRST_DATE": df.DATE.min(), "LAST_DATE": df.DATE.max(),
                            "CHECKED_AT": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "SOURCE": source, "NOTE": note}])
    save_dataset(status, f"{stem}_STATUS.csv", index=False)
    return df


def numeric(value) -> float | None:
    """Parse report-formatted numbers, preserving missing versus zero."""
    if value is None or pd.isna(value):
        return None
    text = str(value).strip().replace(",", "").replace("$", "").replace("%", "")
    if text in ("", "-", "--", "N/A", "NA", "nan", "None", "(D)", "(NA)"):
        return None
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        return float(text)
    except ValueError:
        return None
