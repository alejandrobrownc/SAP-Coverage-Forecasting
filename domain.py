import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple
import pandas as pd

# Canonical internal codes (decoupled from UI language DE/EN)
STATUS_IMMEDIATE = "IMMEDIATE_SHORTAGE"
STATUS_CRITICAL = "CRITICAL"
STATUS_WATCH = "WATCH"
STATUS_COVERED = "COVERED"

EOP_UNDER = "EOP_UNDER"
EOP_TIGHT = "EOP_TIGHT"
EOP_FULL = "EOP_FULL"

PROFILE_SERIES = "SERIES"
PROFILE_HYBRID = "HYBRID"
PROFILE_SPARE = "SPARE"

TAB_IDS = ("TAB1", "TAB2", "TAB3", "TAB4", "TAB5", "TAB6")


def parse_year_week(woche_str: str) -> Tuple[int, int]:
    """Parses 'WW.YYYY' into a sortable (year, week) integer tuple."""
    m = re.match(r"^\s*(\d{1,2})\.(\d{4})\s*$", str(woche_str or ""))
    if not m:
        return (9999, 99)
    kw, yr = int(m.group(1)), int(m.group(2))
    return (yr, kw)


@dataclass(frozen=True)
class RepositoryConfig:
    """Central configuration for SQLite database and table names."""
    db_name: str = "sap_pp_showcase.db"
    tbl_chain: str = "Z_REAL_SAP_CHAIN"
    tbl_spares: str = "Z_REAL_SPARE_PARTS"
    tbl_snapshots: str = "Z_IMPORT_SNAPSHOTS"
    tbl_mf50: str = "Z_REAL_MF50"
    tbl_md04: str = "Z_REAL_MD04"
    tbl_cm01: str = "Z_REAL_CM01"
    tbl_cm02: str = "Z_REAL_CM02"
    tbl_mb52: str = "Z_REAL_MB52"
    tbl_wc_map: str = "Z_REAL_LINE_WC_MAP"
    tbl_cap_matrix: str = "Z_REAL_FERT_STAGE_CAP"
    tbl_dq_issues: str = "Z_DATA_QUALITY_ISSUES"
    tbl_daily_demand: str = "Z_REAL_DAILY_DEMAND"
    tbl_marc: str = "Z_REAL_MARC"
    tbl_md04_receipts: str = "Z_REAL_MD04_RECEIPTS"


@dataclass(frozen=True)
class PlantPolicy:
    """Parameterized plant & replenishment policy using canonical internal codes."""
    immediate_shortage_days: float = 1.0
    critical_days: float = 3.0
    watch_days: float = 7.0
    eop_min_coverage_pct: float = 100.0
    eop_buffer_coverage_pct: float = 120.0
    hybrid_zero_demand_ratio: float = 0.35
    sporadic_zero_demand_ratio: float = 0.65
    workdays_per_week: float = 5.0
    review_horizon_days: int = 10
    max_simulation_bdays: int = 180
    # Forecasting & Dynamic Safety Stock defaults
    forecast_history_days: int = 30
    forecast_horizon_days: int = 14
    forecast_alpha: float = 0.30
    service_level_pct: float = 95.0
    default_lead_time_days: float = 5.0
    default_lead_time_std_days: float = 1.0
    include_lead_time_and_avis: bool = False
    include_avis_in_coverage: bool = True
    residual_relax_threshold_ratio: float = 0.15
    aftermarket_keywords: Tuple[str, ...] = ("ERSATZ", "SPARE", "AFTERMARKET", "EOP", "SERIENAUSLAUF")
    aftermarket_mtarts: Tuple[str, ...] = ("ERSA", "UNBW")

    def evaluate_series_code(self, stock: float, min_cov_days: float) -> str:
        if stock <= 0 or min_cov_days < self.immediate_shortage_days:
            return STATUS_IMMEDIATE
        if min_cov_days < self.critical_days:
            return STATUS_CRITICAL
        if min_cov_days < self.watch_days:
            return STATUS_WATCH
        return STATUS_COVERED

    def evaluate_eop_code(self, coverage_pct: float) -> str:
        if coverage_pct < self.eop_min_coverage_pct:
            return EOP_UNDER
        if coverage_pct < self.eop_buffer_coverage_pct:
            return EOP_TIGHT
        return EOP_FULL


