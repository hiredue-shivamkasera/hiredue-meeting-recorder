"""How much of the VM the recorder is using, for the Health page: CPU, memory, the disk that holds the data, and the recordings container in Blob storage.

Read from inside the glue container, without the Docker socket:
- /proc/stat and /proc/loadavg are not namespaced, so they are the VM's: every core, every process (Attendee's Chrome bots included).
- /proc/meminfo is the VM's too, unless the container runs under LXCFS, which mounts a per-container copy over it. lxcfs_meminfo() looks for that mount in /proc/self/mountinfo and the page says which one it shows.
- The disk is os.statvfs on /data, the glue's named volume. Docker keeps named volumes under /var/lib/docker/volumes on the VM, so this is the VM filesystem that holds Docker's data (the OS disk unless Docker's data-root was moved); mountinfo names its device and type.

UsageSampler runs on its own thread: CPU % is the busy share of the jiffies between two readings of /proc/stat, taken every SAMPLE_EVERY_S, and the last hour stays in memory for the sparklines. Listing the container is slow on thousands of blobs, so that runs on a second thread every BLOB_EVERY_S. The Health page reads snapshot() and does none of this work itself. Anything that cannot be read is None and the page says so.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
SAMPLE_EVERY_S = 30
KEEP_S = 3600
BLOB_EVERY_S = 15 * 60
SUSTAINED_S = 5 * 60  # CPU is judged on its average over this window, so one busy sample (a thumbnail starting) does not turn the page amber

# (amber at, red at) in percent. CPU is the five-minute average.
THRESHOLDS = {"cpu": (85.0, 95.0), "memory": (85.0, 95.0), "disk": (80.0, 90.0)}


def parse_stat(text: str) -> dict[str, int] | None:
    """{total, idle, cores} from /proc/stat: total jiffies over user..steal on the 'cpu' line (guest time is already inside user and nice), idle including iowait, and the number of cpuN lines. None when there is no cpu line."""
    total = idle = None
    cores = 0
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "cpu":
            nums = [int(x) for x in parts[1:9]]
            nums += [0] * (8 - len(nums))
            total = sum(nums)
            idle = nums[3] + nums[4]
        elif parts[0].startswith("cpu") and parts[0][3:].isdigit():
            cores += 1
    if total is None or idle is None:
        return None
    return {"total": total, "idle": idle, "cores": cores}


def cpu_percent(prev: dict[str, int] | None, cur: dict[str, int] | None) -> float | None:
    """Busy share of the time between two parse_stat readings, 0 to 100; None without two readings or when no time passed."""
    if not prev or not cur:
        return None
    dt = cur["total"] - prev["total"]
    if dt <= 0:
        return None
    busy = dt - (cur["idle"] - prev["idle"])
    return round(max(0.0, min(100.0, 100.0 * busy / dt)), 1)


def parse_meminfo(text: str) -> dict[str, int] | None:
    """{total, available, used} in bytes from /proc/meminfo. used is total minus available, the way `free` counts it; kernels before 3.14 have no MemAvailable, so it falls back to free + buffers + cached. None without MemTotal."""
    kb: dict[str, int] = {}
    for line in (text or "").splitlines():
        name, _, rest = line.partition(":")
        bits = rest.split()
        if bits and bits[0].isdigit():
            kb[name.strip()] = int(bits[0])
    if "MemTotal" not in kb:
        return None
    total = kb["MemTotal"] * 1024
    avail = kb.get("MemAvailable", kb.get("MemFree", 0) + kb.get("Buffers", 0) + kb.get("Cached", 0)) * 1024
    return {"total": total, "available": avail, "used": max(0, total - avail)}


def parse_loadavg(text: str) -> tuple[float, float, float] | None:
    bits = (text or "").split()
    try:
        return float(bits[0]), float(bits[1]), float(bits[2])
    except (IndexError, ValueError):
        return None


def disk_usage(path: str) -> dict[str, int] | None:
    """{total, used, free} in bytes for the filesystem holding path, counted like df: used over used + what an ordinary user may still write. None when the path cannot be read."""
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    free = st.f_bavail * st.f_frsize
    return {"total": total, "used": used, "free": free}


def mount_of(path: str, mountinfo: str) -> dict[str, str] | None:
    """{mount, fstype, source} of the mount holding path, from /proc/self/mountinfo (the longest mount point that is a prefix of path)."""
    best: dict[str, str] | None = None
    for line in (mountinfo or "").splitlines():
        left, sep, right = line.partition(" - ")
        a, b = left.split(), right.split()
        if not sep or len(a) < 5 or len(b) < 2:
            continue
        point = a[4]
        if (path == point or path.startswith(point.rstrip("/") + "/")) and (best is None or len(point) > len(best["mount"])):
            best = {"mount": point, "fstype": b[0], "source": b[1]}
    return best


def lxcfs_meminfo(mountinfo: str) -> bool:
    """True when LXCFS has mounted its own /proc/meminfo over the kernel's, which makes it show the container's memory limit instead of the VM's."""
    return any(" /proc/meminfo " in f" {line} " and "lxcfs" in line for line in (mountinfo or "").splitlines())


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def level(kind: str, pct: float | None) -> str:
    """'ok', 'warn' or 'bad' for a percentage against THRESHOLDS; '' when there is no number."""
    if pct is None:
        return ""
    amber, red = THRESHOLDS[kind]
    return "bad" if pct > red else "warn" if pct > amber else "ok"


def sparkline(values: list[float | None], width: int = 160, height: int = 32, top: float = 100.0) -> str:
    """SVG polyline points for values on a 0..top scale, oldest on the left; gaps (None) are skipped. '' with fewer than two values."""
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(pts) < 2:
        return ""
    n = max(1, len(values) - 1)
    return " ".join(f"{i * width / n:.1f},{height - max(0.0, min(top, v)) * height / top:.1f}" for i, v in pts)


