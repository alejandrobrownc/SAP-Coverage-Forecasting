# SAP PP/MM Coverage Radar, Variance Monitor & Dynamic Replenishment Engine

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-1B365D.svg)](https://www.python.org/)
[![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B.svg)](https://streamlit.io/)
[![Bilingual](https://img.shields.io/badge/Language-EN%20%7C%20DE-2E7D32.svg)](#bilingual-interface--zweisprachige-oberfläche)

A side-by-side **Supply Chain, Disposition & Production Planning Analytics Engine** built in **Python, SQLite, and Streamlit**. It ingests standard SAP logistics exports (`CS12`, `MF50`, `MD04`, `COOIS`, `CM01`, `CM02`, `MB52`) to detect component coverage gaps, multi-level BOM bottlenecks, baseline-vs.-current plan drift ($t_0$ vs. $t_1$), capacity overloads, and dynamic safety stock / reorder dates.

> **Read-Only Side-by-Side Architecture:** Designed as an analytical decision and early-warning layer without write-back into SAP transactional tables.

---

## Key Capabilities

1. **Coverage Radar (`Plan vs. Worst-Case`):**
   - Explodes multi-level Bills of Materials (`CS12`) and evaluates forward daily stock coverage (`MB52` vs. `MF50`/`MD04`).
   - Simulates daily worst-case component consumption driven by line-anchoring product variants and work center capacities (`CM01`/`CM02`).
2. **Baseline vs. Current Variance Monitor ($t_0$ vs. $t_1$):**
   - Compares a saved reference snapshot ($t_0$) against the current ERP state ($t_1$), adjusting for elapsed worked hours to isolate unplanned stock variances, demand shifts, and newly introduced or phased-out BOM components.
3. **Demand Forecasting & Dynamic Safety Stock (`forecasting.py`):**
   - Automatically selects **Simple Exponential Smoothing (`SES_SMOOTHING`)** for steady series demand or **Syntetos-Boylan Approximation (`CROSTON_SBA`)** for intermittent/spare-part demand profiles.
   - Computes statistical safety stock ($SS$) and reorder point ($ROP$) under combined demand and replenishment lead-time uncertainty:
     $$SS = Z \cdot \sqrt{L \cdot \sigma_D^2 + \hat{D}^2 \cdot \sigma_L^2}, \qquad ROP = \hat{D} \cdot L + SS$$
   - Simulates forward consumption to determine the exact **Dynamic Reorder Date** and **Projected Stockout Date**.
4. **Automated SAP Data Quality & Security Guardrails (`security_and_dq.py`):**
   - Flags negative unrestricted stock, negative demand rows, capacity loads $>120\%$, and negative order values during ingestion.
   - Enforces path traversal protection, upload size limits, SQL identifier validation, and CSV formula-injection sanitization (CWE-1236).
5. **Customizable Workspace & Bilingual UI (`EN` / `DE`):**
   - Users can toggle which analytical tabs (Tabs 1–6) are visible and set their preferred default landing tab directly in the sidebar.

---

## Project Structure

```text
SAP-Coverage-Forecasting/
├── app.py                            # Streamlit presentation layer & cascading filters
├── domain.py                         # Core domain models (PlantInfrastructure, Material, WorkCenter, ShiftModel)
├── engine.py                         # ETL orchestration, BOM explosion, coverage simulation & SQLite persistence
├── forecasting.py                    # SES, Croston-SBA, dynamic safety stock & dynamic reorder date engine
├── parser.py                         # Auto-routing SAP export parser (CS12, MF50, MD04, COOIS, CM01, CM02, MB52)
├── security_and_dq.py                # Input sanitization, path validation & SAP data quality checks
├── i18n.py                           # Complete English / German UI localization dictionary
├── generate_stress_test_exports.py   # Synthetic multi-level SAP export generator (t0 & t1 datasets)
├── requirements.txt                  # Python dependencies
└── .gitignore                        # Excludes local SQLite DBs & generated synthetic export folders
```

---

## Quick Start (Run Locally in 3 Steps)

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Generate synthetic SAP exports (creates sap_exports_t0_vorher/ and sap_exports_t1_aktuell/)
python generate_stress_test_exports.py

# 3. Launch the Streamlit application
streamlit run app.py
```

### Demo Workflow in the App
1. In the sidebar under **1. SAP Data Pipeline**, select **`2️⃣ Save baseline snapshot (t0 - Prior)`** and click **Run Pipeline** (auto-detects `sap_exports_t0_vorher`).
2. Switch to **`1️⃣ Load current state (t1 - Now)`** and click **Run Pipeline** (auto-detects `sap_exports_t1_aktuell`).
3. Explore **Tab 1 (Coverage Radar)**, **Tab 2 (Variance Monitor $t_0$ vs. $t_1$)**, **Tab 4 (Capacity Overview)**, and **Tab 6 (Forecast & Dynamic Safety Stock)**.

---

## Kurzbeschreibung (Deutsch)

Dieses Repository enthält eine Side-by-Side Supply-Chain- & Dispositions-Engine auf Basis von **Python, SQLite und Streamlit**. Das System verarbeitet standardisierte SAP-Exporte (`CS12`, `MF50`, `MD04`, `COOIS`, `CM01`, `CM02`, `MB52`), löst mehrstufige Stücklisten auf und simuliert linienübergreifende **Worst-Case-Verbräuche**: Dabei wird für gemeinsam genutzte Roh- und Zukaufteile der Maximalverbrauch der materialintensivsten Produktvariante über alle beteiligten Fertigungslinien und deren jeweilige Schichtmodelle hinweg kumuliert. Ergänzend vergleicht die Engine Referenz- und Ist-Stände ($t_0$ vs. $t_1$), prüft Kapazitätsengpässe und berechnet dynamische Sicherheitsbestände sowie Bestellzeitpunkte mittels **Exponentieller Glättung (SES)** und **Croston-SBA** (für sporadische Bedarfe / Ersatzteile).
