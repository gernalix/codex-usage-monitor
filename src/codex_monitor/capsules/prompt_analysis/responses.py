"""Ephemeral response diagnostics for the native cost reader. Never persist content."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import hashlib
from pathlib import Path
import re
import sqlite3

from . import costs_api as costs

DEFAULT_STATE = Path.home() / ".codex/state_5.sqlite"
MAX_THREADS = 64
MAX_ROWS = 50000
ID = re.compile(r"[A-Za-z0-9._:-]{1,200}")
FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens",
          "cache_write_input_tokens", "total_tokens")


def identifier(value):
    return value if isinstance(value, str) and ID.fullmatch(value) else None


def usage(data):
    """Preserve unknown subsets. Never sum cache or reasoning into the total twice."""
    if not isinstance(data, dict):
        return None
    result = {k: data.get(k) for k in FIELDS}
    if any(v is not None and (type(v) is not int or v < 0) for v in result.values()):
        return None
    n, cached, out, reasoning, written, total = result.values()
    if (None in (n, out, total) or n + out != total or (cached or 0) > n
            or (written or 0) + (cached or 0) > n or (reasoning or 0) > out):
        return None
    result["uncached_input_tokens"] = n - cached if cached is not None else None
    result["cache_ratio"] = cached / n if n and cached is not None else None
    return result


def transition(previous, current):
    """Screen for changes; a hit-rate drop alone cannot establish eviction."""
    if previous and (not current["model"] or not previous["model"]):
        return {"flags": ["unknown_model"]}
    if previous and current.get("previous_response_id") and current["previous_response_id"] != previous["response_id"]:
        return {"flags": ["missing_predecessor"]}
    if not previous or previous["model"] != current["model"]:
        return {"flags": ["model_change"] if previous else []}
    old, new = previous["input_tokens"], current["input_tokens"]
    delta = new - old
    a, b = previous["cache_ratio"], current["cache_ratio"]
    change = None if a is None or b is None else round(b - a, 5)
    flags = []
    if delta >= max(2048, old * 0.25):
        flags.append("input_jump")
    if min(old, new) >= 1024 and change is not None and change <= -0.2:
        flags.append("cache_ratio_drop")
    return {"from_response_id": previous["response_id"], "delta_input": delta,
            "delta_cache_ratio": change, "flags": flags}


def union_ms(intervals):
    """Elapsed active time, not a sum of overlapping task durations."""
    end = None
    total = 0
    for start, stop in sorted(intervals):
        if end is not None and stop <= end:
            continue
        total += stop - (start if end is None else max(start, end))
        end = stop
    return total if end is not None else None


class ResponseTrace:
    """Optional observer on the cost parser. Only native IDs and numeric facts escape."""

    def __init__(self):
        self.thread = self.session = self.parent = self.turn = self.root_turn = None
        self.model = self.task_key = self.history_start = None
        self.rows = {}
        self.invalid = set()
        self.invalidations = set()
        self.snapshots = []
        self.last = None
        self.starts = {}
        self.intervals = []
        self.answer_key = None
        self.work = set()
        self.observed = Counter()
        self.pending = Counter()
        self.seen = set()
        self.tool_errors = 0
        self.completed = self.aborted = 0
        self.position = 0
        self.parent_turns = {}
        self.review_thread = False
        self.primary_seen = False
        self._completed_items = set()
        self._outcomes = set()
        self.decoded_bytes = 0

    def line(self, raw):
        self.decoded_bytes += len(raw.encode("utf-8", "replace"))
        if self.decoded_bytes > 256 * 1024**2:
            raise ValueError("decoded rollout exceeds analysis bound")

    def _content(self, payload):
        # Only exact matches inside this query. No preview, persisted hash or inferred savings.
        kind = payload.get("type")
        role = payload.get("role")
        if kind == "message" and role in ("user", "developer", "system"):
            values = [p.get("text") for p in (payload.get("content") or [])
                      if isinstance(p, dict) and p.get("type") in ("text", "input_text")]
        elif kind in ("function_call_output", "custom_tool_call_output"):
            values = [payload.get("output")]
            role = "tool"
        else:
            return
        for value in values:
            if not isinstance(value, str) or not value:
                continue
            if len(value) < 256 and not (self.parent and role == "user" and self.task_key is None):
                continue
            key = hashlib.sha256(value.encode("utf-8", "replace")).digest()
            if self.parent and not self.review_thread and self.task_key is None and role == "user":
                self.task_key = key
            if len(value) >= 256:
                if (role, key) in self.seen:
                    self.pending["reinsertions"] += 1
                if len(self.seen) < 4096:
                    self.seen.add((role, key))

    def _row(self, p, source, values, ordinal, *, guardian=False):
        rid = identifier(p.get("response_id"))
        if values is None or not rid:
            self.observed["invalid_usage_or_id"] += 1
            if rid:
                self.invalid.add(rid)
            return
        if not guardian:
            self.primary_seen = True
        old = self.rows.get(rid)
        if old is not None:
            if (any(old[k] != values[k] for k in FIELDS if None not in (old[k], values[k]))
                    or old["guardian"] != guardian or
                    old["turn_id"] and p.get("turn_id") and p["turn_id"] != old["turn_id"]):
                self.invalid.add(rid)
                self.observed["conflicts"] += 1
            else:
                self.observed["duplicate_responses"] += 1
            if old["source"] == "token_usage_record" or source != "token_usage_record":
                return
        row = dict(values, response_id=rid, turn_id=identifier(p.get("turn_id")) or self.turn,
                   root_turn_id=identifier(p.get("root_turn_id")) or self.root_turn,
                   model=identifier(p.get("model")) or self.model, source=source,
                   ordinal=ordinal, guardian=guardian, sequence=self.position,
                   previous_response_id=identifier(p.get("previous_response_id")),
                   cache_invalidation="unverified")
        if old is not None:
            # Late enrichment of the same response is not a new transition.
            for field in ("sequence", "ordinal", "reinsertions", "compactions_before", "tool_transitions"):
                if field in old:
                    row[field] = old[field]
            for field in ("previous_response_id", "model", "root_turn_id", "turn_id"):
                row[field] = row[field] or old[field]
        elif not guardian:
            row.update(self.pending)
            self.pending.clear()
        self.rows[rid] = row

    def observe(self, kind, p, ts: datetime | None, ordinal):
        self.position += 1
        if len(self.rows) + len(self.snapshots) >= MAX_ROWS:
            raise ValueError("response analysis bound exceeded")
        if kind == "session_meta":
            if self.thread is None:
                self.thread = identifier(p.get("id")) or identifier(p.get("session_id"))
                self.session = identifier(p.get("session_id")) or self.thread
                self.parent = identifier(p.get("parent_thread_id"))
                self.review_thread = p.get("thread_source") == "guardian_review"
                self.history_start = p.get("subagent_history_start_ordinal")
                src = p.get("source")
                sub = src.get("subagent") if isinstance(src, dict) else None
                spawn = sub.get("thread_spawn") if isinstance(sub, dict) else None
                if isinstance(spawn, dict):
                    self.parent = self.parent or identifier(spawn.get("parent_thread_id"))
            return
        if (type(self.history_start) is int and type(ordinal) is int and ordinal < self.history_start
                or p.get("thread_id") and p["thread_id"] != self.thread):
            self.observed["inherited_events"] += 1
            return
        if type(ordinal) is not int:
            ordinal = None
        event = p.get("type")
        if kind == "turn_context":
            self.turn = identifier(p.get("turn_id"))
            self.root_turn = identifier(p.get("root_turn_id"))
            self.model = identifier(p.get("model"))
        elif kind == "response_item":
            self._content(p)
        elif kind == "compacted":
            # latest_token_usage_record is a snapshot, not another response.
            self.pending["compactions_before"] += 1
            self.observed["compactions"] += 1
        elif kind == "token_usage_record":
            self._row(p, kind, usage(p.get("usage")), ordinal,
                      guardian=self.review_thread or p.get("model") == "codex-auto-review")
        elif kind == "event_msg":
            thread_turn = identifier(p.get("turn_id")) or self.turn
            clock = round(ts.timestamp() * 1000) if ts and ts.tzinfo else None
            if event == "task_started":
                self.turn = thread_turn
                self.root_turn = identifier(p.get("root_turn_id"))
                if thread_turn:
                    if thread_turn in self.starts:
                        self.observed["duplicate_start"] += 1
                        self.starts[thread_turn] = None
                    else:
                        self.starts[thread_turn] = clock
                    attribution = p.get("turn_attribution")
                    if isinstance(attribution, dict):
                        self.parent_turns[thread_turn] = identifier(attribution.get("parent_turn_id"))
            elif event in ("task_complete", "turn_aborted"):
                if thread_turn and thread_turn in self._outcomes:
                    self.observed["duplicate_outcome"] += 1
                    return
                if thread_turn:
                    self._outcomes.add(thread_turn)
                self.answer_key = None
                answer = p.get("last_agent_message") if event == "task_complete" else None
                if isinstance(answer, str) and answer:
                    self.answer_key = hashlib.sha256(answer.encode("utf-8", "replace")).digest()
                self.completed += int(event == "task_complete")
                self.aborted += int(event == "turn_aborted")
                start = self.starts.pop(thread_turn, None)
                if start is not None and clock is not None and clock >= start:
                    self.intervals.append((start, clock))
                else:
                    self.observed["missing_interval"] += 1
            elif event == "item_completed":
                item = p.get("item")
                if isinstance(item, dict) and str(item.get("type")).replace("_", "").casefold() in (
                        "commandexecution", "mcptoolcall", "dynamictoolcall", "filechange"):
                    item_id = identifier(item.get("id"))
                    if item_id:
                        key = thread_turn, item_id
                        if key in self._completed_items:
                            self.observed["duplicate_items"] += 1
                            return
                        if len(self._completed_items) < MAX_ROWS:
                            self._completed_items.add(key)
                    code = item.get("exit_code", item.get("exitCode"))
                    result = item.get("result")
                    failed = (item.get("status") == "failed" or type(code) is int and code != 0
                              or bool(item.get("error")) or isinstance(result, dict) and result.get("isError") is True)
                    self.tool_errors += int(failed)
                    self.pending["tool_transitions"] += 1
                    command = item.get("command")
                    result = item.get("aggregated_output", item.get("aggregatedOutput"))
                    if (self.parent and not self.review_thread and not failed and len(self.work) < 2048
                            and command and item.get("cwd")
                            and type(code) is int and code == 0 and isinstance(result, str) and result):
                        import json
                        self.work.add(hashlib.sha256(json.dumps(
                            [command, item["cwd"], result], sort_keys=True).encode()).digest())
            elif event == "raw_response_completed":
                guard = p.get("guardian")
                if isinstance(guard, dict):
                    if guard.get("incomplete_error"):
                        self.observed["guardian_incomplete"] += 1
                    p = dict(p, turn_id=identifier(guard.get("parent_turn_id")) or thread_turn,
                             model=identifier(guard.get("model")) or "codex-auto-review")
                self._row(p, event, usage(p.get("token_usage")), ordinal,
                          guardian=guard is True or isinstance(guard, dict) or self.review_thread)
            elif event == "token_count" and isinstance(p.get("info"), dict):
                self._legacy(p["info"], ordinal)
            elif event == "cache_invalidated" and identifier(p.get("response_id")):
                # A provider must mark the exact response explicitly.
                self.invalidations.add(p["response_id"])

    def _legacy(self, info, ordinal):
        current = usage(info.get("total_token_usage"))
        delta = usage(info.get("last_token_usage"))
        if not current or current == self.last:
            return
        old, self.last = self.last, current
        if self.primary_seen or not delta or self.parent or self.review_thread:
            return
        if any(current[k] - (old[k] if old else 0) != delta[k]
               for k in ("input_tokens", "output_tokens", "total_tokens")):
            self.observed["unmatched_snapshots"] += 1
            return
        self.snapshots.append(dict(delta, response_id=None, source="matched_delta", turn_id=self.turn,
                                   root_turn_id=self.root_turn, ordinal=ordinal, sequence=self.position,
                                   model=self.model, guardian=False, cache_invalidation="unverified",
                                   **self.pending))
        self.pending.clear()

    def responses(self, *, excluded=()):
        previous = None
        growing = 0
        records = list(self.rows.values())
        if not records:
            records.extend(self.snapshots)
        for row in sorted(records, key=lambda x: x["sequence"]):
            if row["response_id"] in self.invalid or row["response_id"] in excluded:
                if not row["guardian"]:
                    growing, previous = 0, None
                continue
            item = dict(row)
            if item["response_id"] in self.invalidations:
                item["cache_invalidation"] = "explicit_event"
            item["parent_turn_id"] = (item["turn_id"] if row["guardian"] and not self.review_thread
                                      else self.parent_turns.get(item["turn_id"]))
            item["delegated"] = bool(self.parent and not row["guardian"])
            if not row["guardian"]:
                diff = transition(previous, row)
                growing = growing + 1 if diff.get("delta_input", 0) >= 1024 else 0
                if growing == 3:
                    diff["flags"].append("sustained_growth")
                if row.get("compactions_before"):
                    diff["flags"].append("after_compaction")
                    growing = 0
                if row.get("reinsertions"):
                    diff["flags"].append("repeated_content")
                item["transition"] = diff
                previous = row
            yield item


def summarize(rows):
    if not rows:
        return None
    return {k: sum(row[k] for row in rows) if all(row[k] is not None for row in rows) else None
            for k in (*FIELDS, "uncached_input_tokens")}


def _review_mirror(threads, rid):
    """Return the thread with the echoed event only for one verified review pair."""
    if len(threads) != 2:
        return None
    parent, review = sorted(threads, key=lambda t: t.review_thread)
    if (parent.review_thread or not review.review_thread or review.parent != parent.thread
            or not parent.session or parent.session != review.session
            or rid in parent.invalid or rid in review.invalid):
        return None
    copy, original = parent.rows[rid], review.rows[rid]
    turn = copy["turn_id"]
    if (copy["source"] == "raw_response_completed" and original["source"] == "token_usage_record"
            and copy["guardian"] and original["guardian"] and copy["model"]
            and copy["model"] == original["model"] and turn and original["turn_id"]
            and turn == review.parent_turns.get(original["turn_id"]) == original["root_turn_id"]
            and all(copy[k] == original[k] for k in FIELDS)):
        return parent.thread
    return None


def forest(traces, *, root=None, limit=20):
    """Report each real thread once. Conflicting identities are never billed twice."""
    if not 1 <= limit <= 500:
        raise ValueError("limit must be in 1..500")
    by_id = {}
    owners = defaultdict(set)
    for trace in traces:
        if not trace.thread or trace.thread in by_id:
            raise ValueError("missing or duplicate native thread")
        by_id[trace.thread] = trace
        for rid in trace.rows:
            owners[rid].add(trace.thread)
    conflicts, mirrors = set(), defaultdict(set)
    for rid, threads in owners.items():
        if len(threads) > 1:
            echoed = _review_mirror([by_id[tid] for tid in threads], rid)
            if echoed is None:
                conflicts.add(rid)
            else:
                mirrors[echoed].add(rid)
    agents, all_rows, intervals, seen_tasks, seen_work = [], [], [], {}, {}
    duplicates = []
    attributed = Counter()
    for tid, trace in by_id.items():
        seen = set()
        ancestor = tid
        while ancestor in by_id:
            if ancestor in seen:
                raise ValueError("cycle in native thread ancestry")
            seen.add(ancestor)
            ancestor = by_id[ancestor].parent
        if root and root not in seen:
            raise ValueError("unrelated native thread")
        rows = list(trace.responses(excluded=conflicts | mirrors[tid]))
        observations = trace.observed.copy()
        if trace.rows and not trace.primary_seen and trace.snapshots:
            observations["unattributed_legacy"] = len(trace.snapshots)
        observations.update(ambiguous_response_ids=len(conflicts.intersection(trace.rows)),
                            mirrored_guardian_responses=len(mirrors[tid]),
                            incomplete_turns=len(trace.starts), excluded_ids=len(trace.invalid),
                            pending_compactions=trace.pending["compactions_before"])
        flags = Counter(f for r in rows for f in r.get("transition", {}).get("flags", ()))
        if trace.parent and not trace.review_thread:
            if trace.parent not in by_id:
                flags["missing_parent"] += 1
            if trace.task_key:
                key = (trace.parent, trace.task_key)
                peer = seen_tasks.setdefault(key, trace)
                if peer is not trace:
                    flags["same_request"] += 1
                    if trace.answer_key and trace.answer_key == peer.answer_key:
                        flags["same_observed_result"] += 1
                        duplicate_cost = summarize(rows)
                        if (trace.completed == peer.completed == 1 and not trace.aborted and not peer.aborted
                                and not trace.starts and not peer.starts and duplicate_cost
                                and duplicate_cost["total_tokens"] > 0):
                            duplicates.append(dict(left=peer.thread, right=tid,
                                observed_tokens=duplicate_cost["total_tokens"],
                                matching_operations=len(peer.work & trace.work),
                                evidence="equal_request_and_final_output", causal_waste=None))
            for work in trace.work:
                peer = seen_work.setdefault((trace.parent, work), trace)
                if peer is not trace:
                    flags["same_operation_and_result"] += 1
        intervals.extend(trace.intervals)
        all_rows.extend(rows)
        role = "guardian" if trace.review_thread else "subagent" if trace.parent else "root"
        attributed[role] += 1
        agents.append({
            "role": role, "last_result_observed": trace.answer_key is not None,
            "thread_id": tid, "parent_thread_id": trace.parent, "usage": summarize(rows),
            "assistant_usage": summarize([r for r in rows if not r["guardian"]]),
            "guardian_usage": summarize([r for r in rows if r["guardian"]]),
            "active_ms": union_ms(trace.intervals), "completed_turns": trace.completed,
            "aborted_turns": trace.aborted, "tool_failure_signals": trace.tool_errors,
            "task_success": None, "signals": dict(flags), "coverage": dict(observations),
            "response_count": len(rows), "responses": rows[-limit:],
            "omitted_responses": max(0, len(rows) - limit),
        })
    costs_by_id = {a["thread_id"]: a["assistant_usage"] for a in agents}
    for agent in agents:
        parent = costs_by_id.get(agent["parent_thread_id"])
        if (agent["role"] == "subagent" and parent and agent["assistant_usage"]
                and agent["assistant_usage"]["total_tokens"] >= max(4096, 2 * parent["total_tokens"])):
            agent["signals"]["large_relative_to_parent"] = 1
    return {"agents": agents, "unique_usage": summarize(all_rows),
            "active_ms": union_ms(intervals), "ambiguous_response_ids": len(conflicts),
            "mirrored_guardian_responses": sum(map(len, mirrors.values())),
            "roles": dict(attributed), "duplicate_delegation_candidates": duplicates,
            "guardian_usage": summarize([r for r in all_rows if r["guardian"]]),
            "subagent_usage": summarize([r for r in all_rows if not r["guardian"] and r.get("delegated")]),
            "unnecessary_delegations_proven": None,
            "scope": "observed responses only; signals do not prove waste, success or quota cost"}


def read_trace(path):
    from .costs_incremental import native_stamp
    before = native_stamp(path)
    trace = ResponseTrace()
    costs.analyze_with_prompts(path, observer=trace)
    if native_stamp(path) != before:
        raise RuntimeError("rollout changed during analysis")
    return trace


def _native_path(value, source_root):
    root = source_root.expanduser().absolute()
    allowed = [root]
    if root.name == "sessions":
        allowed.append(root.with_name("archived_sessions"))
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.name.endswith((".jsonl", ".jsonl.zst")):
        return None
    for candidate in (path, Path(str(path) + ".zst")):
        if (candidate.is_file() and candidate.resolve() == candidate
                and any(candidate.is_relative_to(r) for r in allowed)):
            return candidate
    return None


def query_responses(thread, *, state=DEFAULT_STATE, source_root=costs.DEFAULT_SOURCE_ROOT,
                    db=costs.DEFAULT_ARCHIVE_ROOT / "index/task_costs.sqlite", tree=False, limit=20):
    """Look up only selected rollouts. Stale or incomplete links remain visible."""
    if not identifier(thread):
        raise ValueError("invalid thread id")
    links = {thread: None}
    missing, traces, paths = [], [], {}
    state = state.expanduser()
    with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as con:
        con.execute("BEGIN")
        queue = [thread]
        for tid in queue:
            row = con.execute("SELECT rollout_path FROM threads WHERE id=?", (tid,)).fetchone()
            if row:
                paths[tid] = _native_path(row[0], source_root) if row[0] else None
            if tree:
                for child, in con.execute(
                        "SELECT child_thread_id FROM thread_spawn_edges WHERE parent_thread_id=? "
                        "ORDER BY child_thread_id LIMIT ?", (tid, MAX_THREADS + 1)):
                    if len(links) >= MAX_THREADS or child in links or not identifier(child):
                        raise ValueError("oversized or ambiguous native delegation tree")
                    links[child] = tid
                    queue.append(child)
    if db.is_file() and any(not paths.get(tid) for tid in links):
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as con:
            for tid in links:
                if not paths.get(tid):
                    for value, in con.execute("SELECT source_path FROM session_costs WHERE session_id=? "
                                              "ORDER BY last_timestamp_utc DESC LIMIT 4", (tid,)):
                        if path := _native_path(value, source_root):
                            paths[tid] = path
                            break
    total_bytes = decoded = 0
    for tid, parent in links.items():
        path = paths.get(tid)
        if not path or parent in missing:
            missing.append(tid)
            continue
        total_bytes += path.stat().st_size
        if total_bytes > 256 * 1024**2:
            raise ValueError("selected rollouts exceed stored byte budget")
        trace = read_trace(path)
        decoded += trace.decoded_bytes
        if decoded > 256 * 1024**2:
            raise ValueError("decoded tree exceeds analysis bound")
        if trace.thread != tid or (parent and trace.parent and parent != trace.parent):
            raise ValueError("native identity or parent mismatch")
        if parent:
            trace.parent = parent
        traces.append(trace)
    if not traces:
        raise RuntimeError("no verified native rollout for root")
    report = forest(traces, root=thread, limit=limit)
    incomplete = any(not a["usage"] or any(a["coverage"].get(k) for k in (
        "excluded_ids", "invalid_usage_or_id", "ambiguous_response_ids", "malformed_records", "unattributed_legacy"))
        for a in report["agents"])
    return dict(report, missing_threads=missing, tree_requested=tree,
                usage_coverage="partial" if missing or incomplete else "observed")
