#!/usr/bin/env python3

import pickle

def inspect_cache():
    """Inspecteer het cache bestand om te zien welke data erin staat."""
    with open('data/cache/energy_data_20260619_20260626.pkl', 'rb') as f:
        data = pickle.load(f)

    print("Columns:", data.columns.tolist())
    print("\nData sample:")
    print(data.head())
    print("\nPV production values:", data['pv_production'].unique())
    print("\nPV production sum:", data['pv_production'].sum())
    print("\nGrid import sum:", data['grid_import'].sum())
    print("\nGrid export sum:", data['grid_export'].sum())
    print("\nEV charging sum:", data['ev_charging'].sum())

    # Check if there are any non-zero values
    print("\nNon-zero PV production values:")
    non_zero_pv = data[data['pv_production'] > 0]
    if not non_zero_pv.empty:
        print(non_zero_pv[['pv_production']].head())
    else:
        print("No non-zero PV production values found")

if __name__ == "__main__":
    inspect_cache()