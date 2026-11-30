"""Answer extraction, presentation-only normalisation and a persistent verifier.

The verifier keeps the project's strict typed gate
(``scripts/training/math_verify_v3_strict_worker.check``) but runs it in a
persistent ``spawn`` process pool, so a hung or crashing Math-Verify call is
isolated and timed out without paying a Python start-up per completion (the
legacy entry spawned one subprocess per call).

Normalisation strips outer delimiters (``$...$``, ``\\(...\\)``), leading
approximation markers (``\\approx``, ``≈``), simple leading variable
assignments (``var = expr`` -> ``expr``), degree symbols, and trailing units.
It does not add numeric rounding tolerance in this layer (D4); callers on
tasks where variable identity, units, or exact-vs-approximate distinction
affect grading should note these permissive stripping rules.
"""
import concurrent.futures as cf
import multiprocessing as mp
from multiprocessing.connection import wait as wait_for_exit
import re
import time

VERSION = "answer-verifier-v2-reference-status"
UNGRADABLE_REFERENCE_STATUSES = frozenset({"unparsed_reference", "unsupported_reference"})
INFRA_ERROR_STATUSES = frozenset({
    "verifier_timeout",
    "verifier_crashed",
    "verifier_cancelled",
    "verifier_init_failed",
}) | UNGRADABLE_REFERENCE_STATUSES


class VerifierPoolError(RuntimeError):
    """Raised when the verifier process pool cannot be initialized or its timed-out workers cannot be reaped."""
_ASSIGN = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*)\s*=\s*([^=]+)$")
_UNITS = re.compile(
    r"(?:\s*(?:\\,|\\ |~)?\s*(?:\\text\{\s*)?(?:cm|mm|km|m|in\.?|inch(?:es)?|ft|feet|yd|yards?|units?|"
    r"square\s+(?:units?|cm|m|in(?:ches)?|ft|feet)|sq\.?\s*(?:units?|cm|m|in|ft)|degrees?|deg)\s*\}?"
    r"(?:\s*\^\s*\{?\s*[23]\s*\}?|[²³])?)$",
    re.I,
)
_DEGREE = re.compile(r"(?:\s*\^\s*\{?\s*\\circ\s*\}?|\s*°|\s*\\degree)$")


def normalize_answer(text):
    s = (text or "").strip()
    for _ in range(3):
        s = s.strip().rstrip(".").strip()
        if s.startswith("$") and s.endswith("$") and len(s) > 1:
            s = s.strip("$").strip()
        if s.startswith(r"\(") and s.endswith(r"\)"):
            s = s[2:-2].strip()
        if s.startswith(r"\approx") or s.startswith("≈"):
            s = s.removeprefix(r"\approx").removeprefix("≈").strip()
        match = _ASSIGN.match(s)
        if match:
            s = match.group(2).strip()
        s = _DEGREE.sub("", s).strip()
        s = _UNITS.sub("", s).strip()
    return s


def _wrap(answer):
    return answer if r"\boxed" in answer else r"\boxed{" + answer + "}"


def _check(payload):
    try:
        from scripts.training.math_verify_v3_strict_worker import check

        return check(payload)
    except Exception as exc:  # parse errors are reported, never raised into the trainer
        return {"correct": False, "status": str(exc)[:120] or type(exc).__name__, "error_type": type(exc).__name__}


def _warm():
    import math_verify  # noqa: F401


def _probe_ready():
    return True


