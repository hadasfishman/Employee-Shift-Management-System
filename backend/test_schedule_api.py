"""Integration tests for Flask API endpoints (/api/schedule, /api/save_schedule)
and the OR-Tools CP-SAT shift-scheduling solver in app.py.

Demonstrates:
- @pytest.fixture (reusable setup & teardown via `yield`, fresh per test)
- Flask `test_client()` for in-memory HTTP requests (no live server needed)
- `tmp_path` + `monkeypatch` for isolated database testing
- `monkeypatch` for mocking failures (simulating a DB crash -> HTTP 500)

Run just this file:
    pytest test_schedule_api.py -v --tb=short
"""

import sqlite3
import time
import pytest
import app as app_module
from app import app


@pytest.fixture
def client():
    """Provide an in-memory Flask test client with automatic cleanup after each test."""
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client  # hands client to the test; exits `with` block afterward


@pytest.fixture
def base_payload():
    """Return a fresh, valid /api/schedule request payload.

    Each test gets its own copy (default function scope) and can safely mutate
    just the single field it wants to test (e.g. emptying employees_list).
    """
    return {
        "days_horizon": 3,
        "max_shifts_per_employee": 3,
        "min_shifts_per_week": 1,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {
                "name": "בוקר",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 2,
                "require_team_lead": True,
                "require_senior": False,
            },
            {
                "name": "לילה",
                "start_hour": "22:00",
                "end_hour": "06:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": True,
            },
        ],
        "employees_list": [
            {"name": "Alice", "rank": 3},
            {"name": "Bob", "rank": 2},
            {"name": "Charlie", "rank": 1},
            {"name": "Dana", "rank": 3},
        ],
    }


def test_empty_employees_returns_400(client, base_payload):
    """Negative test: sending an empty employee list must return HTTP 400."""
    # Arrange: override only the field under test
    base_payload["employees_list"] = []

    # Act: send fake HTTP POST directly to Flask
    res = client.post("/api/schedule", json=base_payload)

    # Assert: check both HTTP status code and JSON body
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


def test_valid_schedule_has_team_lead(client, base_payload):
    """Happy path + hard constraint: valid input succeeds and every morning shift has a rank-3 lead."""
    # Act
    res = client.post("/api/schedule", json=base_payload)

    # Assert: HTTP 200, 3 days * 2 shifts = 6 scheduled items
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"
    assert len(data["schedule"]) == 6

    # Assert CP-SAT hard constraint: every morning shift includes at least one Team Lead (rank 3)
    for item in data["schedule"]:
        if item["ShiftName"] == "בוקר":
            assert any(person["rank"] == 3 for person in item["Staff"])


def test_infeasible_without_team_lead(client, base_payload):
    """Infeasibility test: morning shifts require rank 3, so providing only rank 1-2 must fail cleanly."""
    # Arrange: remove all rank-3 Team Leads
    base_payload["employees_list"] = [
        {"name": "Alice", "rank": 1},
        {"name": "Bob", "rank": 2},
        {"name": "Charlie", "rank": 1},
        {"name": "Dana", "rank": 2},
    ]

    # Act
    res = client.post("/api/schedule", json=base_payload)

    # Assert: solver reports infeasibility instead of returning an invalid schedule
    assert "No feasible solution" in res.get_json()["message"]
    assert res.get_json()["status"] == "error"


def test_save_schedule_success_isolated_db(client, monkeypatch, tmp_path):
    """DB isolation test: save a schedule to a temporary SQLite DB without touching real schedule.db."""
    # Arrange: redirect app.DB_NAME to a temporary file managed by pytest's tmp_path
    temp_db = str(tmp_path / "test_schedule.db")
    monkeypatch.setattr(app_module, "DB_NAME", temp_db)
    app_module.init_db()

    payload = {
        "schedule": [
            {
                "Day": "יום 1",
                "ShiftName": "בוקר",
                "Hours": "08:00 - 16:00",
                "Staff": [{"name": "Alice", "rank": 3}],
            }
        ]
    }

    # Act
    res = client.post("/api/save_schedule", json=payload)

    # Assert
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"