DEFAULT_CONFIG = RepositoryConfig()
DEFAULT_POLICY = PlantPolicy()


@dataclass(frozen=True)
class ShiftModel:
    """Derives shift tier/model from weekly capacity hours and shift length."""
    weekly_hours: float
    shift_length_h: float = 8.0
    workdays_per_week: float = 5.0

    @property
    def shifts_per_week(self) -> float:
        return round(self.weekly_hours / self.shift_length_h, 2) if self.shift_length_h > 0 else 0.0

    @property
    def shifts_per_day(self) -> float:
        if self.workdays_per_week <= 0 or self.shift_length_h <= 0 or self.weekly_hours <= 0:
            return 0.0
        raw_spd = (self.weekly_hours / self.shift_length_h) / self.workdays_per_week
        if raw_spd < 0.85:
            return round(raw_spd, 2)
        return float(min(3, max(1, int(round(raw_spd)))))

    @property
    def label(self) -> str:
        if self.weekly_hours <= 0:
            return "Inactive (0h)"
        spw = self.shifts_per_week
        if (spw / max(self.workdays_per_week, 1.0)) < 0.85:
            return f"Cell/Island ({self.weekly_hours:g}h/wk · {spw:g}×{self.shift_length_h:g}h)"
        tier = int(self.shifts_per_day)
        return f"{tier}-Shift ({self.shift_length_h:g}h · {spw:g} sh/wk)"

    @property
    def short_tag(self) -> str:
        if self.weekly_hours <= 0:
            return "0h"
        if (self.shifts_per_week / max(self.workdays_per_week, 1.0)) < 0.85:
            return f"Cell {self.weekly_hours:g}h/wk"
        return f"{int(self.shifts_per_day)}-Shift ({self.shift_length_h:g}h)"


@dataclass
class BOMEdge:
    parent: "Material"
    child: "Material"
    qty_per_parent: float
    level: int


@dataclass
class MF50PeriodMetric:
    """Period metric from MF50 including derived planned order quantity."""
    iso_date: str
    demand_qty: float
    avail_qty: Optional[float]
    derived_planned_qty: float


@dataclass
class WorkCenter:
    arbpl: str
    name: str = ""
    werk: str = ""
    produced_materials: Set[str] = field(default_factory=set)
    weekly_loads: List[dict] = field(default_factory=list)
    orders: List[dict] = field(default_factory=list)

    def is_aftermarket_wc(self, policy: PlantPolicy = DEFAULT_POLICY) -> bool:
        txt = f"{self.arbpl} {self.name}".upper()
        return any(k.upper() in txt for k in policy.aftermarket_keywords)

    def primary_weekly_capacity_h(self, fallback_h: float) -> float:
        if not self.weekly_loads:
            return fallback_h
        sorted_w = sorted(self.weekly_loads, key=lambda x: parse_year_week(x.get("WOCHE", "")))
        return float(sorted_w[0].get("ANGEBOT_H", fallback_h) or fallback_h)

    def material_rate_per_hour(self, matnr: str) -> float:
        mat_orders = [o for o in self.orders if o["MATNR"] == matnr and o["BEDARF_H"] > 0]
        target = mat_orders if mat_orders else [o for o in self.orders if o["BEDARF_H"] > 0]
        if not target:
            return 0.0
        tot_qty = sum(o["BED_MNG"] for o in target)
        tot_h = sum(o["BEDARF_H"] for o in target)
        return round(tot_qty / tot_h, 2) if tot_h > 0 else 0.0

    def hours_per_unit(self, matnr: str) -> float:
        r = self.material_rate_per_hour(matnr)
        return (1.0 / r) if r > 0 else 0.0

    def daily_planned_hours_by_date(self, workdays_per_week: float = 5.0) -> Dict[str, float]:
        """Returns planned capacity load (h) per date from CM02 orders,
        with fallback to weekly CM01 hours distributed across workdays."""
        by_date: Dict[str, float] = {}
        for o in self.orders:
            h_val = float(o.get("BEDARF_H", 0.0) or 0.0)
            if h_val <= 0:
                continue
            dt_iso = o.get("ISO_END") or o.get("ISO_START") or ""
            if dt_iso:
                by_date[dt_iso] = round(by_date.get(dt_iso, 0.0) + h_val, 3)

        if by_date:
            return by_date

        wd = max(1.0, float(workdays_per_week))
        n_workdays = min(int(math.ceil(wd)), 7)
        for wl in self.weekly_loads:
            w_str = str(wl.get("WOCHE", ""))
            m = re.match(r"^\s*(\d{1,2})\.(\d{4})\s*$", w_str)
            if not m:
                continue
            kw, yr = int(m.group(1)), int(m.group(2))
            try:
                monday = datetime.fromisocalendar(yr, kw, 1)
            except ValueError:
                continue
            daily_h = float(wl.get("BEDARF_H", 0.0) or 0.0) / wd
            for d_idx in range(n_workdays):
                day_iso = (monday + pd.Timedelta(days=d_idx)).strftime("%Y-%m-%d")
                by_date[day_iso] = round(by_date.get(day_iso, 0.0) + daily_h, 3)
        return by_date

    def peak_daily_load_pct(self, horizon_days: int = 10, workdays_per_week: float = 5.0) -> float:
        if not self.weekly_loads:
            return 0.0
        weeks_needed = max(1, math.ceil(horizon_days / max(workdays_per_week, 1.0)))
        sorted_w = sorted(self.weekly_loads, key=lambda x: parse_year_week(x.get("WOCHE", "")))
        sub = sorted_w[:weeks_needed]
        return max((float(w.get("BELAST_PCT", 0.0)) for w in sub), default=0.0)


