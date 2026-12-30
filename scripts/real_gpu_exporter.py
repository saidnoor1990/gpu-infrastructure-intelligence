#!/usr/bin/env python3
"""Publish this PC's real NVIDIA GPU as Prometheus metrics. Read-only, standard library only.

    python3 scripts/real_gpu_exporter.py        # then open http://127.0.0.1:9600/metrics

It runs `nvidia-smi --query-gpu`, which only reads. Names start with gii_real_gpu_ and every
sample carries simulated="false", so real and simulated data can never be mixed up.
"""

import argparse
import csv
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# nvidia-smi field -> (metric, factor to a base unit, help)
FIELDS = {
    "temperature.gpu": ("temperature_celsius", 1, "GPU temperature."),
    "power.draw": ("power_watts", 1, "Power draw."),
    "utilization.gpu": ("utilization_ratio", 0.01, "Share of time the GPU was busy."),
    "memory.used": ("memory_used_bytes", 1024**2, "Memory in use."),
    "memory.total": ("memory_total_bytes", 1024**2, "Memory installed."),
    "clocks.sm": ("sm_clock_hertz", 1e6, "Current speed."),
    "clocks.max.sm": ("sm_clock_max_hertz", 1e6, "Maximum speed."),
    "pcie.link.width.current": ("pcie_link_width", 1, "PCIe lanes in use."),
    "pcie.link.width.max": ("pcie_link_width_max", 1, "Most lanes this GPU and system support."),
    "pcie.link.gen.current": ("pcie_link_gen", 1, "Current PCIe generation."),
}
CACHE_SECONDS = 2
_lock = threading.Lock()
_cache = (0.0, "")


def read_gpus(command: str) -> list[dict[str, str]]:
    names = ["index", "name", "driver_version", *FIELDS]
    result = subprocess.run(  # fixed arguments, no shell
        [command, f"--query-gpu={','.join(names)}", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=10, check=True,
    )  # fmt: skip
    rows = csv.reader(result.stdout.strip().splitlines(), skipinitialspace=True)
    return [dict(zip(names, row, strict=True)) for row in rows]


def render(gpus: list[dict[str, str]] | None) -> str:
    out = [
        "# HELP gii_real_gpu_up Whether nvidia-smi answered.",
        "# TYPE gii_real_gpu_up gauge",
        f'gii_real_gpu_up{{simulated="false"}} {int(gpus is not None)}',
    ]
    gpus = gpus or []
    if gpus:
        out += ["# HELP gii_real_gpu_info Model and driver, value is always 1.",
                "# TYPE gii_real_gpu_info gauge"]  # fmt: skip
        for g in gpus:
            out.append(
                f'gii_real_gpu_info{{gpu="{g["index"]}",model="{g["name"]}",'
                f'driver="{g["driver_version"]}",simulated="false"}} 1'
            )
    for field, (metric, factor, text) in FIELDS.items():
        samples = []
        for g in gpus:
            try:
                value = float(g[field]) * factor
            except ValueError:
                continue  # "[N/A]" means not measurable here. Leave it out; never write 0.
            samples.append(f'gii_real_gpu_{metric}{{gpu="{g["index"]}",simulated="false"}} {value}')
        if samples:
            out += [f"# HELP gii_real_gpu_{metric} {text}", f"# TYPE gii_real_gpu_{metric} gauge"]
            out += samples
    return "\n".join(out) + "\n"


def collect(command: str) -> str:
    """Cached briefly, so several readers do not start several nvidia-smi processes."""
    global _cache
    with _lock:
        if time.monotonic() - _cache[0] > CACHE_SECONDS or not _cache[1]:
            try:
                gpus = read_gpus(command)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                print(f"nvidia-smi failed: {e}", file=sys.stderr, flush=True)
                gpus = None
            _cache = (time.monotonic(), render(gpus))
        return _cache[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # Docker Desktop reaches services on 127.0.0.1. Native Linux needs the bridge address.
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9600)
    parser.add_argument("--nvidia-smi", default="nvidia-smi")
    args = parser.parse_args()
    command = shutil.which(args.nvidia_smi)
    if command is None:
        sys.exit("nvidia-smi was not found. Is the NVIDIA driver installed?")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/metrics":
                self.send_error(404)
                return
            body = collect(command).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass  # a line per scrape would hide real errors

    print(f"reading your real GPU: http://{args.bind}:{args.port}/metrics  (Ctrl+C to stop)")
    try:
        ThreadingHTTPServer((args.bind, args.port), Handler).serve_forever()
    except KeyboardInterrupt:
        print("stopped")


if __name__ == "__main__":
    main()