def test_save_schedule_db_failure_returns_500(client, monkeypatch):
    """Mocking failure test: simulate a SQLite crash and verify the API returns HTTP 500."""
    # Arrange: replace sqlite3.connect with a fake that raises an OperationalError
    def fake_connect(*args, **kwargs):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(app_module.sqlite3, "connect", fake_connect)

    payload = {
        "schedule": [
            {"Day": "יום 1", "ShiftName": "בוקר", "Hours": "08:00 - 16:00", "Staff": []}
        ]
    }

    # Act
    res = client.post("/api/save_schedule", json=payload)

    # Assert: API catches the exception and returns HTTP 500 with the error detail
    assert res.status_code == 500
    assert "disk full" in res.get_json()["message"]


def test_overnight_shift_english_name_enforces_next_day_morning_rest(client):
    """Constraint 5 regression test: overnight shift (end_hour < start_hour) named 'Night'
    must block the same employee from working a morning shift the next day."""
    payload = {
        "days_horizon": 2,
        "max_shifts_per_employee": 4,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {
                "name": "Morning",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            },
            {
                "name": "Night",
                "start_hour": "22:00",
                "end_hour": "06:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            },
        ],
        "employees_list": [
            {"name": "Alice", "rank": 3},
        ],
    }

    res = client.post("/api/schedule", json=payload)

    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "error"
    assert "No feasible solution" in data["message"]


def test_db_history_overnight_shift_english_name_blocks_day1_morning(client, monkeypatch, tmp_path):
    """History regression test: a saved overnight shift named 'Night' (22:00 - 06:00)
    must block that employee from working a Day 1 morning shift."""
    temp_db = str(tmp_path / "test_history_overnight.db")
    monkeypatch.setattr(app_module, "DB_NAME", temp_db)
    app_module.init_db()

    save_payload = {
        "schedule": [
            {
                "Day": "יום 1",
                "ShiftName": "Night",
                "Hours": "22:00 - 06:00",
                "Staff": [{"name": "Alice", "rank": 3}],
            }
        ]
    }
    save_res = client.post("/api/save_schedule", json=save_payload)
    assert save_res.status_code == 200
    assert save_res.get_json()["status"] == "success"

    schedule_payload = {
        "days_horizon": 1,
        "max_shifts_per_employee": 2,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": True},
        "active_shifts": [
            {
                "name": "Morning",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            },
        ],
        "employees_list": [
            {"name": "Alice", "rank": 3},
        ],
    }

    res = client.post("/api/schedule", json=schedule_payload)

    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "error"
    assert "No feasible solution" in data["message"]



def test_db_history_only_blocks_last_day_night_worker(client, monkeypatch, tmp_path):
    """Fix #1: DB history must only block night workers from the LAST saved day, not earlier days."""
    temp_db = str(tmp_path / "test_last_day_only.db")
    monkeypatch.setattr(app_module, "DB_NAME", temp_db)
    app_module.init_db()

    save_payload = {
        "schedule": [
            {
                "Day": "יום 1",
                "ShiftName": "Night",
                "Hours": "22:00 - 06:00",
                "Staff": [{"name": "Alice", "rank": 2}],
            },
            {
                "Day": "יום 7",
                "ShiftName": "Night",
                "Hours": "22:00 - 06:00",
                "Staff": [{"name": "Bob", "rank": 2}],
            },
        ]
    }
    assert client.post("/api/save_schedule", json=save_payload).status_code == 200

    # Only Alice is available for Day 1 morning — she worked Night on Day 1 (6 days ago), NOT Day 7
    schedule_payload = {
        "days_horizon": 1,
        "max_shifts_per_employee": 2,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": True},
        "active_shifts": [
            {
                "name": "Morning",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            }
        ],
        "employees_list": [{"name": "Alice", "rank": 2}],
    }
    res = client.post("/api/schedule", json=schedule_payload)
    assert res.status_code == 200
    assert res.get_json()["status"] == "success"


