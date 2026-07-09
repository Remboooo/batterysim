import requests
import pandas as pd
import pickle
from pathlib import Path
from datetime import datetime, timedelta

from authconfig import HA_URL, HA_TOKEN as TOKEN
from settings import GRID_IMPORT_SENSOR, GRID_EXPORT_SENSOR, EV_CHARGING_SENSOR

# ============================================================
# CONFIG
# ============================================================

CACHE_FILE = "ha_history_cache.pkl"
CSV_FILE = "hourly_energy_profile.csv"

SENSORS = [
    GRID_IMPORT_SENSOR,
    GRID_EXPORT_SENSOR,
    EV_CHARGING_SENSOR,
]

DAYS = 365

# ============================================================
# DOWNLOAD HISTORY
# ============================================================

def fetch_history(entity_id, start_time, end_time):
    url = f"{HA_URL}/api/history/period/{start_time.isoformat()}"

    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
    }

    params = {
        "filter_entity_id": entity_id,
        "minimal_response": False,
        "significant_changes_only": False,
        "end_time": end_time.isoformat()
    }

    print(f"Downloading {entity_id}...")

    response = requests.get(
        url,
        headers=headers,
        params=params,
        timeout=300,
    )

    response.raise_for_status()

    return response.json()


def load_or_fetch():
    cache_path = Path(CACHE_FILE)

    if cache_path.exists():
        print("Loading cached history...")
        with open(cache_path, "rb") as f:
            return pickle.load(f)

    end_time = datetime.utcnow()
    start_time = end_time - timedelta(days=DAYS)

    history = {}

    for sensor in SENSORS:
        history[sensor] = fetch_history(sensor, start_time, end_time)

    with open(cache_path, "wb") as f:
        pickle.dump(history, f)

    print("Cache written.")

    return history


# ============================================================
# CONVERT HISTORY TO HOURLY USAGE
# ============================================================

def sensor_history_to_hourly_consumption(history_json):
    """
    Converts cumulative daily counter history into hourly energy.
    """

    records = history_json[0]

    rows = []

    for state in records:
        try:
            value = float(state["state"])
        except Exception:
            continue

        ts = pd.to_datetime(state["last_changed"])

        rows.append({
            "timestamp": ts,
            "value": value
        })

    df = pd.DataFrame(rows)

    if len(df) == 0:
        return pd.DataFrame()

    df = df.sort_values("timestamp")

    # difference between measurements
    df["delta"] = df["value"].diff()

    # detect midnight reset
    df.loc[df["delta"] < 0, "delta"] = df["value"]

    df["delta"] = df["delta"].fillna(0)

    df["hour"] = df["timestamp"].dt.hour

    hourly = (
        df.groupby("hour")["delta"]
        .sum()
        .reindex(range(24), fill_value=0)
    )

    return hourly


# ============================================================
# MAIN
# ============================================================
if __name__ == '__main__':
    history = load_or_fetch()

    grid_in_hourly = sensor_history_to_hourly_consumption(
        history[GRID_IMPORT_SENSOR]
    )

    grid_out_hourly = sensor_history_to_hourly_consumption(
        history[GRID_EXPORT_SENSOR]
    )

    ev_hourly = sensor_history_to_hourly_consumption(
        history[EV_CHARGING_SENSOR]
    )

    result = pd.DataFrame({
        "hour": range(24),
        "grid_import_kwh": grid_in_hourly.values,
        "grid_export_kwh": grid_out_hourly.values,
        "ev_charge_kwh": ev_hourly.values,
    })

    #result["grid_avg_per_day"] = result["grid_import_kwh"] / DAYS
    #result["ev_avg_per_day"] = result["ev_charge_kwh"] / DAYS

    # result["grid_pct"] = (
    #     result["grid_import_kwh"]
    #     / result["grid_import_kwh"].sum()
    #     * 100
    # )
    #
    # result["ev_pct"] = (
    #     result["ev_charge_kwh"]
    #     / result["ev_charge_kwh"].sum()
    #     * 100
    # )

    result.to_csv(CSV_FILE, index=False)

    print(result)
    print()
    print(f"CSV written: {CSV_FILE}")

    records = history[EV_CHARGING_SENSOR][0]

    print("Aantal records:", len(records))
    print("Eerste:", records[0]["last_changed"])
    print("Laatste:", records[-1]["last_changed"])