from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Tuple
import math
import numpy as np
import pandas as pd

SERVICE_LEVEL_Z = {
    0.90: 1.282,
    0.95: 1.645,
    0.975: 1.960,
    0.98: 2.054,
    0.99: 2.326,
    0.995: 2.576,
}


def z_score_for_service_level(service_level: float) -> float:
    """Returns exact or rational-approximated normal Z-score without requiring SciPy."""
    sl = min(0.999, max(0.50, float(service_level)))
    if sl in SERVICE_LEVEL_Z:
        return SERVICE_LEVEL_Z[sl]
    a = [2.50662823884, -18.61500062529, 41.39119773534, -25.44106049637]
    b = [-8.47351093090, 23.08336743743, -21.06224101826, 3.13082909833]
    c = [
        0.3374754822726147, 0.9761690190917186, 0.1607979714918209,
        0.0276438810333863, 0.0038405729373609, 0.0003951896511919,
        0.0000321767881768, 0.0000002888167364, 0.0000003960315187,
    ]
    y = sl - 0.5
    if abs(y) < 0.42:
        r = y * y
        num = y * (((a[3] * r + a[2]) * r + a[1]) * r + a[0])
        den = (((b[3] * r + b[2]) * r + b[1]) * r + b[0]) * r + 1.0
        return round(num / den, 4)
    r = (1.0 - sl) if y > 0 else sl
    r = math.log(-math.log(r))
    x = c[0] + r * (c[1] + r * (c[2] + r * (c[3] + r * (c[4] + r * (c[5] + r * (c[6] + r * (c[7] + r * c[8])))))))
    return round(x if y > 0 else -x, 4)


def simple_exponential_smoothing(values: List[float], alpha: float = 0.30) -> Tuple[float, float]:
    """
    Runs Simple Exponential Smoothing (SES) on a chronological demand window.
    Returns (forecast_level_per_day, one_step_forecast_rmse).
    """
    if not values:
        return 0.0, 0.0
    a = min(0.95, max(0.05, float(alpha)))
    level = float(values[0])
    sq_errors: List[float] = []
    for actual in values[1:]:
        err = float(actual) - level
        sq_errors.append(err * err)
        level = a * float(actual) + (1.0 - a) * level
    rmse = math.sqrt(sum(sq_errors) / len(sq_errors)) if sq_errors else float(np.std(values, ddof=1)) if len(values) > 1 else level * 0.25
    return round(max(0.0, level), 3), round(max(0.0, rmse), 3)


def croston_sba_forecast(values: List[float], alpha: float = 0.25) -> Tuple[float, float]:
    """
    Syntetos-Boylan Approximation (SBA) for intermittent / sporadic demand series
    (e.g., spare parts or slow-moving retail SKUs with >= 35% zero-demand periods).
    Returns (expected_daily_demand, std_daily_demand).
    """
    if not values:
        return 0.0, 0.0
    non_zero_idx = [i for i, v in enumerate(values) if v > 0]
    if not non_zero_idx:
        return 0.0, 0.0

    a = min(0.90, max(0.05, float(alpha)))
    first_i = non_zero_idx[0]
    z_est = float(values[first_i])
    p_est = float(first_i + 1)
    prev_i = first_i

    for idx in non_zero_idx[1:]:
        interval = float(idx - prev_i)
        z_est = a * float(values[idx]) + (1.0 - a) * z_est
        p_est = a * interval + (1.0 - a) * p_est
        prev_i = idx

    # SBA debiasing factor: (1 - alpha / 2) * (z / p)
    daily_rate = (1.0 - (a / 2.0)) * (z_est / max(1.0, p_est))
    std_val = float(np.std(values, ddof=1)) if len(values) > 1 else daily_rate * 0.5
    return round(max(0.0, daily_rate), 3), round(max(0.0, std_val), 3)


def calculate_dynamic_safety_stock(
    mean_daily_demand: float,
    std_daily_demand: float,
    lead_time_days: float,
    lead_time_std_days: float = 0.0,
    service_level: float = 0.95,
) -> Tuple[float, float, float]:
    """
    Statistical Safety Stock (SS) and Reorder Point (ROP) under combined
    demand variance and supplier/production lead-time variance:
        SS = Z * sqrt(L * sigma_D^2 + D_bar^2 * sigma_L^2)
        ROP = D_bar * L + SS
    """
    d_bar = max(0.0, float(mean_daily_demand))
    sigma_d = max(0.0, float(std_daily_demand))
    lt = max(0.0, float(lead_time_days))
    sigma_lt = max(0.0, float(lead_time_std_days))
    z = z_score_for_service_level(service_level)

    variance_term = (lt * (sigma_d ** 2)) + ((d_bar ** 2) * (sigma_lt ** 2))
    safety_stock = round(z * math.sqrt(max(0.0, variance_term)), 2)
    reorder_point = round((d_bar * lt) + safety_stock, 2)
    return z, safety_stock, reorder_point