def test_balance_strategy_equalizes_workload(client):
    """Fix #2: 'balance' strategy must minimize max - min shifts worked across employees."""
    payload = {
        "days_horizon": 4,
        "max_shifts_per_employee": 4,
        "min_shifts_per_week": 0,
        "optimization_strategy": "balance",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {
                "name": "Day",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            }
        ],
        "employees_list": [
            {"name": "E1", "rank": 1},
            {"name": "E2", "rank": 1},
            {"name": "E3", "rank": 1},
            {"name": "E4", "rank": 1},
        ],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"

    counts = {name: 0 for name in ("E1", "E2", "E3", "E4")}
    for item in data["schedule"]:
        for person in item["Staff"]:
            counts[person["name"]] += 1

    # 4 shifts across 4 equal employees -> balanced workload gives every employee exactly 1 shift
    assert all(c == 1 for c in counts.values())


def test_weekly_quota_enforced_in_week_three(client):
    """Fix #3: Weekly min/max shift quotas must apply beyond 14 days (e.g., Week 3)."""
    payload = {
        "days_horizon": 21,
        "max_shifts_per_employee": 4,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {
                "name": "Day",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            }
        ],
        "employees_list": [
            {"name": "E1", "rank": 1},
            {"name": "E2", "rank": 1},
        ],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"
    assert len(data["schedule"]) == 21

    week3_counts = {"E1": 0, "E2": 0}
    for item in data["schedule"][14:21]:
        for person in item["Staff"]:
            week3_counts[person["name"]] += 1
    assert all(c <= 4 for c in week3_counts.values())


@pytest.mark.parametrize("override", [
    {"days_horizon": 0},
    {"days_horizon": -3},
    {"min_shifts_per_week": 5, "max_shifts_per_employee": 2},
    {
        "active_shifts": [
            {"name": "Bad", "start_hour": "25:99", "end_hour": "16:00", "count": 1}
        ]
    },
])
def test_invalid_schedule_parameters_return_400(client, base_payload, override):
    """Fixes #3 & #4: Invalid parameters or malformed shift times return HTTP 400, not 500."""
    base_payload.update(override)
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


@pytest.mark.parametrize("endpoint", ["/api/schedule", "/api/save_schedule"])
def test_missing_json_body_returns_400(client, endpoint):
    """Fix #4: Sending a non-JSON body returns HTTP 400 instead of crashing with HTTP 500."""
    res = client.post(endpoint, data="not-json", content_type="text/plain")
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


def test_daytime_shift_does_not_block_next_morning(client):
    """Positive check: a normal daytime shift (08:00-16:00) must NOT block the next morning."""
    payload = {
        "days_horizon": 2,
        "max_shifts_per_employee": 4,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {
                "name": "Morning",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            }
        ],
        "employees_list": [{"name": "Alice", "rank": 3}],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"
    assert len(data["schedule"]) == 2


def test_db_history_error_logs_warning(client, base_payload, monkeypatch, caplog):
    """Fix #5: DB failure while reading history logs a warning instead of failing silently."""
    def fake_connect(*args, **kwargs):
        raise sqlite3.OperationalError("history db locked")

    monkeypatch.setattr(app_module.sqlite3, "connect", fake_connect)
    base_payload["history"] = {"use_db": True}

    with caplog.at_level("WARNING"):
        res = client.post("/api/schedule", json=base_payload)

    assert res.status_code == 200
    assert any("history db locked" in rec.message for rec in caplog.records)


