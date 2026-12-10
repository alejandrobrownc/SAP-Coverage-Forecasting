import logging
import sqlite3
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple
import pandas as pd
from domain import (
    DEFAULT_CONFIG,
    DEFAULT_POLICY,
    PROFILE_SPARE,
    PlantInfrastructure,
    PlantPolicy,
    ProductionLine,
    RepositoryConfig,
    ShiftModel,
    parse_year_week,
)
from parser import SAPExportParser
from security_and_dq import (
    run_data_quality_checks,
    safe_resolve_folder,
    validate_blob_size,
    validate_sql_identifier,
)

logger = logging.getLogger("sap_supply_chain_engine")


class SupplyChainEngine:
    def __init__(
        self,
        config: RepositoryConfig = DEFAULT_CONFIG,
        policy: PlantPolicy = DEFAULT_POLICY,
        allowed_roots: Optional[Sequence[Path]] = None,
    ):
        self.config = config
        self.policy = policy
        self.parser = SAPExportParser()
        self.allowed_roots = list(allowed_roots) if allowed_roots else [Path.cwd().resolve()]

    def _connect_db(self) -> sqlite3.Connection:
        db_path = Path(self.config.db_name).resolve()
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @staticmethod
    def simulate_daily_series_coverage(
        stock: float,
        daily_series: List[Tuple[str, float]],
        fallback_daily_demand: float,
        base_date: str,
        max_bdays: int = 180
    ) -> Tuple[float, Optional[str]]:
        """Simulates coverage across calendar/series entries first, then business days."""
        if stock <= 0:
            return (0.0, base_date) if (daily_series or fallback_daily_demand > 0) else (999.0, None)

        remaining = float(stock)
        days_covered = 0.0
        last_dt: Optional[pd.Timestamp] = None

        if daily_series:
            for d_iso, d_qty in daily_series:
                try:
                    last_dt = pd.Timestamp(d_iso)
                except Exception:
                    last_dt = None
                if d_qty <= 0:
                    days_covered += 1.0
                    continue
                if remaining < d_qty:
                    frac = round(remaining / d_qty, 2)
                    return round(days_covered + frac, 2), d_iso
                remaining -= d_qty
                days_covered += 1.0
                if remaining <= 1e-6:
                    return round(days_covered, 2), d_iso

        if fallback_daily_demand > 0:
            curr_dt = (last_dt + pd.offsets.BDay(1)) if last_dt is not None else pd.Timestamp(base_date)
            if curr_dt.weekday() >= 5:
                curr_dt = curr_dt + pd.offsets.BDay(1)
            for _ in range(max_bdays):
                if remaining < fallback_daily_demand:
                    frac = round(remaining / fallback_daily_demand, 2)
                    return round(days_covered + frac, 2), curr_dt.strftime("%Y-%m-%d")
                remaining -= fallback_daily_demand
                days_covered += 1.0
                if remaining <= 1e-6:
                    return round(days_covered, 2), curr_dt.strftime("%Y-%m-%d")
                curr_dt = curr_dt + pd.offsets.BDay(1)

        return 999.0, None

    def collect_files_from_folder(self, folder_path: str) -> List[Tuple[str, bytes]]:
        safe_dir = safe_resolve_folder(folder_path, allowed_roots=self.allowed_roots)
        collected: List[Tuple[str, bytes]] = []
        for entry in sorted(safe_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file() and entry.suffix.lower() in {".txt", ".xls", ".csv", ".tsv"}:
                raw = entry.read_bytes()
                validate_blob_size(entry.name, raw)
                collected.append((entry.name, raw))
        return collected

    def _build_dataframes_from_blobs(
        self,
        file_blobs: List[Tuple[str, bytes]],
        shift_length_h: float = 8.0,
        policy: Optional[PlantPolicy] = None
    ):
        active_policy = policy or self.policy
        plant = PlantInfrastructure(shift_length_h=shift_length_h, policy=active_policy)
        mf50_dfs, md04_dfs, cm01_dfs, cm02_dfs, mb52_dfs, marc_dfs = [], [], [], [], [], []
        routing_log: Dict[str, List[str]] = {
            "CS12": [], "MF50": [], "MD04": [], "COOIS": [],
            "CM01": [], "CM02": [], "MB52": [], "MARC": [], "IGNORED": []
        }

        for fname, raw_bytes in file_blobs:
            validate_blob_size(fname, raw_bytes)
            tx_type = self.parser.detect_transaction(raw_bytes)
            if tx_type == "CS12":
                self.parser.parse_cs12_into(raw_bytes, plant)
                routing_log["CS12"].append(fname)
            elif tx_type == "MF50":
                df_m = self.parser.parse_mf50_into(raw_bytes, plant)
                if not df_m.empty:
                    mf50_dfs.append(df_m)
                routing_log["MF50"].append(fname)
            elif tx_type == "MD04":
                df_d = self.parser.parse_md04_into(raw_bytes, plant)
                if not df_d.empty:
                    md04_dfs.append(df_d)
                routing_log["MD04"].append(fname)
            elif tx_type == "COOIS":
                self.parser.parse_coois_into(raw_bytes, plant)
                routing_log["COOIS"].append(fname)
            elif tx_type in ("CM01", "CM02"):
                mode, df_c = self.parser.parse_cm_into(raw_bytes, plant)
                if mode == "CM01" and not df_c.empty:
                    cm01_dfs.append(df_c)
                    routing_log["CM01"].append(fname)
                elif mode == "CM02" and not df_c.empty:
                    cm02_dfs.append(df_c)
                    routing_log["CM02"].append(fname)
            elif tx_type == "MB52":
                df_b = self.parser.parse_mb52_into(raw_bytes, plant)
                if not df_b.empty:
                    mb52_dfs.append(df_b)
                routing_log["MB52"].append(fname)
            elif tx_type == "MARC":
                df_mc = self.parser.parse_marc_into(raw_bytes, plant)
                if not df_mc.empty:
                    marc_dfs.append(df_mc)
                routing_log["MARC"].append(fname)
            else:
                routing_log["IGNORED"].append(fname)

        df_mf50 = pd.concat(mf50_dfs, ignore_index=True) if mf50_dfs else pd.DataFrame()
        df_md04 = pd.concat(md04_dfs, ignore_index=True) if md04_dfs else pd.DataFrame()
        df_cm01 = pd.concat(cm01_dfs, ignore_index=True) if cm01_dfs else pd.DataFrame()
        df_cm02 = pd.concat(cm02_dfs, ignore_index=True) if cm02_dfs else pd.DataFrame()
        df_mb52 = pd.concat(mb52_dfs, ignore_index=True) if mb52_dfs else pd.DataFrame()
        df_marc = pd.concat(marc_dfs, ignore_index=True) if marc_dfs else pd.DataFrame()

        dq_issues = run_data_quality_checks(df_mb52, df_mf50, df_cm01, df_cm02)
        df_dq = pd.DataFrame([asdict(i) for i in dq_issues]) if dq_issues else pd.DataFrame(
            columns=["severity", "source_table", "entity_id", "rule_code", "message"]
        )

        if not plant.base_date:
            plant.base_date = datetime.now().strftime("%Y-%m-%d")

        plant.explode_all_boms()
        plant.discover_production_lines()

        parents_map: Dict[str, Set[str]] = {}
        for p_mat in plant.materials.values():
            for edge in p_mat.children:
                parents_map.setdefault(edge.child.matnr, set()).add(p_mat.matnr)

        def _resolve_work_centers(mat_id: str, visited: Optional[Set[str]] = None) -> Set[str]:
            if visited is None:
                visited = set()
            if mat_id in visited:
                return set()
            visited.add(mat_id)
            m_obj = plant.materials.get(mat_id)
            if not m_obj:
                return set()
            if m_obj.work_centers:
                return set(m_obj.work_centers)
            inherited: Set[str] = set()
            for parent_id in parents_map.get(mat_id, set()):
                inherited.update(_resolve_work_centers(parent_id, visited))
            return inherited

        wd = active_policy.workdays_per_week
        h_days = active_policy.review_horizon_days
        default_wk_cap = 2.0 * wd * shift_length_h

        wc_map_rows = []
        cap_matrix_rows = []

        for l_obj in plant.lines:
            for ap in l_obj.member_work_centers:
                wc_obj = plant.work_centers.get(ap)
                wk_cap = wc_obj.primary_weekly_capacity_h(default_wk_cap) if wc_obj else default_wk_cap
                sm = ShiftModel(
                    weekly_hours=wk_cap,
                    shift_length_h=shift_length_h,
                    workdays_per_week=wd
                )
                wc_map_rows.append({
                    "LINIE": l_obj.name,
                    "IS_ANCHOR": int(ap == l_obj.anchor_work_center),
                    "ARBPL": ap,
                    "ARBPL_NAME": wc_obj.name if wc_obj else ap,
                    "CM01_SCHICHTEN_TAG": sm.shifts_per_day,
                    "CM01_MODELL_LABEL": sm.short_tag,
                })

                ap_stage_set: Set[str] = set()
                ap_fert_set: Set[str] = set()
                for m_item in plant.materials.values():
                    if ap in _resolve_work_centers(m_item.matnr):
                        ap_stage_set.update(m_item.levels_label.split(", "))
                        for r_id in m_item.root_usage_factors.keys():
                            if any(v.matnr == r_id for v in l_obj.variants):
                                ap_fert_set.add(r_id)
                if not ap_fert_set:
                    ap_fert_set = {v.matnr for v in l_obj.variants}

                tot_req_h = round(sum(float(w.get("BEDARF_H", 0.0)) for w in (wc_obj.weekly_loads if wc_obj else [])), 2)
                tot_cap_h = round(sum(float(w.get("ANGEBOT_H", 0.0)) for w in (wc_obj.weekly_loads if wc_obj else [])), 2)
                max_load_pct = round(wc_obj.peak_daily_load_pct(h_days, wd), 1) if wc_obj else 0.0

                cap_matrix_rows.append({
                    "LINIE": l_obj.name,
                    "FERTIGTEILE": ", ".join(sorted(ap_fert_set)) if ap_fert_set else "-",
                    "FERTIGUNGSSTUFEN": ", ".join(sorted(ap_stage_set)) if ap_stage_set else "-",
                    "ARBPL": ap,
                    "ARBPL_NAME": wc_obj.name if wc_obj else ap,
                    "BEDARF_H": tot_req_h,
                    "ANGEBOT_H": tot_cap_h,
                    "MAX_BELAST_PCT": max_load_pct,
                })

        df_wc_map = pd.DataFrame(wc_map_rows)
        df_cap_matrix = pd.DataFrame(cap_matrix_rows)

        root_to_line_obj: Dict[str, ProductionLine] = {}
        for line_obj in plant.lines:
            for var in line_obj.variants:
                root_to_line_obj[var.matnr] = line_obj

        final_rows = []
        spare_rows = []
        daily_demand_rows = []
        md04_receipt_rows = []

        for mat_obj in plant.materials.values():
            d_plan = mat_obj.plan_daily_demand(plant.materials)
            tot_lifecycle_dem = mat_obj.total_lifecycle_demand(plant.materials)
            max_derived_plan = mat_obj.max_derived_planned_in_horizon(plant.materials)
            profile_code = mat_obj.classify_demand_profile_code(plant.work_centers, plant.materials, active_policy)
            rate_st_h = mat_obj.machine_rate_per_hour(plant.work_centers)

            used_roots = sorted(mat_obj.root_usage_factors.keys())
            assigned_lines = []
            seen_line_ids = set()
            for r_mat in used_roots:
                l_obj = root_to_line_obj.get(r_mat)
                if l_obj and l_obj.line_id not in seen_line_ids:
                    assigned_lines.append(l_obj)
                    seen_line_ids.add(l_obj.line_id)

            plan_day_map: Dict[str, float] = {}
            for r_mat, f_val in mat_obj.root_usage_factors.items():
                r_obj = plant.materials.get(r_mat)
                if r_obj:
                    for d_iso, q_val in r_obj.daily_demand_series:
                        plan_day_map[d_iso] = plan_day_map.get(d_iso, 0.0) + (q_val * f_val)
            plan_series = sorted(plan_day_map.items()) if plan_day_map else mat_obj.daily_demand_series
            for d_iso, q_val in plan_series:
                daily_demand_rows.append({
                    "MATNR": mat_obj.matnr,
                    "ISO_DATE": d_iso,
                    "DEMAND_QTY": round(float(q_val), 3),
                })
            for iso_d, av_q, el_t in mat_obj.inbound_avis:
                md04_receipt_rows.append({
                    "MATNR": mat_obj.matnr,
                    "REQ_DATE": iso_d,
                    "QTY": round(float(av_q), 3),
                    "ELEM_TYPE": el_t,
                })

            cov_plan, calc_dt = self.simulate_daily_series_coverage(
                mat_obj.stock_mb52, plan_series, d_plan, plant.base_date, active_policy.max_simulation_bdays
            )
            mf_dt = mat_obj.first_mf50_shortage
            ep_plan = min(mf_dt, calc_dt) if (mf_dt and calc_dt) else (mf_dt or calc_dt)

            wc_day_map: Dict[str, float] = {}
            wc_labels: List[str] = []
            for l_obj in assigned_lines:
                s_list, lbl = l_obj.daily_worst_case_series_for(
                    mat_obj, plant.materials, plant.work_centers, h_days, wd
                )
                if lbl != "-":
                    wc_labels.append(lbl)
                for d_iso, q_wc in s_list:
                    wc_day_map[d_iso] = round(wc_day_map.get(d_iso, 0.0) + q_wc, 3)

            wc_series = sorted(wc_day_map.items())
            d_wc = round(max((q for _, q in wc_series[:h_days]), default=0.0), 2)
            if wc_series:
                cov_wc, ep_wc = self.simulate_daily_series_coverage(
                    mat_obj.stock_mb52, wc_series, d_wc, plant.base_date, active_policy.max_simulation_bdays
                )
                wc_mix_lbl = " | ".join(wc_labels) if wc_labels else "-"
            else:
                cov_wc = 999.0
                ep_wc = None
                wc_mix_lbl = "-"

            min_cov = min(cov_plan, cov_wc)
            status_code = active_policy.evaluate_series_code(mat_obj.stock_mb52, min_cov)

            resolved_aps = sorted(_resolve_work_centers(mat_obj.matnr))
            peak_load_pct = round(
                max((plant.work_centers[ap].peak_daily_load_pct(h_days, wd) for ap in resolved_aps if ap in plant.work_centers), default=0.0),
                1
            )

            arbpl_str = f"BUY -> {', '.join(resolved_aps)}" if (mat_obj.mtart == "ROH" and resolved_aps) else (", ".join(resolved_aps) if resolved_aps else "-")
            linie_str = ", ".join(l.name for l in assigned_lines) if assigned_lines else "UNASSIGNED"
            verwendung_str = ", ".join(used_roots) if used_roots else mat_obj.matnr

            final_rows.append({
                "STATUS_CODE": status_code,
                "PROFILE_CODE": profile_code,
                "LINIE": linie_str,
                "BASE_DATE": plant.base_date,
                "RATE_ST_PRO_H": rate_st_h,
                "STUFE_CS12": mat_obj.min_bom_level,
                "STUFEN_ALLE": mat_obj.levels_label,
                "ARBEITSPLATZ": arbpl_str,
                "MAX_BELAST_PCT": peak_load_pct,
                "MATNR": mat_obj.matnr,
                "MAKTX": mat_obj.maktx,
                "MTART": mat_obj.mtart,
                "VARIANTEN": verwendung_str,
                "BESTAND_MB52": round(mat_obj.stock_mb52, 2),
                "PLAN_TAGESBEDARF": d_plan,
                "MAX_ABGELEITET_PLAN_TAG": max_derived_plan,
                "REICHWEITE_PLAN": cov_plan,
                "ENGPASS_PLAN": ep_plan,
                "WC_SZENARIO": wc_mix_lbl,
                "WC_TAGESBEDARF": d_wc,
                "REICHWEITE_WORST_CASE": cov_wc,
                "ENGPASS_WORST_CASE": ep_wc,
                "BESKZ": mat_obj.procurement_type,
                "DISLS": mat_obj.lot_size_type,
                "PLIFZ": mat_obj.planned_delivery_days,
                "WEBAZ": mat_obj.gr_processing_days,
                "DZEIT": mat_obj.inhouse_prod_days,
                "BSTRF": mat_obj.rounding_value,
                "EISBE": mat_obj.static_safety_stock,
                "RLT_DAYS": mat_obj.total_replenishment_lead_time,
                "AVI_COUNT": len(mat_obj.inbound_avis),
                "AVI_QTY_TOTAL": round(sum(q for _, q, _ in mat_obj.inbound_avis), 2),
            })

            if profile_code != "SERIES" or tot_lifecycle_dem > 0:
                coverage_pct = round((mat_obj.stock_mb52 / tot_lifecycle_dem) * 100, 1) if tot_lifecycle_dem > 0 else 100.0
                shortfall = round(max(0.0, tot_lifecycle_dem - mat_obj.stock_mb52), 2)
                eop_code = active_policy.evaluate_eop_code(coverage_pct)
                spare_rows.append({
                    "EOP_CODE": eop_code,
                    "PROFILE_CODE": profile_code,
                    "LINIE": linie_str,
                    "ARBEITSPLATZ": arbpl_str,
                    "MATNR": mat_obj.matnr,
                    "MAKTX": mat_obj.maktx,
                    "MTART": mat_obj.mtart,
                    "VERWENDUNG": verwendung_str,
                    "BESTAND_MB52": round(mat_obj.stock_mb52, 2),
                    "OFFENER_GESAMTBEDARF": tot_lifecycle_dem,
                    "DECKUNGSGRAD_PCT": coverage_pct,
                    "FEHLMENGE_GESAMT": shortfall,
                    "ABRUF_PEAKS": mat_obj.demand_peaks_count,
                    "NAECHSTER_ABRUF_ABRISS": ep_plan,
                })

        df_chain = pd.DataFrame(final_rows).sort_values(["REICHWEITE_WORST_CASE", "REICHWEITE_PLAN", "LINIE"]) if final_rows else pd.DataFrame()
        df_spares = pd.DataFrame(spare_rows).sort_values(["DECKUNGSGRAD_PCT", "FEHLMENGE_GESAMT"], ascending=[True, False]) if spare_rows else pd.DataFrame()
        df_daily_dem = pd.DataFrame(daily_demand_rows) if daily_demand_rows else pd.DataFrame(columns=["MATNR", "ISO_DATE", "DEMAND_QTY"])
        df_md04_rec = pd.DataFrame(md04_receipt_rows) if md04_receipt_rows else pd.DataFrame(columns=["MATNR", "REQ_DATE", "QTY", "ELEM_TYPE"])
        return df_chain, df_spares, df_mf50, df_md04, df_cm01, df_cm02, df_mb52, df_wc_map, df_cap_matrix, df_dq, df_daily_dem, df_marc, df_md04_rec, routing_log

    def save_snapshot_only(
        self,
        file_blobs: List[Tuple[str, bytes]],
        snapshot_label: str = "Referenzstand (t0)",
        elapsed_hours: float = 8.0,
        shift_length_h: float = 8.0,
        policy: Optional[PlantPolicy] = None
    ) -> Dict[str, List[str]]:
        df_chain, _, _, _, _, _, _, _, _, _, _, _, _, routing_log = self._build_dataframes_from_blobs(file_blobs, shift_length_h, policy)
        if df_chain.empty:
            return routing_log

        tbl_snaps = validate_sql_identifier(self.config.tbl_snapshots)
        snap_cols = [
            col
            for col in (
                "MATNR",
                "MAKTX",
                "MTART",
                "LINIE",
                "STUFEN_ALLE",
                "ARBEITSPLATZ",
                "VARIANTEN",
                "PROFILE_CODE",
                "BESTAND_MB52",
                "PLAN_TAGESBEDARF",
                "REICHWEITE_PLAN",
            )
            if col in df_chain.columns
        ]
        snap = df_chain[snap_cols].copy()
        snap["SNAPSHOT_LABEL"] = snapshot_label
        snap["ELAPSED_HOURS"] = float(elapsed_hours)
        snap["SAVED_AT"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            with self._connect_db() as conn:
                try:
                    existing = pd.read_sql_query(f"SELECT * FROM {tbl_snaps}", conn)
                except (sqlite3.Error, pd.errors.DatabaseError):
                    existing = pd.DataFrame()

                if not existing.empty and "SNAPSHOT_LABEL" in existing.columns:
                    existing = existing[existing["SNAPSHOT_LABEL"] != snapshot_label]

                combined = pd.concat([snap, existing], ignore_index=True) if not existing.empty else snap
                conn.execute(f"DROP TABLE IF EXISTS {tbl_snaps}")
                combined.to_sql(tbl_snaps, conn, if_exists="replace", index=False)
                conn.commit()
        except sqlite3.Error as exc:
            logger.error("Failed saving snapshot '%s': %s", snapshot_label, exc)
            raise
        return routing_log

    def reset_all_data(self):
        tables = (
            self.config.tbl_snapshots, self.config.tbl_chain, self.config.tbl_spares,
            self.config.tbl_mf50, self.config.tbl_md04, self.config.tbl_cm01,
            self.config.tbl_cm02, self.config.tbl_mb52, self.config.tbl_wc_map,
            self.config.tbl_cap_matrix, self.config.tbl_dq_issues, self.config.tbl_daily_demand,
            self.config.tbl_marc, self.config.tbl_md04_receipts,
        )
        try:
            with self._connect_db() as conn:
                for tbl in tables:
                    safe_tbl = validate_sql_identifier(tbl)
                    conn.execute(f"DROP TABLE IF EXISTS {safe_tbl}")
                conn.commit()
        except sqlite3.Error as exc:
            logger.error("Failed resetting SQLite tables: %s", exc)
            raise

    def ingest_exports(
        self,
        file_blobs: List[Tuple[str, bytes]],
        shift_length_h: float = 8.0,
        policy: Optional[PlantPolicy] = None
    ) -> Dict[str, List[str]]:
        df_chain, df_spares, df_mf50, df_md04, df_cm01, df_cm02, df_mb52, df_wc_map, df_cap_matrix, df_dq, df_daily_dem, df_marc, df_md04_rec, routing_log = (
            self._build_dataframes_from_blobs(file_blobs, shift_length_h, policy)
        )
        table_pairs = [
            (self.config.tbl_chain, df_chain),
            (self.config.tbl_spares, df_spares),
            (self.config.tbl_mf50, df_mf50),
            (self.config.tbl_md04, df_md04),
            (self.config.tbl_cm01, df_cm01),
            (self.config.tbl_cm02, df_cm02),
            (self.config.tbl_mb52, df_mb52),
            (self.config.tbl_wc_map, df_wc_map),
            (self.config.tbl_cap_matrix, df_cap_matrix),
            (self.config.tbl_dq_issues, df_dq),
            (self.config.tbl_daily_demand, df_daily_dem),
            (self.config.tbl_marc, df_marc),
            (self.config.tbl_md04_receipts, df_md04_rec),
        ]
        try:
            with self._connect_db() as conn:
                for tbl_name, df_obj in table_pairs:
                    safe_tbl = validate_sql_identifier(tbl_name)
                    if not df_obj.empty:
                        conn.execute(f"DROP TABLE IF EXISTS {safe_tbl}")
                        df_obj.to_sql(safe_tbl, conn, if_exists="replace", index=False)
                conn.commit()
        except sqlite3.Error as exc:
            logger.error("Failed ingesting SAP exports into SQLite: %s", exc)
            raise
        return routing_log