class UsageSampler:
    def __init__(self, *, proc: str = "/proc", data_path: str = "/data", blobs: Any = None, clock: Callable[[], float] = time.time, every_s: int = SAMPLE_EVERY_S, keep_s: int = KEEP_S):
        self.proc = proc
        self.data_path = data_path
        self.blobs = blobs
        self.clock = clock
        self.every_s = every_s
        self.history: deque[tuple[float, float | None, float | None]] = deque(maxlen=max(2, keep_s // every_s))
        self._prev: dict[str, int] | None = None
        self._lock = threading.Lock()
        self.latest: dict[str, Any] = {}
        self.blob: dict[str, Any] | None = None
        self.blob_error = ""

    def sample(self) -> dict[str, Any]:
        """Reads everything once and keeps it as latest; CPU % needs the reading before it, so the first sample has none."""
        stat = parse_stat(_read(os.path.join(self.proc, "stat")) or "")
        mem = parse_meminfo(_read(os.path.join(self.proc, "meminfo")) or "")
        mountinfo = _read(os.path.join(self.proc, "self", "mountinfo")) or ""
        cpu = cpu_percent(self._prev, stat)
        self._prev = stat or self._prev
        mem_pct = round(100.0 * mem["used"] / mem["total"], 1) if mem and mem["total"] else None
        disk = disk_usage(self.data_path)
        disk_pct = round(100.0 * disk["used"] / (disk["used"] + disk["free"]), 1) if disk and disk["used"] + disk["free"] else None
        now = self.clock()
        latest = {
            "at": now,
            "cpu": cpu, "cores": (stat or {}).get("cores") or os.cpu_count(), "load": parse_loadavg(_read(os.path.join(self.proc, "loadavg")) or ""),
            "memory": mem, "memory_pct": mem_pct, "memory_lxcfs": lxcfs_meminfo(mountinfo),
            "disk": disk, "disk_pct": disk_pct, "disk_path": self.data_path, "disk_mount": mount_of(self.data_path, mountinfo),
        }
        with self._lock:
            self.history.append((now, cpu, mem_pct))
            self.latest = latest
        return latest

    def blob_pass(self) -> None:
        """Lists the container once and keeps the totals with the time they were taken."""
        if not (self.blobs and getattr(self.blobs, "configured", False)):
            return
        try:
            t0 = time.monotonic()
            totals = self.blobs.usage()
            with self._lock:
                self.blob = {**totals, "at": self.clock(), "took_s": round(time.monotonic() - t0, 1)}
                self.blob_error = ""
        except Exception as e:  # noqa: BLE001
            log.warning("usage: could not list the recordings container: %s", e)
            with self._lock:
                self.blob_error = f"{type(e).__name__}: {str(e)[:160]}"

    def sustained_cpu(self, window_s: int = SUSTAINED_S) -> float | None:
        with self._lock:
            hist = list(self.history)
        if not hist:
            return None
        cutoff = hist[-1][0] - window_s
        vals = [c for t, c, _ in hist if t >= cutoff and c is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    def snapshot(self) -> dict[str, Any]:
        """What the Health page shows, from memory only: latest readings, the hour's history for the sparklines, levels against THRESHOLDS, and the last container listing."""
        with self._lock:
            latest, hist, blob, blob_error = dict(self.latest), list(self.history), self.blob, self.blob_error
        sustained = self.sustained_cpu()
        return {
            **latest,
            "measured": bool(latest),
            "cpu_sustained": sustained,
            "cpu_level": level("cpu", sustained if sustained is not None else latest.get("cpu")),
            "memory_level": level("memory", latest.get("memory_pct")),
            "disk_level": level("disk", latest.get("disk_pct")),
            "cpu_line": sparkline([c for _, c, _ in hist]),
            "memory_line": sparkline([m for _, _, m in hist]),
            "history_minutes": round((hist[-1][0] - hist[0][0]) / 60) if len(hist) > 1 else 0,
            "blob": blob, "blob_error": blob_error,
            "blob_as_of": datetime.fromtimestamp(blob["at"], timezone.utc).astimezone(IST).strftime("%H:%M") if blob else "",
        }

    def loop(self) -> None:
        threading.Thread(target=self._blob_loop, name="glue-usage-blob", daemon=True).start()
        while True:
            try:
                self.sample()
            except Exception:
                log.exception("usage sample failed")
            time.sleep(self.every_s)

    def _blob_loop(self) -> None:
        while True:
            self.blob_pass()
            time.sleep(BLOB_EVERY_S)


def human_bytes(n: int | float | None) -> str:
    """1536 -> '1.5 KB', binary steps, one decimal under 100."""
    if n is None:
        return "—"
    x = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if x < 1024 or unit == "TB":
            return f"{x:.1f} {unit}" if unit != "B" and x < 100 else f"{x:.0f} {unit}"
        x /= 1024
    return f"{x:.0f} TB"


def disk_check(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """The non-critical Health row for disk use: OK under 80 %, 'Check' above (90 % is red on the resources card). Says so when there is no reading yet."""
    snap = snapshot or {}
    pct, d = snap.get("disk_pct"), snap.get("disk")
    if pct is None or not d:
        return {"ok": True, "detail": "not measured yet; the first reading comes within a minute of start-up"}
    if not isinstance(pct, (int, float)):
        return {"ok": True, "detail": "disk size reads as zero; nothing to judge"}
    detail = f"{pct:.0f}% used: {human_bytes(d['used'])} of {human_bytes(d['used'] + d['free'])} on {snap.get('disk_path')}"
    return {"ok": pct <= THRESHOLDS["disk"][0], "detail": detail}