@dataclass
class Material:
    matnr: str
    maktx: str = ""
    mtart: str = "HALB"
    stock_mb52: float = 0.0
    daily_demand_series: List[Tuple[str, float]] = field(default_factory=list)
    mf50_series: List[MF50PeriodMetric] = field(default_factory=list)
    order_refs: Set[str] = field(default_factory=set)
    direct_daily_demand: float = 0.0
    max_daily_demand_horizon: float = 0.0
    max_derived_planned_horizon: float = 0.0
    total_derived_planned_horizon: float = 0.0
    total_open_horizon_demand: float = 0.0
    zero_demand_ratio: float = 0.0
    demand_peaks_count: int = 0
    first_mf50_shortage: Optional[str] = None
    work_centers: Set[str] = field(default_factory=set)
    children: List[BOMEdge] = field(default_factory=list)
    bom_levels: Set[int] = field(default_factory=set)
    root_usage_factors: Dict[str, float] = field(default_factory=dict)
    # Optional SAP MARC / MM60 / ME1M disposition & procurement parameters
    procurement_type: str = ""      # BESKZ: E (in-house), F (external), X (both)
    mrp_type: str = ""             # DISMM
    planned_delivery_days: Optional[float] = None   # PLIFZ (days)
    gr_processing_days: Optional[float] = None      # WEBAZ (days)
    inhouse_prod_days: Optional[float] = None       # DZEIT (days)
    transport_days: Optional[float] = None          # Optional transport time (days)
    lot_size_type: str = "EX"       # DISLS: EX, FX, HB, MB
    min_lot_size: Optional[float] = None            # BSTMI
    fixed_lot_size: Optional[float] = None          # BSTFE
    max_stock_qty: Optional[float] = None           # MABST
    rounding_value: Optional[float] = None          # BSTRF (e.g. coil size)
    static_safety_stock: Optional[float] = None     # EISBE
    safety_time_days: Optional[float] = None        # SHZET
    inbound_avis: List[Tuple[str, float, str]] = field(default_factory=list)  # (iso_date, qty, elem_type)

    @property
    def total_replenishment_lead_time(self) -> Optional[float]:
        """Computes total replenishment time from maintained SAP MARC/procurement fields."""
        proc = (self.procurement_type or "").upper()
        gr = float(self.gr_processing_days or 0.0)
        tr = float(self.transport_days or 0.0)
        if proc == "E":
            if self.inhouse_prod_days is None and self.gr_processing_days is None:
                return None
            return round(float(self.inhouse_prod_days or 0.0) + gr + tr, 2)
        if proc == "F":
            if self.planned_delivery_days is None and self.gr_processing_days is None and self.transport_days is None:
                return None
            return round(float(self.planned_delivery_days or 0.0) + gr + tr, 2)
        parts = [x for x in (self.planned_delivery_days, self.inhouse_prod_days, self.gr_processing_days, self.transport_days) if x is not None]
        if not parts:
            return None
        if proc == "X":
            base_lt = max(float(self.planned_delivery_days or 0.0), float(self.inhouse_prod_days or 0.0))
            return round(base_lt + gr + tr, 2)
        return round(sum(float(x) for x in parts), 2)

    @property
    def min_bom_level(self) -> int:
        return min(self.bom_levels) if self.bom_levels else 0

    @property
    def levels_label(self) -> str:
        if not self.bom_levels:
            return "Level 0"
        return ", ".join(f"Level {lvl}" for lvl in sorted(self.bom_levels))

    def add_child(self, child: "Material", qty: float, level: int):
        self.children.append(BOMEdge(parent=self, child=child, qty_per_parent=qty, level=level))
        child.bom_levels.add(level)

    def recompute_horizon_demand(self, horizon_days: int = 10, policy: PlantPolicy = DEFAULT_POLICY):
        w_days = max(1, int(horizon_days))
        if self.mf50_series:
            h_pts = self.mf50_series[:w_days]
            self.max_derived_planned_horizon = round(
                max((p.derived_planned_qty for p in h_pts), default=0.0), 2
            )
            self.total_derived_planned_horizon = round(
                sum(p.derived_planned_qty for p in h_pts), 2
            )

        if not self.daily_demand_series:
            return
        pos_days = [(d, q) for d, q in self.daily_demand_series if q > 0]
        if not pos_days:
            self.direct_daily_demand = 0.0
            self.max_daily_demand_horizon = 0.0
            return
        window = pos_days[:w_days]
        self.max_daily_demand_horizon = round(max(q for _, q in window), 2)
        if self.zero_demand_ratio >= policy.hybrid_zero_demand_ratio:
            cal_slice = self.daily_demand_series[:w_days]
            self.direct_daily_demand = round(sum(q for _, q in cal_slice) / len(cal_slice), 2)
        else:
            self.direct_daily_demand = round(sum(q for _, q in window) / len(window), 2)

    def machine_rate_per_hour(self, work_centers_registry: Dict[str, WorkCenter]) -> float:
        rates = []
        for ap in self.work_centers:
            wc = work_centers_registry.get(ap)
            if wc:
                r = wc.material_rate_per_hour(self.matnr)
                if r > 0:
                    rates.append(r)
        return round(min(rates), 2) if rates else 0.0

    def classify_demand_profile_code(
        self,
        work_centers_registry: Dict[str, WorkCenter],
        materials_registry: Dict[str, "Material"],
        policy: PlantPolicy = DEFAULT_POLICY
    ) -> str:
        has_aftermarket_wc = any(
            work_centers_registry.get(ap) and work_centers_registry[ap].is_aftermarket_wc(policy)
            for ap in self.work_centers
        )
        has_series_wc = any(
            work_centers_registry.get(ap) and not work_centers_registry[ap].is_aftermarket_wc(policy)
            for ap in self.work_centers
        )

        used_in_spare_root = False
        used_in_series_root = False
        for r_matnr in self.root_usage_factors.keys():
            if r_matnr == self.matnr:
                continue
            r_obj = materials_registry.get(r_matnr)
            if r_obj:
                if (
                    r_obj.mtart.upper() in policy.aftermarket_mtarts
                    or r_obj.zero_demand_ratio >= policy.sporadic_zero_demand_ratio
                    or any(
                        work_centers_registry.get(ap) and work_centers_registry[ap].is_aftermarket_wc(policy)
                        for ap in r_obj.work_centers
                    )
                ):
                    used_in_spare_root = True
                else:
                    used_in_series_root = True

        if (used_in_spare_root and used_in_series_root) or (has_aftermarket_wc and has_series_wc):
            return PROFILE_HYBRID
        if policy.hybrid_zero_demand_ratio <= self.zero_demand_ratio < policy.sporadic_zero_demand_ratio and self.total_open_horizon_demand > 0:
            return PROFILE_HYBRID
        if self.mtart.upper() in policy.aftermarket_mtarts or has_aftermarket_wc or (used_in_spare_root and not used_in_series_root):
            return PROFILE_SPARE
        if self.zero_demand_ratio >= policy.sporadic_zero_demand_ratio and self.total_open_horizon_demand > 0:
            return PROFILE_SPARE
        return PROFILE_SERIES

    def plan_daily_demand(self, materials_registry: Dict[str, "Material"]) -> float:
        if not self.root_usage_factors:
            return round(self.direct_daily_demand, 2)
        total = 0.0
        for root_matnr, cum_factor in self.root_usage_factors.items():
            root_mat = materials_registry.get(root_matnr)
            root_dem = root_mat.direct_daily_demand if root_mat else 0.0
            total += root_dem * cum_factor
        if total == 0.0 and self.direct_daily_demand > 0:
            total = self.direct_daily_demand
        return round(total, 2)

    def max_derived_planned_in_horizon(self, materials_registry: Dict[str, "Material"]) -> float:
        if not self.root_usage_factors:
            return round(self.max_derived_planned_horizon, 2)
        total = 0.0
        for root_matnr, cum_factor in self.root_usage_factors.items():
            root_mat = materials_registry.get(root_matnr)
            root_max_po = root_mat.max_derived_planned_horizon if root_mat else 0.0
            total += root_max_po * cum_factor
        if total == 0.0 and self.max_derived_planned_horizon > 0:
            total = self.max_derived_planned_horizon
        return round(total, 2)

    def total_lifecycle_demand(self, materials_registry: Dict[str, "Material"]) -> float:
        if not self.root_usage_factors:
            return round(self.total_open_horizon_demand, 2)
        total = 0.0
        for root_matnr, cum_factor in self.root_usage_factors.items():
            root_mat = materials_registry.get(root_matnr)
            root_tot = root_mat.total_open_horizon_demand if root_mat else 0.0
            total += root_tot * cum_factor
        if total == 0.0 and self.total_open_horizon_demand > 0:
            total = self.total_open_horizon_demand
        return round(total, 2)


