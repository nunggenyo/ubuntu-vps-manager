# Ubuntu VPS Manager

A desktop application (Python 3.11+, PySide6, Paramiko, SQLite, Keyring) that manages Ubuntu VPS servers
over SSH/SFTP with a graphical interface – no manual terminal work required.

## Run

```bash
cd ubuntu_vps_manager
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

## Feature map

| Area | Where | Notes |
|---|---|---|
| VPS profiles, connect/disconnect, test | **VPS Manager** | password or private-key auth, sudo password, keyring storage |
| Metrics, charts, services, admin buttons | **Dashboard** | CPU/RAM/disk gauges, history chart, one-click Update/Upgrade/Install Git, Python, Node.js, Nginx, PM2, Docker, Restart/Reboot/Shutdown (confirmed) |
| SFTP | **File Manager** | local + remote side by side, upload/download files & folders, mkdir, rename, delete, edit, chmod (sudo fallback) |
| Deployments + profiles | **Deployment** | React, Node.js, Python, Django, Flask, Static; SFTP upload or Git pull; select profile → Deploy |
| systemd + PM2 | **Service Manager** | start/stop/restart/enable/disable, logs |
| Nginx | **Nginx Manager** | create server blocks (static/SPA/reverse proxy), enable/disable, edit, test, reload, restart |
| Output | **Execution Logs** | current operation, progress, stdout, stderr, status, history, cancel, optional custom command box |

## Security model

* Passwords, key passphrases and sudo passwords are stored **only** in the OS keyring (service `UbuntuVPSManager`).
  SQLite holds profile metadata only.
* sudo passwords are sent over stdin (`sudo -S`) – never in the command line.
* All output is passed through a redactor that masks known secrets, private keys and `password=…` patterns
  before it reaches the UI, the history database or exported logs.
* Host keys are learned on first use and verified afterwards (changed keys are rejected).

## Architecture

```
main.py                     entry point
app/config.py               paths / constants
app/security.py             keyring + redaction
app/database.py             SQLite (servers, deployment profiles, settings, logs)
app/ssh_client.py           Paramiko session (streaming exec, sudo, SFTP helpers)
app/sftp_ops.py             list / transfer / chmod / delete with sudo fallback
app/workers.py              QRunnable async helper + TaskManager (multi-step background tasks)
app/session_manager.py      live sessions + heartbeat
app/context.py              shared context & connect/credential flow
app/services/               system_info, server_tasks, nginx_conf, deploy workflows
app/ui/                     theme, widgets, dialogs and one module per page
```

Nothing network-related runs on the GUI thread: one-off calls use `QThreadPool` + `QRunnable`, long operations
run through `TaskManager`, and results return to the GUI thread via a signal bridge.

## Notes

* Deploying Django/Flask/Python creates a systemd unit `uvm-<profile>`; Node.js apps run under PM2.
* Private Git repositories need credentials configured on the server (deploy key / credential helper).
* Let's Encrypt (optional) requires the domain to already point at the VPS.
