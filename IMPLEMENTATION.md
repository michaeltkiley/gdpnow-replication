# Implementation guide: public-data GDPNow

This repository re-implements the Federal Reserve Bank of Atlanta's GDPNow nowcast of real GDP growth and
runs it from public data. This guide describes what the implementation does today and **every way it differs
from the GDPNow approach**. It is written for someone who wants to run it, interpret its output, or extend it.

Sources for the GDPNow method: Higgins (2014), FRBA Working Paper 2014-7 ("WP"), and the Atlanta Fed's
"Modifications to GDPNow Model" ("Mods", Oct 2017 – Dec 2025), both in `references/`.

## 1. What it does

For a given as-of date the implementation builds the 13-component bottom-up nowcast of real GDP growth for the
current quarter:

1. Assemble monthly and quarterly data (public sources only; section 6).
2. Estimate **every parameter from that data on each run** (section 4): a one-factor dynamic factor model,
   factor-augmented autoregressions for monthly indicators, bridge equations, quarterly and monthly BVARs,
   blend weights, the inventory system and the trade models. No coefficient is read from the GDPNow workbook.
3. Forecast each GDP component, combine bridge-equation and BVAR forecasts with the estimated blend weights,
   aggregate with a Fisher chain, and compute contributions to growth.

Three levels are produced so the pieces can be checked separately:

| Level | Inputs | Parameters | Purpose |
|---|---|---|---|
| L1 | GDPNow workbook (data and coefficients) | from the workbook | tests the assembly and aggregation code |
| L2 | GDPNow workbook data | estimated here | tests the estimation code |
| L3 | **public data only** | estimated here | the public-data implementation (this guide) |

The workbook is used for L1/L2 and as a benchmark; the L3 path never reads workbook coefficients (checked by a
provenance test in `scripts/06_verify.py`).

## 2. Current results (2026:Q3 nowcast as of October 1, 2026; published 3.677319)

| Level | GDP (% SAAR) | Difference |
|---|---|---|
| L1 | 3.6773 | −1.5e-7 (135 of 138 intermediate cells within 1e-8; 3 documented exceptions) |
| L2 | 3.969 | +0.29 |
| **L3** | **3.762** | **+0.085** |

L3 components (growth, % SAAR, and contribution for inventories) against the published values:

| Component | L3 | GDPNow |
|---|---|---|
| PCE goods | 3.06 | 2.98 |
| PCE services | 3.42 | 3.41 |
| Equipment | 17.33 | 18.50 |
| Intellectual property products | 6.76 | 6.72 |
| Nonresidential structures | 6.64 | 6.64 |
| Residential | −1.86 | −1.17 |
| Federal government | 5.63 | 5.49 |
| State and local government | 1.11 | 1.07 |
| Goods exports | −13.24 | −11.61 |
| Services exports | 4.76 | 4.83 |
| Goods imports | 14.12 | 16.47 |
| Services imports | 1.83 | 1.45 |
| Change in private inventories (contribution, pp) | 2.08 | 2.04 |

The headline difference is the net of component differences that partly offset each other (for example goods
exports and goods imports). Section 5 lists the causes.

The implementation was validated for this one nowcast date. Behaviour on other dates (different data-release
patterns, other quarters) has not been tested.

## 3. Running it

```
python scripts/01_ingest_workbook.py --date YYYYMMDD    # L1/L2 only: download the workbook (+sha256) -> DuckDB
python scripts/02_build_public.py --asof YYYY-MM-DD --last-price-month YYYY-MM   # build the L3 data bundle
python scripts/04_estimate.py --level L3 --asof YYYY-MM-DD                        # estimate all parameters
python scripts/05_nowcast.py --level L3 --asof YYYY-MM-DD                         # nowcast + contributions
python scripts/06_verify.py --run L3_YYYYMMDD                                    # compare with published values
python scripts/07_site.py                                                         # local HTML report -> report_local/ (not deployed)
```

* Each stage skips work that is already done; `--force` redoes it. A full L3 run takes about ten minutes.
* **First run on a fresh clone:** run stage 01 once (it downloads the GDPNow workbook) before stage 02, so the
  history prefix (DD4) is stored in the DuckDB growth store; later runs and as-of dates reuse the stored history.
* `--last-price-month` is the last month with published CPI/PPI/trade prices at the as-of date.
* `02_build_public.py --ism seeded` is an optional variant that supplies ISM history from the workbook (DD1).
* Requirements: Python 3 with pandas, numpy, scipy, statsmodels, duckdb, openpyxl; the Census X-13ARIMA-SEATS binary at `tools/x13/x13as/x13as_ascii`
  (statsmodels calls it); free API keys for FRED, BEA and Census in `.env` (`FRED_API_KEY`, `BEA_API_KEY`,
  `CENSUS_API_KEY`).
* Everything lands in `data/` (DuckDB file and dated flat files); nothing in `data/` or `.env` is committed.

## 4. What is estimated each run