@dataclass
class ProductionLine:
    line_id: str
    name: str
    anchor_work_center: str
    variants: List[Material] = field(default_factory=list)
    member_work_centers: List[str] = field(default_factory=list)

    def highest_factor_variant_for(self, mat: Material) -> Tuple[Optional[Material], float]:
        best_var: Optional[Material] = None
        best_factor = 0.0
        for v in self.variants:
            f = mat.root_usage_factors.get(v.matnr, 0.0)
            if f > best_factor:
                best_factor = f
                best_var = v
        return best_var, best_factor

    def daily_worst_case_series_for(
        self,
        mat: Material,
        materials_registry: Dict[str, Material],
        work_centers_registry: Dict[str, WorkCenter],
        horizon_days: int = 10,
        workdays_per_week: float = 5.0
    ) -> Tuple[List[Tuple[str, float]], str]:
        best_var, best_factor = self.highest_factor_variant_for(mat)
        if not best_var or best_factor <= 0:
            return [], "-"

        wc_obj = work_centers_registry.get(self.anchor_work_center)
        h_per_unit = wc_obj.hours_per_unit(best_var.matnr) if wc_obj else 0.0
        cap_by_day = wc_obj.daily_planned_hours_by_date(workdays_per_week) if wc_obj else {}

        day_plan_units: Dict[str, float] = {}
        for v in self.variants:
            for d_iso, q_val in v.daily_demand_series[:max(1, int(horizon_days))]:
                if q_val > 0:
                    day_plan_units[d_iso] = day_plan_units.get(d_iso, 0.0) + q_val

        all_days = sorted(set(day_plan_units.keys()) | set(cap_by_day.keys()))[:max(1, int(horizon_days))]
        series: List[Tuple[str, float]] = []
        for d_iso in all_days:
            planned_units_day = day_plan_units.get(d_iso, 0.0)
            planned_h_day = cap_by_day.get(d_iso, 0.0)
            if h_per_unit > 0 and planned_h_day > 0:
                effective_var_units = planned_h_day / h_per_unit
            else:
                effective_var_units = planned_units_day
            wc_qty_day = round(effective_var_units * best_factor, 3)
            if wc_qty_day > 0:
                series.append((d_iso, wc_qty_day))

        return series, f"{best_var.matnr} (×{best_factor:g})"


