"""Reward bank for protocol v3 GRPO: one computation per batch, three reward heads.

TRL calls ``answer_reward``, ``format_reward`` and ``perception_reward`` in turn
with the same completions list. The bank computes every component once, caches
it for the batch and appends one JSONL record per rollout, so logs never depend
on TRL's own logging. Every record carries the reward actually used by the arm
*and* the v5 score against the row's own metadata (``v5_own``), which is the
quantity that tells whether a placebo-trained policy perceives its own image.
"""
import hashlib
import json
import threading
import time
from pathlib import Path

from src.data.intergps_index import Geometry
from src.data.perception_v4 import scoped_score
from src.rewards.answer import AnswerVerifier, INFRA_ERROR_STATUSES, UNGRADABLE_REFERENCE_STATUSES, VerifierPoolError
from src.rewards.perception_v5 import V5Config, score_v5
from src.training.protocol_v3 import PROTOCOL, extract_answer, format_reward, parse_completion

RECORD_SCHEMA = "rl-rollout-v1"
DEFAULT_BREAKER_MIN_ERRORS = 2
DEFAULT_BREAKER_ERROR_RATE = 0.10
DEFAULT_BREAKER_CONSECUTIVE_BATCHES = 3
V5_FIELDS = ["reward", "status", "tp", "false", "unknown", "chunks", "unique", "recall", "verified_precision",
             "false_reasons", "gated"]
REWARD_COLUMNS = ("reference_answer", "sample_id", "original_id", "meta_source", "gold_reward", "neg_reward",
                  "geom_reward", "gold_own", "neg_own", "geom_own")


def completion_text(completion):
    if isinstance(completion, str):
        return completion
    message = completion[-1] if isinstance(completion, list) else completion
    content = message.get("content", "") if isinstance(message, dict) else str(message)
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


