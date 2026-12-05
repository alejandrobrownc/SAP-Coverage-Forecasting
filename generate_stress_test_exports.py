import shutil
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIR_T0 = ROOT / "sap_exports_t0_vorher"
DIR_T1 = ROOT / "sap_exports_t1_aktuell"

for d in (DIR_T0, DIR_T1):
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)


def write_sap_file(folder: Path, filename: str, lines: list[str]):
    (folder / filename).write_text("\n".join(lines) + "\n", encoding="utf-8")


def iso_week_dates(woche_str: str) -> tuple[str, str]:
    """Returns (start_dd.mm.yyyy, end_dd.mm.yyyy) for an ISO week 'WW.YYYY'."""
    kw_s, yr_s = woche_str.split(".")
    monday = datetime.fromisocalendar(int(yr_s), int(kw_s), 1)
    friday = monday + timedelta(days=4)
    return monday.strftime("%d.%m.%Y"), friday.strftime("%d.%m.%Y")


# ==============================================================================
# 1. MULTI-LEVEL BOMs (CS12) - T0 VS. T1
# ==============================================================================
cs12_base = {
    "V1-100": ("E-Drive Base 150kW", [
        (1, "B1-110", "Stator Core 150kW", 1, "L", "HALB"),
        (2, "R1-111", "Flat Copper Wire Winding", 12, "L", "ROH"),
        (2, "NORM-M8-88", "Socket Head Screw M8x30 8.8", 8, "L", "ROH"),
        (1, "B1-120", "Power Electronics Base", 1, "L", "HALB"),
        (2, "R1-121", "IGBT Module Standard", 1, "L", "ROH"),
        (2, "SEAL-VIT-40", "Viton Shaft Seal 40mm", 2, "L", "ROH"),
    ]),
    "V1-200": ("E-Drive Performance 220kW", [
        (1, "B1-210", "Stator Core 220kW High-Current", 1, "L", "HALB"),
        (2, "R1-111", "Flat Copper Wire Winding", 18, "L", "ROH"),
        (2, "NORM-M8-88", "Socket Head Screw M8x30 8.8", 12, "L", "ROH"),
        (1, "B1-220", "Inverter 800V SiC", 1, "L", "HALB"),
        (2, "R1-221", "SiC Semiconductor Chipset", 2, "L", "ROH"),
        (2, "HYB-5501", "Sensor Interface Board", 1, "L", "HALB"),
    ]),
    "V1-300": ("E-Drive Dual-Motor 350kW (Worst-Case Driver)", [
        (1, "B1-210", "Stator Core 220kW High-Current", 2, "L", "HALB"),
        (2, "R1-111", "Flat Copper Wire Winding", 18, "L", "ROH"),
        (2, "NORM-M8-88", "Socket Head Screw M8x30 8.8", 16, "L", "ROH"),
        (1, "B1-220", "Inverter 800V SiC", 2, "L", "HALB"),
        (2, "R1-221", "SiC Semiconductor Chipset", 2, "L", "ROH"),
        (2, "BEAR-6205", "Deep Groove Ball Bearing 6205-2Z", 4, "L", "ROH"),
    ]),
    "V2-100": ("2-Speed Gearbox Standard", [
        (1, "B2-110", "Spur Gear Stage 1", 1, "L", "HALB"),
        (2, "B2-111", "Case-Hardened Gear Blank (Stage 2)", 2, "L", "HALB"),
        (3, "R2-112", "Case Steel Billet 16MnCr5 (Stage 3)", 3, "L", "ROH"),
        (2, "BEAR-6205", "Deep Groove Ball Bearing 6205-2Z", 2, "L", "ROH"),
        (1, "B2-120", "Aluminum Gearbox Housing", 1, "L", "HALB"),
        (2, "NORM-M8-88", "Socket Head Screw M8x30 8.8", 14, "L", "ROH"),
    ]),
    "V2-200": ("2-Speed Gearbox AWD Transfer", [
        (1, "B2-110", "Spur Gear Stage 1", 2, "L", "HALB"),
        (2, "B2-111", "Case-Hardened Gear Blank (Stage 2)", 2, "L", "HALB"),
        (3, "R2-112", "Case Steel Billet 16MnCr5 (Stage 3)", 3, "L", "ROH"),
        (1, "B2-220", "Differential Lock Module", 1, "L", "HALB"),
        (2, "HYB-5502", "Actuator Valve Block", 1, "L", "HALB"),
        (2, "NORM-M8-88", "Socket Head Screw M8x30 8.8", 18, "L", "ROH"),
    ]),
    "V2-300": ("Heavy-Duty Gearbox 900Nm", [
        (1, "B2-310", "Reinforced Planetary Gearset", 1, "L", "HALB"),
        (2, "B2-111", "Case-Hardened Gear Blank (Stage 2)", 4, "L", "HALB"),
        (3, "R2-112", "Case Steel Billet 16MnCr5 (Stage 3)", 3, "L", "ROH"),
        (2, "R2-315", "Hardened Special Alloy Pin", 6, "L", "ROH"),
        (2, "BEAR-6205", "Deep Groove Ball Bearing 6205-2Z", 4, "L", "ROH"),
    ]),
    "V3-100": ("Thermal Management Module Compact", [
        (1, "B3-110", "Coolant Valve Unit", 1, "L", "HALB"),
        (2, "SEAL-VIT-40", "Viton Shaft Seal 40mm", 4, "L", "ROH"),
        (2, "NORM-M8-88", "Socket Head Screw M8x30 8.8", 6, "L", "ROH"),
        (2, "R3-115", "NTC Temperature Sensor Capsule", 2, "L", "ROH"),
    ]),
    "V3-200": ("Thermal Management Module Heat Pump", [
        (1, "B3-210", "Heat Pump Compressor Block", 1, "L", "HALB"),
        (2, "SEAL-VIT-40", "Viton Shaft Seal 40mm", 6, "L", "ROH"),
        (2, "BEAR-6205", "Deep Groove Ball Bearing 6205-2Z", 2, "L", "ROH"),
        (2, "R3-215", "Electronic Expansion Valve", 2, "L", "ROH"),
    ]),
    "SPARE-9001": ("Spare Kit Gen1 Inverter (EOP 15Y)", [
        (1, "HYB-5501", "Sensor Interface Board", 1, "L", "HALB"),
        (1, "R9-901", "Seal Kit Legacy Gen1", 1, "L", "ROH"),
    ]),
    "SPARE-9002": ("Spare Gearbox Set Gen1 (EOP 15Y)", [
        (1, "HYB-5502", "Actuator Valve Block", 1, "L", "HALB"),
        (1, "BEAR-6205", "Deep Groove Ball Bearing 6205-2Z", 2, "L", "ROH"),
    ]),
}

