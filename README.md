# JOBSHEET MZ COMPUTER CHUKAI

This project is to build a system for computer shop to manage their repair job

## Files

| File | What it is |
|---|---|
| `README.md` | A short introduction to the project and how to start it |
| `requirement.md` | What we need, what we do not need, and why |
| `AGENTS.md` | Rules the AI agent must follow |
| `app.py` | Local web server and all pages (offline, Python built-ins only) |
| `db.py` | Local SQLite database helper (customers, jobs, comments, Admin password) |
| `style.css` | Offline page styling |
| `start.bat` | Double-click launcher for Windows |
| `jobsheet.db` | Local SQLite database file (created automatically on first run) |

## How to start it

### Option 1: Double-click (easiest)
1. Open the `d:\Arif\Desktop\AI-Demo\project-template` folder.
2. Double-click **`start.bat`**.
3. Keep the black window open while you use the system.
4. Open your web browser and go to: `http://127.0.0.1:8000`
5. To stop the system, press `Ctrl+C` in the black window (or close it).

### Option 2: Run from PowerShell / Command Prompt
```powershell
cd d:\Arif\Desktop\AI-Demo\project-template
& "$env:LOCALAPPDATA\Python\pythoncore-3.15-64\python.exe" app.py
```
Then open `http://127.0.0.1:8000` in your browser.

### First-time Admin setup
- The system opens in **Staff Mode** (no Delete button, status can only move forward).
- Click **Admin Login** in the top menu the first time to create your own private Admin password (at least 6 characters).
- After unlocking **Admin Mode**, you can delete jobs (with confirmation) and move a job status backward. Remember to click **Lock / Return to Staff Mode** when you are done.

### Important reminder
- Keep **test data only** in this practice folder (do not enter real customer names, phone numbers, or device passwords).
- Sample jobs included on first run are fictional test records (including returning customer *Ahmad Test* with 2 devices).
