# ZKTeco Attendance Web App

A self-hosted web application for managing ZKTeco biometric attendance devices. Runs entirely in Docker — connect your device, fetch attendance logs, track who's in and who's absent, and export reports.

---

## Features

- **Live Attendance Logs** — fetch attendance records directly from the ZKTeco device
- **Cached Records** — all fetched records are stored locally in SQLite; works offline
- **Auto-sync** — background sync keeps the cache fresh automatically (configurable interval)
- **Employee Aliases** — map device user IDs to real names and departments; import directly from the device
- **Filter by Person, Date Range, or both** — date presets (Today / This Week / This Month / Last Month)
- **Live Dashboard** — see who is currently on-site and who hasn't shown up today
- **Per-Employee Summary** — days present, total hours worked, average arrival time per date range
- **Export** — CSV, Excel (.xlsx), and PDF reports
- **No lingering connections** — each operation opens a fresh TCP connection and closes it immediately after

---

## Screenshots

| Logs | Live Dashboard | Summary | Settings |
|------|---------------|---------|----------|
| Attendance table with filters | Who's In / Absent Today | Per-employee report | Aliases & Auto-sync |

---

## Requirements

- Docker + Docker Compose
- ZKTeco device accessible on the local network (TCP port 4370)

---

## Quick Start

### 1. Clone

```bash
git clone https://github.com/Nenosaj/ZKTeco-Attendance-Web-App.git
cd ZKTeco-Attendance-Web-App
```

### 2. Configure your device

Copy `devices.json.example` to `devices.json` on a fresh checkout, then edit it with your ZKTeco device's IP and port. Keep the configured file outside source control.

```json
[
  {
    "name": "Main Entrance",
    "ip": "192.168.1.100",
    "port": 4370
  }
]
```

### 3. Run

```bash
docker compose up -d
```

Open `http://localhost:5050` in your browser.

> If running on a server, replace `localhost` with the server's IP address.

---

## Docker Compose (standalone)

If you are **not** using a master compose file, use this:

```yaml
services:
  zk-attendance-web:
    build: .
    container_name: zk-attendance-web
    restart: unless-stopped
    ports:
      - "5050:5050"
    volumes:
      - ./devices.json:/app/devices.json
      - zk_attendance_cache:/app/data

volumes:
  zk_attendance_cache:
```

---

## Usage Guide

### Connecting to a Device

1. Select a saved device from the dropdown, or enter IP/port/name manually
2. Click **Connect** — the app verifies the device is reachable, then saves the config
3. The connection is released immediately after verification; no persistent socket is held

> **Note:** ZKTeco devices only allow one active connection at a time. If another app is connected, disconnect it first.

### Fetching Logs

- **Get Live Logs** — connects to the device, fetches all records for the selected date range, stores them in cache, then disconnects
- **From Cache** — loads previously fetched records from the local SQLite database without touching the device

Use the date presets for quick selection:

| Preset | Range |
|--------|-------|
| Today | Current day only |
| This Week | Monday → today |
| This Month | 1st of month → today |
| Last Month | Full previous month |

### Person Filter

After loading records, the **Person** dropdown populates with all employees found. Select one to filter the table to that person's records only. Works combined with the search box.

### Live Tab

Shows real-time (from cache) data for **today**:

- **Currently In** — employees whose last punch of the day was a Check In
- **Absent Today** — employees in your alias roster who have no punch record today

> The Live tab reads from the cache. Enable **Auto-sync** (Settings) to keep it up to date automatically.

Auto-refreshes every 60 seconds while the tab is open.

### Summary Tab

Generates a per-employee report for the selected date range:

| Column | Description |
|--------|-------------|
| Days Present | Number of unique days with at least one punch |
| Total Hours | Calculated from first check-in to last check-out per day |
| Avg Arrival | Average time of first check-in across all days |

Click any row to see that employee's individual log records.

### Settings Tab

#### Auto-Sync

| Setting | Description |
|---------|-------------|
| Enabled toggle | Turn background sync on/off |
| Interval | How often to sync (in minutes, default: 10) |
| Sync Now | Trigger an immediate sync |
| Status | Shows last sync time and result |

> Auto-sync state is **not persisted** across container restarts. Re-enable it after restarting.

#### Employee Aliases

Aliases map device user IDs (numbers) to real names and departments.

- **Import from Device** — connects to the device, fetches the full user list, and adds any new users. Existing aliases are not overwritten.
- **Add Manually** — enter a user ID, display name, and department
- **Edit / Delete** — manage individual entries

Aliases are stored in `/app/data/aliases.json` inside the persistent Docker volume — they survive container restarts and rebuilds.

---

## Architecture

```
Browser
  └── Flask (port 5050)
        ├── /api/devices        — saved device management
        ├── /api/connect        — validate device reachability
        ├── /api/attendance/raw — live fetch or cache read
        ├── /api/attendance/export/{csv,excel,pdf}
        ├── /api/aliases        — employee name/department mapping
        ├── /api/live/in-now    — who's currently checked in (from cache)
        ├── /api/live/absent    — who's absent today (from cache + aliases)
        ├── /api/summary        — per-employee summary (from cache)
        └── /api/sync/*         — auto-sync control

SQLite DB (/app/data/attendance_cache.db)  ← persistent volume
Aliases   (/app/data/aliases.json)         ← persistent volume
Devices   (/app/devices.json)              ← bind mount (host file)
```

### Key design principle — ephemeral connections

Every operation that touches the ZKTeco device follows this pattern:

```
connect → perform operation → disconnect immediately
```

No TCP socket is held open between requests. This prevents the device from entering a "busy" state and avoids broken-pipe errors.

---

## Project Structure

```
.
├── app.py                  # Flask backend — all API routes
├── attendance_system.py    # ZKTecoAttendance class (wraps pyzk)
├── templates/
│   └── index.html          # Single-page frontend (Alpine.js, custom CSS)
├── devices.json            # Saved device configurations
├── requirements.txt        # Python dependencies
├── Dockerfile
└── README.md
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DEVICES_FILE` | `devices.json` | Path to saved devices JSON |
| `DB_FILE` | `/app/data/attendance_cache.db` | SQLite cache database |
| `ALIASES_FILE` | `/app/data/aliases.json` | Employee alias mappings |
| `FLASK_PORT` | `5050` | HTTP port Flask listens on |

---

## Troubleshooting

### Cannot connect to device

- Verify the device IP and port (default: 4370) are correct
- Ensure no other software (ZKTeco software, another browser tab) is currently connected to the device — ZKTeco devices only allow **one connection at a time**
- If the device is unresponsive after many failed attempts, **power cycle it** (unplug and replug) to clear its TCP session table
- The app container connects via Docker Desktop's NAT — the device sees connections coming from your host machine's IP

### No records returned after fetching

- Widen the date range — the device may not have records for today specifically
- Try **From Cache** if you've fetched before
- Check container logs: `docker logs zk-attendance-web --tail 50`

### Absent Today shows everyone

- Go to **Settings → Employee Aliases** and add your employees (or Import from Device)
- Absent Today only tracks people in your alias roster

---

## Dependencies

| Package | Purpose |
|---------|---------|
| [pyzk](https://github.com/fananimi/pyzk) | ZKTeco device communication |
| Flask | Web framework |
| pandas | Data processing |
| openpyxl | Excel export |
| fpdf2 | PDF export |
| Alpine.js | Frontend reactivity (CDN) |

---

## License

See [LICENSE](LICENSE).