cs12_t0 = {k: (v[0], list(v[1])) for k, v in cs12_base.items()}
cs12_t1 = {k: (v[0], list(v[1])) for k, v in cs12_base.items()}

cs12_t0["V2-100"][1].append((2, "R2-888", "Phase-Out Shim Gen1 (T0 only)", 2, "L", "ROH"))
cs12_t1["V1-300"][1].append((2, "R1-999", "EMC Filter Ferrite Core New (from T1)", 2, "L", "ROH"))

for folder, cs_map in ((DIR_T0, cs12_t0), (DIR_T1, cs12_t1)):
    for root_mat, (root_desc, items) in cs_map.items():
        lines = [
            "Mehrstufige Stückliste (CS12)",
            f"Material\t{root_mat}",
            f"Bezeichnung\t{root_desc}",
            "Werk\t2040",
            "Stufe\tPos\tObjekt\tId\tKomponente\t\tBezeichnung\t\tMenge\tME\tPtp\t\t\t\t\t\t\tMatArt",
        ]
        for idx, (lvl, comp, desc, qty, ptp, mtart) in enumerate(items, start=1):
            dots = "." * lvl + str(lvl)
            qty_de = f"{qty:,.3f}".replace(",", "X").replace(".", ",").replace("X", ".")
            cols = ["", dots, f"{idx:04d}", "", comp, "", desc, "", qty_de, "ST", ptp, "", "", "", "", "", "", mtart]
            lines.append("\t".join(cols))
        write_sap_file(folder, f"CS12_{root_mat}.txt", lines)