class RewardBank:
    def __init__(self, arm, weights, v5_config=None, log_path=None, verifier=None, run_meta=None, protocol=PROTOCOL,
                 breaker_min_errors=DEFAULT_BREAKER_MIN_ERRORS, breaker_error_rate=DEFAULT_BREAKER_ERROR_RATE,
                 breaker_consecutive_batches=DEFAULT_BREAKER_CONSECUTIVE_BATCHES):
        self.protocol = protocol  # the run's protocol id, written into every rollout record
        self.mode = arm["perception_reward"]
        if self.mode not in {"none", "v4", "v5"}:
            raise ValueError("unknown perception reward mode")
        self.weights = {"answer": float(weights["answer"]), "format": float(weights["format"]),
                        "perception": float(weights["perception"])}
        self.v5_config = v5_config or V5Config()
        self.verifier = verifier or AnswerVerifier()
        self.log_path = Path(log_path) if log_path else None
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.run_meta = dict(run_meta or {})
        self.breaker_min_errors = int(breaker_min_errors)
        self.breaker_error_rate = float(breaker_error_rate)
        self.breaker_consecutive_batches = int(breaker_consecutive_batches)
        self._consecutive_infra_error_batches = 0
        self._lock = threading.Lock()
        self._geometry = {}
        self._cached_completions, self._cache_key, self._cache = None, None, None
        self.calls = 0

    def reward_funcs(self):
        return [self.answer_reward, self.format_reward, self.perception_reward]

    def reward_weights(self):
        return [self.weights["answer"], self.weights["format"], self.weights["perception"]]

    def _geom(self, text):
        key = hashlib.sha1(text.encode()).hexdigest()
        if key not in self._geometry:
            self._geometry[key] = Geometry.from_json(text)
        return self._geometry[key]

    def compute(self, completions, kw):
        texts = [completion_text(c) for c in completions]
        n = len(texts)
        for column in REWARD_COLUMNS:
            if len(kw.get(column, [])) != n:
                raise ValueError(f"reward metadata misaligned for column {column}")
        state = kw.get("trainer_state")
        step = getattr(state, "global_step", None)
        ids = kw.get("completion_ids")
        lengths = tuple(map(len, ids)) if ids is not None else None
        key = (tuple(texts), step, lengths, tuple(tuple(kw[column]) for column in REWARD_COLUMNS))
        if completions is self._cached_completions and key == self._cache_key:
            return self._cache
        answers = [extract_answer(t)[0] for t in texts]
        # The verifier checks the reference even when the prediction is blank.
        submitted = len(answers)
        try:
            verdicts = self.verifier.verify_many(answers, kw["reference_answer"])
        except VerifierPoolError as exc:
            self._write_breaker_diagnostic({
                "reason": "verifier_pool_failure",
                "error": str(exc),
                "global_step": step,
                "call": self.calls,
                "batch_size": n,
                "submitted": submitted,
                "time": time.time(),
            })
            raise RuntimeError(f"Verifier infrastructure breaker tripped before TRL update: {exc}") from exc
        for sample_id, verdict in zip(kw["sample_id"], verdicts, strict=True):
            if verdict.get("status") in UNGRADABLE_REFERENCE_STATUSES:
                raise ValueError(f"Ungradable training reference at {sample_id}: {verdict['status']}")
        records = []
        infra_errors = 0
        for i, text in enumerate(texts):
            gold_reward = json.loads(kw["gold_reward"][i])
            neg_reward = json.loads(kw["neg_reward"][i])
            v5 = score_v5(text, gold_reward, self._geom(kw["geom_reward"][i]), neg_reward, self.v5_config)
            own_is_reward = kw["meta_source"][i] == kw["sample_id"][i]
            v5_own = v5 if own_is_reward else score_v5(text, json.loads(kw["gold_own"][i]), self._geom(kw["geom_own"][i]),
                                                        json.loads(kw["neg_own"][i]), self.v5_config)
            v4 = scoped_score(text, gold_reward, neg_reward)
            v_item = verdicts[i]
            infra = bool(v_item.get("infra_error")) or (v_item.get("status") in INFRA_ERROR_STATUSES)
            if infra:
                infra_errors += 1
            # Isolated verifier failure falls back to 0.0 for answer reward only; infra_error stays tracked separately.
            answer = 0.0 if infra else float(bool(v_item.get("correct")))
            fmt = format_reward(text, self.v5_config.max_claims)
            perception = {"none": 0.0, "v4": float(v4["reward"]), "v5": float(v5["reward"])}[self.mode]
            total = self.weights["answer"] * answer + self.weights["format"] * fmt + self.weights["perception"] * perception
            parsed = parse_completion(text)
            records.append({
                "schema": RECORD_SCHEMA,
                "protocol": self.protocol,
                **self.run_meta,
                "global_step": step,
                "call": self.calls,
                "index": i,
                "sample_id": kw["sample_id"][i],
                "original_id": kw["original_id"][i],
                "meta_source": kw["meta_source"][i],
                "completion": text,
                "completion_tokens": lengths[i] if lengths is not None else None,
                "protocol_ok": parsed["protocol_ok"],
                "answer": {"extracted": answers[i], "correct": None if infra else bool(v_item.get("correct")),
                           "infra_error": infra, "status": v_item.get("status"),
                           "normalized": v_item.get("normalized_answer")},
                "format": fmt,
                "v4": {k: v4.get(k) for k in ["reward", "precision", "recall", "f1", "masked_predictions", "format_valid"]},
                "v5": {k: v5.get(k) for k in V5_FIELDS + ["verdicts"]},
                "v5_own": {k: v5_own.get(k) for k in V5_FIELDS},
                "rewards": {"answer": answer, "format": fmt, "perception": perception},
                "weights": dict(self.weights),
                "weighted_total": total,
                "time": time.time(),
            })
        self._write(records)
        self._log_metrics(records, kw.get("log_metric"))
        self.calls += 1
        if submitted > 0:
            if infra_errors > 0:
                self._consecutive_infra_error_batches += 1
            else:
                self._consecutive_infra_error_batches = 0
            rate = infra_errors / submitted
            batch_tripped = infra_errors >= self.breaker_min_errors and rate >= self.breaker_error_rate
            consec_tripped = self._consecutive_infra_error_batches >= self.breaker_consecutive_batches
            if batch_tripped or consec_tripped:
                diag = {
                    "reason": "batch_infra_error_threshold" if batch_tripped else "consecutive_infra_error_batches",
                    "global_step": step,
                    "call": self.calls - 1,
                    "batch_size": n,
                    "submitted": submitted,
                    "infra_errors": infra_errors,
                    "infra_error_rate": round(rate, 6),
                    "consecutive_infra_error_batches": self._consecutive_infra_error_batches,
                    "thresholds": {
                        "min_errors": self.breaker_min_errors,
                        "error_rate": self.breaker_error_rate,
                        "consecutive_batches": self.breaker_consecutive_batches,
                    },
                    "time": time.time(),
                }
                self._write_breaker_diagnostic(diag)
                raise RuntimeError(f"Verifier infrastructure breaker tripped before TRL update: {json.dumps(diag)}")
        self._cached_completions, self._cache_key, self._cache = completions, key, records
        return records

    def _write_breaker_diagnostic(self, diagnostic):
        if not self.log_path:
            return
        target = self.log_path.with_name("verifier_breaker.json")
        with self._lock:
            target.write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _write(self, records):
        if not self.log_path:
            return
        with self._lock, self.log_path.open("a", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    @staticmethod
    def _log_metrics(records, log_metric):
        if not callable(log_metric) or not records:
            return
        n = len(records)
        claims = sum(r["v5_own"]["unique"] or 0 for r in records)
        unknown = sum(r["v5_own"]["unknown"] or 0 for r in records)
        metrics = {
            "p3/answer_acc": sum(r["rewards"]["answer"] for r in records) / n,
            "p3/format_rate": sum(r["rewards"]["format"] for r in records) / n,
            "p3/protocol_ok": sum(bool(r["protocol_ok"]) for r in records) / n,
            "p3/perception_reward": sum(r["rewards"]["perception"] for r in records) / n,
            "p3/v5_own_reward": sum(r["v5_own"]["reward"] for r in records) / n,
            "p3/v5_own_false_per_completion": sum(r["v5_own"]["false"] or 0 for r in records) / n,
            "p3/v5_own_recall": sum(r["v5_own"]["recall"] or 0 for r in records) / n,
            "p3/claims_per_completion": claims / n,
            "p3/unknown_fraction": unknown / claims if claims else 0.0,
            "p3/v4_f1": sum(r["v4"]["f1"] or 0 for r in records) / n,
            "p3/verifier_errors": sum(
                bool(r["answer"].get("infra_error")) or r["answer"]["status"] in INFRA_ERROR_STATUSES
                for r in records
            ) / n,
        }
        for name, value in metrics.items():
            log_metric(name, float(value))

    def answer_reward(self, completions, **kw):
        return [r["rewards"]["answer"] for r in self.compute(completions, kw)]

    def format_reward(self, completions, **kw):
        return [r["rewards"]["format"] for r in self.compute(completions, kw)]

    def perception_reward(self, completions, **kw):
        return [r["rewards"]["perception"] for r in self.compute(completions, kw)]

    def close(self):
        self.verifier.close()


__all__ = ["RECORD_SCHEMA", "RewardBank", "completion_text"]