def test_frontend_default_payload_continuity_invariants(client):
    """Contract + Invariant test: exact default payload from App.jsx using 'continuity'
    strategy must satisfy every hard constraint (counts, ranks, night-to-morning rest, quotas)."""
    payload = {
        "days_horizon": 7,
        "max_shifts_per_employee": 5,
        "min_shifts_per_week": 1,
        "prefer_consecutive_rest": True,
        "optimization_strategy": "continuity",
        "seed": 1,
        "employees_list": [
            {"name": "Alice", "rank": 2},
            {"name": "Bob", "rank": 1},
            {"name": "Charlie", "rank": 3},
            {"name": "Diana", "rank": 3},
            {"name": "Ethan", "rank": 1},
            {"name": "Fiona", "rank": 3},
            {"name": "George", "rank": 2},
            {"name": "Hannah", "rank": 2},
            {"name": "Ian", "rank": 1},
            {"name": "Jane", "rank": 1},
        ],
        "active_shifts": [
            {
                "id": "morning",
                "name": "משמרת יום ☀️",
                "start_hour": "08:00",
                "end_hour": "20:00",
                "count": 2,
                "require_team_lead": True,
                "require_senior": False,
            },
            {
                "id": "night",
                "name": "משמרת לילה 🌙",
                "start_hour": "20:00",
                "end_hour": "08:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": True,
            },
        ],
        "history": {"use_db": False, "manual_last_night_worker": ""},
    }

    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"

    schedule = data["schedule"]
    assert len(schedule) == 14  # 7 days * 2 shifts

    # Track per-employee weekly totals and per-day night/morning staff
    emp_counts = {emp["name"]: 0 for emp in payload["employees_list"]}
    night_workers_by_day = {}
    day_workers_by_day = {}

    for item in schedule:
        day = item["Day"]
        staff = item["Staff"]
        names = {p["name"] for p in staff}
        for p in staff:
            emp_counts[p["name"]] += 1

        if "יום" in item["ShiftName"]:
            assert len(staff) == 2
            assert any(p["rank"] == 3 for p in staff)  # Team Lead required
            day_workers_by_day[day] = names
        else:
            assert len(staff) == 1
            assert any(p["rank"] >= 2 for p in staff)  # Senior+ required
            night_workers_by_day[day] = names

    # Invariant: no employee works night on day d and morning on day d+1
    for d in range(1, 7):
        prev_night = night_workers_by_day[f"יום {d}"]
        next_morning = day_workers_by_day[f"יום {d + 1}"]
        assert prev_night.isdisjoint(next_morning)

    # Invariant: every employee stays within weekly [min_shifts, max_shifts]
    for name, count in emp_counts.items():
        assert 1 <= count <= 5, f"{name} worked {count} shifts (expected 1..5)"


@pytest.mark.parametrize("start_hour, end_hour, expected_msg", [
    ("16:00", "15:00", "cannot exceed 16 hours"),  # 23h reversed/wrap-around shift
    ("08:00", "00:01", "cannot exceed 16 hours"),  # boundary: 16h 1m exceeds limit
    ("08:00", "08:00", "cannot be the same"),      # 0h identical start & end
])
def test_invalid_shift_duration_returns_400(client, base_payload, start_hour, end_hour, expected_msg):
    """Domain validation: zero-length or >16h shifts (e.g. 16:00-15:00) must return HTTP 400."""
    base_payload["active_shifts"] = [
        {
            "name": "BadDuration",
            "start_hour": start_hour,
            "end_hour": end_hour,
            "count": 1,
            "require_team_lead": False,
            "require_senior": False,
        }
    ]
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 400
    data = res.get_json()
    assert data["status"] == "error"
    assert expected_msg in data["message"]


def test_max_allowed_16h_shift_succeeds(client, base_payload):
    """Boundary check: a shift of exactly 16 hours (08:00-00:00) is accepted."""
    base_payload["days_horizon"] = 1
    base_payload["min_shifts_per_week"] = 0
    base_payload["active_shifts"] = [
        {
            "name": "LongShift",
            "start_hour": "08:00",
            "end_hour": "00:00",
            "count": 1,
            "require_team_lead": False,
            "require_senior": False,
        }
    ]
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 200
    assert res.get_json()["status"] == "success"


