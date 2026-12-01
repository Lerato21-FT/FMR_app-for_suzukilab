"""VNA smoke check run by ``make smoke`` (not collected by pytest).

Starts the real app with uvicorn on 127.0.0.1 and simulated instruments, runs
a short VNA run over HTTP, and checks the served page, the run state, the
trace endpoint, and the saved files. It fails if the run does not finish or
the simulated resonance is missing, not merely if a route answers.
"""

import csv
import json
import sys
import threading
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

from app.api import create_app
from app.config import PROJECT_ROOT, AppConfig, resolve_data_dir

HOST = "127.0.0.1"


def request(base: str, path: str, payload: dict | None = None) -> tuple[int, bytes]:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        base + path, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        return response.status, response.read()


def main() -> int:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    data_dir = resolve_data_dir(f".cache/smoke-data/{stamp}")
    env_config = AppConfig.from_env()
    config = AppConfig(**{**env_config.__dict__, "data_dir": data_dir})
    app = create_app(config)
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            print("vna smoke: server did not start")
            return 1
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    base = f"http://{HOST}:{port}"
    try:
        status, page = request(base, "/vna.html")
        assert status == 200 and b"VNA FMR" in page, "VNA page not served"
        settings = {
            "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 801},
            "field_start_oe": 984.0,
            "field_stop_oe": 1084.0,
            "field_step_oe": 100.0,
            "background_wait_ms": 0,
            "settle_wait_ms": 0,
            "ramp_wait_ms": 0,
            "file_prefix": "smoke",
        }
        status, body = request(base, "/api/vna/runs", settings)
        assert status == 201, f"VNA run not created: {status}"
        run_id = json.loads(body)["run_id"]
        deadline = time.monotonic() + 30
        while True:
            _, body = request(base, f"/api/vna/runs/{run_id}")
            run = json.loads(body)
            if run["state"] != "running":
                break
            if time.monotonic() > deadline:
                print("vna smoke: run did not finish")
                return 1
            time.sleep(0.1)
        assert run["state"] == "finished", f"run ended {run['state']}: {run['error']}"
        assert [t["state"] for t in run["traces"]] == ["complete", "complete"]
        _, body = request(base, f"/api/vna/runs/{run_id}/traces/0?max_points=500")
        trace = json.loads(body)
        assert min(trace["amplitude_db"]) < -1.0, "no resonance dip in simulated data"
        saved = Path(data_dir) / "vna" / run["traces"][0]["file_name"]
        with saved.open(newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 801, "saved trace has the wrong number of rows"
        assert (Path(data_dir) / "vna" / run["background_file_name"]).exists()
    except AssertionError as exc:
        print(f"vna smoke: FAILED: {exc}")
        return 1
    finally:
        server.should_exit = True
        thread.join(10)
    where = saved.relative_to(PROJECT_ROOT)
    print(f"vna smoke: passed (2 fields, {len(rows)} points each, e.g. {where})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
