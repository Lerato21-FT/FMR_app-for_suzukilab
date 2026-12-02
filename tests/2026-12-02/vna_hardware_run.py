"""Short VNA run on the real instruments, run by ``make vna-hardware-run``.

Not collected by pytest, and never part of ``make verify``. It talks to an
app that is already running (``make run`` with ``FMR_INSTRUMENTS=hardware``)
on 127.0.0.1:$FMR_PORT, exactly as the VNA page does: it identifies the
instruments, starts a deliberately small run (-10 dBm, 801 points, two fields
of 100 and 200 Oe, 4 averages, a 0 Oe background before each field), prints
every change of run state, and prints the run's
error and shutdown errors if it fails. All safety checks are the app's own.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

HOST = "127.0.0.1"

SETTINGS = {
    "sweep": {
        "start_ghz": 5.5,
        "stop_ghz": 15.0,
        "points": 801,
        "power_dbm": -10.0,
        "averages": 4,
    },
    "field_start_oe": 100.0,
    "field_stop_oe": 200.0,
    "field_step_oe": 100.0,
    "background_wait_ms": 1000,
    "settle_wait_ms": 500,
    "save_folder": "vna-diagnostic",
    "file_prefix": "diag" + time.strftime("%Y%m%d-%H%M%S"),
}


def request(base: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    """Send one request; return the status and the decoded JSON body."""
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        base + path, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def main() -> int:
    """Run the check; return 0 if the run finished."""
    base = f"http://{HOST}:{int(os.environ.get('FMR_PORT', '8766'))}"
    try:
        _, instruments = request(base, "/api/vna/instruments")
    except urllib.error.URLError as exc:
        print(f"cannot reach the app at {base} ({exc.reason}); is `make run` running?")
        return 1
    print(f"mode: {instruments.get('mode')}")
    for item in instruments.get("instruments", []):
        reply = item["identity"] or item["error"]
        print(f"  {item['role']:7} {item['address']:40} {reply}")
    if instruments.get("mode") != "hardware":
        print("the app is not in hardware mode; set FMR_INSTRUMENTS=hardware")
        return 1

    status, run = request(base, "/api/vna/runs", SETTINGS)
    if status != 201:
        print(f"run refused ({status}): {json.dumps(run, indent=2)}")
        return 1
    run_id = run["run_id"]
    print(f"run {run_id} started")
    last = None
    deadline = time.monotonic() + 600
    while True:
        _, run = request(base, f"/api/vna/runs/{run_id}")
        summary = (run.get("state"), [t.get("state") for t in run.get("traces", [])])
        if summary != last:
            print(f"  state={summary[0]} traces={summary[1]}")
            last = summary
        if run.get("state") != "running":
            break
        if time.monotonic() > deadline:
            print("run still running after 10 min; stopping it")
            request(base, f"/api/vna/runs/{run_id}/stop", {})
            return 1
        time.sleep(0.5)
    print(f"final state: {run.get('state')}")
    if run.get("error"):
        print(f"error: {run['error']}")
    for item in run.get("shutdown_errors") or []:
        print(f"shutdown error: {item}")
    return 0 if run.get("state") == "finished" else 1


if __name__ == "__main__":
    sys.exit(main())