@dataclass(frozen=True)
class ForecastAndReplenishmentRow:
    matnr: str
    maktx: str
    mtart: str
    profile_code: str
    linie: str
    arbeitsplatz: str
    varianten: str
    model_used: str
    history_days_used: int
    forecast_horizon_days: int
    current_stock: float
    plan_daily_demand: float
    forecast_daily_demand: float
    demand_std_daily: float
    cv_demand: float
    forecast_horizon_total: float
    lead_time_days: float
    lead_time_std_days: float
    service_level_pct: float
    z_score: float
    dynamic_safety_stock: float
    reorder_point_qty: float
    stock_vs_rop_qty: float
    projected_stockout_date: Optional[str]
    dynamic_reorder_date: Optional[str]
    days_until_reorder: Optional[float]
    action_code: str


def evaluate_material_forecast_and_ss(
    matnr: str,
    maktx: str,
    mtart: str,
    profile_code: str,
    linie: str,
    arbeitsplatz: str,
    varianten: str,
    current_stock: float,
    demand_series: List[Tuple[str, float]],
    fallback_daily_demand: float,
    history_window_days: int = 30,
    forecast_horizon_days: int = 14,
    alpha: float = 0.30,
    service_level: float = 0.95,
    lead_time_days: float = 5.0,
    lead_time_std_days: float = 1.0,
    base_date: Optional[str] = None,
    max_horizon_bdays: int = 180,
) -> ForecastAndReplenishmentRow:
    """
    Evaluates demand forecast + dynamic safety stock + dynamic reorder date
    across an explicit lookback/planning window H_hist and forward horizon H_fcst.
    """
    start_ts = pd.Timestamp(base_date or datetime.now().strftime("%Y-%m-%d"))
    if start_ts.weekday() >= 5:
        start_ts = start_ts + pd.offsets.BDay(1)

    sorted_series = sorted(demand_series, key=lambda x: x[0])
    window_slice = sorted_series[-max(1, int(history_window_days)):] if sorted_series else []
    vals = [max(0.0, float(q)) for _, q in window_slice]

    if not vals and fallback_daily_demand > 0:
        vals = [float(fallback_daily_demand)]

    zero_ratio = (sum(1 for v in vals if v <= 0) / len(vals)) if vals else 1.0
    if not vals or sum(vals) <= 0:
        model_used = "NONE"
        fcst_daily = 0.0
        sigma_d = 0.0
    elif zero_ratio >= 0.35 or profile_code in ("SPARE", "HYBRID"):
        model_used = "CROSTON_SBA"
        fcst_daily, sigma_d = croston_sba_forecast(vals, alpha=alpha)
    else:
        model_used = "SES_SMOOTHING"
        fcst_daily, sigma_d = simple_exponential_smoothing(vals, alpha=alpha)

    cv_val = round(sigma_d / fcst_daily, 2) if fcst_daily > 0 else 0.0
    fcst_total = round(fcst_daily * max(1, int(forecast_horizon_days)), 2)

    z_val, ss_qty, rop_qty = calculate_dynamic_safety_stock(
        mean_daily_demand=fcst_daily,
        std_daily_demand=sigma_d,
        lead_time_days=lead_time_days,
        lead_time_std_days=lead_time_std_days,
        service_level=service_level,
    )
    stock_vs_rop = round(float(current_stock) - rop_qty, 2)

    if fcst_daily <= 0:
        return ForecastAndReplenishmentRow(
            matnr=matnr,
            maktx=maktx,
            mtart=mtart,
            profile_code=profile_code,
            linie=linie,
            arbeitsplatz=arbeitsplatz,
            varianten=varianten,
            model_used=model_used,
            history_days_used=len(vals),
            forecast_horizon_days=int(forecast_horizon_days),
            current_stock=round(float(current_stock), 2),
            plan_daily_demand=round(float(fallback_daily_demand), 2),
            forecast_daily_demand=0.0,
            demand_std_daily=0.0,
            cv_demand=0.0,
            forecast_horizon_total=0.0,
            lead_time_days=float(lead_time_days),
            lead_time_std_days=float(lead_time_std_days),
            service_level_pct=round(service_level * 100, 1),
            z_score=z_val,
            dynamic_safety_stock=0.0,
            reorder_point_qty=0.0,
            stock_vs_rop_qty=round(float(current_stock), 2),
            projected_stockout_date=None,
            dynamic_reorder_date=None,
            days_until_reorder=None,
            action_code="NO_DEMAND",
        )

    # Simulate forward consumption using explicit series dates if present, then forecast daily rate
    rem = float(current_stock)
    elapsed_bdays = 0.0
    reorder_dt_str: Optional[str] = start_ts.strftime("%Y-%m-%d") if current_stock <= rop_qty else None
    days_to_rop: Optional[float] = 0.0 if current_stock <= rop_qty else None
    stockout_dt_str: Optional[str] = start_ts.strftime("%Y-%m-%d") if current_stock <= 0 else None
    last_ts = start_ts

    if stockout_dt_str is None:
        for d_iso, q_raw in sorted_series:
            dt = pd.Timestamp(d_iso)
            last_ts = dt
            q_eff = max(0.0, float(q_raw)) if model_used == "SES_SMOOTHING" else fcst_daily
            if q_eff <= 0:
                elapsed_bdays += 1.0
                continue
            if reorder_dt_str is None and (rem - q_eff) <= rop_qty:
                frac = max(0.0, (rem - rop_qty) / q_eff)
                days_to_rop = round(elapsed_bdays + frac, 2)
                reorder_dt_str = d_iso
            if rem < q_eff:
                stockout_dt_str = d_iso
                rem = 0.0
                break
            rem -= q_eff
            elapsed_bdays += 1.0

    if stockout_dt_str is None and fcst_daily > 0:
        cursor = (last_ts + pd.offsets.BDay(1)) if sorted_series else start_ts
        for _ in range(max_horizon_bdays):
            if reorder_dt_str is None and (rem - fcst_daily) <= rop_qty:
                frac = max(0.0, (rem - rop_qty) / fcst_daily)
                days_to_rop = round(elapsed_bdays + frac, 2)
                reorder_dt_str = cursor.strftime("%Y-%m-%d")
            if rem < fcst_daily:
                stockout_dt_str = cursor.strftime("%Y-%m-%d")
                rem = 0.0
                break
            rem -= fcst_daily
            elapsed_bdays += 1.0
            cursor = cursor + pd.offsets.BDay(1)

    if current_stock <= ss_qty:
        action_code = "ORDER_NOW_BELOW_SS"
    elif current_stock <= rop_qty:
        action_code = "ORDER_NOW_ROP"
    elif days_to_rop is not None and days_to_rop <= 3.0:
        action_code = "ORDER_SOON_3D"
    else:
        action_code = "BUFFER_OK"

    return ForecastAndReplenishmentRow(
        matnr=matnr,
        maktx=maktx,
        mtart=mtart,
        profile_code=profile_code,
        linie=linie,
        arbeitsplatz=arbeitsplatz,
        varianten=varianten,
        model_used=model_used,
        history_days_used=len(vals),
        forecast_horizon_days=int(forecast_horizon_days),
        current_stock=round(float(current_stock), 2),
        plan_daily_demand=round(float(fallback_daily_demand), 2),
        forecast_daily_demand=round(fcst_daily, 2),
        demand_std_daily=round(sigma_d, 2),
        cv_demand=cv_val,
        forecast_horizon_total=fcst_total,
        lead_time_days=float(lead_time_days),
        lead_time_std_days=float(lead_time_std_days),
        service_level_pct=round(service_level * 100, 1),
        z_score=z_val,
        dynamic_safety_stock=ss_qty,
        reorder_point_qty=rop_qty,
        stock_vs_rop_qty=stock_vs_rop,
        projected_stockout_date=stockout_dt_str,
        dynamic_reorder_date=reorder_dt_str,
        days_until_reorder=days_to_rop,
        action_code=action_code,
    )


