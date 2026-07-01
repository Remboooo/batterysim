#!/usr/bin/env python3

from authconfig import HA_URL, HA_TOKEN
import requests

def find_sensors():
    """Vind de juiste sensoren in Home Assistant."""
    headers = {'Authorization': f'Bearer {HA_TOKEN}', 'content-type': 'application/json'}
    response = requests.get(f'{HA_URL}/api/states', headers=headers)
    data = response.json()

    print("=== PV/Solar sensors ===")
    pv_sensors = [entity for entity in data if 'pv' in entity['entity_id'].lower() or 'solar' in entity['entity_id'].lower()]
    for sensor in pv_sensors:
        print(f"{sensor['entity_id']}: {sensor.get('state', 'N/A')} {sensor.get('attributes', {}).get('unit_of_measurement', '')}")

    print("\n=== Energy sensors ===")
    energy_sensors = [entity for entity in data if 'energy' in entity['entity_id'].lower() or 'grid' in entity['entity_id'].lower()]
    for sensor in energy_sensors:
        print(f"{sensor['entity_id']}: {sensor.get('state', 'N/A')} {sensor.get('attributes', {}).get('unit_of_measurement', '')}")

    print("\n=== EV sensors ===")
    ev_sensors = [entity for entity in data if 'ev' in entity['entity_id'].lower() or 'zappi' in entity['entity_id'].lower()]
    for sensor in ev_sensors:
        print(f"{sensor['entity_id']}: {sensor.get('state', 'N/A')} {sensor.get('attributes', {}).get('unit_of_measurement', '')}")

if __name__ == "__main__":
    find_sensors()