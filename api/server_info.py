import os

from fastapi import APIRouter

router = APIRouter()


def first(*paths):
    for path in paths:
        try:
            with open(path) as file:
                return file.read().split()
        except OSError:
            pass
    return []


def number(value):
    return int(value) if value.isdigit() else None


def read():
    """Host totals as the kernel reports them, plus this container's cgroup limits. Missing values are null."""
    meminfo = first("/proc/meminfo")
    total = number(meminfo[meminfo.index("MemTotal:") + 1]) if "MemTotal:" in meminfo else None
    cpu = first("/sys/fs/cgroup/cpu.max")
    quota = number(cpu[0]) if len(cpu) == 2 else None
    limit, used = (first(p)[:1] for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"))
    return {
        "cpus": os.cpu_count(),
        "memory_bytes": total * 1024 if total else None,
        "limit_cpus": round(quota / int(cpu[1]), 2) if quota and number(cpu[1]) else None,
        "limit_memory_bytes": number(limit[0]) if limit else None,
        "used_memory_bytes": number(used[0]) if used else None,
    }


@router.get("/api/server")
def server():
    return read()