# ---------------------------------------------------------------------------
# Test Plan Gap Coverage (FR1-FR8, NFR1-NFR2)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("override", [
    {"active_shifts": []},
    {"days_horizon": True},
])
def test_fr1_empty_shifts_and_bool_horizon_return_400(client, base_payload, override):
    """FR1 negative: empty active_shifts and boolean days_horizon must return HTTP 400."""
    base_payload.update(override)
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


def test_fr2_infeasible_without_senior(client, base_payload):
    """FR2 negative: night shift requires senior (rank >= 2), so rank-1-only roster must fail."""
    base_payload["active_shifts"] = [
        {
            "name": "Night",
            "start_hour": "22:00",
            "end_hour": "06:00",
            "count": 1,
            "require_team_lead": False,
            "require_senior": True,
        }
    ]
    base_payload["employees_list"] = [
        {"name": "J1", "rank": 1},
        {"name": "J2", "rank": 1},
    ]
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "error"
    assert "No feasible solution" in data["message"]


@pytest.mark.parametrize("bad_count", [0, -1])
def test_fr2_invalid_shift_count_returns_400(client, base_payload, bad_count):
    """FR2/NFR2 negative: shift count <= 0 must be rejected with HTTP 400."""
    base_payload["active_shifts"][0]["count"] = bad_count
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


def test_fr2_employee_missing_rank_returns_400(client, base_payload):
    """FR2/NFR2 negative: employee entry missing 'rank' must return HTTP 400, not 500 KeyError."""
    base_payload["employees_list"] = [{"name": "Ghost"}]
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


@pytest.mark.parametrize("s2_start, s2_end, expect_success", [
    ("12:00", "20:00", False),  # overlaps 08:00-16:00 -> infeasible for 1 employee
    ("16:00", "20:00", True),   # back-to-back boundary -> feasible for 1 employee
])
def test_fr3_same_day_overlap_enforced_in_api(client, s2_start, s2_end, expect_success):
    """FR3 integration: CP-SAT prevents same-day overlapping shifts but allows back-to-back shifts."""
    payload = {
        "days_horizon": 1,
        "max_shifts_per_employee": 2,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {"name": "S1", "start_hour": "08:00", "end_hour": "16:00", "count": 1},
            {"name": "S2", "start_hour": s2_start, "end_hour": s2_end, "count": 1},
        ],
        "employees_list": [{"name": "Alice", "rank": 3}],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    expected_status = "success" if expect_success else "error"
    assert res.get_json()["status"] == expected_status


@pytest.mark.parametrize("next_start, next_end, expect_success", [
    ("11:59", "19:00", False),  # < 12:00 -> blocked after overnight shift
    ("12:00", "20:00", True),   # == 12:00 -> NOT blocked after overnight shift
])
def test_fr4_overnight_rest_noon_boundary(client, next_start, next_end, expect_success):
    """FR4 boundary: overnight shift blocks next-day shifts starting at 11:59, but allows 12:00."""
    payload = {
        "days_horizon": 2,
        "max_shifts_per_employee": 4,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {"name": "Night", "start_hour": "22:00", "end_hour": "06:00", "count": 1},
            {"name": "Midday", "start_hour": next_start, "end_hour": next_end, "count": 1},
        ],
        "employees_list": [{"name": "Alice", "rank": 3}],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    expected_status = "success" if expect_success else "error"
    assert res.get_json()["status"] == expected_status


def test_fr5_manual_last_night_worker_case_and_whitespace(client):
    """FR5 integration: manual_last_night_worker blocks Day 1 morning case-insensitively with trimming."""
    payload = {
        "days_horizon": 1,
        "max_shifts_per_employee": 2,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False, "manual_last_night_worker": "  alice  "},
        "active_shifts": [
            {"name": "Morning", "start_hour": "08:00", "end_hour": "16:00", "count": 1},
        ],
        "employees_list": [{"name": "Alice", "rank": 3}],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    assert res.get_json()["status"] == "error"


