"""Deploy and verify LoopForge Autopilot as a persistent systemd user service inside WSL2 Ubuntu."""
from __future__ import annotations

import os
import subprocess
import time
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
HOME = Path.home()
DATA_DIR = HOME / ".local" / "share" / "loopforge-autopilot"
SERVICE_DIR = HOME / ".config" / "systemd" / "user"
SERVICE_FILE = SERVICE_DIR / "loopforge-autopilot.service"


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SERVICE_DIR.mkdir(parents=True, exist_ok=True)

    path_env = f"{HOME / '.local/bin'}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    unit = f"""[Unit]
Description=LoopForge Autopilot Autonomous Epic Server (Port 8095)
After=network.target

[Service]
Type=simple
WorkingDirectory={APP_DIR}
Environment="PATH={path_env}"
Environment="AUTOPILOT_DATA_DIR={DATA_DIR}"
Environment="LOOPFORGE_URL=http://127.0.0.1:8090"
ExecStart=/usr/bin/python3 {APP_DIR / 'server.py'} --host 0.0.0.0 --port 8095 --loopforge-url http://127.0.0.1:8090 --data-dir {DATA_DIR}
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
"""
    SERVICE_FILE.write_text(unit, encoding="utf-8")

    uid = os.getuid()
    sys_env = os.environ.copy()
    sys_env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    sys_env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")

    used_systemd = False
    if Path(f"/run/user/{uid}/bus").exists():
        r1 = subprocess.run(["systemctl", "--user", "daemon-reload"], env=sys_env)
        r2 = subprocess.run(["systemctl", "--user", "enable", "loopforge-autopilot.service"], env=sys_env)
        r3 = subprocess.run(["systemctl", "--user", "restart", "loopforge-autopilot.service"], env=sys_env)
        used_systemd = (r1.returncode == 0 and r3.returncode == 0)

    if not used_systemd:
        subprocess.run(["pkill", "-f", "LoopForge_Autopilot/server.py"], check=False)
        log_file = open(DATA_DIR / "autopilot.log", "a", encoding="utf-8")
        subprocess.Popen(
            [
                "/usr/bin/python3",
                str(APP_DIR / "server.py"),
                "--host",
                "0.0.0.0",
                "--port",
                "8095",
                "--loopforge-url",
                "http://127.0.0.1:8090",
                "--data-dir",
                str(DATA_DIR),
            ],
            cwd=str(APP_DIR),
            stdout=log_file,
            stderr=log_file,
            start_new_session=True,
        )

    # Ensure LoopForge docker stack & runner are up if machine rebooted
    lf_dir = HOME / "projects" / "LoopForge"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open("http://127.0.0.1:8090/api/health", timeout=2)
    except Exception:
        if lf_dir.exists():
            print("Starting LoopForge docker compose stack...")
            subprocess.run(["docker", "compose", "up", "-d"], cwd=str(lf_dir), check=False)
        if used_systemd:
            subprocess.run(["systemctl", "--user", "start", "agentflow-runner.service"], env=sys_env, check=False)

    # Wait up to 10s and probe live Autopilot status + UI HTML
    for _ in range(20):
        try:
            with opener.open("http://127.0.0.1:8095/api/status", timeout=4) as resp:
                body = resp.read().decode("utf-8")
                print("LIVE_STATUS:", body)
            with opener.open("http://127.0.0.1:8095/", timeout=4) as ui_resp:
                html_head = ui_resp.read(200).decode("utf-8", errors="replace").splitlines()[0]
                print("UI_INDEX_OK:", ui_resp.status, html_head)
            break
        except Exception as err:
            last_err = err
            time.sleep(0.5)
    else:
        if used_systemd:
            logs = subprocess.run(
                ["journalctl", "--user", "-u", "loopforge-autopilot.service", "-n", "25", "--no-pager"],
                env=sys_env,
                capture_output=True,
                text=True,
            )
            print("JOURNALCTL:\n", logs.stdout)
        raise RuntimeError(f"Service did not respond on http://127.0.0.1:8095/api/status: {last_err}")

    if used_systemd:
        st = subprocess.run(
            ["systemctl", "--user", "is-active", "loopforge-autopilot.service"],
            env=sys_env,
            capture_output=True,
            text=True,
        )
        print("SYSTEMD_STATE:", st.stdout.strip())
    else:
        print("DAEMON_STATE: running via background process")


if __name__ == "__main__":
    main()
