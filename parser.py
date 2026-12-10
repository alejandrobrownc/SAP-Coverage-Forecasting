import re
import unicodedata
from typing import Dict, List, Optional
import pandas as pd
from domain import MF50PeriodMetric, Material, PlantInfrastructure


class SAPExportParser:
    @staticmethod
    def decode_bytes(raw_bytes: bytes) -> str:
        if not raw_bytes:
            return ""
        if raw_bytes.startswith(b"\xff\xfe") or raw_bytes.startswith(b"\xfe\xff"):
            txt = raw_bytes.decode("utf-16", errors="replace")
        elif raw_bytes.startswith(b"\xef\xbb\xbf"):
            txt = raw_bytes.decode("utf-8-sig", errors="replace")
        elif raw_bytes[:200].count(b"\x00") > 10:
            for enc in ("utf-16-le", "utf-16-be"):
                try:
                    txt = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    txt = ""
            else:
                txt = raw_bytes.decode("latin1", errors="replace")
        else:
            txt = ""
            for enc in ("utf-8", "cp1252", "latin1"):
                try:
                    txt = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if not txt:
                txt = raw_bytes.decode("latin1", errors="replace")
        return unicodedata.normalize("NFC", txt)

    @staticmethod
    def detect_delimiter(txt: str) -> str:
        sample = "\n".join(txt.splitlines()[:20])
        if sample.count("|") >= 10:
            return "|"
        return "\t" if sample.count("\t") >= sample.count(";") else ";"

    @classmethod
    def split_cols(cls, line: str, delim: str) -> List[str]:
        return [c.strip().strip('"') for c in line.split(delim)]

    @classmethod
    def detect_transaction(cls, raw_bytes: bytes) -> str:
        txt = cls.decode_bytes(raw_bytes)
        head = "\n".join(txt.splitlines()[:35])
        head_up = head.upper()

        if "AKTUELLE BEDARFS-/BESTANDSLISTE" in head_up or ("DISPOEL." in head_up and "ZUGANG/BEDARF" in head_up):
            return "MD04"
        if "AUFART" in head_up and "SOLLMENGE" in head_up and "ECKSTART" in head_up:
            return "COOIS"
        if "MEHRSTUFIGE STÜCKLISTE" in head_up or ("STUFE" in head_up and "KOMPONENTE" in head_up) or ("|STF|" in head_up and "OBJEKTKURZTEXT" in head_up):
            return "CS12"
        if "PLANUNGSTABLEAU" in head_up or "SUMME BEDARFE" in head_up or "VERFÜGBARE MENGE" in head_up:
            return "MF50"
        if "ARBEITSPLATZ" in head_up and "BEDVERURS" in head_up:
            return "CM02"
        if "ARBEITSPLATZ" in head_up and "ANGEBOT" in head_up:
            return "CM01"
        if "FREI VERWENDBAR" in head_up or ("LORT" in head_up and "MATERIAL" in head_up):
            return "MB52"
        if any(tok in head_up for tok in ("PLIFZ", "WEBAZ", "DZEIT", "BSTRF", "EISBE", "DISMM", "BESKZ", "DISLS")):
            return "MARC"
        return "UNKNOWN"

    @staticmethod
    def to_iso_date(date_str: str) -> Optional[str]:
        m = re.match(r"^(\d{2})\.(\d{2})\.(\d{2,4})$", str(date_str).strip())
        if not m:
            return None
        dd, mm, yy = m.groups()
        yyyy = f"20{yy}" if len(yy) == 2 else yy
        return f"{yyyy}-{mm}-{dd}"

    @staticmethod
    def parse_de_float(val_str: str) -> float:
        s = str(val_str).strip()
        neg = s.endswith("-")
        if neg:
            s = s[:-1]
        cleaned = s.replace(".", "").replace(",", ".")
        val = float(cleaned)
        return -val if neg else val

    def parse_cs12_into(self, raw_bytes: bytes, plant: PlantInfrastructure):
        txt = self.decode_bytes(raw_bytes)
        delim = self.detect_delimiter(txt)
        lines = txt.splitlines()
        root_mat, root_maktx = "", ""
        for line in lines[:20]:
            if delim == "|":
                m_mat = re.search(r"\bMaterial\s+([A-Z0-9\-_]+)", line)
                if m_mat:
                    root_mat = m_mat.group(1)
                m_bez = re.search(r"\bBezeichnung\s+(.+?)\s*$", line)
                if m_bez:
                    root_maktx = m_bez.group(1).strip()
                m_wrk = re.search(r"Werk/Verw\./Alt\.\s+(\d+)", line)
                if m_wrk:
                    plant.werks.add(m_wrk.group(1))
            else:
                parts = [p for p in self.split_cols(line, delim) if p]
                if len(parts) >= 2 and parts[0] == "Material":
                    root_mat = parts[1]
                elif len(parts) >= 2 and parts[0].startswith("Bezeichnung"):
                    root_maktx = parts[1]
                elif len(parts) >= 2 and parts[0] == "Werk":
                    plant.werks.add(parts[1])

        if not root_mat:
            return

        root_obj = plant.get_or_create_material(root_mat, root_maktx, "FERT")
        level_stack: Dict[int, Material] = {0: root_obj}

        for line in lines:
            cols = self.split_cols(line, delim)
            if len(cols) < 10:
                continue
            level = None
            lvl_idx = -1
            for idx_c, val_c in enumerate(cols[:4]):
                m = re.match(r"^\.+(\d+)$", val_c)
                if m:
                    level = int(m.group(1))
                    lvl_idx = idx_c
                    break
            if level is None:
                continue

            if len(cols) >= 18:
                matnr, maktx = cols[4], cols[6]
                qty_str, ptp = cols[8], cols[10]
                mart = cols[17] or "HALB"
            else:
                non_empty = [c for c in cols[lvl_idx + 1:] if c]
                if len(non_empty) < 4:
                    continue
                matnr, maktx, qty_str = non_empty[1], non_empty[2], non_empty[3]
                ptp = non_empty[5] if len(non_empty) > 5 else "L"
                mart = non_empty[-1] if non_empty[-1] in ("FERT", "HALB", "ROH", "ERSA") else "HALB"

            if ptp == "D" or not matnr or "DES" in matnr:
                continue
            try:
                qty = self.parse_de_float(qty_str)
            except ValueError:
                qty = 1.0

            child_obj = plant.get_or_create_material(matnr, maktx, mart)
            parent_obj = level_stack.get(level - 1, root_obj)
            parent_obj.add_child(child_obj, qty, level)
            level_stack[level] = child_obj

    def parse_mb52_into(self, raw_bytes: bytes, plant: PlantInfrastructure) -> pd.DataFrame:
        txt = self.decode_bytes(raw_bytes)
        delim = self.detect_delimiter(txt)
        rows = []
        curr_mat, curr_maktx, curr_werk = None, "", ""
        units = {"ST", "KG", "M", "L", "PC", "EA"}

        for line in txt.splitlines():
            if not line.strip() or line.strip().startswith("*"):
                continue
            non_empty = [c for c in self.split_cols(line, delim) if c]
            if not non_empty or non_empty[0] in ("Material", "LOrt"):
                continue

            if (
                len(non_empty) >= 3
                and re.match(r"^[A-Z0-9\-_]+$", non_empty[0])
                and non_empty[2].isdigit()
                and non_empty[-1] not in units
            ):
                curr_mat, curr_maktx, curr_werk = non_empty[0], non_empty[1], non_empty[2]
                plant.werks.add(curr_werk)
                plant.get_or_create_material(curr_mat, curr_maktx)
            elif curr_mat and len(non_empty) >= 3 and non_empty[-1] in units:
                lgort = non_empty[0]
                try:
                    qty = self.parse_de_float(non_empty[-2])
                except ValueError:
                    qty = 0.0
                mat_obj = plant.get_or_create_material(curr_mat, curr_maktx)
                mat_obj.stock_mb52 += qty
                rows.append({
                    "MATNR": curr_mat, "MAKTX": curr_maktx, "WERK": curr_werk,
                    "LGORT": lgort, "LABST": qty
                })
        return pd.DataFrame(rows)

    def parse_md04_into(self, raw_bytes: bytes, plant: PlantInfrastructure) -> pd.DataFrame:
        txt = self.decode_bytes(raw_bytes)
        matnr, maktx, mtart = "", "", "HALB"
        rows = []
        dem_by_day: Dict[str, float] = {}

        for raw_line in txt.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m_mat = re.match(r"^Material\s+([A-Z0-9\-_]+)\s+(.+?)(?:\s+Extras)?\s*$", line)
            if m_mat:
                matnr, maktx = m_mat.group(1).strip(), m_mat.group(2).strip()
                continue
            m_mart = re.search(r"Materialart\s+([A-Z]+)", line)
            if m_mart:
                mtart = m_mart.group(1).strip()
                continue
            m_dt = re.match(r"^Aktuelles Datum\s+(\d{2}\.\d{2}\.\d{4})", line)
            if m_dt:
                iso_d = self.to_iso_date(m_dt.group(1))
                if iso_d:
                    plant.base_date = min(plant.base_date, iso_d) if plant.base_date else iso_d
                continue

            m_row = re.match(r"^(\d{2}\.\d{2}\.\d{4})\s+([A-Za-z\-]+)\s+(.+)$", line)
            if m_row and matnr:
                iso_d = self.to_iso_date(m_row.group(1))
                el_type = m_row.group(2).strip()
                tokens = m_row.group(3).split()
                ref_doc = tokens[0] if tokens else ""
                m_obj = plant.get_or_create_material(matnr, maktx, mtart)
                if ref_doc and ("/LA" in ref_doc or "/FE" in ref_doc):
                    m_obj.order_refs.add(ref_doc.split("/")[0].lstrip("0"))

                nums = [
                    self.parse_de_float(t) for t in tokens[1:]
                    if re.match(r"^-?[\d\.]+(?:,\d+)?-?$", t) and not re.match(r"^\d{2}\.\d{2}\.\d{4}$", t)
                ]
                qty_val = nums[0] if nums else 0.0
                m_obj_curr = plant.get_or_create_material(matnr, maktx, mtart)
                if iso_d and el_type != "Best." and qty_val < 0:
                    abs_q = abs(qty_val)
                    dem_by_day[iso_d] = dem_by_day.get(iso_d, 0.0) + abs_q
                    rows.append({
                        "MATNR": matnr, "MAKTX": maktx, "REQ_DATE": iso_d,
                        "ELEM_TYPE": el_type, "REF_DOC": ref_doc, "QTY": abs_q
                    })
                elif iso_d and el_type != "Best." and qty_val > 0:
                    m_obj_curr.inbound_avis.append((iso_d, round(qty_val, 3), el_type))

        if matnr and dem_by_day and not plant.get_or_create_material(matnr, maktx, mtart).daily_demand_series:
            m_obj = plant.get_or_create_material(matnr, maktx, mtart)
            sorted_d = sorted(dem_by_day.items())
            m_obj.daily_demand_series = sorted_d
            m_obj.total_open_horizon_demand = round(sum(q for _, q in sorted_d), 2)
            m_obj.demand_peaks_count = len(sorted_d)
            m_obj.recompute_horizon_demand(plant.policy.review_horizon_days, plant.policy)

        return pd.DataFrame(rows)

    def parse_coois_into(self, raw_bytes: bytes, plant: PlantInfrastructure):
        txt = self.decode_bytes(raw_bytes)
        for raw_line in txt.splitlines():
            m = re.match(
                r"^(\d+)\s+([A-Z0-9\-_]+)\s+(LA|FE|YBM1|PP01)\s+\S+\s+\S+\s+(\d{4})\s+([\d\.,]+)\s+\S+\s+(\d{2}\.\d{2}\.\d{4})\s+(\d{2}\.\d{2}\.\d{4})",
                raw_line.strip()
            )
            if m:
                auftr, matnr, _, werk, _, start_d, end_d = m.groups()
                plant.werks.add(werk)
                m_obj = plant.get_or_create_material(matnr)
                m_obj.order_refs.add(auftr.lstrip("0"))
                for wc_obj in plant.work_centers.values():
                    for o in wc_obj.orders:
                        if str(o.get("AUFTRAG", "")).lstrip("0") == auftr.lstrip("0"):
                            o["ISO_START"] = self.to_iso_date(start_d) or ""
                            o["ISO_END"] = self.to_iso_date(end_d) or ""

    def parse_mf50_into(self, raw_bytes: bytes, plant: PlantInfrastructure) -> pd.DataFrame:
        txt = self.decode_bytes(raw_bytes)
        delim = self.detect_delimiter(txt)
        lines = [self.split_cols(l, delim) for l in txt.splitlines() if l.strip()]
        dates, matnr, maktx, rows = [], "", "", []
        for l in lines:
            first = l[0] if l else ""
            if first == "" and any(re.match(r"\d{2}\.\d{2}\.\d{2,4}", c) for c in l):
                dates = l
                iso_list = sorted([d for d in (self.to_iso_date(x) for x in dates) if d])
                if iso_list:
                    plant.base_date = min(plant.base_date, iso_list[0]) if plant.base_date else iso_list[0]
            elif dates and not matnr and first and first not in ("Verfügbare Menge", "Summe Bedarfe", "nicht zugeordnet"):
                parts = first.split(None, 1)
                matnr = parts[0]
                maktx = parts[1] if len(parts) > 1 else matnr
            elif dates and first:
                for i in range(2, min(len(dates), len(l))):
                    val_str = l[i]
                    if val_str and dates[i] and dates[i] != "<":
                        try:
                            val = self.parse_de_float(val_str)
                        except ValueError:
                            continue
                        rows.append({
                            "MATNR": matnr, "MAKTX": maktx, "ROW_TYPE": first,
                            "REQ_DATE": dates[i], "QTY": val
                        })

        df_mf = pd.DataFrame(rows)
        if not df_mf.empty and matnr:
            mat_obj = plant.get_or_create_material(matnr, maktx)
            df_mf["ISO_DATE"] = df_mf["REQ_DATE"].apply(self.to_iso_date)
            valid_mf = df_mf.dropna(subset=["ISO_DATE"]).copy()

            dem = valid_mf[valid_mf["ROW_TYPE"] == "Summe Bedarfe"].groupby("ISO_DATE", as_index=False)["QTY"].sum()
            avail = valid_mf[valid_mf["ROW_TYPE"] == "Verfügbare Menge"].groupby("ISO_DATE", as_index=False)["QTY"].last()

            if not dem.empty:
                dem_sorted = dem.sort_values("ISO_DATE").reset_index(drop=True)
                mat_obj.daily_demand_series = list(zip(dem_sorted["ISO_DATE"], dem_sorted["QTY"].abs()))
                total_slots = max(1, len(dem_sorted))
                zero_slots = int((dem_sorted["QTY"] == 0).sum())
                positive_slots = dem_sorted[dem_sorted["QTY"].abs() > 0]
                mat_obj.zero_demand_ratio = round(zero_slots / total_slots, 2)
                mat_obj.demand_peaks_count = len(positive_slots)
                mat_obj.total_open_horizon_demand = round(float(dem_sorted["QTY"].abs().sum()), 2)

            comb = pd.merge(
                dem.rename(columns={"QTY": "DEMAND"}),
                avail.rename(columns={"QTY": "AVAIL"}),
                on="ISO_DATE",
                how="outer"
            ).sort_values("ISO_DATE").reset_index(drop=True)
            comb["DEMAND"] = comb["DEMAND"].fillna(0.0).abs()

            prev_av: Optional[float] = None
            period_metrics: List[MF50PeriodMetric] = []
            for _, r in comb.iterrows():
                d_q = float(r["DEMAND"])
                av_q = float(r["AVAIL"]) if pd.notna(r["AVAIL"]) else None
                if av_q is not None and prev_av is not None:
                    derived_q = round(max(0.0, av_q - prev_av + d_q), 2)
                else:
                    derived_q = 0.0
                if av_q is not None:
                    prev_av = av_q
                period_metrics.append(MF50PeriodMetric(
                    iso_date=str(r["ISO_DATE"]),
                    demand_qty=round(d_q, 2),
                    avail_qty=round(av_q, 2) if av_q is not None else None,
                    derived_planned_qty=derived_q
                ))

            mat_obj.mf50_series = period_metrics
            mat_obj.recompute_horizon_demand(plant.policy.review_horizon_days, plant.policy)

            neg_avail = valid_mf[(valid_mf["ROW_TYPE"] == "Verfügbare Menge") & (valid_mf["QTY"] < 0)].sort_values("ISO_DATE")
            if not neg_avail.empty and not mat_obj.first_mf50_shortage:
                mat_obj.first_mf50_shortage = str(neg_avail["ISO_DATE"].iloc[0])
        return df_mf

    def parse_cm_into(self, raw_bytes: bytes, plant: PlantInfrastructure):
        txt = self.decode_bytes(raw_bytes)
        delim = self.detect_delimiter(txt)
        arbpl, arbpl_name, werk, mode, rows = "", "", "", None, []
        for raw_line in txt.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            cols = [c for c in self.split_cols(line, delim) if c]
            if not cols:
                continue

            m_wc = re.search(r"Arbeitsplatz\s+([A-Z0-9\-_]+)\s*(.*?)\s+Werk\s+(\d+)", line)
            if m_wc:
                arbpl, arbpl_name, werk = m_wc.group(1).strip(), m_wc.group(2).strip(), m_wc.group(3).strip()
                plant.get_or_create_work_center(arbpl, arbpl_name, werk)
                continue
            if line.startswith("Arbeitsplatz"):
                m_wc2 = re.search(r"Arbeitsplatz\s+([A-Z0-9\-_]+)\s*(.*)", line)
                if m_wc2:
                    arbpl, arbpl_name = m_wc2.group(1).strip(), m_wc2.group(2).strip()
                    plant.get_or_create_work_center(arbpl, arbpl_name, werk)
                continue

            if "Woche" in line and "Angebot" in line:
                mode = "CM01"
                continue
            if "Woche" in line and "BedVerurs" in line:
                mode = "CM02"
                continue

            tokens = cols if len(cols) >= 5 else line.split()
            if mode == "CM01" and tokens and re.match(r"^\d{2}\.\d{4}$", tokens[0]):
                nums = [t for t in tokens[1:] if re.match(r"^-?[\d\.,]+$", t)]
                if len(nums) >= 4:
                    rec = {
                        "SOURCE": "CM01", "ARBPL": arbpl, "ARBPL_NAME": arbpl_name, "WERK": werk,
                        "WOCHE": tokens[0],
                        "BEDARF_H": self.parse_de_float(nums[0]),
                        "ANGEBOT_H": self.parse_de_float(nums[1]),
                        "BELAST_PCT": self.parse_de_float(nums[2]),
                        "FREIE_KAP_H": self.parse_de_float(nums[3]),
                    }
                    rows.append(rec)
                    plant.get_or_create_work_center(arbpl, arbpl_name, werk).weekly_loads.append(rec)
            elif mode == "CM02" and tokens and re.match(r"^\d{2}\.\d{4}$", tokens[0]):
                dates_found = [t for t in tokens if re.match(r"^\d{2}\.\d{2}\.\d{4}$", t)]
                fr_start = dates_found[0] if len(dates_found) >= 1 else ""
                spaet_end = dates_found[1] if len(dates_found) >= 2 else ""

                if len(tokens) >= 9:
                    auftr, mat_nr = tokens[1], tokens[2]
                    bed_mng = self.parse_de_float(tokens[3])
                    bedarf_h = self.parse_de_float(tokens[5])
                elif len(tokens) >= 7:
                    auftr, mat_nr = tokens[1], tokens[2]
                    bed_mng = self.parse_de_float(tokens[3])
                    bedarf_h = self.parse_de_float(tokens[4]) if re.match(r"^[\d\.,]+$", tokens[4]) else self.parse_de_float(tokens[5])
                else:
                    continue

                rec = {
                    "SOURCE": "CM02", "ARBPL": arbpl, "ARBPL_NAME": arbpl_name, "WERK": werk,
                    "WOCHE": tokens[0], "AUFTRAG": auftr, "MATNR": mat_nr,
                    "BED_MNG": bed_mng, "BEDARF_H": bedarf_h,
                    "FR_START": fr_start, "SPAET_END": spaet_end,
                    "ISO_START": self.to_iso_date(fr_start) or "",
                    "ISO_END": self.to_iso_date(spaet_end) or "",
                }
                rows.append(rec)
                wc_obj = plant.get_or_create_work_center(arbpl, arbpl_name, werk)
                wc_obj.produced_materials.add(mat_nr)
                wc_obj.orders.append(rec)
                mat_obj = plant.get_or_create_material(mat_nr)
                mat_obj.work_centers.add(arbpl)
                if auftr:
                    mat_obj.order_refs.add(auftr.lstrip("0"))
        return mode, pd.DataFrame(rows)
    def parse_marc_into(self, raw_bytes: bytes, plant: PlantInfrastructure) -> pd.DataFrame:
        """Parses tabular/delimited MARC, MM60, or ME1M disposition & procurement exports."""
        txt = self.decode_bytes(raw_bytes)
        delim = self.detect_delimiter(txt)
        raw_lines = [l for l in txt.splitlines() if l.strip()]
        if not raw_lines:
            return pd.DataFrame()

        header_idx = 0
        header_cols: List[str] = []
        known_keys = {
            "MATNR", "MATERIAL", "WERKS", "WERK", "MTART", "MATART",
            "BESKZ", "DISMM", "DISLS", "PLIFZ", "WEBAZ", "DZEIT",
            "BSTMI", "BSTFE", "MABST", "BSTRF", "EISBE", "SHZET", "TRANSPORT", "TRZ",
        }
        for i, line in enumerate(raw_lines[:15]):
            parts = [c.strip().upper() for c in line.split(delim)]
            if len(set(parts).intersection(known_keys)) >= 2:
                header_idx = i
                header_cols = parts
                break

        if not header_cols:
            return pd.DataFrame()

        def _col_idx(*aliases: str) -> Optional[int]:
            for al in aliases:
                if al.upper() in header_cols:
                    return header_cols.index(al.upper())
            return None

        idx_mat = _col_idx("MATNR", "MATERIAL")
        idx_wrk = _col_idx("WERKS", "WERK")
        idx_mtart = _col_idx("MTART", "MATART")
        idx_beskz = _col_idx("BESKZ")
        idx_dismm = _col_idx("DISMM")
        idx_disls = _col_idx("DISLS")
        idx_plifz = _col_idx("PLIFZ")
        idx_webaz = _col_idx("WEBAZ")
        idx_dzeit = _col_idx("DZEIT")
        idx_tr = _col_idx("TRANSPORT", "TRZ")
        idx_bstmi = _col_idx("BSTMI")
        idx_bstfe = _col_idx("BSTFE")
        idx_mabst = _col_idx("MABST")
        idx_bstrf = _col_idx("BSTRF")
        idx_eisbe = _col_idx("EISBE")
        idx_shzet = _col_idx("SHZET")

        def _opt_float(cols: List[str], idx: Optional[int]) -> Optional[float]:
            if idx is None or idx >= len(cols):
                return None
            raw_v = cols[idx].strip()
            if not raw_v or raw_v in ("-", "0", "0,000", "0.000"):
                return None
            try:
                return round(self.parse_de_float(raw_v), 3)
            except ValueError:
                return None

        parsed_rows = []
        for line in raw_lines[header_idx + 1:]:
            cols = self.split_cols(line, delim)
            if idx_mat is None or idx_mat >= len(cols) or not cols[idx_mat]:
                continue
            matnr = cols[idx_mat].strip()
            werk = cols[idx_wrk].strip() if (idx_wrk is not None and idx_wrk < len(cols)) else ""
            mtart = cols[idx_mtart].strip() if (idx_mtart is not None and idx_mtart < len(cols) and cols[idx_mtart].strip()) else ""
            if werk:
                plant.werks.add(werk)

            m_obj = plant.get_or_create_material(matnr, mtart=mtart)
            if idx_beskz is not None and idx_beskz < len(cols) and cols[idx_beskz].strip():
                m_obj.procurement_type = cols[idx_beskz].strip().upper()
            if idx_dismm is not None and idx_dismm < len(cols) and cols[idx_dismm].strip():
                m_obj.mrp_type = cols[idx_dismm].strip().upper()
            if idx_disls is not None and idx_disls < len(cols) and cols[idx_disls].strip():
                m_obj.lot_size_type = cols[idx_disls].strip().upper()

            plifz = _opt_float(cols, idx_plifz)
            webaz = _opt_float(cols, idx_webaz)
            dzeit = _opt_float(cols, idx_dzeit)
            tr_d = _opt_float(cols, idx_tr)
            bstmi = _opt_float(cols, idx_bstmi)
            bstfe = _opt_float(cols, idx_bstfe)
            mabst = _opt_float(cols, idx_mabst)
            bstrf = _opt_float(cols, idx_bstrf)
            eisbe = _opt_float(cols, idx_eisbe)
            shzet = _opt_float(cols, idx_shzet)

            if plifz is not None:
                m_obj.planned_delivery_days = plifz
            if webaz is not None:
                m_obj.gr_processing_days = webaz
            if dzeit is not None:
                m_obj.inhouse_prod_days = dzeit
            if tr_d is not None:
                m_obj.transport_days = tr_d
            if bstmi is not None:
                m_obj.min_lot_size = bstmi
            if bstfe is not None:
                m_obj.fixed_lot_size = bstfe
            if mabst is not None:
                m_obj.max_stock_qty = mabst
            if bstrf is not None:
                m_obj.rounding_value = bstrf
            if eisbe is not None:
                m_obj.static_safety_stock = eisbe
            if shzet is not None:
                m_obj.safety_time_days = shzet

            parsed_rows.append({
                "MATNR": matnr,
                "WERK": werk,
                "BESKZ": m_obj.procurement_type,
                "DISMM": m_obj.mrp_type,
                "DISLS": m_obj.lot_size_type,
                "PLIFZ": m_obj.planned_delivery_days,
                "WEBAZ": m_obj.gr_processing_days,
                "DZEIT": m_obj.inhouse_prod_days,
                "TRANSPORT_D": m_obj.transport_days,
                "BSTMI": m_obj.min_lot_size,
                "BSTFE": m_obj.fixed_lot_size,
                "MABST": m_obj.max_stock_qty,
                "BSTRF": m_obj.rounding_value,
                "EISBE": m_obj.static_safety_stock,
                "SHZET": m_obj.safety_time_days,
            })

        return pd.DataFrame(parsed_rows)