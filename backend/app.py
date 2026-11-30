from flask import Flask, request, jsonify
from flask_cors import CORS
from ortools.sat.python import cp_model
from datetime import datetime
import logging
import os
import re
import sqlite3

app = Flask(__name__)
CORS(app)
logger = logging.getLogger(__name__)

DB_NAME = "schedule.db"
MAX_SHIFT_DURATION_MINUTES = 16 * 60
MAX_DAYS_HORIZON = 90
VALID_STRATEGIES = {"fairness", "balance", "continuity"}
VALID_RANKS = {1, 2, 3}

# Helper function to initialize the database and tables if they do not exist
def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # Table for saving finalized and approved schedules
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS past_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            day_name TEXT,
            shift_name TEXT,
            hours TEXT,
            employee_name TEXT,
            rank INTEGER,
            saved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

init_db()

def parse_time(time_str):
    return datetime.strptime(time_str, "%H:%M").time()

def is_overnight_shift(start_str, end_str):
    return parse_time(end_str) < parse_time(start_str)


def shift_duration_minutes(start_str, end_str):
    s, e = parse_time(start_str), parse_time(end_str)
    s_min = s.hour * 60 + s.minute
    e_min = e.hour * 60 + e.minute
    if e_min == s_min:
        return 0
    if e_min > s_min:
        return e_min - s_min
    return (24 * 60 - s_min) + e_min


def _extract_day_number(day_name):
    match = re.search(r"\d+", str(day_name or ""))
    return int(match.group()) if match else 0

def _to_intervals(start_str, end_str):
    s, e = parse_time(start_str), parse_time(end_str)
    s_min = s.hour * 60 + s.minute
    e_min = e.hour * 60 + e.minute
    if e_min > s_min:
        return [(s_min, e_min)]
    return [(s_min, 24 * 60), (0, e_min)]


def is_overlapping(start1, end1, start2, end2):
    intervals1 = _to_intervals(start1, end1)
    intervals2 = _to_intervals(start2, end2)
    return any(
        max(a, c) < min(b, d)
        for a, b in intervals1
        for c, d in intervals2
    )

# Endpoint: Save the approved schedule to the database for future continuity
@app.route('/api/save_schedule', methods=['POST'])
def save_schedule():
    content = request.get_json(silent=True)
    if not isinstance(content, dict):
        return jsonify({"status": "error", "message": "Invalid or missing JSON payload."}), 400

    final_schedule = content.get('schedule', [])

    if not isinstance(final_schedule, list) or not final_schedule:
        return jsonify({"status": "error", "message": "Empty schedule received."}), 400

    for item in final_schedule:
        if not isinstance(item, dict):
            return jsonify({"status": "error", "message": "Invalid schedule item format."}), 400
        staff = item.get('Staff', [])
        if not isinstance(staff, list):
            return jsonify({"status": "error", "message": "Invalid Staff list format."}), 400
        for person in staff:
            if (
                not isinstance(person, dict)
                or not isinstance(person.get('name'), str)
                or not person['name'].strip()
                or isinstance(person.get('rank'), bool)
                or not isinstance(person.get('rank'), int)
            ):
                return jsonify({"status": "error", "message": "Each staff entry must include valid 'name' and integer 'rank'."}), 400

    conn = None
    try:
        conn = sqlite3.connect(DB_NAME)
        cursor = conn.cursor()

        # For simplicity, we clear the previous schedule so only the latest approved schedule acts as history
        cursor.execute("DELETE FROM past_schedules")

        for item in final_schedule:
            day = item.get('Day')
            shift = item.get('ShiftName')
            hours = item.get('Hours')
            staff = item.get('Staff', [])

            for person in staff:
                cursor.execute('''
                    INSERT INTO past_schedules (day_name, shift_name, hours, employee_name, rank)
                    VALUES (?, ?, ?, ?, ?)
                ''', (day, shift, hours, person['name'], person['rank']))

        conn.commit()
        return jsonify({"status": "success", "message": "Schedule successfully locked and saved to DB."})
    except Exception as e:
        return jsonify({"status": "error", "message": f"Database error: {str(e)}"}), 500
    finally:
        if conn is not None:
            conn.close()


