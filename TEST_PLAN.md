# Test Plan: Employee Shift Scheduling Service

Traceability matrix mapping `HLD.md` (`FR1`–`FR8`, `NFR1`–`NFR3`) to test levels, positive/negative cases, explicit test oracles, and automated `pytest` coverage (**69 passing tests**).

---

## 1. Unit Tests (`backend/test_time_helpers.py` — 25 Tests)
**Scope:** Pure deterministic helper functions in isolation (no Flask, no SQLite, no CP-SAT).

| Req | Target Function | Positive Case | Negative / Boundary Case | Status |
| :--- | :--- | :--- | :--- | :--- |
| **FR3** | `parse_time` | `"08:30"` → `time(8, 30)` | `"25:00"`, `"not-a-time"`, `""`, `"08:99"` → `ValueError` | Covered (5) |
| **FR3** | `is_overlapping` | Partial day (`08:00–16:00` vs `12:00–20:00`) & overnight (`22:00–06:00` vs `00:00–04:00`) → `True` | Back-to-back boundaries (`08:00–16:00` vs `16:00–22:00`, `22:00–06:00` vs `06:00–14:00`) & separate → `False` | Covered (5) |
| **FR4** | `is_overnight_shift` | `"20:00"` → `"08:00"` (`True`), `"08:00"` → `"20:00"` (`False`) | `"00:00"` → `"08:00"` (`False`), `"23:59"` → `"00:00"` (`True`), `"08:00"` → `"08:00"` (`False`) | Covered (5) |
| **FR5** | `_extract_day_number` | `"יום 7"` → `7`, `"Day 14"` → `14` | `""`, `None`, `"Sunday"` → `0` | Covered (5) |
| **NFR2** | `shift_duration_minutes` | `8h`, `12h` overnight, `16h` exact (`08:00–00:00`) | `0h` (`08:00–08:00`), `23h` (`16:00–15:00`) | Covered (5) |

---

## 2. Integration Tests (`backend/test_schedule_api.py` — 41 Tests)
**Scope:** Real Flask routes via `app.test_client()` + real OR-Tools CP-SAT solver + isolated SQLite DB (`tmp_path` + `monkeypatch`) + fault injection (`monkeypatch` + `caplog`).
**Oracle Policy:** Verify mathematical invariants on CP-SAT output (never brittle hardcoded schedules).

| Req | Integration Behavior | Positive Case | Negative / Boundary Case | Status |
| :--- | :--- | :--- | :--- | :--- |
| **FR1** | Schedule generation across horizon & shifts | Valid payload returns `200`, `days * shifts` entries | Empty `employees_list`, empty `active_shifts`, `days_horizon <= 0`, `days_horizon=True` → `400` | Covered |
| **FR2** | Exact staffing + Team Lead (`rank==3`) + Senior (`rank>=2`) | Exact counts, ≥1 `rank==3` on lead shifts, ≥1 `rank>=2` on senior shifts | Missing rank-3 or rank-2+ → `INFEASIBLE`; `count <= 0` or missing employee `rank` → `400` | Covered |
| **FR3** | Same-day non-overlap enforced by CP-SAT | Back-to-back shifts (`08:00–16:00` + `16:00–20:00`) feasible for 1 employee | Overlapping shifts (`08:00–16:00` + `12:00–20:00`) infeasible for 1 employee | Covered |
| **FR4** | Intra-horizon night-to-morning rest (`<12:00`) | Daytime shift does NOT block next morning; `12:00` exact NOT blocked after night shift | Overnight shift (English `"Night"`) blocks `08:00` and `11:59` next day | Covered |
| **FR5** | Cross-cycle history (DB + manual) | DB history blocks ONLY last-day overnight worker; manual worker (case-insensitive & trimmed) blocks Day 1 morning | Empty DB history does not block Day 1 morning | Covered |
| **FR6** | Weekly quotas (`min`..`max` per 7-day chunk) | 21-day schedule enforces `max_shifts` in Week 3 | `min_shifts > max_shifts` → `400` | Covered |
| **FR7** | Soft constraints & strategies (`fairness`, `balance`, `continuity`, rank conservation) | `balance` equalizes 4 shifts across 4 employees (1 each); `continuity` assigns same worker consecutively; rank conservation prefers Junior over Team Lead when lead not required | Unknown `optimization_strategy` → `400` | Covered |
| **FR8** | Persistence (`POST /api/save_schedule`) | Writes rows to isolated SQLite DB; second save overwrites first (no duplicates) | Empty `schedule: []` → `400`; malformed `Staff` missing `rank` → `400` | Covered |
| **NFR2** | Validation (`400`) & DB write failure (`500`) + no connection leak | Non-JSON, bad times, `0h` or `>16h` shift → `400`; `OperationalError("disk full")` → `500` | Connection explicitly verified closed in `finally` on `INSERT` failure | Covered |
| **NFR3** | Graceful fallback on history DB read error | Simulated DB read failure logs `WARNING` (`caplog`) and returns `200` | N/A (negative path itself) | Covered |

---

## 3. Contract & Non-Functional Tests (`backend/test_schedule_api.py` — 3 Tests)
**Scope:** Frontend–Backend payload contract, strict `seed` determinism, and solver time budget (`NFR1`).

| Req | Scenario | Oracle | Status |
| :--- | :--- | :--- | :--- |
| **Contract** | Exact default payload from `frontend/src/App.jsx` (`min=1`, 10 employees, 7 days, Hebrew emoji shift names, `continuity`) | `200`, 14 items, all hard invariants (counts, ranks, night-to-morning rest, weekly quotas) | Covered |
| **NFR1** | Strict determinism with `seed=42` (`num_search_workers=1`) | Two identical requests produce identical schedules | Covered |
| **NFR1** | Scale smoke test (30 employees × 14 days × 2 shifts) | Completes within `<= 6.5s` (`5s` solver cap + overhead) with `200` and 28 items | Covered |

---

## 4. Real Defects Caught & Fixed via This Test Plan (Interview Summary)
1. **Overnight `is_overlapping` boundary bug:** `>=`/`<=` falsely flagged back-to-back shifts (`22:00–06:00` + `06:00–14:00`) as overlapping.
2. **Hardcoded Hebrew `'לילה'` matching:** English shift `"Night"` silently bypassed mandatory rest rules.
3. **DB history over-blocking:** Blocked night workers from *every* day of the prior week instead of only the last saved day.
4. **Silent no-op `balance` / `fairness` strategy:** Penalized `total_assigned` (a constant fixed by Constraint 1) instead of `max_worked - min_worked`.
5. **Weekly quotas ignored after Day 14:** Hardcoded only Weeks 1–2; Week 3+ had zero min/max limits.
6. **Input validation, silent `except: pass`, connection leaks, & `debug=True`:** Hardened to `400`, `logger.warning`, `try/finally`, `FLASK_DEBUG`.
7. **Default UI `minShifts=2` mathematically infeasible (`8 > 7` Junior slots):** Caught by Frontend–Backend contract test; fixed default to `1`.
8. **Missing shift duration validation (`16:00–15:00` = 23h, `08:00–08:00` = 0h):** Caught by exploratory testing; added `1m..16h` validation.
9. **Dirty array / strategy validation gaps (`count <= 0`, missing `rank`, unknown strategy, malformed `Staff`):** Returned `200` or `500 KeyError`; hardened to `400`.
10. **Multi-threaded CP-SAT non-determinism:** Identical `seed=42` returned different schedules due to default multi-worker portfolio races; pinned `num_search_workers = 1` for strict reproducibility.