class AnswerVerifier:
    """Process-isolated Math-Verify with bounded batch deadline, real worker reaping, and pool restart."""

    def __init__(self, workers=4, timeout=10.0, batch_timeout=None, worker_fn=None, initializer=None,
                 init_timeout=30.0):
        self.workers = int(workers)
        self.timeout = float(timeout)
        self.batch_timeout = None if batch_timeout is None else float(batch_timeout)
        self.init_timeout = float(init_timeout)
        self._worker_fn = worker_fn or _check
        self._initializer = initializer if initializer is not None else (_warm if self._worker_fn is _check else None)
        self._pool = None
        self.restarts = 0

    def _ensure(self):
        if self._pool is None:
            pool = None
            try:
                pool = cf.ProcessPoolExecutor(
                    max_workers=self.workers,
                    mp_context=mp.get_context("spawn"),
                    initializer=self._initializer,
                )
                # Explicitly verify worker startup & initializer completion before accepting grading work.
                ready_fut = pool.submit(_probe_ready)
                ready_fut.result(timeout=self.init_timeout)
                self._pool = pool
            except Exception as exc:
                self._pool = None
                if pool is not None:
                    try:
                        self._reap_pool(pool, kill_workers=True)
                    except Exception:
                        pass
                raise VerifierPoolError(f"failed to initialize verifier pool: {type(exc).__name__}: {exc}") from exc
        return self._pool

    def _reap_pool(self, pool, kill_workers=False):
        if not kill_workers:
            pool.shutdown(wait=True, cancel_futures=True)
            return
        procs = {proc.sentinel: proc for proc in (getattr(pool, "_processes", None) or {}).values()}
        manager = getattr(pool, "_executor_manager_thread", None)
        deadline = time.monotonic() + 4.0
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        for proc in procs.values():
            try:
                proc.terminate()
            except OSError:
                pass

        # Executor's manager owns waitpid/join. Observe the exit handles without
        # racing it to reap the same multiprocessing.Process objects.
        remaining = set(procs)
        for until in (deadline - 2.0, deadline):
            while remaining:
                exited = wait_for_exit(remaining, timeout=max(0.0, until - time.monotonic()))
                if not exited:
                    break
                remaining.difference_update(exited)
            if until < deadline:
                for sentinel in remaining:
                    try:
                        procs[sentinel].kill()
                    except OSError:
                        pass
        if remaining:
            raise VerifierPoolError(f"failed to reap timed-out verifier workers: {[procs[s].pid for s in remaining]}")
        if manager is not None:
            manager.join(timeout=max(0.0, deadline - time.monotonic()))
            if manager.is_alive():
                raise VerifierPoolError("verifier worker manager did not finish shutdown")

    def _restart(self, kill_workers=True):
        pool = self._pool
        self._pool = None
        self.restarts += 1
        if pool is not None:
            self._reap_pool(pool, kill_workers=kill_workers)

    def verify_many(self, answers, references):
        if len(answers) != len(references):
            raise ValueError("answers/references length mismatch")
        results = [None] * len(answers)
        pending = {}
        submitted_order = []
        for i, (answer, reference) in enumerate(zip(answers, references)):
            missing = answer is None or not str(answer).strip()
            if missing and self._worker_fn is not _check:
                results[i] = {
                    "correct": False,
                    "infra_error": False,
                    "status": "no_answer",
                    "normalized_answer": "",
                    "verifier": VERSION,
                }
                continue
            pool = self._ensure()
            normalized = "" if missing else normalize_answer(str(answer))
            payload = {"output": None if missing else _wrap(normalized), "reference": str(reference)}
            try:
                fut = pool.submit(self._worker_fn, payload)
            except Exception as exc:
                try:
                    self._restart(kill_workers=True)
                    pool = self._ensure()
                    fut = pool.submit(self._worker_fn, payload)
                except VerifierPoolError:
                    raise
                except Exception as retry_exc:
                    raise VerifierPoolError(
                        f"verifier pool submission failed after restart: {type(retry_exc).__name__}: {retry_exc}"
                    ) from (retry_exc or exc)
            pending[fut] = (i, normalized)
            submitted_order.append(fut)

        if not pending:
            return results

        batch_budget = self.batch_timeout if self.batch_timeout is not None else self.timeout
        done, not_done = cf.wait(pending.keys(), timeout=batch_budget)

        broken = False
        pool_crashed = False
        for fut in done:
            i, normalized = pending[fut]
            try:
                result = dict(fut.result(timeout=0))
                status = str(result.get("status", "ok"))
                infra = bool(result.get("infra_error")) or status in INFRA_ERROR_STATUSES
                result["infra_error"] = infra
                result["correct"] = None if infra else bool(result.get("correct"))
            except cf.process.BrokenProcessPool as exc:
                pool_crashed = True
                broken = True
                result = {
                    "correct": None,
                    "infra_error": True,
                    "status": "verifier_crashed",
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                }
            except Exception as exc:
                result = {
                    "correct": None,
                    "infra_error": True,
                    "status": "verifier_crashed",
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                }
                broken = True
            result["normalized_answer"] = normalized
            result["verifier"] = VERSION
            results[i] = result

        if not_done:
            broken = True
            for fut in submitted_order:
                if fut not in not_done:
                    continue
                i, normalized = pending[fut]
                cancelled_before_start = fut.cancel()
                if pool_crashed:
                    status = "verifier_cancelled"
                else:
                    status = "verifier_cancelled" if cancelled_before_start else "verifier_timeout"
                results[i] = {
                    "correct": None,
                    "infra_error": True,
                    "status": status,
                    "normalized_answer": normalized,
                    "verifier": VERSION,
                }

        if broken:
            # Reap the broken pool (raises VerifierPoolError only if workers cannot be reaped);
            # preserve completed verdicts and per-item crash/timeout statuses for callers.
            self._restart(kill_workers=True)
        return results

    def close(self):
        pool = self._pool
        self._pool = None
        if pool is not None:
            self._reap_pool(pool, kill_workers=False)


__all__ = ["AnswerVerifier", "INFRA_ERROR_STATUSES", "VERSION", "VerifierPoolError", "normalize_answer"]