@app.route('/api/schedule', methods=['POST'])
def generate_schedule():
    content = request.get_json(silent=True)
    if not isinstance(content, dict):
        return jsonify({"status": "error", "message": "Invalid or missing JSON payload."}), 400

    days_horizon = content.get('days_horizon', 7)
    max_shifts = content.get('max_shifts_per_employee', 5)
    min_shifts = content.get('min_shifts_per_week', 2)
    strategy = content.get('optimization_strategy', 'fairness')
    active_shifts = content.get('active_shifts', [])
    seed = content.get('seed', 1)
    employees_list = content.get('employees_list', [])
    history_config = content.get('history', {})

    if not isinstance(active_shifts, list) or not active_shifts:
        return jsonify({"status": "error", "message": "No active shifts selected."}), 400
    if not isinstance(employees_list, list) or not employees_list:
        return jsonify({"status": "error", "message": "Employee list is empty."}), 400
    if isinstance(days_horizon, bool) or not isinstance(days_horizon, int) or days_horizon <= 0 or days_horizon > MAX_DAYS_HORIZON:
        return jsonify({"status": "error", "message": f"days_horizon must be an integer between 1 and {MAX_DAYS_HORIZON}."}), 400
    if (
        isinstance(min_shifts, bool)
        or not isinstance(min_shifts, int)
        or isinstance(max_shifts, bool)
        or not isinstance(max_shifts, int)
        or min_shifts < 0
        or max_shifts < 0
        or min_shifts > max_shifts
    ):
        return jsonify({"status": "error", "message": "Invalid shift quota: min_shifts and max_shifts must be integers with 0 <= min_shifts <= max_shifts."}), 400
    if isinstance(seed, bool) or not isinstance(seed, int):
        return jsonify({"status": "error", "message": "seed must be an integer."}), 400
    if not isinstance(history_config, dict):
        return jsonify({"status": "error", "message": "history must be a JSON object."}), 400
    if strategy not in VALID_STRATEGIES:
        return jsonify({"status": "error", "message": "Invalid optimization_strategy. Expected 'fairness', 'balance', or 'continuity'."}), 400

    for emp in employees_list:
        if (
            not isinstance(emp, dict)
            or not isinstance(emp.get('name'), str)
            or not emp['name'].strip()
            or isinstance(emp.get('rank'), bool)
            or emp.get('rank') not in VALID_RANKS
        ):
            return jsonify({"status": "error", "message": "Each employee must include a non-empty 'name' and valid 'rank' (1, 2, or 3)."}), 400

    for shift in active_shifts:
        if not isinstance(shift, dict):
            return jsonify({"status": "error", "message": "Invalid shift object."}), 400
        shift_count = shift.get('count', 1)
        if isinstance(shift_count, bool) or not isinstance(shift_count, int) or shift_count <= 0:
            return jsonify({"status": "error", "message": "Shift count must be a positive integer."}), 400
        try:
            duration = shift_duration_minutes(shift['start_hour'], shift['end_hour'])
        except (KeyError, TypeError, ValueError):
            return jsonify({"status": "error", "message": "Invalid shift time format. Expected HH:MM."}), 400
        if duration == 0:
            return jsonify({"status": "error", "message": "Shift start_hour and end_hour cannot be the same."}), 400
        if duration > MAX_SHIFT_DURATION_MINUTES:
            return jsonify({"status": "error", "message": "Shift duration cannot exceed 16 hours."}), 400

    model = cp_model.CpModel()
    num_days = days_horizon
    num_employees = len(employees_list)
    
    # Decision Variables
    shift_vars = {}
    for e in range(num_employees):
        for d in range(num_days):
            for s_idx, shift in enumerate(active_shifts):
                shift_vars[(e, d, s_idx)] = model.NewBoolVar(f'shift_e{e}_d{d}_s{s_idx}')

    # Constraint 1: Exact staff count required per shift
    for d in range(num_days):
        for s_idx, shift in enumerate(active_shifts):
            required_count = shift.get('count', 1)
            model.Add(sum(shift_vars[(e, d, s_idx)] for e in range(num_employees)) == required_count)

    # Constraint 2: Mandatory presence of a Team Lead (rank == 3) if required by the shift
    for d in range(num_days):
        for s_idx, shift in enumerate(active_shifts):
            if shift.get('require_team_lead', False):
                model.Add(sum(shift_vars[(e, d, s_idx)] for e in range(num_employees) if employees_list[e]['rank'] == 3) >= 1)

    # Constraint 3: Mandatory presence of a Senior Researcher or above (rank >= 2) if required
    for d in range(num_days):
        for s_idx, shift in enumerate(active_shifts):
            if shift.get('require_senior', False):
                model.Add(sum(shift_vars[(e, d, s_idx)] for e in range(num_employees) if employees_list[e]['rank'] >= 2) >= 1)

    # Smart History Logic: Retrieve previous LAST-DAY night shift workers to enforce rest rules on Day 0
    blocked_for_first_morning = []

    if history_config.get('use_db', True):
        conn = None
        try:
            conn = sqlite3.connect(DB_NAME)
            cursor = conn.cursor()
            cursor.execute("SELECT day_name, employee_name, hours FROM past_schedules")
            rows = cursor.fetchall()
            if rows:
                last_day_num = max(_extract_day_number(row[0]) for row in rows)
                for day_name, employee_name, hours in rows:
                    if _extract_day_number(day_name) != last_day_num:
                        continue
                    if hours and "-" in hours:
                        start_str, end_str = [part.strip() for part in hours.split("-", 1)]
                        try:
                            if is_overnight_shift(start_str, end_str):
                                blocked_for_first_morning.append(employee_name)
                        except ValueError:
                            continue
        except Exception as e:
            logger.warning("Failed to load schedule history from DB: %s", e)
        finally:
            if conn is not None:
                conn.close()
    else:
        manual_worker = history_config.get('manual_last_night_worker', '')
        if manual_worker:
            blocked_for_first_morning.append(manual_worker.strip())

    # Historical Hard Constraint: Block morning shifts on Day 1 for employees who worked the previous night shift
    for worker_name in blocked_for_first_morning:
        for e in range(num_employees):
            if employees_list[e]['name'].lower() == worker_name.lower():
                for s_idx, shift in enumerate(active_shifts):
                    start_hour = int(shift['start_hour'].split(':')[0])
                    if start_hour < 12: # Any shift starting before 12:00 PM
                        model.Add(shift_vars[(e, 0, s_idx)] == 0)

    # Constraint 4: Prevent overlapping shifts for the same employee on the same day
    for d in range(num_days):
        for e in range(num_employees):
            for s1_idx, shift1 in enumerate(active_shifts):
                for s2_idx, shift2 in enumerate(active_shifts):
                    if s1_idx < s2_idx:
                        if is_overlapping(shift1['start_hour'], shift1['end_hour'], shift2['start_hour'], shift2['end_hour']):
                            model.Add(shift_vars[(e, d, s1_idx)] + shift_vars[(e, d, s2_idx)] <= 1)

    # Constraint 5: Mandatory rest after a night shift within the current scheduling horizon
    for d in range(num_days - 1):
        for e in range(num_employees):
            for s1_idx, shift1 in enumerate(active_shifts):
                if is_overnight_shift(shift1['start_hour'], shift1['end_hour']):
                    for s2_idx, shift2 in enumerate(active_shifts):
                        start_hour_next_day = int(shift2['start_hour'].split(':')[0])
                        if start_hour_next_day < 12:
                            model.Add(shift_vars[(e, d, s1_idx)] + shift_vars[(e, d+1, s2_idx)] <= 1)

    # Constraint 6: Weekly quotas (Minimum and Maximum shifts per employee for any horizon)
    for e in range(num_employees):
        for week_start in range(0, num_days, 7):
            week_end = min(week_start + 7, num_days)
            week_shifts = sum(
                shift_vars[(e, d, s_idx)]
                for d in range(week_start, week_end)
                for s_idx in range(len(active_shifts))
            )
            model.Add(week_shifts <= max_shifts)
            model.Add(week_shifts >= min_shifts)

    # Soft Constraints (Penalties and Bonuses for Optimization)
    penalties = []
    bonuses = []

    for d in range(num_days):
        for s_idx, shift in enumerate(active_shifts):
            num_leads = sum(shift_vars[(e, d, s_idx)] for e in range(num_employees) if employees_list[e]['rank'] == 3)
            num_seniors = sum(shift_vars[(e, d, s_idx)] for e in range(num_employees) if employees_list[e]['rank'] == 2)

            # Optimization for Team Leads (Rank 3)
            if shift.get('require_team_lead', False):
                excess_leads = model.NewIntVar(0, num_employees, f'excess_leads_d{d}_s{s_idx}')
                model.Add(excess_leads == num_leads - 1)
                penalties.append(excess_leads * 30)
            else:
                penalties.append(num_leads * 20)

            # Optimization for Senior Researchers (Rank 2) - Prevent unnecessary grouping of experienced staff
            if shift.get('require_senior', False):
                total_experienced = sum(shift_vars[(e, d, s_idx)] for e in range(num_employees) if employees_list[e]['rank'] >= 2)
                excess_exp = model.NewIntVar(0, num_employees, f'excess_exp_d{d}_s{s_idx}')
                model.Add(excess_exp == total_experienced - 1)
                penalties.append(excess_exp * 25)
            else:
                penalties.append(num_seniors * 15) # Penalty for wasting senior staff on non-critical shifts

    # Strategy Modifiers
    if strategy == 'continuity':
        for e in range(num_employees):
            for d in range(num_days - 1):
                for s_idx in range(len(active_shifts)):
                    consec_var = model.NewBoolVar(f'consec_e{e}_d{d}_s{s_idx}')
                    model.Add(consec_var <= shift_vars[(e, d, s_idx)])
                    model.Add(consec_var <= shift_vars[(e, d+1, s_idx)])
                    bonuses.append(consec_var * 50)
                    
    elif strategy in ('balance', 'fairness') and num_employees > 1:
        max_possible = num_days * len(active_shifts)
        max_worked = model.NewIntVar(0, max_possible, 'max_worked')
        min_worked = model.NewIntVar(0, max_possible, 'min_worked')
        for e in range(num_employees):
            emp_total = sum(
                shift_vars[(e, d, s_idx)]
                for d in range(num_days)
                for s_idx in range(len(active_shifts))
            )
            model.Add(emp_total <= max_worked)
            model.Add(emp_total >= min_worked)
        workload_spread = model.NewIntVar(0, max_possible, 'workload_spread')
        model.Add(workload_spread == max_worked - min_worked)
        penalties.append(workload_spread * 40)

    # Maximize Objective Function
    model.Maximize(sum(bonuses) - sum(penalties))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 5.0
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 1
    
    status = solver.Solve(model)

    if status == cp_model.OPTIMAL or status == cp_model.FEASIBLE:
        generated_schedule = []
        for d in range(num_days):
            day_name = f"יום {d + 1}"
            for s_idx, shift in enumerate(active_shifts):
                staff_assigned = []
                for e in range(num_employees):
                    if solver.Value(shift_vars[(e, d, s_idx)]) == 1:
                        staff_assigned.append({
                            "name": employees_list[e]["name"],
                            "rank": employees_list[e]["rank"]
                        })
                generated_schedule.append({
                    "Day": day_name,
                    "ShiftName": shift['name'],
                    "Hours": f"{shift['start_hour']} - {shift['end_hour']}",
                    "Staff": staff_assigned
                })
        return jsonify({"status": "success", "schedule": generated_schedule})
    else:
        return jsonify({"status": "error", "message": "No feasible solution found for the given constraints."})

if __name__ == '__main__':
    # host='0.0.0.0' allows external devices on the same network to access the server
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    app.run(debug=debug_mode, host='0.0.0.0', port=5000)