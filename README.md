# FieldTripTracker

A local Flask field trip and field service tracking dashboard based on the provided FieldTrack reference application. It includes synthetic route simulation, browser GPS check-ins, historical day selection, employee filtering, activity history, summary counters, and CSV export.

## Run on Windows

1. Install Python 3.10 or later.
2. Open this folder in File Explorer and double-click `START_WINDOWS.bat`, or run these commands in PowerShell:

   ```powershell
   py -m pip install -r requirements.txt
   py app.py
   ```

3. Open <http://127.0.0.1:5000>.

The app creates `tracking.db` beside `app.py` on first launch and seeds sample history only when the database is empty. Keep this file to retain records. The app never deletes historical rows. The attached `app_demo.py` is kept as the supplied reference; run `app.py` for the updated dashboard.

## Employee filtering

Use the employee dropdown to select any combination of engineers. “All engineers” selects everyone and “Clear selection” clears the selection. An empty selection shows no markers, routes, counters, statuses, or activities, and exports only the CSV header. The chosen employees remain selected while the dashboard refreshes. These filters apply to simulation display, live device display, historical records, and CSV export.

## Notes

The demo routes are synthetic and are not road matched. Browser GPS requires location permission; mobile GPS requires HTTPS. The prototype has no authentication and should only be used on a trusted local network. Leaflet and OpenStreetMap tiles require internet access. The existing employee identifiers and names are BU, SU, YS, DK, Kiran, and Ravi.