# ==============================================================================
# 2. PLANNING BOARDS (MF50) - 10 WORKDAYS (MON-FRI FROM 2026-11-19)
# ==============================================================================
start_dt = datetime(2026, 11, 19)
workdays_dates = []
cursor = start_dt
while len(workdays_dates) < 10:
    if cursor.weekday() < 5:
        workdays_dates.append(cursor.strftime("%d.%m.%Y"))
    cursor += timedelta(days=1)

mf50_t0 = {
    "V1-100": ("E-Drive Base 150kW", 160, [40] * 10),
    "V1-200": ("E-Drive Performance 220kW", 120, [30] * 10),
    "V1-300": ("E-Drive Dual-Motor 350kW (Worst-Case Driver)", 85, [15] * 10),
    "V2-100": ("2-Speed Gearbox Standard", 200, [65] * 10),
    "V2-200": ("2-Speed Gearbox AWD Transfer", 95, [30] * 10),
    "V2-300": ("Heavy-Duty Gearbox 900Nm", 60, [20] * 10),
    "V3-100": ("Thermal Management Module Compact", 310, [80] * 10),
    "V3-200": ("Thermal Management Module Heat Pump", 180, [60] * 10),
    "HYB-5501": ("Sensor Interface Board", 110, [20, 0, 25, 0, 0, 30, 0, 20, 0, 25]),
    "HYB-5502": ("Actuator Valve Block", 120, [0, 15, 0, 20, 0, 0, 25, 0, 15, 0]),
    "SPARE-9001": ("Spare Kit Gen1 Inverter (EOP 15Y)", 360, [0, 0, 80, 0, 0, 0, 0, 120, 0, 150]),
    "SPARE-9002": ("Spare Gearbox Set Gen1 (EOP 15Y)", 320, [0, 0, 0, 60, 0, 0, 0, 0, 80, 40]),
}

mf50_t1 = {
    "V1-100": ("E-Drive Base 150kW", 147, [40, 40, 40, 35, 35, 35, 42, 40, 40, 40]),
    "V1-200": ("E-Drive Performance 220kW", 110, [30, 30, 30, 25, 25, 25, 34, 30, 30, 30]),
    "V1-300": ("E-Drive Dual-Motor 350kW (Worst-Case Driver)", 80, [35, 35, 35, 30, 30, 30, 52, 35, 35, 35]),
    "V2-100": ("2-Speed Gearbox Standard", 178, [35] * 10),
    "V2-200": ("2-Speed Gearbox AWD Transfer", 85, [30, 30, 35, 30, 30, 30, 40, 30, 30, 30]),
    "V2-300": ("Heavy-Duty Gearbox 900Nm", 53, [20] * 10),
    "V3-100": ("Thermal Management Module Compact", 283, [80] * 10),
    "V3-200": ("Thermal Management Module Heat Pump", 160, [60] * 10),
    "HYB-5501": ("Sensor Interface Board", 95, [20, 0, 25, 0, 0, 30, 0, 20, 0, 25]),
    "HYB-5502": ("Actuator Valve Block", 110, [0, 15, 0, 20, 0, 0, 25, 0, 15, 0]),
    "SPARE-9001": ("Spare Kit Gen1 Inverter (EOP 15Y)", 180, [0, 0, 80, 0, 0, 0, 0, 120, 0, 150]),
    "SPARE-9002": ("Spare Gearbox Set Gen1 (EOP 15Y)", 320, [0, 0, 0, 60, 0, 0, 0, 0, 80, 40]),
}

for folder, prof_dict in ((DIR_T0, mf50_t0), (DIR_T1, mf50_t1)):
    for mat, (desc, init_stk, demands) in prof_dict.items():
        avail = []
        running = init_stk
        for d in demands:
            running -= d
            avail.append(running)
        lines = [
            "Planungstableau Serienfertigung (MF50)",
            "\t\t" + "\t".join(workdays_dates),
            f"{mat} {desc}",
            "Summe Bedarfe\t\t" + "\t".join(str(x) for x in demands),
            "Verfügbare Menge\t\t" + "\t".join(str(x) for x in avail),
        ]
        write_sap_file(folder, f"MF50_{mat}.XLS", lines)