All parameter families are listed in [`registry/parameters.csv`](registry/parameters.csv) (53 families in six
groups) with the module that produces each one. In summary:

| Estimated every run (module) | Method |
|---|---|
| Dynamic factor: loadings, AR(3) factor, AR(1) idiosyncratic errors (`factor.py`) | PCA start, EM, Kalman smoother |
| Factor-augmented AR equations incl. AIC lag orders and 2020 dummies (`faar.py`) | OLS, AIC over own lags 1–6 (consumption 3–6), factor lags 0–3 |
| Bridge equations; AR(1) + 2020 dummies where no indicator (`bridge.py`) | OLS from 1985Q1 |
| Blend weights (`blend.py`) | restricted weighted least squares, recency weights 1/(1+t/80)², 2020 excluded |
| Quarterly quantity and price BVARs (`bvar.py`) | dummy-observation (Banbura–Giannone–Reichlin) prior |
| Monthly price BVAR with conditional forecasts (`estimate.py`) | 12 lags, Waggoner–Zha |
| Services-trade deflator regressions, electricity and travel PCE regressions (`estimate.py`) | OLS |
| Inventory system: IVA model, core BVAR, block equations, farm/other AR(4) (`inventory.py`) | see MD1–MD4 |
| Gold BVAR and capital-goods-shares BVAR (`trade_bvar.py`) | see MD6 |
| Aggregation weights, share weights, price indices | computed from the data each run |

Fixed specification constants taken from the GDPNow documentation (lags, BVAR tightness 0.15 / 0.12 / 0.05 / 0.07
/ 0.25, sample starts, dummy structure) are in [`config/spec.toml`](config/spec.toml) with a citation for each.
Bridge structure (which indicators feed which sub-component) is in `config/bridges.toml`.

## 5. Differences from GDPNow

Each item states what GDPNow does, what this implementation does, and the consequence.

### Data that is not public or not available in the same form

