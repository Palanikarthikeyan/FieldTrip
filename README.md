# FieldTripTracker

FieldTripTracker is a mobile-friendly Streamlit web app for coordinating field service engineers. The operations dashboard shows selected employees on a Leaflet/OpenStreetMap map, current status, route history, travel/service/waiting time, customer visits and activity events. Engineers use the same site on a phone to share GPS and record each service stop.

## Engineer workflow

1. Sign in with the assigned engineer name and access PIN.
2. Tap **Start shift & share GPS** when leaving the office. Allow location access.
3. At each stop, enter the customer/site name and tap **Reached customer**.
4. Tap **Start service**, then **Finish service & travel** when work is complete.
5. Use **Waiting / traffic** when stopped, and **Resume travel** when moving again.
6. Tap **End shift** at the hotel, room or home.

The page must stay open while tracking. Mobile browsers may pause GPS in the background; a native Android app is the next step for reliable background tracking. The dashboard marks a location as **No signal** when a GPS heartbeat has been missing for more than 60 seconds. A browser cannot reliably distinguish traffic from a voluntary stop, so an engineer records waiting/traffic with the status button.

## Run locally on Windows

1. Install Python 3.10 or later.
2. Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml`.
3. Replace every placeholder with a private admin password (at least 12 characters), employee names, and unique engineer PINs (at least 8 characters). The app will not open the sign-in screen while example placeholders remain.
4. Double-click `START_WINDOWS.bat`, or run in PowerShell:

   ```powershell
   py -m pip install -r requirements.txt
   py -m streamlit run app.py
   ```

5. Open the local URL Streamlit prints, usually <http://localhost:8501>.

The app creates `fieldtrip.db` beside `app.py`. It stores salted PIN hashes, GPS samples, and status/activity events. The schema is created automatically. The database is excluded from Git and should be backed up separately.

## Deploy from GitHub to Streamlit Community Cloud

Choose repository `Palanikarthikeyan/FieldTrip`, branch `main`, and entrypoint `app.py`. In the deployment's **Advanced settings / Secrets**, paste the contents of your private `secrets.toml`. Never commit `.streamlit/secrets.toml` to GitHub. The checked-in `.streamlit/secrets.toml.example` is only a template.

Community Cloud does not guarantee persistence of files written while an app runs, so its local SQLite database can be deleted during a restart or rebuild. Use Community Cloud for a demo with sample routes; for real customer tracking, run the app on a host with persistent disk or move SQLite to a managed persistent database before collecting real employee locations. Back up the database and restrict who can access the app.

## Dashboard features

- Filter one, several, all or no engineers. The map, status list, activity, metrics, history and CSV export follow the selection.
- Live operations refresh every 10 seconds without resetting the employee filter.
- Historical trip view supports date ranges, route paths, visit duration and selected employee CSV export.
- The demo page creates clearly labelled synthetic routes in a separate `demo` data source; live GPS records remain separate.
- Route colors: green travelling, orange waiting/traffic, blue reached, purple service, red no signal, and gray off duty.

## Notes for the customer demonstration

Leaflet map tiles require internet access and browser location requires HTTPS on phones (localhost is allowed for laptop testing). The initial version is a foreground mobile web app. It does not reliably track when the phone browser is closed or suspended. Android background tracking, managed accounts, customer/site management and production hosting can be added after the web workflow is approved.