def test_fr5_empty_db_history_does_not_block_day1_morning(client, monkeypatch, tmp_path):
    """FR5 boundary: an empty past_schedules table must not block Day 1 morning shifts."""
    temp_db = str(tmp_path / "empty_history.db")
    monkeypatch.setattr(app_module, "DB_NAME", temp_db)
    app_module.init_db()

    payload = {
        "days_horizon": 1,
        "max_shifts_per_employee": 2,
        "min_shifts_per_week": 0,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": True},
        "active_shifts": [
            {"name": "Morning", "start_hour": "08:00", "end_hour": "16:00", "count": 1},
        ],
        "employees_list": [{"name": "Alice", "rank": 3}],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    assert res.get_json()["status"] == "success"


def test_fr7_continuity_strategy_prefers_consecutive_same_shift(client):
    """FR7 soft constraint: 'continuity' assigns the same worker on consecutive days for +50 bonus."""
    payload = {
        "days_horizon": 2,
        "max_shifts_per_employee": 2,
        "min_shifts_per_week": 0,
        "optimization_strategy": "continuity",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {"name": "Day", "start_hour": "08:00", "end_hour": "16:00", "count": 1},
        ],
        "employees_list": [
            {"name": "E1", "rank": 1},
            {"name": "E2", "rank": 1},
        ],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"
    day1_worker = data["schedule"][0]["Staff"][0]["name"]
    day2_worker = data["schedule"][1]["Staff"][0]["name"]
    assert day1_worker == day2_worker


def test_fr7_rank_conservation_avoids_team_lead_on_non_lead_shift(client):
    """FR7 soft constraint: when a shift does not require a Team Lead, solver prefers Junior over Lead."""
    payload = {
        "days_horizon": 1,
        "max_shifts_per_employee": 1,
        "min_shifts_per_week": 0,
        "optimization_strategy": "continuity",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {
                "name": "General",
                "start_hour": "08:00",
                "end_hour": "16:00",
                "count": 1,
                "require_team_lead": False,
                "require_senior": False,
            }
        ],
        "employees_list": [
            {"name": "Lead", "rank": 3},
            {"name": "Junior", "rank": 1},
        ],
    }
    res = client.post("/api/schedule", json=payload)
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"
    assert data["schedule"][0]["Staff"][0]["name"] == "Junior"


def test_fr7_unknown_optimization_strategy_returns_400(client, base_payload):
    """FR7/NFR2 negative: unsupported optimization_strategy must return HTTP 400, not silently no-op."""
    base_payload["optimization_strategy"] = "unknown_mode"
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


def test_fr8_save_schedule_overwrites_previous_history(client, monkeypatch, tmp_path):
    """FR8 integration: saving a new schedule replaces all prior rows in past_schedules."""
    temp_db = str(tmp_path / "overwrite.db")
    monkeypatch.setattr(app_module, "DB_NAME", temp_db)
    app_module.init_db()

    first = {
        "schedule": [
            {"Day": "יום 1", "ShiftName": "Night", "Hours": "22:00 - 06:00", "Staff": [{"name": "Alice", "rank": 3}]}
        ]
    }
    second = {
        "schedule": [
            {"Day": "יום 1", "ShiftName": "Night", "Hours": "22:00 - 06:00", "Staff": [{"name": "Bob", "rank": 2}]}
        ]
    }
    assert client.post("/api/save_schedule", json=first).status_code == 200
    assert client.post("/api/save_schedule", json=second).status_code == 200

    conn = sqlite3.connect(temp_db)
    rows = conn.execute("SELECT employee_name FROM past_schedules").fetchall()
    conn.close()
    assert rows == [("Bob",)]


def test_fr8_save_schedule_empty_list_returns_400(client):
    """FR8 negative: saving an empty schedule returns HTTP 400."""
    res = client.post("/api/save_schedule", json={"schedule": []})
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


