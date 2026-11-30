# High-Level Design (HLD): Employee Shift Scheduling Service

## 1. Overview
A Flask REST service backed by Google OR-Tools (CP-SAT) and SQLite (`schedule.db`) that generates shift schedules for a React frontend and persists approved schedules for cross-cycle continuity.

## 2. API Endpoints
- `POST /api/schedule` — Validates parameters, optionally loads prior shift history, runs the CP-SAT solver, and returns a generated schedule (or error).
- `POST /api/save_schedule` — Persists an approved schedule to SQLite (`past_schedules`), replacing the previous saved schedule.

## 3. Request / Response Summary
### `POST /api/schedule` Input Fields
- `days_horizon` (int, default `7`)
- `max_shifts_per_employee` (int, default `5`)
- `min_shifts_per_week` (int, default `2`)
- `optimization_strategy` (`"fairness"` | `"balance"` | `"continuity"`, default `"fairness"`)
- `seed` (int, default `1`)
- `employees_list`: list of `{ "name": str, "rank": 1 | 2 | 3 }`
- `active_shifts`: list of `{ "name": str, "start_hour": "HH:MM", "end_hour": "HH:MM", "count": int, "require_team_lead": bool, "require_senior": bool }`
- `history`: `{ "use_db": bool, "manual_last_night_worker": str | None }`

### `POST /api/save_schedule` Input Fields
- `schedule`: list of `{ "Day": str, "ShiftName": str, "Hours": "HH:MM - HH:MM", "Staff": [{ "name": str, "rank": int }] }`

## 4. Functional Requirements (FR)
- **FR1 — Schedule Generation:** Generate a schedule across `days_horizon` days and all `active_shifts` using CP-SAT.
- **FR2 — Staffing & Rank Coverage:** Every shift on every day must have exactly `count` employees, at least one Team Lead (`rank == 3`) if `require_team_lead` is true, and at least one Senior+ (`rank >= 2`) if `require_senior` is true.
- **FR3 — Same-Day Non-Overlap:** No employee may be assigned to two overlapping shifts on the same day (including overnight shifts crossing midnight).
- **FR4 — Intra-Horizon Night-to-Morning Rest:** Any employee who works an overnight shift (`end < start`) on day `d` must not work a morning shift (starting before `12:00`) on day `d + 1`.
- **FR5 — Cross-Cycle Continuity:** Employees who worked an overnight shift on the **last saved day** in SQLite history (when `use_db=True`) — or `manual_last_night_worker` (when `use_db=False`) — must be blocked from Day 1 morning shifts (`< 12:00`).
- **FR6 — Weekly Quotas:** Each employee must work between `min_shifts_per_week` and `max_shifts_per_employee` shifts in every 7-day window.
- **FR7 — Optimization Strategies & Soft Constraints:**
  - `fairness` / `balance`: minimize workload spread (`max_worked - min_worked`).
  - `continuity`: reward consecutive days on the same shift.
  - Rank conservation: penalize unnecessary Team Leads (`rank == 3`) and Seniors (`rank == 2`) beyond shift requirements.
- **FR8 — Schedule Persistence:** `POST /api/save_schedule` overwrites `past_schedules` with the newly approved schedule.

## 5. Non-Functional Requirements (NFR)
- **NFR1 — Solver Time Budget:** Solver execution is capped at `5.0` seconds (`max_time_in_seconds`).
- **NFR2 — Validation & Error Handling:** Invalid inputs or invalid shift durations (`0h` or `>16h`) return `HTTP 400`. DB write failures return `HTTP 500` without leaking DB connections.
- **NFR3 — History Read Fallback:** If reading SQLite history fails during `/api/schedule`, the service logs a warning and degrades gracefully without crashing.