# ==============================================================================
# 3. CAPACITY (CM01 & CM02) WITH WEEK-ALIGNED ORDER DATES
# ==============================================================================
work_centers = [
    ("L1-STAT01", "L1 Stator Winding Cell", [
        ("47.2026", 105.0, 98.0, "100101", "B1-110", 200, 32.0),
        ("48.2026", 105.0, 134.0, "100102", "B1-210", 350, 70.0),
        ("49.2026", 105.0, 110.0, "100103", "B1-210", 300, 60.0),
    ]),
    ("L1-ELEK02", "L1 Electronics & Inverter Line", [
        ("47.2026", 105.0, 88.0, "100121", "B1-120", 200, 28.0),
        ("48.2026", 105.0, 126.0, "100122", "B1-220", 350, 75.0),
        ("49.2026", 105.0, 96.0, "100123", "HYB-5501", 120, 24.0),
    ]),
    ("L1-MONT03", "L1 E-Drive Final Assembly", [
        ("47.2026", 105.0, 102.0, "100111", "V1-100", 200, 40.0),
        ("48.2026", 105.0, 138.0, "100112", "V1-300", 175, 63.0),
        ("49.2026", 105.0, 114.0, "100113", "V1-200", 200, 50.0),
    ]),
    ("L2-HAERT01", "L2 Case Hardening & Grinding", [
        ("47.2026", 105.0, 92.0, "200201", "B2-111", 440, 44.0),
        ("48.2026", 120.0, 132.0, "200202", "B2-111", 650, 78.0),
        ("49.2026", 120.0, 110.0, "200203", "B2-111", 600, 60.0),
    ]),
    ("L2-MECH02", "L2 Gear & Housing Machining", [
        ("47.2026", 105.0, 84.0, "200221", "B2-110", 250, 42.0),
        ("48.2026", 105.0, 96.0, "200222", "B2-220", 150, 36.0),
        ("49.2026", 105.0, 90.0, "200223", "B2-310", 100, 30.0),
    ]),
    ("L2-MONT03", "L2 Gearbox Final Assembly", [
        ("47.2026", 105.0, 88.0, "200211", "V2-100", 175, 35.0),
        ("48.2026", 105.0, 118.0, "200212", "V2-300", 100, 40.0),
        ("49.2026", 105.0, 108.0, "200213", "V2-200", 150, 45.0),
    ]),
    ("L3-ASSY02", "L3 Thermal Module Continuous Line", [
        ("47.2026", 120.0, 112.0, "300301", "V3-100", 400, 56.0),
        ("48.2026", 120.0, 134.0, "300302", "V3-200", 300, 66.0),
        ("49.2026", 120.0, 108.0, "300303", "V3-100", 400, 56.0),
    ]),
    ("EOP-SPARE01", "Aftermarket & Spare Parts Cell", [
        ("47.2026", 21.0, 14.0, "900901", "SPARE-9001", 80, 14.0),
        ("48.2026", 21.0, 18.0, "900902", "SPARE-9002", 60, 12.0),
        ("49.2026", 21.0, 16.0, "900903", "HYB-5502", 60, 12.0),
    ]),
]

for folder in (DIR_T0, DIR_T1):
    for arbpl, name, weeks in work_centers:
        cm01_lines = [
            "Kapazitätsauswertung (CM01)",
            f"Arbeitsplatz\t{arbpl}\t{name}\tWerk\t2040",
            "Woche\tBedarf\tAngebot\tBelast\tEinheit\tFreieKap",
        ]
        cm02_lines = [
            "Kapazitäts-Einzelaufträge (CM02)",
            f"Arbeitsplatz\t{arbpl}\t{name}\tWerk\t2040",
            "Woche\tBedVerurs\tMaterial\tBedMng\tME\tBedarf\tEinheit\tFrStart\tSpaetEnd",
        ]
        for w, ang, bed_tot, auftr, mat, mng, auftr_h in weeks:
            pct = round((bed_tot / ang) * 100, 1)
            free = round(ang - bed_tot, 1)
            fr_start, spaet_end = iso_week_dates(w)
            cm01_lines.append(
                f"{w}\t{str(bed_tot).replace('.', ',')}\t{str(ang).replace('.', ',')}\t{str(pct).replace('.', ',')}\tSTD\t{str(free).replace('.', ',')}"
            )
            cm02_lines.append(
                f"{w}\t{auftr}\t{mat}\t{mng}\tST\t{str(auftr_h).replace('.', ',')}\tSTD\t{fr_start}\t{spaet_end}"
            )
        write_sap_file(folder, f"CM01_{arbpl}.txt", cm01_lines)
        write_sap_file(folder, f"CM02_{arbpl}.txt", cm02_lines)