**DD1. ISM manufacturing indexes.** GDPNow uses the ISM PMI composite, inventories and prices indexes (licensed;
ISM publishes them behind a login).
*Here:* stand-ins built from the regional Federal Reserve manufacturing surveys on FRED, averaged and rescaled to
the ISM convention (50 + x/2): composite = the ISM-style index of each district (the equal-weighted average of its current
new orders, shipments or production, employment, delivery time and inventories indexes, as the ISM PMI is built), averaged
across Philadelphia, New York and Dallas; prices = the three districts' prices-paid indexes; inventories = New York,
Philadelphia and Dallas (finished goods) inventory indexes (Dallas's materials index ended in December 2017 and is no longer used). Uses: the composite is a factor-panel
input; the prices stand-in conditions the monthly price BVAR. **The ISM inventories stand-in is not used anywhere,
and neither stand-in is used in the inventory models** (the core inventory BVAR runs on 14 instead of 16 variables
and the block equations omit the two ISM terms; `ism_in_inventory_models` in `spec.toml`). The stand-ins track ISM's
monthly changes only loosely (the inventories one very loosely). `--ism seeded` instead uses the workbook's ISM
history through the last released month and a regression nowcast for the latest month.

**DD2. Monthly nominal GDP.** GDPNow uses Macroeconomic Advisers' (S&P) monthly GDP, actual through the latest
release and extended at 4.5% SAAR.
*Here:* BEA quarterly nominal GDP interpolated to months with monthly nominal PCE (the GDP/PCE ratio held linear
within the quarter), extended at 4.5% SAAR after the last actual month as GDPNow does. Month-to-month movements
differ from the Macro Advisers series. It is used only for the GDP shares in the net-exports contribution formula.

**DD3. Existing-home sales (NAR).** NAR sells the historical data file (its site: "Historical data can be
purchased"); its free monthly release PDFs and the FRED mirror carry only the latest 13–14 months, and no complete
free source was found (FRED/ALFRED hold no longer history). Earlier history therefore comes from the
workbook-derived prefix (DD4), with the 13 public months as the live layer. The level of the series (existing
versus new sales) uses unit sales × the trailing 12-month average NAR median price ÷ the real-estate-brokerage
PPI. The series enters only the brokers'-commissions bridge (about 15% of residential investment).

**DD4. Workbook-derived history prefix (data only).** For 65 series the public source starts later than the model
needs (for example Census end-use trade from 1999, Treasury defense outlays from 2015, NAR existing-home sales, and
many Census manufacturing, trade and construction series that begin in 1992–1993 on the public APIs). The months before the first public observation
are filled with the GDPNow workbook's own growth rates for that series. This is **data, never coefficients**; it
is stored once in the DuckDB growth store (`hist_growth`) and reused, and each public series is checked against
the workbook where they overlap (`hist_splice_checks`). The full list with the first public month and the length
of the filled prefix is [`registry/workbook_history_prefix.csv`](registry/workbook_history_prefix.csv) (rewritten by stage 02). Without
the workbook (production use after the first run) the stored history is used. If a public series is later
redefined, the store detects that its stored growth no longer agrees with the live source, drops the stored live
rows and logs a `store_reset`.

**DD7. History windows of the BEA files.** The previous build limited every BEA table to the dates the old API served. Now each table shows all the history
BEA has (`config/bea_windows.toml`), with these exceptions and consequences (compare-history runs 6 to 10, 2026-10-08; nowcast before/after +0.081 pp on the
data of that day, of which +0.048 pp inventories and +0.032 pp trade):
- *Documented windows are unchanged* (bridge and blend from 1985Q1, quarterly BVAR from 1968Q1, monthly price and inventory BVARs from 1983-01, factor panel
  from 1967-02); longer data only lets a regression reach its documented start. The one regression that was short is the AR(4) of farm and other-industries
  real inventories (documented start 1985Q1): its sample was 114 quarters starting 1998 and is now 166 starting 1985Q1.
- *Private inventories by industry* (tables 5.8.5B, 5.8.6B, 5.8.9B and the monthly underlying detail) stay on the NAICS basis from 1996Q4/1997: the same series
  codes carry SIC-basis industry history that does not match the workbook (growth correlation 0.54 and 0.59). Total and farm inventory lines (full_lines) have
  full history and match the workbook (1.00). The other-industries stock reaches 1959 through the quarterly GDPNow splice (DD4), the live series matching the
  workbook at 0.99999999 over 118 quarters.
- *Light-vehicle totals* stay at 1976, where the workbook's own series starts (the component sheets go back to 1967).
- *Imports and exports by type of product (table 4.2.5B) have full history* by decision. Its nominal import shares weight the goods import price index, so the
  index is built from the eight BLS end-use categories back to about 1990 rather than spliced to the all-imports index. Before 1999 this agrees less with the
  workbook (growth correlation 0.89 against 0.98 for the price, 0.992 against 0.9998 for real goods imports); from 1999 on it is identical. The effect is on
  the pre-1999 sample of the trade regressions and the monthly price model: 51 estimates move slightly (bridge coefficients by at most 0.0007, the inventory/trade
  blend weight by 0.007) and the nowcast by +0.03 pp. The monthly splice check (planned) will report the agreement with the workbook.
- The chained real level of a constructed stock now starts at its first growth rate, so a table with lines of different length cannot give another line a flat,
  invented history.

**DD5. Data vintages.** The ~20 series still read from FRED are retrieved as known on the as-of date (ALFRED). Everything
read from primary-source files (BLS flat files, Census program zips, BEA bulk files, trade and vehicle workbooks, the Fed's G.17
files, BEA IDS-0182, Treasury) is **current vintage on the download date**, archived with the retrieval date (the archive keeps
seven days in the run's database; the durable vintage archive below keeps every value as first seen or revised). During a build those readers serve only the build's own as-of date: a request for any other vintage raises `PastVintageError` instead of silently returning today's data (`public_data.current_vintage_only`); an earlier vintage comes from ALFRED through `public_data.alfred()`. GDPNow uses the vintages its workbook held on its update date, so revisions
published after that date can differ (for example Census book values for the prior month).

**DD6. Prior-vintage travel data.** GDPNow's workbook keeps the previous vintage of the monthly travel-services
trade series to estimate revisions to the latest month of travel PCE. The previous vintage of that BEA file is not
available, so those columns are empty and the travel revision adjustment is inactive. (It is also inactive under
GDPNow's own rule on the replicated date.) The previous-vintage retail and food-services series used for the
analogous retail revision terms are read from ALFRED as known one month earlier (`public_data.alfred`, archived as source
`alfred` under that date); the current vintage comes from Census's bulk file. From 2026-10-06 to 2026-11-19 the previous vintage
was read through the bulk file too, which holds only today's vintage, so it equalled the current one and the revision terms were
zero (see `docs/data/method_changes.csv`).

### Seasonal adjustment

**DD7. X-13ARIMA-SEATS here, Haver default there.** GDPNow seasonally adjusts some series with Haver's default
settings. This implementation uses Census X-13ARIMA-SEATS (default automatic settings, from a stated start year)
for: manufacturing PPI (1985), intermediate-materials PPI (1985), new-home average price (1975),
manufactured-home price (2014), Treasury total outlays (1990), defense outlays (2000), civilian-aircraft PPI
(1990), petroleum import price (1990). The Treasury outlay series match the workbook's adjusted series only
approximately (growth correlation about 0.95 and 0.98).

### Series built differently from GDPNow's

**SD1. Structures price (monthly private nonresidential construction).** GDPNow: previous-quarter-share-weighted
log change of ~25 structure-type prices (WP eq. A1, Table A9; Mods Dec-2025 for data centers). *Here:* the same
construction with public series: PPIs for new office, warehouse and industrial construction, the steel-pipe PPI,
the Census house-price deflator, and the Atkeson–Ohanian extrapolation of each type's own NIPA deflator. Growth
correlation with the workbook's series is 0.97 (not exact).

**SD2. Improvements deflator.** GDPNow: geometric mean of the Census house-price deflator, a PPI for net inputs to
residential maintenance and repair, and a construction-ECI extrapolation. *Here:* identical from 2015 on (that
PPI series was discontinued in 2014, after which the mean is of the other two); before 2015 the PPI term uses
BLS `WPUIP2321001` as the closest public series.

**SD3. Goods import price.** Eight BLS end-use import price indexes (foods, petroleum seasonally adjusted,
industrial supplies durable and nondurable ex petroleum, computers, capital goods ex computers, autos, consumer
goods) weighted by previous-quarter NIPA import shares. Growth correlation with the workbook's series is 0.99,
not exact. The goods export price is the BLS all-exports index (matches exactly).

**SD4. Services-trade deflators.** The quarterly regression (NIPA services deflator change on a goods price and
the lagged four-quarter change) is applied to every month. Exports use the BLS all-exports index and match the
workbook's series exactly; imports use the BLS all-imports-excluding-petroleum index.

**SD5. Manufactured-homes value.** Census shipments × the seasonally adjusted Census average sales price; the
price (published with a longer lag) is extended at its trailing 12-month growth rate; no PPI deflator is applied.
Growth correlation with the workbook's series is 0.99.

**SD6. Construction spending detail.** Federal and state-and-local construction come from Census historical
tables (deflated by the structures price); new single-family plus multifamily construction (permanent-site
housing) from the Census private-construction table; the Census house-price deflator from `price_uc_cust.xlsx`.

**SD7. Trade detail.** Goods trade by end use, BOP-basis nonmonetary gold, and BEA's own seasonal adjustment
come from BEA IDS-0182 (current vintage); the advance-report month comes from the Census Advance Economic
Indicators report's Excel Table 1 (`tab1adv.xlsx`); monthly travel services trade from BEA's
trade-release time-series file. Core capital-goods exports follow the Mods composition and have growth
correlation 0.99 with the workbook's series (core imports match exactly); the remaining difference is not
identified.

**SD8. Other series.** CPI major appliances from the BLS API (not on FRED); retail ex-autos and other-industries
inventories by Törnqvist subtraction; truck/bus shares from BEA underlying-detail table 7.2.5S with a
constant-share proxy where the public history is short.

### Model components that differ

**MD1. Inventory valuation adjustment (IVA) model.** GDPNow estimates the IVA turnover weights and the CIPI block
models jointly by maximum likelihood with industry PPI composites. *Here:* the first month of the quarter is
rebuilt exactly from BEA underlying-detail stocks (as in the Mods); later months use a holding-gain model
IVA = −12 · book₋₁ · Σ w·Δln PPI with non-negative weights over a fixed set of public PPIs per industry (turnover
lags ≤ 4) plus an AR(1) discrepancy, estimated by non-negative least squares **sequentially**, not jointly.

**MD2. Inventory deflators for the nowcast quarter.** GDPNow uses a Denton interpolation of the monthly sales
prices (WP fn. 32). *Here:* proportional extrapolation of each end-of-quarter deflator with the end-of-quarter-month
change in the matching sales deflator (CPI new vehicles, carried forward, for motor-vehicle dealers).

**MD3. Inventory block equations.** GDPNow's industry block models are Bayesian blocks combined with the IVA
likelihood (WP step 7f). *Here:* the six industry block equations are estimated by OLS from 1997 (NAICS data),
scaled as in WP Table A8b, and used sequentially with the IVA model (MD1); the core BVAR uses the paper's
variables, 6 lags, from 1983, tightness 0.07.

**MD4. Farm and other-industry inventories.** An AR(4) on quarterly growth is re-estimated each run from 1985Q1.
The workbook's own AR(4) coefficients cannot be reproduced by any sample window tried, so the forecasts differ
(in L2 this accounts for about +0.12 pp of the headline).

**MD5. Housing: not implemented.** The WP appendix algorithm (eq. A2) that forecasts construction spending for
months where housing starts and prices are out but the Census spending release is not, and the multifamily
starts/spending BVAR, are not implemented. Permanent-site residential investment uses published Census spending.
This has no effect on the replicated date (August spending was already released) but would matter on dates when
spending lags starts.

**MD6. Gold BVAR and capital-goods-shares BVAR (the advance-report month).** Both follow the Mods (gold: five
variables, six lags, tightness 0.25; shares: eleven variables, six lags) but the Mods leave several choices
open. Choices made here: both use the BGR sum-of-coefficients prior (variables in log levels, shares in levels); the
gold BVAR sample starts in 2013; the shares BVAR uses the full IDS-0182 sample (1999 onward) and chooses its tightness each run
from {0.01, 0.02, 0.05, 0.1, 0.25, 0.5} by recursive pseudo-out-of-sample error over the last 36 months. These
choices were checked against the one published vintage, which is a calibration risk for other dates. The
August goods exports/imports they produce differ from GDPNow's (goods exports −13.2 vs −11.6, goods imports 14.1
vs 16.5, growth); in the headline the two nearly offset. Census-basis aggregates in the gold BVAR come from the
advance report; BOP gold from IDS-0182.

**MD7. BVAR tightness.** Fixed at the documented values (no data-driven rule) except the shares BVAR (MD6). The
Banbura–Giannone–Reichlin data-driven tightness rule is not implemented.

**MD8. Dynamic factor at the ragged edge.** Same specification as GDPNow, estimated on the public panel (the
ISM inventories stand-in is excluded, DD1), with three deliberate differences:
* *Newest-month shrink.* When few series report the newest month, its factor is pulled toward the AR prediction by a
  weight between 0 and 1 estimated in pseudo real time (`factor.edge_weight`; 1 when at least 90% of the usual series
  report). GDPNow takes the newest month at full weight. `GDPNOW_FACTOR_SHRINK=0` turns the shrink off (experiments).
* *AR fit without 2020.* The factor's AR(3) coefficients and innovation variance are estimated without 2020
  (`factor.ar_exclude` in `spec.toml`): the COVID swings (-21.9 in April 2020) pulled the AR(1) term from about 0.44
  to 0.19 and inflated the innovation variance, so the filter over-reacted to a few early series. AR(3) is now about
  (0.26, 0.27, 0.21) against GDPNow's (0.19, -0.12, 0.05). The loadings use the full sample.
* *No ISM gate.* GDPNow holds month-h data out of the factor until the month-h ISM release (WP fn 12); here they enter
  when published (`ism_gate = false`, not read by the code).
Much of GDPNow's newest-month reading comes from licensed series its factor uses but the workbook does not carry
(ISM's component indexes, Conference Board confidence; 27 FA-AR targets outside the workbook panel), so the latest
month differs most right after the ISM release (Dec 1, 2026: GDPNow's November factor 0.94, here about 0).

**BOISM.** Haver's Philadelphia ISM-weighted index (`BOISM@SURVEYS`) is rebuilt as 50 + the average of the survey's
current new orders, shipments, employment, delivery time and inventories indexes / 2 (correlation 0.995 with the
workbook series; the headline general-activity index used before gave 0.84 and could move in the opposite direction).
`tools/factor_research.py` screens further public series for the factor (opt-in through `GDPNOW_FACTOR_EXTRA`, not used
in production): the Chicago Fed NFCI and other financial-conditions series improve the newest-month factor modestly
(about 5% lower error, 2021-26), not enough to adopt. Tested and rejected (2026-12-02): every sub-index of the Philadelphia,
New York and Dallas manufacturing surveys, the Dallas services and retail surveys, the Richmond manufacturing and services
surveys (bank website), Treasury yields, credit spreads, stock indexes, the dollar, oil, mortgage rates, bank loans, ADP,
Baker-Bloom-Davis policy and equity-market uncertainty, the SF Fed daily news sentiment, Michigan's current-conditions and
expectations indexes and the Weekly Economic Index (the last is about as useful as VIX). The Kansas City Fed's site timed out.
Daily and weekly series enter only for complete months (calendar-month averages): `tools/intramonth_research.py` found that a
month still under way, built from them on day 5, 10 or 20 (month-to-date average, month-to-date plus the latest value carried
forward, or the last 22 business days), lowers the error of that month's factor by at most about 3%.

**MD9. Monthly price BVAR with missing last months.** Series whose last one to three months are not yet published
(for example the BEA sales deflators) are kept in the panel: the BVAR is fitted on the complete sample and the
missing months are filled by the conditional forecast, with published values imposed where they exist.

## 6. Public sources

| Source | Used for | Access |
|---|---|---|
| BLS flat files (`download.bls.gov/pub/time.series/`, 17 files) | employment, hours, earnings, CPI, PPI, import/export prices, ECI (68 series that FRED mirrors, plus BLS-only series) | public download; `BLS_CONTACT` secret supplies the User-Agent contact string (`gdpnow/bls_flat.py`, `config/bls_series.toml`) |
| Census program zips (`census.gov/econ_getzippedfile/?programCode=`) | M3 and advance durable goods, retail and wholesale trade and inventories, advance goods trade, new residential construction and sales, construction spending, manufactured housing, ~40 series that FRED mirrors | public download (`gdpnow/census_bulk.py`, `config/census_series.toml`) |
| Census Advance Economic Indicators table | advance-month goods trade by end-use category | public xlsx `census.gov/econ/indicators/tab1adv.xlsx` (`gdpnow/trade_bvar.py`) |
| Census construction tables, price file | owner-split and private construction spending; house-price deflator | public xlsx |
| BEA bulk files (`apps.bea.gov/national/Release/TXT/`) | all 33 NIPA and underlying-detail tables (quarterly and monthly) and the PCE, income and wage series FRED mirrors | public download (`gdpnow/bea_bulk.py`, `config/bea_series.toml`, `config/bea_windows.toml`) |
| BEA trade-release time series | monthly goods and services trade balances, travel services | public xlsx (`gdpnow/bea_trade.py`) |
| BEA Motor vehicles workbook (`apps.bea.gov/national/xls/gap_hist.xlsx`) | light-vehicle sales (domestic, foreign, heavy trucks) | public xlsx (`gdpnow/bea_vehicles.py`) |
| BEA IDS-0182 | goods trade by end use, Census and BOP basis, SA, nonmonetary gold | public zip download |
| Federal Reserve G.17 files (`federalreserve.gov/releases/g17/Current/ipdisk/`) | industrial production, capacity utilization, motor vehicle assemblies (`ip_sa.txt`, `utl_sa.txt`, `auto_sa.txt`) | public text files (`gdpnow/fed_g17.py`, `config/g17_series.toml`) |
| Treasury FiscalData | Monthly Treasury Statement (defense outlays) | API (no key) |
| FRED / ALFRED | what has no clean public file: regional Fed surveys (Dallas, Philadelphia, New York), Cleveland Fed median and trimmed-mean CPI, CFNAI, jobless claims, WTI oil, UMich sentiment, the Treasury statement balance, NAR existing-home sales and prices (licensed: FRED serves 13 months only) | API, `FRED_API_KEY` |
| Census X-13ARIMA-SEATS | seasonal adjustment | binary in `tools/x13/` |

Every file source has the same contract: one download per file per run, each series archived in `raw_pulls`, values checked
against FRED's over their full history before they replaced it (`tools/explore_apis.py`), and **no fallback**: a failed
download or a missing series fails the run (the workflow emails the failure).

**As-of date.** The run's date is its data date (`gdpnow/clock.py`): the Eastern date if the run starts at or after 08:30 ET, when
the first releases come out, else the business day before; weekends and federal holidays roll back to the last business day. GitHub
starts scheduled runs hours late (on 2026-12-01 the Monday-evening run started at 05:10 ET Tuesday and, stamped with the Central
date, recorded November 30's data as December 1). The data date is never after the Central date, so FRED's real-time requests stay
valid. The daily workflow runs at 18:23 and 23:47 UTC on weekdays (after the 10:00 ET releases and FRED's lag; the later run catches
late FRED updates and the Atlanta Fed's posting); each run replaces that data date's record, and the record keeps the run's start
time (`run_started`). The MIDAS workflow starts when a replication run finishes and uses the same data date.

**Daily change check (`gdpnow/probe.py`).** Before building, the daily run repeats the cheap signal of every request logged by the
last production build and skips the build when none changed (and the code, config, month and last run are as before). The signal
is chosen per source: BLS, BEA, Fed and file downloads whose server sends Last-Modified and an ETag are checked by a header-only
request (Content-Length is ignored: BLS sends it intermittently); Census program zips by their size and last-updated stamp on
`census.gov/econ_datasets/` (one request; the zips' own Last-Modified is just the current time); Census spreadsheets, whose CDN
sends no ETag and a Last-Modified that differs between its servers, by a digest of the content; FRED by a digest of the
response. A probe replays about 60 small requests in a few seconds.

**The page (`docs/index.html`).** Laid out like the GDPNow page and styled like the other trackers on michaeltkiley.github.io: a latest-estimate headline in GDPNow's wording (quarter, date, change since the previous run, and the published GDPNow figure), a "How this was tested" note at the foot (the L1/L2/L3 test on the Atlanta Fed's own data; no links, details on request) followed by the author's disclaimer, the evolution of the estimate for a chosen quarter (replication against published GDPNow, direct end labels, crosshair tooltip, table view), contributions to the estimate by six spending categories over the quarter's runs (colors validated for colour-vision deficiency in light and dark; table view of all 13 components), the next-quarter card while it applies, and the breakdown of what moved the estimate. Charts size to the screen and redraw on resize; a missing GDPNow value shows as a dash.

**Next quarter (chained; `gdpnow/chain.py`, stage 05 `--emit-pseudo`, stage 02 `--pseudo`, stage 09 `--next`).** While the production quarter has ended but BEA has
not yet published its advance estimate (the production quarter's last day is before the as-of date), the daily run also nowcasts the following quarter:
the production nowcast is entered as if it were the published estimate (one pseudo-actual row for the production quarter in each quarterly table: levels,
nominal detail, detailed growth, deflators, inventory stocks and the actual-growth history; `chain.COLUMNS`), the data are rebuilt on the archived pulls of the
day, and the estimation and assembly run unchanged with T moved forward a quarter. The monthly and factor models carry the new quarter's growth: the factor is
forecast past the target quarter, unreleased indicator months are filled by their factor-augmented ARs, and the monthly price BVAR already reaches the last
price month plus four months; the chain supplies only the quarterly base (levels, shares, deflators, stocks, AR terms and one observation in the quarterly
BVARs). Monthly trade prices outside the price BVAR panel continue at their six-month mean log change after the last release. Records go to
`docs/data/next/history.csv` and `docs/data/next/runs/<asof>.json`; the run id is `L3_<asof>_next`. A day without new data repeats the previous record. The
step runs after the production record; if it fails, production still publishes and the workflow fails afterwards (`next_failed` in `status.json`). On the page
the next quarter appears under the headline while it is produced, and a quarter's history is continuous: points from when it was the next quarter (open
markers), then the production series. No GDPNow figure exists for the next quarter. `tools/chain_check.py` (dispatch of `compare-history` with `tool=chain`)
tests the machinery: entering BEA's published values of the latest quarter into data cut one quarter back must reproduce the production nowcast exactly.

**Quarter rollover.** The replication's target quarter is the quarter after the latest quarter with real GDP in BEA's bulk NIPA file, so it rolls
over on the day BEA publishes the advance estimate (the daily rebuild sees the BEA change). GDPNow's quarter is whatever its workbook's tracking
sheets are labelled with, and it rolls on its own schedule; the two can differ for a day or more. Neither order may stop a run or mislead the page:
GDPNow rows for the target quarter that do not exist yet leave the benchmark and the difference blank (the page shows a dash and says GDPNow has
not published that quarter); a workbook rolled to a new quarter with no dated nowcast yet is skipped by stage 08 with a log line; the L1 integrity
check (our code on the workbook's inputs) is compared with GDPNow's published value for the quarter the L1 run itself nowcasts, never with ours;
and the day-to-day jump check compares only runs of the same quarter. The first run of a quarter has no decomposition.

**Monthly splice check (`gdpnow/splice_check.py`, `scripts/13_splice_check.py`, workflow `splice-check`).** The history borrowed from the
GDPNow workbook (the prefix before each spliced series' public data begin, plus `SNOZ_USNAqtrExtrap` quarterly) is stored as growth rates
(`hist_growth`, source `workbook:*`) and is also written to the vintage archive as source `workbook_prefix` (series = name), so a lost cache
cannot erase it. On the first weekday of each month (Central time) the workflow downloads the newest workbook, compares each stored
growth with the same series' growth in it (absolute tolerance 1e-6; log or difference, whichever reproduces the stored rows), and opens a
GitHub issue titled "Monthly splice check YYYY-MM: passed" or "failed", mentioning the owner, with the series, months and size of each
change; also listed (informational, not a failure) are any live-vs-workbook agreements below the 0.90 gate, e.g. the ISM stand-ins. It does not hold the daily nowcast. When the check
finds a revision, the same job runs the refresh below with `--auto` (see "Automatic refresh"), re-runs the check, and the issue title says
"revised, refreshed automatically, re-check clean", "refreshed but re-check still differs" or "failed, held for review". The job fails
(email) unless the re-check is clean. Manual run: dispatch `splice-check`.

**Automatic refresh (`splice_refresh.guard`, `scripts/14_refresh_history.py --auto`, in workflow `splice-check`).** The refresh is applied
without the owner only when the revision is routine: no month's log growth changes by more than `MAX_ABS_CHANGE` (0.02), fewer than
`MAX_SERIES_SHARE` (50%) of the stored borrowed series change, and no series or date vanished from the workbook. Otherwise nothing is
changed, the script exits 4 and the issue is titled "failed, held for review" with the reasons. After an applied refresh the job re-runs
`13_splice_check.py`; only a clean re-check saves the state (cache key `state-refresh-<run id>`), so a partial refresh never reaches the
daily run. The workflow shares the `daily-nowcast` concurrency group. A cache saved from a branch cannot be read from `main`, so a test
dispatch from a branch only shows the report; dispatch again on `main` for the refresh to take effect. First live use: the 2026-11-02
workbook (17 series, 1,476 values, largest change 0.016), issues #73, #75, #76.

**Refreshing the borrowed history (`gdpnow/splice_refresh.py`, `scripts/14_refresh_history.py`, workflow `refresh-history`).** When the monthly
check reports a revision outside the automatic limits, the owner decides whether the stored history should follow the workbook. The
manual workflow is two-step:
dispatch with `apply = false` (default) to list the series, number of values, dates and size of every revision that would be replaced
(nothing is written); dispatch again with `apply = true` to replace them. Only stored borrowed growth that differs from the newest
workbook is replaced, for dates the workbook still carries; vanished series or dates are reported and left alone. Each replaced value
is logged (old and new value, vintage, time) in `hist_growth_refresh_log`, the state is saved under the cache key `state-refresh-<run id>`
so the next daily run restores it, and the vintage archive records the change on that run (source `workbook_prefix`, with the prior
value). The effect on the nowcast shows in that next daily run; the workflow shares the daily run's concurrency group. Nothing is applied
automatically.

**Vintage archive (`gdpnow/vintage.py`, branch `data`).** After each successful daily run the workflow records every input
value the model read (FRED, the bulk files, IDS-0182, the AEI advance trade table) as it was first seen and each time it changed,
so the inputs as they stood on any past day can be rebuilt. The archive is a directory of Parquet files,
`deltas/<as_of>_<UTC write time>.parquet` (source, series, date, value, prior_value, seen_at, as_of), on the orphan `data` branch; the
first file is the whole baseline, later files hold only new or revised observations (relative tolerance 1e-9) plus a row with a NULL
value for each date that disappeared from a series pulled that day; unchanged days write nothing. The state on a day is the newest
row per (source, series, date) among the files up to that day (`tools/vintage_asof.py`, or DuckDB over `deltas/*.parquet`). The step
runs after the results commit, so a failure emails but cannot lose a result; it is idempotent. First production run (2026-10-07):
3.5 MB baseline, 0.75 MB the next day, 37 KB for a day with few changes.

**Input freshness check (`gdpnow/freshness.py`, `gdpnow/gates.py`).** On every day the inputs are rebuilt, after the build, the run
compares each series in `raw_pulls` with baselines saved by passing runs (observation count and last date per series, table
`freshness_baseline`, one baseline per *regime* and each stamped with the run's code hash). The regime is the day's gate states: a read
that depends on the calendar or on data availability calls `gates.gate(con, asof, name, condition)` (today: `aei_window`, the advance
trade report newer than the full release, which gates the AEI table, CFNAI and the end-use detail of the gold and capital-goods BVARs).
What a finding is depends on what can explain it.

| Finding | Severity |
|---|---|
| a series is absent today that a baseline with the **same gates and same code** had | **hold** (the model is missing an input nothing explains) |
| last observation earlier than in the last baseline, or more than 2 observations fewer | **hold** |
| last observation older than 2.5 times the series' own median release gap plus 45 days | **hold** |
| series not read today that earlier runs under other gates or code read | note: baseline relearned |
| 1-2 observations fewer, last observation unchanged (a source revision) | note |

A hold works as before: results are written, the page is not updated, the workflow fails and GitHub emails, and the baselines stay as
they were so the problem is not forgotten after one email. Notes are published in `status.json` (`warnings`) and shown as workflow
annotations. BEA lines are matched by table and line number, not label. Series that legitimately end are listed with a reason in
`config/freshness.toml`. Skip days (nothing new) are not checked. **Rule for new code:** an input read inside an `if` on the calendar
or on data availability needs a gate, or the first day that condition flips is held. Blind spot: a code change that drops a read by
mistake relearns instead of holding; tests and review cover it. `tests/test_freshness.py` replays two years of release calendar (window
opening and closing, monthly code changes, revisions, relabels) and fails if any day without a real problem is held; the `tests`
workflow runs it on every pull request.

## 7. Repository map

| Path | Contents |
|---|---|
| `gdpnow/` | library: data builders (`public_*.py`, `ids0182.py`, `history.py`), source readers (`bls_flat.py`, `census_bulk.py`, `bea_bulk.py`, `bea_trade.py`, `bea_vehicles.py`, `fed_g17.py`), change check (`probe.py`), vintage archive (`vintage.py`), freshness check (`freshness.py`), estimation (`factor.py`, `faar.py`, `bridge.py`, `blend.py`, `bvar.py`, `estimate.py`, `inventory.py`, `trade_bvar.py`), assembly (`components.py`, `nowcast.py`, `aggregate.py`) |
| `scripts/` | pipeline stages 01, 02, 04, 05, 06, 07, 12 (vintage archive; `archive_to_branch.sh` pushes it to `data`), 13 (monthly splice check) |
| `config/` | `spec.toml` (documented constants), `bridges.toml`, `transforms.toml`, `public_series.toml`, and the per-source series maps `bls_series.toml`, `census_series.toml`, `bea_series.toml`, `bea_windows.toml`, `g17_series.toml`, `freshness.toml` (ignore list of the freshness check) |
| `registry/` | `parameters.csv` (every non-data quantity), `inputs_used.csv`, `input_audit.csv` and `input_audit_all.csv` (public series vs workbook, per series), `workbook_history_prefix.csv` (DD4), `match_search.csv` |
| `tools/` | `audit_inputs.py` (compare every public series with the workbook), `search_matches.py` (search all Census/BEA series for a match to a workbook series), workbook-audit utilities |
| `docs/index.html` | live dashboard (static; reads `docs/data/`) |
| `DESIGN.md` | chronological development notes (background; superseded by this guide where they differ) |

The input audit (`python tools/audit_inputs.py --all`) classifies each workbook series as exact, good, fair,
poor or not built, and flags those that end earlier than the workbook's; for the series the model reads, none is
poor.

## 8. Limits

* Validated for a single nowcast (2026:Q3 as of 2026-10-01). The real-time track record over many dates is not
  part of this repository.
* Items DD1, DD2, MD1, MD2, MD5, MD6 and MD8 are the main sources of difference between the public run and GDPNow.
* The replication needs the ISM-type licensed data and Macro Advisers' monthly GDP to eliminate DD1 and DD2; the
  other differences are specification or vintage choices that can be changed in code.

This project is not affiliated with the Federal Reserve Bank of Atlanta. License: MIT.