def build_forecast_dataframe(
    df_chain: pd.DataFrame,
    df_daily_demand: pd.DataFrame,
    history_window_days: int = 30,
    forecast_horizon_days: int = 14,
    alpha: float = 0.30,
    service_level: float = 0.95,
    lead_time_days: float = 5.0,
    lead_time_std_days: float = 1.0,
) -> pd.DataFrame:
    """Builds the complete Forecast & Dynamic Safety Stock DataFrame from persisted tables."""
    if df_chain.empty:
        return pd.DataFrame()

    series_by_mat: Dict[str, List[Tuple[str, float]]] = {}
    if df_daily_demand is not None and not df_daily_demand.empty:
        for matnr, grp in df_daily_demand.groupby("MATNR"):
            grp_sorted = grp.sort_values("ISO_DATE")
            series_by_mat[str(matnr)] = list(
                zip(grp_sorted["ISO_DATE"].astype(str), grp_sorted["DEMAND_QTY"].astype(float))
            )

    rows = []
    for _, r in df_chain.iterrows():
        matnr = str(r.get("MATNR", ""))
        res = evaluate_material_forecast_and_ss(
            matnr=matnr,
            maktx=str(r.get("MAKTX", "")),
            mtart=str(r.get("MTART", "")),
            profile_code=str(r.get("PROFILE_CODE", "SERIES")),
            linie=str(r.get("LINIE", "")),
            arbeitsplatz=str(r.get("ARBEITSPLATZ", "")),
            varianten=str(r.get("VARIANTEN", "")),
            current_stock=float(r.get("BESTAND_MB52", 0.0) or 0.0),
            demand_series=series_by_mat.get(matnr, []),
            fallback_daily_demand=float(r.get("PLAN_TAGESBEDARF", 0.0) or 0.0),
            history_window_days=history_window_days,
            forecast_horizon_days=forecast_horizon_days,
            alpha=alpha,
            service_level=service_level,
            lead_time_days=lead_time_days,
            lead_time_std_days=lead_time_std_days,
            base_date=str(r.get("BASE_DATE", "")) or None,
        )
        rows.append(res.__dict__)

    df_out = pd.DataFrame(rows)
    if not df_out.empty:
        df_out = df_out.sort_values(["STOCK_VS_ROP_QTY" if "STOCK_VS_ROP_QTY" in df_out.columns else "stock_vs_rop_qty", "matnr"])
    return df_out