# ==============================================================================
# 4. STOCK OVERVIEW (MB52) - T0 VS. T1
# ==============================================================================
mb52_t0 = [
    ("V1-100", "E-Drive Base 150kW", [("204A", 160)]),
    ("V1-200", "E-Drive Performance 220kW", [("204A", 120)]),
    ("V1-300", "E-Drive Dual-Motor 350kW (Worst-Case Driver)", [("204A", 85)]),
    ("V2-100", "2-Speed Gearbox Standard", [("204A", 200)]),
    ("V2-200", "2-Speed Gearbox AWD Transfer", [("204A", 95)]),
    ("V2-300", "Heavy-Duty Gearbox 900Nm", [("204A", 60)]),
    ("V3-100", "Thermal Management Module Compact", [("204A", 310)]),
    ("V3-200", "Thermal Management Module Heat Pump", [("204A", 180)]),
    ("B1-110", "Stator Core 150kW", [("204A", 140)]),
    ("B1-120", "Power Electronics Base", [("204A", 110)]),
    ("B1-210", "Stator Core 220kW High-Current", [("204A", 210)]),
    ("B1-220", "Inverter 800V SiC", [("204A", 190)]),
    ("B2-110", "Spur Gear Stage 1", [("204A", 260)]),
    ("B2-111", "Case-Hardened Gear Blank (Stage 2)", [("204B", 950)]),
    ("B2-120", "Aluminum Gearbox Housing", [("204A", 210)]),
    ("B2-220", "Differential Lock Module", [("204A", 110)]),
    ("B2-310", "Reinforced Planetary Gearset", [("204A", 90)]),
    ("B3-110", "Coolant Valve Unit", [("204A", 340)]),
    ("B3-210", "Heat Pump Compressor Block", [("204A", 210)]),
    ("R1-221", "SiC Semiconductor Chipset", [("204B", 420)]),
    ("R1-111", "Flat Copper Wire Winding", [("204B", 4800)]),
    ("R1-121", "IGBT Module Standard", [("204B", 310)]),
    ("R2-112", "Case Steel Billet 16MnCr5 (Stage 3)", [("204B", 2200)]),
    ("R2-315", "Hardened Special Alloy Pin", [("204B", 420)]),
    ("R2-888", "Phase-Out Shim Gen1 (T0 only)", [("204B", 340)]),
    ("R3-115", "NTC Temperature Sensor Capsule", [("204B", 1020)]),
    ("R3-215", "Electronic Expansion Valve", [("204B", 560)]),
    ("NORM-M8-88", "Socket Head Screw M8x30 8.8", [("204A", 2500), ("204B", 5400)]),
    ("SEAL-VIT-40", "Viton Shaft Seal 40mm", [("204B", 1650)]),
    ("BEAR-6205", "Deep Groove Ball Bearing 6205-2Z", [("204B", 1300)]),
    ("HYB-5501", "Sensor Interface Board", [("204A", 50), ("204B", 60)]),
    ("HYB-5502", "Actuator Valve Block", [("204A", 65), ("204B", 55)]),
    ("SPARE-9001", "Spare Kit Gen1 Inverter (EOP 15Y)", [("204C", 360)]),
    ("SPARE-9002", "Spare Gearbox Set Gen1 (EOP 15Y)", [("204C", 320)]),
    ("R9-901", "Seal Kit Legacy Gen1", [("204C", 210)]),
]

