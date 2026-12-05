import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
import numpy as np
import pandas as pd
import streamlit as st
from domain import (
    DEFAULT_CONFIG,
    DEFAULT_POLICY,
    PROFILE_SPARE,
    STATUS_COVERED,
    STATUS_CRITICAL,
    STATUS_IMMEDIATE,
    STATUS_WATCH,
    TAB_IDS,
    PlantPolicy,
    RepositoryConfig,
    ShiftModel,
)
from engine import SupplyChainEngine
from forecasting import build_forecast_dataframe
from i18n import TRANSLATIONS, get_text
from security_and_dq import (
    MAX_UPLOAD_BYTES,
    SecurityValidationError,
    sanitize_dataframe_for_export,
    validate_blob_size,
    validate_sql_identifier,
)

st.set_page_config(
    page_title="SAP PP/MM Supply Chain & Capacity Monitor",
    layout="wide",
    initial_sidebar_state="expanded",
)


class SupplyChainDashboard:
    """Object-oriented Streamlit presentation layer for SAP PP/MM supply chain analytics."""

    def __init__(self, config: RepositoryConfig = DEFAULT_CONFIG):
        self.config = config
        # Restrict folder ingestion to current working directory to prevent path traversal
        self.engine = SupplyChainEngine(config, allowed_roots=[Path.cwd().resolve(), Path(__file__).resolve().parent])

    @staticmethod
    def split_tokens(series: pd.Series, strip_buy_prefix: bool = False) -> Set[str]:
        tokens: Set[str] = set()
        if series is None or series.empty:
            return tokens
        for val in series.dropna():
            for item in str(val).split(","):
                cleaned = item.replace("BUY ->", "").strip() if strip_buy_prefix else item.strip()
                if cleaned and cleaned != "-":
                    tokens.add(cleaned)
        return tokens

    @staticmethod
    def matches_any_token(val: object, selected: List[str], strip_buy_prefix: bool = False) -> bool:
        if not selected:
            return True
        items = {
            (p.replace("BUY ->", "").strip() if strip_buy_prefix else p.strip())
            for p in str(val or "").split(",")
            if p.strip() and p.strip() != "-"
        }
        return bool(items.intersection(selected))

    @classmethod
    def filter_material_df(
        cls,
        df: pd.DataFrame,
        sel_mtarts: Optional[List[str]] = None,
        sel_levels: Optional[List[str]] = None,
        sel_lines: Optional[List[str]] = None,
        sel_wcs: Optional[List[str]] = None,
        sel_profiles: Optional[List[str]] = None,
        sel_ferts: Optional[List[str]] = None,
        search_txt: str = "",
    ) -> pd.DataFrame:
        if df.empty:
            return df.copy()

        mask = pd.Series(True, index=df.index)

        if sel_mtarts and "MTART" in df.columns:
            mask &= df["MTART"].isin(sel_mtarts)

        if sel_levels and "STUFEN_ALLE" in df.columns:
            mask &= df["STUFEN_ALLE"].apply(
                lambda x: cls.matches_any_token(x, sel_levels, strip_buy_prefix=False)
            )

        has_line = bool(sel_lines) and "LINIE" in df.columns
        has_wc = bool(sel_wcs) and "ARBEITSPLATZ" in df.columns
        if has_line and has_wc:
            m_line = df["LINIE"].apply(lambda x: cls.matches_any_token(x, sel_lines, strip_buy_prefix=False))
            m_wc = df["ARBEITSPLATZ"].apply(lambda x: cls.matches_any_token(x, sel_wcs, strip_buy_prefix=True))
            mask &= m_line | m_wc
        elif has_line:
            mask &= df["LINIE"].apply(lambda x: cls.matches_any_token(x, sel_lines, strip_buy_prefix=False))
        elif has_wc:
            mask &= df["ARBEITSPLATZ"].apply(lambda x: cls.matches_any_token(x, sel_wcs, strip_buy_prefix=True))

        if sel_profiles and "BEDARFSPROFIL" in df.columns:
            mask &= df["BEDARFSPROFIL"].isin(sel_profiles)

        if sel_ferts and "VARIANTEN" in df.columns:
            mask &= df["VARIANTEN"].apply(lambda x: cls.matches_any_token(x, sel_ferts, strip_buy_prefix=False))

        q = (search_txt or "").strip().lower()
        if q:
            m_mat = df["MATNR"].str.lower().str.contains(q, na=False) if "MATNR" in df.columns else False
            m_txt = df["MAKTX"].str.lower().str.contains(q, na=False) if "MAKTX" in df.columns else False
            mask &= m_mat | m_txt

        return df[mask].copy()

    @classmethod
    def get_cascading_options(
        cls,
        df: pd.DataFrame,
        exclude_dim: str,
        sel_mtarts: Optional[List[str]] = None,
        sel_wcs: Optional[List[str]] = None,
        sel_levels: Optional[List[str]] = None,
        sel_lines: Optional[List[str]] = None,
        sel_profiles: Optional[List[str]] = None,
        sel_ferts: Optional[List[str]] = None,
        search_txt: str = "",
    ) -> List[str]:
        scoped = cls.filter_material_df(
            df,
            sel_mtarts=[] if exclude_dim == "mtart" else (sel_mtarts or []),
            sel_levels=[] if exclude_dim == "level" else (sel_levels or []),
            sel_lines=[] if exclude_dim == "line" else (sel_lines or []),
            sel_wcs=[] if exclude_dim == "wc" else (sel_wcs or []),
            sel_profiles=[] if exclude_dim == "profile" else (sel_profiles or []),
            sel_ferts=[] if exclude_dim == "fert" else (sel_ferts or []),
            search_txt=search_txt,
        )
        if scoped.empty:
            return []
        if exclude_dim == "mtart":
            return sorted(scoped["MTART"].dropna().unique().tolist()) if "MTART" in scoped.columns else []
        if exclude_dim == "wc":
            return sorted(cls.split_tokens(scoped.get("ARBEITSPLATZ", pd.Series(dtype=str)), strip_buy_prefix=True))
        if exclude_dim == "level":
            return sorted(cls.split_tokens(scoped.get("STUFEN_ALLE", pd.Series(dtype=str))))
        if exclude_dim == "line":
            return sorted(cls.split_tokens(scoped.get("LINIE", pd.Series(dtype=str))) - {"UNASSIGNED"})
        if exclude_dim == "profile":
            return sorted(scoped["BEDARFSPROFIL"].dropna().unique().tolist()) if "BEDARFSPROFIL" in scoped.columns else []
        if exclude_dim == "fert":
            return sorted(cls.split_tokens(scoped.get("VARIANTEN", pd.Series(dtype=str))))
        return []

    @classmethod
    def build_wc_dimension_maps(
        cls, ref_chain: pd.DataFrame
    ) -> Tuple[Dict[str, Set[str]], Dict[str, Set[str]]]:
        wc_to_levels: Dict[str, Set[str]] = {}
        wc_to_lines: Dict[str, Set[str]] = {}
        if ref_chain.empty or "ARBEITSPLATZ" not in ref_chain.columns:
            return wc_to_levels, wc_to_lines

        for _, row in ref_chain.iterrows():
            wcs_here = cls.split_tokens(pd.Series([row.get("ARBEITSPLATZ", "")]), strip_buy_prefix=True)
            lvls_here = cls.split_tokens(pd.Series([row.get("STUFEN_ALLE", "")]))
            lines_here = cls.split_tokens(pd.Series([row.get("LINIE", "")])) - {"UNASSIGNED"}
            for wc_id in wcs_here:
                wc_to_levels.setdefault(wc_id, set()).update(lvls_here)
                wc_to_lines.setdefault(wc_id, set()).update(lines_here)
        return wc_to_levels, wc_to_lines

    @staticmethod
    def _reset_tab_filters(
        flag_key: str,
        widget_keys: List[str],
        defaults: Optional[Dict[str, object]] = None,
    ) -> None:
        if st.session_state.pop(flag_key, False):
            defaults = defaults or {}
            for k in widget_keys:
                if k in defaults:
                    st.session_state[k] = defaults[k]
                elif k in st.session_state:
                    del st.session_state[k]

    @staticmethod
    def _prune_multiselect_state(key: str, valid_options: List[str]) -> None:
        if key in st.session_state and isinstance(st.session_state[key], list):
            valid_set = set(valid_options)
            st.session_state[key] = [v for v in st.session_state[key] if v in valid_set]

    def load_table(self, table_name: str, err_template: str) -> pd.DataFrame:
        safe_tbl = validate_sql_identifier(table_name)
        db_path = Path(self.config.db_name).resolve()
        if not db_path.exists():
            return pd.DataFrame()
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        try:
            return pd.read_sql_query(f"SELECT * FROM {safe_tbl}", conn)
        except (sqlite3.Error, pd.errors.DatabaseError) as exc:
            if "no such table" not in str(exc).lower():
                st.warning(err_template.format(table=safe_tbl, exc=exc))
            return pd.DataFrame()
        finally:
            conn.close()

    def _render_policy_sidebar(self, t: dict) -> Tuple[PlantPolicy, float]:
        with st.sidebar.expander(f"⚙️ {t['policy_expander']}", expanded=True):
            review_days_x = st.number_input(
                t["review_horizon_x"],
                min_value=1,
                max_value=60,
                value=DEFAULT_POLICY.review_horizon_days,
                step=1,
            )
            c_p1, c_p2, c_p3 = st.columns(3)
            with c_p1:
                imm_days = st.number_input(
                    t["imm_days"],
                    min_value=0.1,
                    max_value=10.0,
                    value=DEFAULT_POLICY.immediate_shortage_days,
                    step=0.5,
                )
            with c_p2:
                crit_days = st.number_input(
                    t["crit_days"],
                    min_value=0.5,
                    max_value=30.0,
                    value=DEFAULT_POLICY.critical_days,
                    step=0.5,
                )
            with c_p3:
                watch_days = st.number_input(
                    t["watch_days"],
                    min_value=1.0,
                    max_value=60.0,
                    value=DEFAULT_POLICY.watch_days,
                    step=1.0,
                )

            c_e1, c_e2 = st.columns(2)
            with c_e1:
                eop_min_pct = st.number_input(
                    t["eop_min_pct"],
                    min_value=50.0,
                    max_value=150.0,
                    value=DEFAULT_POLICY.eop_min_coverage_pct,
                    step=5.0,
                )
            with c_e2:
                eop_buf_pct = st.number_input(
                    t["eop_buf_pct"],
                    min_value=80.0,
                    max_value=200.0,
                    value=DEFAULT_POLICY.eop_buffer_coverage_pct,
                    step=5.0,
                )

            c_s1, c_s2 = st.columns(2)
            with c_s1:
                hyb_ratio = (
                    st.slider(
                        t["hyb_ratio"],
                        min_value=10,
                        max_value=60,
                        value=int(DEFAULT_POLICY.hybrid_zero_demand_ratio * 100),
                        step=5,
                    )
                    / 100.0
                )
            with c_s2:
                spor_ratio = (
                    st.slider(
                        t["spor_ratio"],
                        min_value=40,
                        max_value=95,
                        value=int(DEFAULT_POLICY.sporadic_zero_demand_ratio * 100),
                        step=5,
                    )
                    / 100.0
                )

            workdays_wk = st.selectbox(t["workdays_wk"], options=[5.0, 6.0, 7.0], index=0)
            shift_len_global = st.selectbox(
                t["shift_len"], options=[8.0, 7.0, 7.5, 8.5, 9.0, 9.5, 10.0, 6.0, 6.5], index=0
            )
            aftermarket_kw_txt = st.text_input(
                t["spare_kw_label"],
                value=",".join(DEFAULT_POLICY.aftermarket_keywords),
            )
            kw_tuple = tuple(k.strip().upper() for k in aftermarket_kw_txt.split(",") if k.strip())

        policy = PlantPolicy(
            immediate_shortage_days=float(imm_days),
            critical_days=float(crit_days),
            watch_days=float(watch_days),
            eop_min_coverage_pct=float(eop_min_pct),
            eop_buffer_coverage_pct=float(eop_buf_pct),
            hybrid_zero_demand_ratio=float(hyb_ratio),
            sporadic_zero_demand_ratio=float(spor_ratio),
            workdays_per_week=float(workdays_wk),
            review_horizon_days=int(review_days_x),
            aftermarket_keywords=kw_tuple or DEFAULT_POLICY.aftermarket_keywords,
        )
        return policy, float(shift_len_global)

    def _render_pipeline_sidebar(
        self,
        t: dict,
        df_snaps: pd.DataFrame,
        df_chain: pd.DataFrame,
        df_dq: pd.DataFrame,
        active_policy: PlantPolicy,
        shift_len_global: float,
    ) -> None:
        st.sidebar.header(t["pipeline_header"])
        has_t0 = not df_snaps.empty and "SNAPSHOT_LABEL" in df_snaps.columns
        has_t1 = not df_chain.empty
        t0_status = f"✅ {df_snaps['SNAPSHOT_LABEL'].iloc[0]}" if has_t0 else f"❌ {t['no_t0']}"
        t1_status = (
            f"✅ {t['has_t1_prefix']} ({len(df_chain)} {t['materials_unit']})"
            if has_t1
            else f"❌ {t['no_t1']}"
        )
        st.sidebar.info(t["storage_state_md"].format(t1=t1_status, t0=t0_status))

        import_mode = st.sidebar.radio(t["step1_role"], options=[t["role_t1"], t["role_t0"]], index=0)
        is_t0_mode = import_mode == t["role_t0"]

        elapsed_h_input = 2.0
        snap_name_input = t["default_t0_label"]
        if is_t0_mode:
            c_t1, c_t2 = st.sidebar.columns([1.4, 1])
            with c_t1:
                snap_name_input = st.text_input(t["label_t0"], value=t["default_t0_label"])
            with c_t2:
                elapsed_h_input = st.number_input(
                    t["elapsed_h_input"], min_value=0.5, max_value=240.0, value=2.0, step=0.5
                )

        input_source = st.sidebar.radio(t["step2_source"], options=[t["src_folder"], t["src_upload"]], index=0)
        is_upload_mode = input_source == t["src_upload"]

        uploaded_files = None
        folder_path_input = ""
        if is_upload_mode:
            max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            uploaded_files = st.sidebar.file_uploader(
                t["uploader_label"].format(max_mb=max_mb),
                type=["txt", "xls", "XLS", "csv", "tsv"],
                accept_multiple_files=True,
                key=f"sap_dropzone_{st.session_state['uploader_key']}",
            )
        else:
            default_folder = self._detect_default_export_folder(is_t0_mode)
            folder_path_input = st.sidebar.text_input(
                t["folder_label"],
                value=default_folder,
                key=f"folder_path_{'t0' if is_t0_mode else 't1'}",
            )

        btn_c1, btn_c2 = st.sidebar.columns([1.6, 1])
        with btn_c1:
            run_clicked = st.button(t["btn_run"], type="primary", width="stretch")
        with btn_c2:
            reset_clicked = st.button(t["btn_reset"], width="stretch")

        if reset_clicked:
            self.engine.reset_all_data()
            st.session_state["last_routing_log"] = None
            st.session_state["uploader_key"] += 1
            st.rerun()

        if run_clicked:
            try:
                file_blobs = []
                if is_upload_mode and uploaded_files:
                    for f in uploaded_files:
                        raw = f.read()
                        validate_blob_size(f.name, raw)
                        file_blobs.append((f.name, raw))
                elif not is_upload_mode and folder_path_input.strip():
                    file_blobs = self.engine.collect_files_from_folder(folder_path_input.strip())

                if file_blobs:
                    if is_t0_mode:
                        log = self.engine.save_snapshot_only(
                            file_blobs,
                            snapshot_label=snap_name_input,
                            elapsed_hours=elapsed_h_input,
                            shift_length_h=shift_len_global,
                            policy=active_policy,
                        )
                        st.session_state["last_routing_log"] = ("t0", log)
                    else:
                        log = self.engine.ingest_exports(
                            file_blobs,
                            shift_length_h=shift_len_global,
                            policy=active_policy,
                        )
                        st.session_state["last_routing_log"] = ("t1", log)
                    st.session_state["uploader_key"] += 1
                    st.rerun()
                else:
                    st.sidebar.warning(t["err_no_files"])
            except (SecurityValidationError, FileNotFoundError, sqlite3.Error) as exc:
                st.sidebar.error(str(exc))

        if st.session_state["last_routing_log"] is not None:
            mode_tag, log = st.session_state["last_routing_log"]
            recognized = sum(len(v) for k, v in log.items() if k != "IGNORED")
            st.sidebar.success(
                t["log_summary"].format(
                    mode=mode_tag.upper(),
                    count=recognized,
                    cs12=len(log["CS12"]),
                    mf50=len(log["MF50"]),
                    md04=len(log["MD04"]),
                    coois=len(log["COOIS"]),
                    cm01=len(log["CM01"]),
                    cm02=len(log["CM02"]),
                    mb52=len(log["MB52"]),
                )
            )

        if not df_dq.empty:
            with st.sidebar.expander(f"⚠️ {t['dq_expander'].format(count=len(df_dq))}", expanded=False):
                st.dataframe(df_dq, width="stretch", hide_index=True)

    @staticmethod
    def _detect_default_export_folder(is_t0_mode: bool) -> str:
        """Auto-detects a local SAP export folder if present without hardcoding client paths."""
        base_dir = Path(__file__).resolve().parent
        preferred = ["sap_exports_t0_vorher"] if is_t0_mode else ["sap_exports_t1_aktuell"]
        for name in preferred:
            for root in (base_dir, Path.cwd().resolve()):
                cand = root / name
                if cand.is_dir():
                    return str(cand)
        # Fallback: first subfolder containing valid SAP export extensions
        for root in (base_dir, Path.cwd().resolve()):
            for sub in sorted(root.iterdir(), key=lambda p: p.name):
                if sub.is_dir() and not sub.name.startswith(".") and sub.name != "__pycache__":
                    if any(f.is_file() and f.suffix.lower() in {".txt", ".xls", ".csv", ".tsv"} for f in sub.iterdir()):
                        return str(sub)
        return ""

    def _render_workspace_sidebar(self, t: dict) -> Tuple[List[str], str]:
        tab_titles = {
            "TAB1": t["tab1_title"],
            "TAB2": t["tab2_title"],
            "TAB3": t["tab3_title"],
            "TAB4": t["tab4_title"],
            "TAB5": t["tab5_title"],
            "TAB6": t["tab6_title"],
        }
        all_ids = list(TAB_IDS)
        with st.sidebar.expander(f"🗂️ {t['view_settings_expander']}", expanded=False):
            selected_ids = st.multiselect(
                t["visible_tabs_label"],
                options=all_ids,
                default=all_ids,
                format_func=lambda tid: tab_titles[tid],
                key="ws_visible_tabs",
            )
            if not selected_ids:
                st.warning(t["err_min_one_tab"])
                selected_ids = ["TAB1"]

            cur_default = st.session_state.get("ws_default_tab", selected_ids[0])
            if cur_default not in selected_ids:
                cur_default = selected_ids[0]
                st.session_state["ws_default_tab"] = cur_default

            default_tab_id = st.selectbox(
                t["default_tab_label"],
                options=selected_ids,
                index=selected_ids.index(cur_default),
                format_func=lambda tid: tab_titles[tid],
                key="ws_default_tab",
            )
        return selected_ids, default_tab_id

    def _render_tab1(self, t: dict, df_chain_calc: pd.DataFrame, active_policy: PlantPolicy) -> None:
        t1_keys = [
            "t1_mtart", "t1_wc", "t1_lvl", "t1_line",
            "t1_profile_filter", "t1_fert", "t1_search",
        ]
        self._reset_tab_filters("t1_do_reset", t1_keys)

        h_col, b_col = st.columns([5, 1])
        with h_col:
            st.subheader(t["tab1_sub"])
        with b_col:
            if st.button(t.get("btn_reset_filters", "Reset filters"), key="t1_reset_btn", width="stretch"):
                st.session_state["t1_do_reset"] = True
                st.rerun()

        if df_chain_calc.empty:
            st.info(t["no_filter_match"])
            return

        cur_mtarts = list(st.session_state.get("t1_mtart", []))
        cur_wcs = list(st.session_state.get("t1_wc", []))
        cur_levels = list(st.session_state.get("t1_lvl", []))
        cur_lines = list(st.session_state.get("t1_line", []))
        cur_profiles = list(st.session_state.get("t1_profile_filter", []))
        cur_ferts = list(st.session_state.get("t1_fert", []))
        cur_search = str(st.session_state.get("t1_search", ""))

        opts_mtart = self.get_cascading_options(
            df_chain_calc, "mtart", cur_mtarts, cur_wcs, cur_levels, cur_lines, cur_profiles, cur_ferts, cur_search
        )
        opts_wc = self.get_cascading_options(
            df_chain_calc, "wc", cur_mtarts, cur_wcs, cur_levels, cur_lines, cur_profiles, cur_ferts, cur_search
        )
        opts_lvl = self.get_cascading_options(
            df_chain_calc, "level", cur_mtarts, cur_wcs, cur_levels, cur_lines, cur_profiles, cur_ferts, cur_search
        )
        opts_line = self.get_cascading_options(
            df_chain_calc, "line", cur_mtarts, cur_wcs, cur_levels, cur_lines, cur_profiles, cur_ferts, cur_search
        )
        opts_prof = self.get_cascading_options(
            df_chain_calc, "profile", cur_mtarts, cur_wcs, cur_levels, cur_lines, cur_profiles, cur_ferts, cur_search
        )
        opts_fert = self.get_cascading_options(
            df_chain_calc, "fert", cur_mtarts, cur_wcs, cur_levels, cur_lines, cur_profiles, cur_ferts, cur_search
        )

        self._prune_multiselect_state("t1_mtart", opts_mtart)
        self._prune_multiselect_state("t1_wc", opts_wc)
        self._prune_multiselect_state("t1_lvl", opts_lvl)
        self._prune_multiselect_state("t1_line", opts_line)
        self._prune_multiselect_state("t1_profile_filter", opts_prof)
        self._prune_multiselect_state("t1_fert", opts_fert)

        r1_1, r1_2, r1_3, r1_4 = st.columns(4)
        with r1_1:
            sel_mtarts = st.multiselect(t["tab_filter_mtart"], options=opts_mtart, default=[], key="t1_mtart")
        with r1_2:
            sel_wcs = st.multiselect(t["tab_filter_wc"], options=opts_wc, default=[], key="t1_wc")
        with r1_3:
            sel_levels = st.multiselect(t["tab_filter_level"], options=opts_lvl, default=[], key="t1_lvl")
        with r1_4:
            sel_lines = st.multiselect(t["tab_filter_line"], options=opts_line, default=[], key="t1_line")

        r2_1, r2_2, r2_3 = st.columns([1.4, 1.4, 1.2])
        with r2_1:
            sel_profiles = st.multiselect(t["tab1_profile_filter"], options=opts_prof, default=[], key="t1_profile_filter")
        with r2_2:
            sel_ferts = st.multiselect(t["tab_filter_fert"], options=opts_fert, default=[], key="t1_fert")
        with r2_3:
            search_q = st.text_input(t["tab_filter_search"], placeholder=t["tab_filter_search_ph"], key="t1_search")

        df_base = self.filter_material_df(
            df_chain_calc,
            sel_mtarts=sel_mtarts,
            sel_levels=sel_levels,
            sel_lines=sel_lines,
            sel_wcs=sel_wcs,
            sel_profiles=sel_profiles,
            sel_ferts=sel_ferts,
            search_txt=search_q,
        )
        if df_base.empty:
            st.info(t["no_filter_match"])
            return

        imm_thresh = active_policy.immediate_shortage_days
        crit_thresh = active_policy.critical_days
        crit_either = df_base[
            (df_base["REICHWEITE_PLAN"] < crit_thresh)
            | ((df_base["WC_TAGESBEDARF"] > 0) & (df_base["REICHWEITE_WORST_CASE"] < crit_thresh))
        ]
        imm_wc = df_base[(df_base["WC_TAGESBEDARF"] > 0) & (df_base["REICHWEITE_WORST_CASE"] < imm_thresh)]
        imm_plan = df_base[df_base["REICHWEITE_PLAN"] < imm_thresh]
        active_wc = df_base[df_base["WC_TAGESBEDARF"] > 0]

        k1, k2, k3, k4 = st.columns(4)
        k1.metric(t["kpi_imm_plan"].format(d=imm_thresh), len(imm_plan))
        k2.metric(t["kpi_imm_wc"].format(d=imm_thresh), len(imm_wc))
        k3.metric(t["kpi_crit"].format(d=crit_thresh), len(crit_either))
        k4.metric(
            t["kpi_min_wc"],
            f"{active_wc['REICHWEITE_WORST_CASE'].min():.2f} d" if not active_wc.empty else "-",
        )

        view_chain = df_base.copy()
        view_chain[t["col_earliest_shortage"]] = view_chain[["ENGPASS_PLAN", "ENGPASS_WORST_CASE"]].min(axis=1)
        display_cols = [
            c
            for c in [
                "STATUS",
                "BEDARFSPROFIL",
                "MAX_BELAST_PCT",
                "MATNR",
                "MAKTX",
                "VARIANTEN",
                "BESTAND_MB52",
                "PLAN_TAGESBEDARF",
                "MAX_ABGELEITET_PLAN_TAG",
                "REICHWEITE_PLAN",
                "WC_SZENARIO",
                "WC_TAGESBEDARF",
                "REICHWEITE_WORST_CASE",
                t["col_earliest_shortage"],
            ]
            if c in view_chain.columns
        ]
        out_df = view_chain[display_cols]
        st.dataframe(out_df, width="stretch", hide_index=True)

        safe_csv_df = sanitize_dataframe_for_export(out_df)
        st.download_button(
            t["btn_export_csv"],
            data=safe_csv_df.to_csv(index=False, sep=";").encode("utf-8-sig"),
            file_name="sap_pp_coverage_radar.csv",
            mime="text/csv",
        )
    def _render_tab2(
        self,
        t: dict,
        df_chain_calc: pd.DataFrame,
        df_snaps: pd.DataFrame,
        active_policy: PlantPolicy,
        shift_len_global: float,
    ) -> None:
        self._reset_tab_filters(
            "t2_do_reset",
            ["t2_mtart", "t2_wc", "t2_lvl", "t2_line", "t2_min_cov_shift"],
            defaults={"t2_min_cov_shift": 0.25},
        )

        h_col, b_col = st.columns([5, 1])
        with h_col:
            st.subheader(t["tab2_sub"])
        with b_col:
            if st.button(t.get("btn_reset_filters", "Reset filters"), key="t2_reset_btn", width="stretch"):
                st.session_state["t2_do_reset"] = True
                st.rerun()

        df_series = (
            df_chain_calc[df_chain_calc["PROFILE_CODE"] != PROFILE_SPARE].copy()
            if not df_chain_calc.empty
            else pd.DataFrame()
        )
        if df_snaps.empty or "SNAPSHOT_LABEL" not in df_snaps.columns or df_series.empty:
            st.info(t["t2_need_both"])
            return

        snap_labels = df_snaps["SNAPSHOT_LABEL"].dropna().unique().tolist()
        c_sel1, c_sel2, c_sel3 = st.columns([1.6, 1.0, 1.3])
        with c_sel1:
            sel_snap_lbl = st.selectbox(t["t2_baseline"], options=snap_labels, index=0)
        with c_sel2:
            default_elapsed = (
                float(df_snaps.loc[df_snaps["SNAPSHOT_LABEL"] == sel_snap_lbl, "ELAPSED_HOURS"].iloc[0])
                if "ELAPSED_HOURS" in df_snaps.columns
                else 2.0
            )
            elapsed_worked_h = st.number_input(
                t["t2_elapsed_worked_h"],
                min_value=0.5,
                max_value=240.0,
                value=default_elapsed,
                step=0.5,
                key="t2_elapsed_worked_h",
            )
        with c_sel3:
            min_cov_shift_days = st.number_input(
                t["t2_min_cov_shift"],
                min_value=0.0,
                value=0.25,
                step=0.25,
                format="%.2f",
                key="t2_min_cov_shift",
            )

        df_ref = df_snaps[df_snaps["SNAPSHOT_LABEL"] == sel_snap_lbl].copy()
        if "PROFILE_CODE" in df_ref.columns:
            df_ref = df_ref[df_ref["PROFILE_CODE"] != PROFILE_SPARE].copy()

        meta_fields = ["MAKTX", "MTART", "STUFEN_ALLE", "LINIE", "ARBEITSPLATZ", "VARIANTEN"]
        metric_fields = ["BESTAND_MB52", "PLAN_TAGESBEDARF", "REICHWEITE_PLAN"]

        curr_cols = ["MATNR"] + [c for c in meta_fields + metric_fields if c in df_series.columns]
        ref_cols = ["MATNR"] + [c for c in meta_fields + metric_fields if c in df_ref.columns]

        merged_all = pd.merge(
            df_series[curr_cols].drop_duplicates(subset=["MATNR"]),
            df_ref[ref_cols].drop_duplicates(subset=["MATNR"]),
            on="MATNR",
            how="outer",
            suffixes=("_NOW", "_PREV"),
            indicator=True,
        )

        # Unify material attributes across t1 and t0 so BOM-level or line shifts
        # between snapshots are filtered accurately rather than misclassified as removals.
        for col in meta_fields:
            c_now, c_prev = f"{col}_NOW", f"{col}_PREV"
            if c_now in merged_all.columns and c_prev in merged_all.columns:
                merged_all[col] = merged_all[c_now].fillna(merged_all[c_prev])
            elif c_now in merged_all.columns:
                merged_all[col] = merged_all[c_now]
            elif c_prev in merged_all.columns:
                merged_all[col] = merged_all[c_prev]

        cur_m2 = list(st.session_state.get("t2_mtart", []))
        cur_w2 = list(st.session_state.get("t2_wc", []))
        cur_l2 = list(st.session_state.get("t2_lvl", []))
        cur_n2 = list(st.session_state.get("t2_line", []))

        opts_m2 = self.get_cascading_options(merged_all, "mtart", cur_m2, cur_w2, cur_l2, cur_n2)
        opts_w2 = self.get_cascading_options(merged_all, "wc", cur_m2, cur_w2, cur_l2, cur_n2)
        opts_l2 = self.get_cascading_options(merged_all, "level", cur_m2, cur_w2, cur_l2, cur_n2)
        opts_n2 = self.get_cascading_options(merged_all, "line", cur_m2, cur_w2, cur_l2, cur_n2)

        self._prune_multiselect_state("t2_mtart", opts_m2)
        self._prune_multiselect_state("t2_wc", opts_w2)
        self._prune_multiselect_state("t2_lvl", opts_l2)
        self._prune_multiselect_state("t2_line", opts_n2)

        f1, f2, f3, f4 = st.columns(4)
        with f1:
            sel_mtarts = st.multiselect(t["tab_filter_mtart"], options=opts_m2, default=[], key="t2_mtart")
        with f2:
            sel_wcs = st.multiselect(t["tab_filter_wc"], options=opts_w2, default=[], key="t2_wc")
        with f3:
            sel_levels = st.multiselect(t["tab_filter_level"], options=opts_l2, default=[], key="t2_lvl")
        with f4:
            sel_lines = st.multiselect(t["tab_filter_line"], options=opts_n2, default=[], key="t2_line")

        merged = self.filter_material_df(
            merged_all,
            sel_mtarts=sel_mtarts,
            sel_levels=sel_levels,
            sel_lines=sel_lines,
            sel_wcs=sel_wcs,
        )

        workday_h = max(1.0, float(shift_len_global) * (float(active_policy.workdays_per_week) / 5.0))
        elapsed_days = float(elapsed_worked_h) / 24.0

        priority_list, cov_shift_list, extra_h_list, driver_list, keep_mask = [], [], [], [], []
        for _, row in merged.iterrows():
            m_flag = row["_merge"]
            if m_flag in ("left_only", "right_only"):
                keep_mask.append(True)
                priority_list.append(1)
                cov_shift_list.append(None)
                extra_h_list.append(None)
                driver_list.append(t["t2_added"] if m_flag == "left_only" else t["t2_removed"])
                continue

            stk_prev = float(row.get("BESTAND_MB52_PREV", 0.0) or 0.0)
            stk_now = float(row.get("BESTAND_MB52_NOW", 0.0) or 0.0)
            dem_prev = float(row.get("PLAN_TAGESBEDARF_PREV", 0.0) or 0.0)
            dem_now = float(row.get("PLAN_TAGESBEDARF_NOW", 0.0) or 0.0)
            rw_prev = float(row.get("REICHWEITE_PLAN_PREV", 0.0) or 0.0)
            rw_now = float(row.get("REICHWEITE_PLAN_NOW", 0.0) or 0.0)

            cov_shift = round(rw_now - rw_prev, 2)
            if abs(cov_shift) < float(min_cov_shift_days):
                keep_mask.append(False)
                priority_list.append(0)
                cov_shift_list.append(cov_shift)
                extra_h_list.append(0.0)
                driver_list.append("")
                continue

            # Expected stock after normal planned burn over elapsed worked hours
            expected_stk = max(0.0, stk_prev - (dem_prev * elapsed_days))
            extra_stk_qty = round(stk_now - expected_stk, 1)
            hourly_rate = (dem_now / workday_h) if dem_now > 0 else 0.0
            extra_stk_h = round(extra_stk_qty / hourly_rate, 1) if hourly_rate > 0 else 0.0
            dem_diff = round(dem_now - dem_prev, 1)

            keep_mask.append(True)
            priority_list.append(1 if abs(extra_stk_h) >= float(elapsed_worked_h) else 2)
            cov_shift_list.append(cov_shift)
            extra_h_list.append(extra_stk_h)

            notes = []
            if abs(extra_stk_qty) >= 1.0:
                notes.append(t["t2_unplanned_qty"].format(val=extra_stk_qty))
            if abs(dem_diff) > 0.0:
                notes.append(t["t2_demand_shift"].format(prev=dem_prev, now=dem_now))
            driver_list.append(" · ".join(notes) if notes else t["t2_cov_shift_note"])

        merged["PRIORITY"] = priority_list
        merged["COV_SHIFT_D"] = cov_shift_list
        merged["EXTRA_WORKED_H"] = extra_h_list
        merged["ABS_EXTRA_H"] = merged["EXTRA_WORKED_H"].abs().fillna(-1.0)
        merged["DRIVER"] = driver_list

        outliers = (
            merged[keep_mask]
            .copy()
            .sort_values(
                ["PRIORITY", "ABS_EXTRA_H", "REICHWEITE_PLAN_NOW", "MATNR"],
                ascending=[True, False, True, True],
                na_position="last",
            )
        )
        if not outliers.empty:
            display_cols = [
                c
                for c in [
                    "MATNR",
                    "MAKTX",
                    "VARIANTEN",
                    "REICHWEITE_PLAN_PREV",
                    "REICHWEITE_PLAN_NOW",
                    "COV_SHIFT_D",
                    "EXTRA_WORKED_H",
                    "DRIVER",
                ]
                if c in outliers.columns
            ]
            st.dataframe(outliers[display_cols], width="stretch", hide_index=True)
        else:
            st.info(t["t2_no_shifts"])

    def _render_tab3(
        self,
        t: dict,
        base_df: pd.DataFrame,
        df_mf50: pd.DataFrame,
        df_mb52: pd.DataFrame,
    ) -> None:
        self._reset_tab_filters("t3_do_reset", ["t3_wc", "t3_lvl", "t3_line"])

        h_col, b_col = st.columns([5, 1])
        with h_col:
            st.subheader(t["tab3_sub"])
        with b_col:
            if st.button(t.get("btn_reset_filters", "Reset filters"), key="t3_reset_btn", width="stretch"):
                st.session_state["t3_do_reset"] = True
                st.rerun()

        if base_df.empty:
            st.info(t["tab3_no_lines"])
            return

        cur_w3 = list(st.session_state.get("t3_wc", []))
        cur_l3 = list(st.session_state.get("t3_lvl", []))
        cur_n3 = list(st.session_state.get("t3_line", []))

        opts_w3 = self.get_cascading_options(base_df, "wc", sel_wcs=cur_w3, sel_levels=cur_l3, sel_lines=cur_n3)
        opts_l3 = self.get_cascading_options(base_df, "level", sel_wcs=cur_w3, sel_levels=cur_l3, sel_lines=cur_n3)
        opts_n3 = self.get_cascading_options(base_df, "line", sel_wcs=cur_w3, sel_levels=cur_l3, sel_lines=cur_n3)

        self._prune_multiselect_state("t3_wc", opts_w3)
        self._prune_multiselect_state("t3_lvl", opts_l3)
        self._prune_multiselect_state("t3_line", opts_n3)

        f1, f2, f3 = st.columns(3)
        with f1:
            sel_wcs = st.multiselect(t["tab_filter_wc"], options=opts_w3, default=[], key="t3_wc")
        with f2:
            sel_levels = st.multiselect(t["tab_filter_level"], options=opts_l3, default=[], key="t3_lvl")
        with f3:
            sel_lines = st.multiselect(t["tab_filter_line"], options=opts_n3, default=[], key="t3_line")

        filtered = self.filter_material_df(base_df, sel_levels=sel_levels, sel_lines=sel_lines, sel_wcs=sel_wcs)
        mat_set = set(filtered["MATNR"].dropna().unique().tolist())
        if not mat_set:
            st.info(t["no_filter_match"])
            return

        if not df_mf50.empty:
            mf_sub = df_mf50[df_mf50["MATNR"].isin(mat_set)]
            for p_mat in sorted(mf_sub["MATNR"].dropna().unique().tolist()):
                st.caption(f"**{p_mat}**")
                piv = mf_sub[mf_sub["MATNR"] == p_mat].pivot_table(
                    index="ROW_TYPE", columns="REQ_DATE", values="QTY", aggfunc="sum"
                ).fillna(0)
                st.dataframe(piv, width="stretch")

        if not df_mb52.empty:
            mb_sub = df_mb52[df_mb52["MATNR"].isin(mat_set)]
            if not mb_sub.empty:
                st.dataframe(
                    mb_sub[[c for c in ["MATNR", "MAKTX", "WERK", "LGORT", "LABST"] if c in mb_sub.columns]],
                    width="stretch",
                    hide_index=True,
                )

    def _render_tab4(
        self,
        t: dict,
        ref_chain: pd.DataFrame,
        df_cap_matrix: pd.DataFrame,
        df_cm01: pd.DataFrame,
        df_cm02: pd.DataFrame,
        active_policy: PlantPolicy,
        shift_len_global: float,
    ) -> None:
        self._reset_tab_filters("t4_do_reset", ["t4_wc", "t4_lvl", "t4_line", "t4_week"])

        h_col, b_col = st.columns([5, 1])
        with h_col:
            st.subheader(t["tab4_sub"])
        with b_col:
            if st.button(t.get("btn_reset_filters", "Reset filters"), key="t4_reset_btn", width="stretch"):
                st.session_state["t4_do_reset"] = True
                st.rerun()

        wc_to_levels, wc_to_lines = self.build_wc_dimension_maps(ref_chain)

        all_wcs = sorted(set(df_cm01["ARBPL"].dropna().unique().tolist()) if (not df_cm01.empty and "ARBPL" in df_cm01.columns) else set())
        all_levels = sorted({lv for s in wc_to_levels.values() for lv in s})
        all_lines = sorted({ln for s in wc_to_lines.values() for ln in s})
        all_weeks = sorted(df_cm01["WOCHE"].dropna().unique().tolist() if (not df_cm01.empty and "WOCHE" in df_cm01.columns) else [])

        cur_w4 = list(st.session_state.get("t4_wc", []))
        cur_l4 = list(st.session_state.get("t4_lvl", []))
        cur_n4 = list(st.session_state.get("t4_line", []))

        def _wcs_for(wcs_s: List[str], lvls_s: List[str], lines_s: List[str]) -> Set[str]:
            m: Set[str] = set(wcs_s)
            if lvls_s:
                m.update({wc for wc, lvs in wc_to_levels.items() if lvs.intersection(lvls_s)})
            if lines_s:
                m.update({wc for wc, lns in wc_to_lines.items() if lns.intersection(lines_s)})
            return m if (wcs_s or lvls_s or lines_s) else set(all_wcs)

        opts_w4 = sorted(_wcs_for([], cur_l4, cur_n4)) if (cur_l4 or cur_n4) else all_wcs
        opts_l4 = sorted({lv for wc in _wcs_for(cur_w4, [], cur_n4) for lv in wc_to_levels.get(wc, set())}) if (cur_w4 or cur_n4) else all_levels
        opts_n4 = sorted({ln for wc in _wcs_for(cur_w4, cur_l4, []) for ln in wc_to_lines.get(wc, set())}) if (cur_w4 or cur_l4) else all_lines

        self._prune_multiselect_state("t4_wc", opts_w4)
        self._prune_multiselect_state("t4_lvl", opts_l4)
        self._prune_multiselect_state("t4_line", opts_n4)
        self._prune_multiselect_state("t4_week", all_weeks)

        f1, f2, f3, f4 = st.columns(4)
        with f1:
            sel_wcs = st.multiselect(t["tab_filter_wc"], options=opts_w4, default=[], key="t4_wc")
        with f2:
            sel_levels = st.multiselect(t["tab_filter_level"], options=opts_l4, default=[], key="t4_lvl")
        with f3:
            sel_lines = st.multiselect(t["tab_filter_line"], options=opts_n4, default=[], key="t4_line")
        with f4:
            sel_weeks = st.multiselect(t["tab4_filter_week"], options=all_weeks, default=[], key="t4_week")

        allowed_wcs: Optional[Set[str]] = None
        if sel_wcs or sel_levels or sel_lines:
            allowed_wcs = _wcs_for(sel_wcs, sel_levels, sel_lines)

        if not df_cap_matrix.empty:
            view_cap = df_cap_matrix.copy()
            if allowed_wcs is not None and "ARBPL" in view_cap.columns:
                view_cap = view_cap[view_cap["ARBPL"].isin(allowed_wcs)]
            st.dataframe(view_cap, width="stretch", hide_index=True)

        view_cm01 = df_cm01.copy() if not df_cm01.empty else pd.DataFrame()
        view_cm02 = df_cm02.copy() if not df_cm02.empty else pd.DataFrame()

        if allowed_wcs is not None:
            if not view_cm01.empty and "ARBPL" in view_cm01.columns:
                view_cm01 = view_cm01[view_cm01["ARBPL"].isin(allowed_wcs)]
            if not view_cm02.empty and "ARBPL" in view_cm02.columns:
                view_cm02 = view_cm02[view_cm02["ARBPL"].isin(allowed_wcs)]

        if sel_weeks:
            if not view_cm01.empty and "WOCHE" in view_cm01.columns:
                view_cm01 = view_cm01[view_cm01["WOCHE"].isin(sel_weeks)]
            if not view_cm02.empty and "WOCHE" in view_cm02.columns:
                view_cm02 = view_cm02[view_cm02["WOCHE"].isin(sel_weeks)]

        c1, c2 = st.columns([1.2, 1])
        with c1:
            if not view_cm01.empty:
                view_cm01["SHIFT_MODEL"] = view_cm01["ANGEBOT_H"].apply(
                    lambda h: ShiftModel(
                        weekly_hours=float(h),
                        shift_length_h=shift_len_global,
                        workdays_per_week=active_policy.workdays_per_week,
                    ).label
                )
                st.dataframe(
                    view_cm01[["ARBPL", "ARBPL_NAME", "WOCHE", "SHIFT_MODEL", "BEDARF_H", "ANGEBOT_H", "BELAST_PCT", "FREIE_KAP_H"]],
                    width="stretch",
                    hide_index=True,
                )
                chart_df = view_cm01.pivot_table(index="WOCHE", columns="ARBPL", values="BELAST_PCT", aggfunc="max").fillna(0)
                st.bar_chart(chart_df, stack=False)
            else:
                st.info(t["tab4_no_cm01"])

        with c2:
            if not view_cm02.empty:
                st.dataframe(
                    view_cm02[["ARBPL", "WOCHE", "AUFTRAG", "MATNR", "BED_MNG", "BEDARF_H", "FR_START", "SPAET_END"]],
                    width="stretch",
                    hide_index=True,
                )
            else:
                st.info(t["tab4_no_cm02"])

    def _render_tab5(self, t: dict, df_spares: pd.DataFrame, df_chain_calc: pd.DataFrame) -> None:
        self._reset_tab_filters("t5_do_reset", ["t5_type", "t5_mtart", "t5_wc", "t5_lvl", "t5_line"])

        h_col, b_col = st.columns([5, 1])
        with h_col:
            st.subheader(t["tab5_sub"])
        with b_col:
            if st.button(t.get("btn_reset_filters", "Reset filters"), key="t5_reset_btn", width="stretch"):
                st.session_state["t5_do_reset"] = True
                st.rerun()

        if df_spares.empty:
            st.info(t["tab5_no_spares"])
            return

        view_spares = df_spares.copy()
        view_spares["EOP_STATUS"] = view_spares["EOP_CODE"].map(t["eop_map"])
        view_spares["PROFILE"] = view_spares["PROFILE_CODE"].map(t["profile_map"])
        view_spares["BEDARFSPROFIL"] = view_spares["PROFILE"]

        if not df_chain_calc.empty:
            meta_cols = [c for c in ["MATNR", "MTART", "STUFEN_ALLE", "LINIE", "ARBEITSPLATZ"] if c in df_chain_calc.columns]
            view_spares = pd.merge(
                view_spares,
                df_chain_calc[meta_cols].drop_duplicates(subset=["MATNR"]),
                on="MATNR",
                how="left",
            )

        cur_t5 = list(st.session_state.get("t5_type", []))
        cur_m5 = list(st.session_state.get("t5_mtart", []))
        cur_w5 = list(st.session_state.get("t5_wc", []))
        cur_l5 = list(st.session_state.get("t5_lvl", []))
        cur_n5 = list(st.session_state.get("t5_line", []))

        opts_t5 = self.get_cascading_options(view_spares, "profile", cur_m5, cur_w5, cur_l5, cur_n5, cur_t5)
        opts_m5 = self.get_cascading_options(view_spares, "mtart", cur_m5, cur_w5, cur_l5, cur_n5, cur_t5)
        opts_w5 = self.get_cascading_options(view_spares, "wc", cur_m5, cur_w5, cur_l5, cur_n5, cur_t5)
        opts_l5 = self.get_cascading_options(view_spares, "level", cur_m5, cur_w5, cur_l5, cur_n5, cur_t5)
        opts_n5 = self.get_cascading_options(view_spares, "line", cur_m5, cur_w5, cur_l5, cur_n5, cur_t5)

        self._prune_multiselect_state("t5_type", opts_t5)
        self._prune_multiselect_state("t5_mtart", opts_m5)
        self._prune_multiselect_state("t5_wc", opts_w5)
        self._prune_multiselect_state("t5_lvl", opts_l5)
        self._prune_multiselect_state("t5_line", opts_n5)

        f1, f2, f3, f4, f5 = st.columns(5)
        with f1:
            sel_types = st.multiselect(t["tab5_filter_type"], options=opts_t5, default=[], key="t5_type")
        with f2:
            sel_mtarts = st.multiselect(t["tab_filter_mtart"], options=opts_m5, default=[], key="t5_mtart")
        with f3:
            sel_wcs = st.multiselect(t["tab_filter_wc"], options=opts_w5, default=[], key="t5_wc")
        with f4:
            sel_levels = st.multiselect(t["tab_filter_level"], options=opts_l5, default=[], key="t5_lvl")
        with f5:
            sel_lines = st.multiselect(t["tab_filter_line"], options=opts_n5, default=[], key="t5_line")

        filtered_spares = self.filter_material_df(
            view_spares,
            sel_mtarts=sel_mtarts,
            sel_levels=sel_levels,
            sel_lines=sel_lines,
            sel_wcs=sel_wcs,
            sel_profiles=sel_types,
        )
        if not filtered_spares.empty:
            st.dataframe(
                filtered_spares[["EOP_STATUS", "PROFILE", "MATNR", "MAKTX", "BESTAND_MB52", "OFFENER_GESAMTBEDARF", "DECKUNGSGRAD_PCT", "FEHLMENGE_GESAMT"]],
                width="stretch",
                hide_index=True,
            )
        else:
            st.info(t["no_filter_match"])

    def _render_tab6(
        self,
        t: dict,
        df_chain_calc: pd.DataFrame,
        df_daily_dem: pd.DataFrame,
        active_policy: PlantPolicy,
    ) -> None:
        t6_keys = [
            "t6_action", "t6_mtart", "t6_wc", "t6_lvl", "t6_line", "t6_search",
            "t6_hist_days", "t6_fcst_days", "t6_sl_pct", "t6_alpha_val", "t6_lt_d", "t6_lt_sd",
        ]
        self._reset_tab_filters(
            "t6_do_reset",
            t6_keys,
            defaults={
                "t6_hist_days": active_policy.forecast_history_days,
                "t6_fcst_days": active_policy.forecast_horizon_days,
                "t6_sl_pct": active_policy.service_level_pct,
                "t6_alpha_val": active_policy.forecast_alpha,
                "t6_lt_d": active_policy.default_lead_time_days,
                "t6_lt_sd": active_policy.default_lead_time_std_days,
            },
        )

        h_col, b_col = st.columns([5, 1])
        with h_col:
            st.subheader(t["tab6_sub"])
        with b_col:
            if st.button(t.get("btn_reset_filters", "Reset filters"), key="t6_reset_btn", width="stretch"):
                st.session_state["t6_do_reset"] = True
                st.rerun()

        if df_chain_calc.empty:
            st.info(t["no_filter_match"])
            return

        p1, p2, p3, p4, p5, p6 = st.columns(6)
        with p1:
            hist_days = st.number_input(
                t["t6_hist_window"], min_value=3, max_value=365, value=active_policy.forecast_history_days, step=5, key="t6_hist_days"
            )
        with p2:
            fcst_days = st.number_input(
                t["t6_fcst_horizon"], min_value=1, max_value=180, value=active_policy.forecast_horizon_days, step=1, key="t6_fcst_days"
            )
        with p3:
            sl_pct = st.selectbox(
                t["t6_service_lvl"], options=[90.0, 95.0, 97.5, 98.0, 99.0, 99.5], index=1, key="t6_sl_pct"
            )
        with p4:
            alpha_val = st.slider(
                t["t6_alpha"], min_value=0.05, max_value=0.80, value=float(active_policy.forecast_alpha), step=0.05, key="t6_alpha_val"
            )
        with p5:
            lt_days = st.number_input(
                t["t6_lt_days"], min_value=0.5, max_value=120.0, value=float(active_policy.default_lead_time_days), step=0.5, key="t6_lt_d"
            )
        with p6:
            lt_std = st.number_input(
                t["t6_lt_std"], min_value=0.0, max_value=60.0, value=float(active_policy.default_lead_time_std_days), step=0.5, key="t6_lt_sd"
            )

        df_fcst = build_forecast_dataframe(
            df_chain=df_chain_calc,
            df_daily_demand=df_daily_dem,
            history_window_days=int(hist_days),
            forecast_horizon_days=int(fcst_days),
            alpha=float(alpha_val),
            service_level=float(sl_pct) / 100.0,
            lead_time_days=float(lt_days),
            lead_time_std_days=float(lt_std),
        )
        if df_fcst.empty:
            st.info(t["no_filter_match"])
            return

        if "STUFEN_ALLE" in df_chain_calc.columns:
            lvl_map = df_chain_calc.set_index("MATNR")["STUFEN_ALLE"].to_dict()
            df_fcst["STUFEN_ALLE"] = df_fcst["matnr"].map(lvl_map).fillna("-")

        df_fcst["MATNR"] = df_fcst["matnr"]
        df_fcst["MAKTX"] = df_fcst["maktx"]
        df_fcst["MTART"] = df_fcst["mtart"]
        df_fcst["LINIE"] = df_fcst["linie"]
        df_fcst["ARBEITSPLATZ"] = df_fcst["arbeitsplatz"]
        df_fcst["VARIANTEN"] = df_fcst["varianten"]
        df_fcst["ACTION"] = df_fcst["action_code"].map(t["t6_action_map"])
        df_fcst["MODEL"] = df_fcst["model_used"].map(t["t6_model_map"])

        f1, f2, f3, f4, f5 = st.columns([1.4, 1.0, 1.1, 1.1, 1.2])
        with f1:
            sel_actions = st.multiselect(
                t["t6_action_filter"],
                options=sorted(df_fcst["ACTION"].dropna().unique().tolist()),
                default=[],
                key="t6_action",
            )
        with f2:
            sel_mtarts = st.multiselect(
                t["tab_filter_mtart"],
                options=sorted(df_fcst["MTART"].dropna().unique().tolist()),
                default=[],
                key="t6_mtart",
            )
        with f3:
            sel_wcs = st.multiselect(
                t["tab_filter_wc"],
                options=sorted(self.split_tokens(df_fcst["ARBEITSPLATZ"], strip_buy_prefix=True)),
                default=[],
                key="t6_wc",
            )
        with f4:
            sel_lines = st.multiselect(
                t["tab_filter_line"],
                options=sorted(self.split_tokens(df_fcst["LINIE"]) - {"UNASSIGNED"}),
                default=[],
                key="t6_line",
            )
        with f5:
            search_q = st.text_input(t["tab_filter_search"], placeholder=t["tab_filter_search_ph"], key="t6_search")

        filtered = self.filter_material_df(
            df_fcst,
            sel_mtarts=sel_mtarts,
            sel_lines=sel_lines,
            sel_wcs=sel_wcs,
            search_txt=search_q,
        )
        if sel_actions:
            filtered = filtered[filtered["ACTION"].isin(sel_actions)]

        if filtered.empty:
            st.info(t["no_filter_match"])
            return

        k1, k2, k3, k4 = st.columns(4)
        k1.metric(t["t6_kpi_below_ss"], int((filtered["action_code"] == "ORDER_NOW_BELOW_SS").sum()))
        k2.metric(t["t6_kpi_rop"], int(filtered["action_code"].isin(["ORDER_NOW_BELOW_SS", "ORDER_NOW_ROP"]).sum()))
        k3.metric(t["t6_kpi_soon"], int((filtered["action_code"] == "ORDER_SOON_3D").sum()))
        k4.metric(t["t6_kpi_total_ss"], f"{filtered['dynamic_safety_stock'].sum():,.1f}")

        out_df = filtered[[
            "ACTION",
            "MODEL",
            "MATNR",
            "MAKTX",
            "VARIANTEN",
            "current_stock",
            "plan_daily_demand",
            "forecast_daily_demand",
            "demand_std_daily",
            "cv_demand",
            "forecast_horizon_total",
            "dynamic_safety_stock",
            "reorder_point_qty",
            "stock_vs_rop_qty",
            "days_until_reorder",
            "dynamic_reorder_date",
            "projected_stockout_date",
        ]].rename(columns={
            "current_stock": "STOCK_MB52",
            "plan_daily_demand": "PLAN_DEMAND_D",
            "forecast_daily_demand": "FCST_DEMAND_D",
            "demand_std_daily": "DEMAND_STD_D",
            "cv_demand": "CV_DEMAND",
            "forecast_horizon_total": f"FCST_SUM_{int(fcst_days)}D",
            "dynamic_safety_stock": "DYN_SAFETY_STOCK",
            "reorder_point_qty": "REORDER_POINT_ROP",
            "stock_vs_rop_qty": "DELTA_VS_ROP",
            "days_until_reorder": "DAYS_TO_ORDER",
            "dynamic_reorder_date": "DYN_REORDER_DATE",
            "projected_stockout_date": "PROJ_STOCKOUT_DATE",
        })
        st.dataframe(out_df, width="stretch", hide_index=True)

        safe_csv_df = sanitize_dataframe_for_export(out_df)
        st.download_button(
            t["btn_export_csv"],
            data=safe_csv_df.to_csv(index=False, sep=";").encode("utf-8-sig"),
            file_name="sap_forecast_dynamic_safety_stock.csv",
            mime="text/csv",
        )

    def render(self) -> None:
        if "uploader_key" not in st.session_state:
            st.session_state["uploader_key"] = 0
        if "last_routing_log" not in st.session_state:
            st.session_state["last_routing_log"] = None

        lang = st.sidebar.selectbox(TRANSLATIONS["EN"]["lang_label"], options=["EN", "DE"], index=0)
        t = get_text(lang)

        df_mb52 = self.load_table(self.config.tbl_mb52, t["err_db_read"])
        df_chain = self.load_table(self.config.tbl_chain, t["err_db_read"])
        df_spares = self.load_table(self.config.tbl_spares, t["err_db_read"])
        df_snaps = self.load_table(self.config.tbl_snapshots, t["err_db_read"])
        df_mf50 = self.load_table(self.config.tbl_mf50, t["err_db_read"])
        df_cm01 = self.load_table(self.config.tbl_cm01, t["err_db_read"])
        df_cm02 = self.load_table(self.config.tbl_cm02, t["err_db_read"])
        df_cap_matrix = self.load_table(self.config.tbl_cap_matrix, t["err_db_read"])
        df_dq = self.load_table(self.config.tbl_dq_issues, t["err_db_read"])
        df_daily_dem = self.load_table(self.config.tbl_daily_demand, t["err_db_read"])

        werks = (
            sorted(df_mb52["WERK"].dropna().unique().tolist())
            if (not df_mb52.empty and "WERK" in df_mb52.columns)
            else []
        )
        werk_label = f"{t['plant_prefix']} {', '.join(werks)}" if werks else t["default_system_tag"]

        st.title(f"{t['title_prefix']} ({werk_label})")
        st.caption(t["caption"])

        visible_tab_ids, default_tab_id = self._render_workspace_sidebar(t)
        active_policy, shift_len_global = self._render_policy_sidebar(t)
        self._render_pipeline_sidebar(t, df_snaps, df_chain, df_dq, active_policy, shift_len_global)

        if df_chain.empty and df_mf50.empty and df_cm01.empty and df_mb52.empty:
            st.info(t["empty_db_info"])
            st.stop()

        df_chain_calc = pd.DataFrame()
        if not df_chain.empty:
            df_chain_calc = df_chain.copy()
            stk_arr = df_chain_calc["BESTAND_MB52"].astype(float).to_numpy()
            min_cov_arr = np.minimum(
                df_chain_calc["REICHWEITE_PLAN"].astype(float).to_numpy(),
                df_chain_calc["REICHWEITE_WORST_CASE"].astype(float).to_numpy(),
            )
            df_chain_calc["STATUS_CODE"] = np.where(
                (stk_arr <= 0) | (min_cov_arr < active_policy.immediate_shortage_days),
                STATUS_IMMEDIATE,
                np.where(
                    min_cov_arr < active_policy.critical_days,
                    STATUS_CRITICAL,
                    np.where(min_cov_arr < active_policy.watch_days, STATUS_WATCH, STATUS_COVERED),
                ),
            )
            df_chain_calc["STATUS"] = df_chain_calc["STATUS_CODE"].map(t["status_map"])
            df_chain_calc["BEDARFSPROFIL"] = df_chain_calc["PROFILE_CODE"].map(t["profile_map"])

        # Order tabs so the user's chosen default landing tab appears first and opens automatically
        ordered_tab_ids = [default_tab_id] + [tid for tid in visible_tab_ids if tid != default_tab_id]
        tab_label_lookup = {
            "TAB1": t["tab1_title"],
            "TAB2": t["tab2_title"],
            "TAB3": t["tab3_title"],
            "TAB4": t["tab4_title"],
            "TAB5": t["tab5_title"],
            "TAB6": t["tab6_title"],
        }
        tab_containers = st.tabs([tab_label_lookup[tid] for tid in ordered_tab_ids])

        for tid, container in zip(ordered_tab_ids, tab_containers):
            with container:
                if tid == "TAB1":
                    self._render_tab1(t, df_chain_calc, active_policy)
                elif tid == "TAB2":
                    self._render_tab2(t, df_chain_calc, df_snaps, active_policy, shift_len_global)
                elif tid == "TAB3":
                    self._render_tab3(t, df_chain_calc if not df_chain_calc.empty else df_chain, df_mf50, df_mb52)
                elif tid == "TAB4":
                    self._render_tab4(t, df_chain_calc if not df_chain_calc.empty else df_chain, df_cap_matrix, df_cm01, df_cm02, active_policy, shift_len_global)
                elif tid == "TAB5":
                    self._render_tab5(t, df_spares, df_chain_calc)
                elif tid == "TAB6":
                    self._render_tab6(t, df_chain_calc if not df_chain_calc.empty else df_chain, df_daily_dem, active_policy)


if __name__ == "__main__":
    dashboard = SupplyChainDashboard(DEFAULT_CONFIG)
    dashboard.render()