def apply_lot_size_and_residual_rule(
    net_demand_qty: float,
    target_safety_stock: float,
    lot_size_type: str = "EX",
    rounding_value: Optional[float] = None,
    min_lot_size: Optional[float] = None,
    fixed_lot_size: Optional[float] = None,
    max_stock_qty: Optional[float] = None,
    current_position_qty: Optional[float] = None,
    residual_relax_threshold_ratio: float = 0.15,
    z_score: float = 1.645,
) -> dict:
    """
    Applies SAP-like lot-sizing (EX, FX, HB), rounding values (BSTRF, e.g. coils),
    and the economic coil-residual trade-off: if rounding up by one full coil only
    covers a small safety-stock residual (<= threshold * rounding_value), avoid buying
    the extra coil and report the realized safety stock & effective service level.
    """
    net_q = max(0.0, float(net_demand_qty))
    ss_req = max(0.0, float(target_safety_stock))
    ls_type = (lot_size_type or "EX").upper()
    round_unit = float(rounding_value) if (rounding_value and rounding_value > 0) else 0.0
    min_lot = float(min_lot_size) if (min_lot_size and min_lot_size > 0) else 0.0
    fix_lot = float(fixed_lot_size) if (fixed_lot_size and fixed_lot_size > 0) else 0.0
    max_stk = float(max_stock_qty) if (max_stock_qty and max_stock_qty > 0) else 0.0

    # Base requirement before safety stock vs. including safety stock
    base_raw = net_q
    full_raw = net_q + ss_req
    if ls_type == "HB" and max_stk > 0 and current_position_qty is not None:
        base_raw = max(0.0, max_stk - float(current_position_qty))
        full_raw = max(base_raw, max_stk - max(0.0, float(current_position_qty) - ss_req))

    def _quantize(qty: float) -> float:
        if qty <= 0:
            return 0.0
        q = max(qty, min_lot)
        if ls_type == "FX" and fix_lot > 0:
            return round(math.ceil(q / fix_lot) * fix_lot, 2)
        if round_unit > 0:
            return round(math.ceil(q / round_unit) * round_unit, 2)
        return round(q, 2)

    q_base = _quantize(base_raw)
    q_full = _quantize(full_raw)

    coil_saved = False
    ss_shortfall = 0.0
    realized_ss = ss_req
    effective_sl_pct = round(min(99.9, max(50.0, (0.5 + 0.5 * math.erf(z_score / math.sqrt(2.0))) * 100.0)), 1)

    if round_unit > 0 and q_full > q_base and ss_req > 0:
        # Check if an extra rounding increment (e.g. an entire coil) was added solely for safety stock
        extra_added_for_ss = max(0.0, q_full - q_base)
        shortfall_if_skip_extra = max(0.0, (net_q + ss_req) - q_base)
        if extra_added_for_ss >= 0.8 * round_unit and shortfall_if_skip_extra <= (residual_relax_threshold_ratio * round_unit):
            coil_saved = True
            q_order = q_base
            realized_ss = round(max(0.0, q_base - net_q), 2)
            ss_shortfall = round(max(0.0, ss_req - realized_ss), 2)
            if ss_req > 0:
                eff_z = z_score * (realized_ss / ss_req)
                effective_sl_pct = round(min(99.9, max(50.0, (0.5 + 0.5 * math.erf(eff_z / math.sqrt(2.0))) * 100.0)), 1)
        else:
            q_order = q_full
    else:
        q_order = q_full

    return {
        "order_qty_recommended": q_order,
        "order_qty_without_coil_relax": q_full,
        "coil_saved": coil_saved,
        "realized_safety_stock": realized_ss,
        "ss_shortfall_qty": ss_shortfall,
        "effective_service_level_pct": effective_sl_pct,
    }