def test_fr8_save_schedule_malformed_staff_returns_400(client, monkeypatch, tmp_path):
    """FR8/NFR2 negative: staff object missing 'rank' must return HTTP 400, not 500 KeyError."""
    temp_db = str(tmp_path / "malformed_staff.db")
    monkeypatch.setattr(app_module, "DB_NAME", temp_db)
    app_module.init_db()

    payload = {
        "schedule": [
            {"Day": "יום 1", "ShiftName": "Day", "Hours": "08:00 - 16:00", "Staff": [{"name": "Alice"}]}
        ]
    }
    res = client.post("/api/save_schedule", json=payload)
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"


def test_nfr2_save_schedule_closes_connection_on_write_error(client, monkeypatch):
    """NFR2 fault injection: DB connection must still be closed in finally when INSERT fails."""
    class FakeCursor:
        def execute(self, sql, *args):
            if "INSERT" in sql:
                raise sqlite3.OperationalError("write failed")

    class FakeConn:
        def __init__(self):
            self.closed = False

        def cursor(self):
            return FakeCursor()

        def commit(self):
            pass

        def close(self):
            self.closed = True

    fake_conn = FakeConn()
    monkeypatch.setattr(app_module.sqlite3, "connect", lambda *a, **kw: fake_conn)

    payload = {
        "schedule": [
            {"Day": "יום 1", "ShiftName": "Day", "Hours": "08:00 - 16:00", "Staff": [{"name": "Alice", "rank": 3}]}
        ]
    }
    res = client.post("/api/save_schedule", json=payload)
    assert res.status_code == 500
    assert fake_conn.closed is True


def test_nfr1_same_seed_is_deterministic(client, base_payload):
    """NFR1 determinism: identical requests with the same seed return identical schedules."""
    base_payload["seed"] = 42
    res1 = client.post("/api/schedule", json=base_payload)
    res2 = client.post("/api/schedule", json=base_payload)
    assert res1.status_code == 200 and res2.status_code == 200
    assert res1.get_json()["schedule"] == res2.get_json()["schedule"]


def test_nfr1_scale_smoke_within_time_budget(client):
    """NFR1 non-functional: 30 employees x 14 days x 2 shifts solves within the 5s solver budget."""
    employees = [{"name": f"Emp{i}", "rank": (i % 3) + 1} for i in range(30)]
    payload = {
        "days_horizon": 14,
        "max_shifts_per_employee": 5,
        "min_shifts_per_week": 1,
        "optimization_strategy": "fairness",
        "seed": 1,
        "history": {"use_db": False},
        "active_shifts": [
            {"name": "Day", "start_hour": "08:00", "end_hour": "20:00", "count": 4, "require_team_lead": True},
            {"name": "Night", "start_hour": "20:00", "end_hour": "08:00", "count": 2, "require_senior": True},
        ],
        "employees_list": employees,
    }
    t0 = time.monotonic()
    res = client.post("/api/schedule", json=payload)
    elapsed = time.monotonic() - t0

    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"
    assert len(data["schedule"]) == 28
    assert elapsed < 6.5, f"Solve took {elapsed:.2f}s (exceeded 5s budget + overhead)"


@pytest.mark.parametrize("override", [
    {"min_shifts_per_week": None},       # cleared numeric input in UI -> null
    {"max_shifts_per_employee": None},   # cleared numeric input in UI -> null
    {"min_shifts_per_week": True},       # boolean must not pass int check
    {"days_horizon": 91},                # exceeds 90-day upper bound
    {"days_horizon": 5000},              # huge horizon DoS protection
    {"seed": "not-an-int"},              # non-integer seed
    {"history": None},                   # null history object
])
def test_nfr2_null_and_upper_bound_inputs_return_400(client, base_payload, override):
    """Regression: cleared UI numeric inputs (None), huge horizons (>90), bad seed, or null history return 400."""
    base_payload.update(override)
    res = client.post("/api/schedule", json=base_payload)
    assert res.status_code == 400
    assert res.get_json()["status"] == "error"