mb52_t1 = [
    ("V1-100", "E-Drive Base 150kW", [("204A", 147)]),
    ("V1-200", "E-Drive Performance 220kW", [("204A", 110)]),
    ("V1-300", "E-Drive Dual-Motor 350kW (Worst-Case Driver)", [("204A", 80)]),
    ("V2-100", "2-Speed Gearbox Standard", [("204A", 178)]),
    ("V2-200", "2-Speed Gearbox AWD Transfer", [("204A", 85)]),
    ("V2-300", "Heavy-Duty Gearbox 900Nm", [("204A", 53)]),
    ("V3-100", "Thermal Management Module Compact", [("204A", 283)]),
    ("V3-200", "Thermal Management Module Heat Pump", [("204A", 160)]),
    ("B1-110", "Stator Core 150kW", [("204A", 127)]),
    ("B1-120", "Power Electronics Base", [("204A", 97)]),
    ("B1-210", "Stator Core 220kW High-Current", [("204A", 185)]),
    ("B1-220", "Inverter 800V SiC", [("204A", 100)]),
    ("B2-110", "Spur Gear Stage 1", [("204A", 218)]),
    ("B2-111", "Case-Hardened Gear Blank (Stage 2)", [("204B", 1570)]),
    ("B2-120", "Aluminum Gearbox Housing", [("204A", 188)]),
    ("B2-220", "Differential Lock Module", [("204A", 100)]),
    ("B2-310", "Reinforced Planetary Gearset", [("204A", 83)]),
    ("B3-110", "Coolant Valve Unit", [("204A", 313)]),
    ("B3-210", "Heat Pump Compressor Block", [("204A", 190)]),
    ("R1-221", "SiC Semiconductor Chipset", [("204B", 140)]),
    ("R1-999", "EMC Filter Ferrite Core New (from T1)", [("204B", 45)]),
    ("R1-111", "Flat Copper Wire Winding", [("204B", 4200)]),
    ("R1-121", "IGBT Module Standard", [("204B", 297)]),
    ("R2-112", "Case Steel Billet 16MnCr5 (Stage 3)", [("204B", 1900)]),
    ("R2-315", "Hardened Special Alloy Pin", [("204B", 380)]),
    ("R3-115", "NTC Temperature Sensor Capsule", [("204B", 967)]),
    ("R3-215", "Electronic Expansion Valve", [("204B", 520)]),
    ("NORM-M8-88", "Socket Head Screw M8x30 8.8", [("204A", 2500), ("204B", 4800)]),
    ("SEAL-VIT-40", "Viton Shaft Seal 40mm", [("204B", 1450)]),
    ("BEAR-6205", "Deep Groove Ball Bearing 6205-2Z", [("204B", 1150)]),
    ("HYB-5501", "Sensor Interface Board", [("204A", 45), ("204B", 50)]),
    ("HYB-5502", "Actuator Valve Block", [("204A", 60), ("204B", 50)]),
    ("SPARE-9001", "Spare Kit Gen1 Inverter (EOP 15Y)", [("204C", 180)]),
    ("SPARE-9002", "Spare Gearbox Set Gen1 (EOP 15Y)", [("204C", 320)]),
    ("R9-901", "Seal Kit Legacy Gen1", [("204C", 210)]),
]

for folder, stock_list in ((DIR_T0, mb52_t0), (DIR_T1, mb52_t1)):
    mb52_lines = ["Bestandsliste Werk 2040 (MB52)", "Material\tKurztext\tWerk\tLOrt\tFrei verwendbar\tME"]
    for mat, desc, locs in stock_list:
        mb52_lines.append(f"{mat}\t{desc}\t2040\t\t\t")
        for lort, qty in locs:
            qty_de = f"{qty:,.3f}".replace(",", "X").replace(".", ",").replace("X", ".")
            mb52_lines.append(f"\t{lort}\t\t{qty_de}\tST")
    write_sap_file(folder, "MB52_Werk_2040.txt", mb52_lines)

print(f"Generated '{DIR_T0.name}/' and '{DIR_T1.name}/'.")