class PlantInfrastructure:
    def __init__(self, shift_length_h: float = 8.0, policy: PlantPolicy = DEFAULT_POLICY):
        self.werks: Set[str] = set()
        self.base_date: str = ""
        self.shift_length_h: float = shift_length_h
        self.policy: PlantPolicy = policy
        self.materials: Dict[str, Material] = {}
        self.work_centers: Dict[str, WorkCenter] = {}
        self.lines: List[ProductionLine] = []

    def get_or_create_material(self, matnr: str, maktx: str = "", mtart: str = "") -> Material:
        if matnr not in self.materials:
            self.materials[matnr] = Material(matnr=matnr, maktx=maktx or matnr, mtart=mtart or "HALB")
        else:
            m = self.materials[matnr]
            if maktx and m.maktx == matnr:
                m.maktx = maktx
            if mtart:
                m.mtart = mtart
        return self.materials[matnr]

    def get_or_create_work_center(self, arbpl: str, name: str = "", werk: str = "") -> WorkCenter:
        if arbpl not in self.work_centers:
            self.work_centers[arbpl] = WorkCenter(arbpl=arbpl, name=name, werk=werk)
        else:
            wc = self.work_centers[arbpl]
            if name and not wc.name:
                wc.name = name
            if werk and not wc.werk:
                wc.werk = werk
        if werk:
            self.werks.add(werk)
        return self.work_centers[arbpl]

    def explode_all_boms(self):
        roots = [m for m in self.materials.values() if m.mtart in ("FERT", "ERSA") and m.children]
        for m in self.materials.values():
            m.root_usage_factors.clear()
            if not m.bom_levels:
                m.bom_levels.add(0)

        def _dfs(curr: Material, root_matnr: str, cum_qty: float, depth: int, visited: Set[str]):
            if curr.matnr in visited:
                return
            curr.bom_levels.add(depth)
            curr.root_usage_factors[root_matnr] = curr.root_usage_factors.get(root_matnr, 0.0) + cum_qty
            next_visited = visited | {curr.matnr}
            for edge in curr.children:
                _dfs(edge.child, root_matnr, cum_qty * edge.qty_per_parent, depth + 1, next_visited)

        for r in roots:
            r.bom_levels.add(0)
            _dfs(r, r.matnr, 1.0, 0, set())

    def discover_production_lines(self):
        roots = sorted(
            [
                m for m in self.materials.values()
                if m.mtart in ("FERT", "ERSA") or (not m.root_usage_factors and m.total_open_horizon_demand > 0)
            ],
            key=lambda x: x.matnr
        )
        clusters: Dict[str, List[Material]] = {}
        for r in roots:
            sorted_aps = sorted(r.work_centers)
            anchor = sorted_aps[-1] if sorted_aps else f"FAM-{r.matnr}"
            clusters.setdefault(anchor, []).append(r)

        self.lines = []
        for idx, (anchor, variants) in enumerate(clusters.items(), start=1):
            wc_obj = self.work_centers.get(anchor)
            variant_ids = {v.matnr for v in variants}
            member_aps = set()
            if anchor in self.work_centers:
                member_aps.add(anchor)
            for m in self.materials.values():
                if variant_ids.intersection(set(m.root_usage_factors.keys())):
                    for ap in m.work_centers:
                        if ap in self.work_centers:
                            member_aps.add(ap)

            label = f"{anchor} ({wc_obj.name})" if (wc_obj and wc_obj.name) else anchor
            self.lines.append(ProductionLine(
                line_id=f"L{idx}",
                name=label,
                anchor_work_center=anchor,
                variants=variants,
                member_work_centers=sorted(member_aps)
            ))