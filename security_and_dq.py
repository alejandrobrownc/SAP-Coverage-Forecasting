import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence
import pandas as pd

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB per file
ALLOWED_EXTENSIONS = {".txt", ".xls", ".csv", ".tsv"}
SQL_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class SecurityValidationError(ValueError):
    """Raised when input paths, identifiers, or payloads violate safety rules."""


def validate_sql_identifier(name: str) -> str:
    """Allows only safe SQL identifiers (prevents dynamic table/column injection)."""
    if not isinstance(name, str) or not SQL_IDENTIFIER_RE.match(name):
        raise SecurityValidationError(f"Unsafe SQL identifier rejected: {name!r}")
    return name


def safe_resolve_folder(folder_path: str, allowed_roots: Optional[Sequence[Path]] = None) -> Path:
    """Resolves a directory path safely and optionally enforces allowlisted root directories."""
    if not folder_path or not folder_path.strip():
        raise SecurityValidationError("Empty folder path is not allowed.")

    resolved = Path(os.path.abspath(folder_path.strip())).resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {resolved}")

    if allowed_roots:
        norm_roots = [Path(os.path.abspath(str(r))).resolve() for r in allowed_roots]
        inside_allowed = any(
            resolved == root or root in resolved.parents
            for root in norm_roots
        )
        if not inside_allowed:
            raise SecurityValidationError(
                f"Access denied outside allowed export directories: {resolved}"
            )
    return resolved


def validate_blob_size(filename: str, raw_bytes: bytes, max_bytes: int = MAX_UPLOAD_BYTES) -> None:
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise SecurityValidationError(f"Unsupported file extension '{ext}' for file '{filename}'.")
    if len(raw_bytes) > max_bytes:
        raise SecurityValidationError(
            f"File '{filename}' ({len(raw_bytes)} bytes) exceeds max allowed size ({max_bytes} bytes)."
        )


def sanitize_csv_cell(val):
    """Neutralizes spreadsheet formula injection (CWE-1236) on string values."""
    if isinstance(val, str) and val.startswith(FORMULA_PREFIXES):
        return "'" + val
    return val


def sanitize_dataframe_for_export(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df.copy()
    out = df.copy()
    for col in out.select_dtypes(include=["object", "string"]).columns:
        out[col] = out[col].map(sanitize_csv_cell)
    return out


@dataclass(frozen=True)
class DataQualityIssue:
    severity: str  # "ERROR" | "WARN"
    source_table: str
    entity_id: str
    rule_code: str
    message: str


def run_data_quality_checks(
    df_mb52: pd.DataFrame,
    df_mf50: pd.DataFrame,
    df_cm01: pd.DataFrame,
    df_cm02: pd.DataFrame,
) -> List[DataQualityIssue]:
    """Runs pragmatic supply-chain & SAP data quality checks on parsed frames."""
    issues: List[DataQualityIssue] = []

    if not df_mb52.empty and "LABST" in df_mb52.columns:
        neg_stock = df_mb52[df_mb52["LABST"] < 0]
        for _, r in neg_stock.iterrows():
            issues.append(DataQualityIssue(
                severity="WARN",
                source_table="MB52",
                entity_id=str(r.get("MATNR", "")),
                rule_code="NEG_STOCK",
                message=f"Negative unrestricted stock ({r['LABST']}) in LGORT {r.get('LGORT', '')}."
            ))

    if not df_mf50.empty and "QTY" in df_mf50.columns:
        bad_dem = df_mf50[(df_mf50["ROW_TYPE"] == "Summe Bedarfe") & (df_mf50["QTY"] < 0)]
        for _, r in bad_dem.iterrows():
            issues.append(DataQualityIssue(
                severity="WARN",
                source_table="MF50",
                entity_id=str(r.get("MATNR", "")),
                rule_code="NEG_DEMAND",
                message=f"Negative demand ({r['QTY']}) on {r.get('REQ_DATE', '')}."
            ))

    if not df_cm01.empty and {"ANGEBOT_H", "BELAST_PCT"}.issubset(df_cm01.columns):
        over_cap = df_cm01[(df_cm01["ANGEBOT_H"] <= 0) | (df_cm01["BELAST_PCT"] > 120.0)]
        for _, r in over_cap.iterrows():
            issues.append(DataQualityIssue(
                severity="WARN",
                source_table="CM01",
                entity_id=f"{r.get('ARBPL', '')} ({r.get('WOCHE', '')})",
                rule_code="HIGH_CAP_LOAD",
                message=f"Capacity load {r['BELAST_PCT']}% (offered {r['ANGEBOT_H']}h)."
            ))

    if not df_cm02.empty and {"BED_MNG", "BEDARF_H"}.issubset(df_cm02.columns):
        bad_orders = df_cm02[(df_cm02["BED_MNG"] < 0) | (df_cm02["BEDARF_H"] < 0)]
        for _, r in bad_orders.iterrows():
            issues.append(DataQualityIssue(
                severity="WARN",
                source_table="CM02",
                entity_id=str(r.get("AUFTRAG", "")),
                rule_code="NEG_ORDER_VAL",
                message=f"Negative order qty ({r['BED_MNG']}) or hours ({r['BEDARF_H']}) for {r.get('MATNR', '')}."
            ))

    return issues