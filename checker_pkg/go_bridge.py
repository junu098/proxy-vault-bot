"""Cross-platform streaming bridge to the compiled Go proxy-checker binary."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional

from checker_pkg.prober import CONNECT_TIMEOUT, ECHO_URL, SOCKS_TOTAL_TIMEOUT, TOTAL_TIMEOUT


def find_go_checker_bin() -> Optional[str]:
    env_bin = (os.environ.get("GO_CHECKER_BIN") or "").strip()
    root = Path(__file__).resolve().parent.parent
    candidates = [
        Path(env_bin) if env_bin else None,
        Path("/app/bin/proxy-checker"),
        root / "checker_go" / ("proxy-checker.exe" if sys.platform == "win32" else "proxy-checker"),
    ]
    for p in candidates:
        if p and p.exists() and p.is_file():
            return str(p)
    return None


async def _run_go_stream(
    bin_path: str,
    proxies: list[str],
    own_ip: str,
    on_probe: Callable[[str, bool, str, float, str, bool], Awaitable[None]],
    should_stop: Optional[Callable[[], bool]] = None,
    concurrency: int = 200,
) -> bool:
    args = [
        bin_path,
        "-concurrency", str(max(10, concurrency)),
        "-connect-timeout", str(int(CONNECT_TIMEOUT * 1000)),
        "-total-timeout", str(int(TOTAL_TIMEOUT * 1000)),
        "-socks-timeout", str(int(SOCKS_TOTAL_TIMEOUT * 1000)),
    ]
    if own_ip:
        args.extend(["-own-ip", own_ip])
    if ECHO_URL:
        args.extend(["-echo-url", ECHO_URL])

    go_env = os.environ.copy()
    go_env.setdefault("GOMAXPROCS", "1")
    go_env.setdefault("GOMEMLIMIT", "128MiB")

    try:
        proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="ignore", bufsize=1, env=go_env,
        )
    except Exception:
        return False

    loop = asyncio.get_running_loop()
    out_q: asyncio.Queue[Optional[list[dict]]] = asyncio.Queue(maxsize=max(16, concurrency))
    truncated = False

    def _writer():
        try:
            assert proc.stdin is not None
            for p in proxies:
                if should_stop and should_stop():
                    break
                proc.stdin.write(p + "\n")
            proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass

    def _reader():
        nonlocal truncated
        batch: list[dict] = []
        last_flush = time.monotonic()

        def _flush_batch() -> bool:
            nonlocal batch, last_flush, truncated
            if not batch:
                return True
            chunk = batch
            batch = []
            last_flush = time.monotonic()
            fut = asyncio.run_coroutine_threadsafe(out_q.put(chunk), loop)
            try:
                fut.result(timeout=60.0)
                return True
            except Exception:
                truncated = True
                return False

        try:
            assert proc.stdout is not None
            for raw_line in iter(proc.stdout.readline, ""):
                if should_stop and should_stop():
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                batch.append(rec)
                if len(batch) >= 20 or (time.monotonic() - last_flush) >= 0.05:
                    if not _flush_batch():
                        break
            if not truncated and not (should_stop and should_stop()):
                _flush_batch()
        except Exception:
            truncated = True
        finally:
            try:
                loop.call_soon_threadsafe(out_q.put_nowait, None)
            except Exception:
                pass

    def _cleanup():
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        wt.join(timeout=2.0)
        rt.join(timeout=2.0)

    wt = threading.Thread(target=_writer, daemon=True)
    rt = threading.Thread(target=_reader, daemon=True)
    wt.start()
    rt.start()

    try:
        while True:
            chunk = await out_q.get()
            if chunk is None:
                break
            for rec in chunk:
                if should_stop and should_stop():
                    continue
                await on_probe(
                    str(rec.get("proxy") or ""), bool(rec.get("alive")),
                    str(rec.get("anonymity") or "unknown"), float(rec.get("latency_ms") or 0.0),
                    str(rec.get("exit_ip") or ""), bool(rec.get("https_ok")),
                )
    finally:
        await asyncio.to_thread(_cleanup)
    stopped = bool(should_stop and should_stop())
    crashed = (proc.returncode is not None and proc.returncode != 0 and not stopped)
    return (not truncated) and (not crashed)
