"""Public synthetic tests only."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from codex_monitor.capsules.prompt_analysis.query_api import (
    ResponseTrace, forest, query_responses, read_trace,
)


def values(n, cached=0, out=9):
    return dict(input_tokens=n, cached_input_tokens=cached, output_tokens=out,
                reasoning_output_tokens=3, total_tokens=n+out)


def response(rid, n, cached=0, **extra):
    return dict(response_id=rid, usage=values(n, cached), model="same", **extra)


def header(tid, parent=None):
    return {"id": tid, "parent_thread_id": parent, "session_id": "shared"}


def trace(tid="one", parent=None):
    t = ResponseTrace()
    t.observe("session_meta", header(tid, parent), None, 0)
    return t


def event(t, kind, clock=None, **kw):
    ts = datetime.fromtimestamp(clock, timezone.utc) if clock is not None else None
    t.observe("event_msg", dict(type=kind, **kw), ts, t.position)


def add(t, rid, n, cached=0, **kw):
    t.observe("token_usage_record", response(rid, n, cached, **kw), None, t.position)


class DiagnosticsTests(unittest.TestCase):
    def test_native_records_win_without_counting_cache_or_reasoning_again(self):
        t = trace()
        event(t, "token_count", info=dict(total_token_usage=values(2000), last_token_usage=values(2000)))
        add(t, "r", 2000, 1700)
        event(t, "raw_response_completed", response_id="r", token_usage=values(2000, 1700))
        event(t, "raw_response_completed", response_id="control", guardian=True, token_usage=values(10))
        agent = forest([t])["agents"][0]
        self.assertEqual(agent["usage"]["total_tokens"], 2028)
        self.assertEqual(agent["assistant_usage"]["uncached_input_tokens"], 300)
        self.assertEqual(agent["guardian_usage"]["total_tokens"], 19)
        self.assertEqual(agent["coverage"]["duplicate_responses"], 1)

    def test_jump_compaction_and_reinsertion_are_observations(self):
        t = trace()
        data = {"type": "message", "role": "developer", "content": [{"type": "text", "text": "PRIVATE"*80}]}
        t.observe("response_item", data, None, 1)
        add(t, "a", 4096, 3950)
        t.observe("compacted", {"latest_token_usage_record": response("a", 4096, 3950)}, None, 2)
        t.observe("response_item", data, None, 3)
        add(t, "b", 8192, 100, previous_response_id="a")
        report = forest([t], limit=1)
        row = report["agents"][0]["responses"][0]
        self.assertEqual(row["transition"]["delta_input"], 4096)
        self.assertEqual(set(row["transition"]["flags"]),
                         {"input_jump", "cache_ratio_drop", "after_compaction", "repeated_content"})
        self.assertEqual(row["cache_invalidation"], "unverified")
        self.assertEqual(report["agents"][0]["omitted_responses"], 1)
        self.assertNotIn("PRIVATE", json.dumps(report))
        event(t, "cache_invalidated", response_id="b")
        self.assertEqual(list(t.responses())[-1]["cache_invalidation"], "explicit_event")

    def test_sustained_growth_and_missing_breakdown(self):
        t = trace()
        for i in range(4):
            add(t, f"r{i}", 2000 + i * 1200)
        self.assertIn("sustained_growth", list(t.responses())[-1]["transition"]["flags"])
        t.observe("token_usage_record", {"response_id": "z", "model": "other",
                  "usage": {"input_tokens": 9, "output_tokens": 2, "total_tokens": 11}}, None, 6)
        a = forest([t])["agents"][0]
        self.assertIsNone(a["usage"]["cached_input_tokens"])
        self.assertEqual(a["responses"][-1]["transition"]["flags"], ["model_change"])

    def test_legacy_requires_an_exact_increment(self):
        t = trace()
        for total, last in [(100, 100), (100, 100), (300, 100), (13, 13)]:
            event(t, "token_count", info=dict(total_token_usage=values(total), last_token_usage=values(last)))
        rows = list(t.responses())
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["response_id"])
        self.assertEqual(t.observed["unmatched_snapshots"], 2)

    def test_inheritance_invalid_usage_and_conflicts_are_excluded(self):
        a, b = trace("a"), trace("b", "a")
        b.observe("session_meta", header("a"), None, 1)
        add(a, "shared", 10)
        add(b, "shared", 10)
        add(b, "inherited", 50, thread_id="a")
        add(b, "x", 10)
        add(b, "x", 11)
        add(b, "bad", 10, 11)
        add(b, "good", 25, 4)
        report = forest([a, b])
        self.assertEqual(report["ambiguous_response_ids"], 1)
        self.assertEqual(report["unique_usage"]["total_tokens"], 34)
        self.assertEqual(report["agents"][1]["thread_id"], "b")
        self.assertEqual(report["agents"][1]["coverage"]["inherited_events"], 1)

    def test_delegation_union_and_repeated_activity(self):
        parent, left, right = trace("p"), trace("l", "p"), trace("r", "p")
        for t, start, end in ((parent, 1, 12), (left, 4, 17), (right, 4, 16)):
            event(t, "task_started", start, turn_id=t.thread,
                  turn_attribution={"parent_turn_id": t.parent})
            t.observe("response_item", {"type": "message", "role": "user",
                      "content": [{"type": "input_text", "text": "secret query"}]}, None, 2)
            event(t, "item_completed", item={"type": "command_execution", "command": ["secret"],
                                              "cwd": "local", "exit_code": 0, "aggregated_output": "private"})
            add(t, t.thread, 6000 if t.parent else 100)
            event(t, "item_completed", item={"type": "mcp_tool_call", "status": "failed"})
            event(t, "task_complete", end, turn_id=t.thread, last_agent_message="secret answer")
        report = forest([parent, left, right], root="p")
        self.assertEqual(report["active_ms"], 16000)
        self.assertEqual(report["unique_usage"]["total_tokens"], 12127)
        agent = report["agents"][-1]
        self.assertEqual(agent["responses"][0]["parent_turn_id"], "p")
        self.assertEqual(agent["tool_failure_signals"], 1)
        self.assertIsNone(agent["task_success"])
        self.assertEqual(set(agent["signals"]), {"same_request", "same_observed_result",
                                                  "same_operation_and_result", "large_relative_to_parent"})
        self.assertNotRegex(json.dumps(report), "secret|private")
        with self.assertRaises(ValueError):
            forest([trace("x", "y"), trace("y", "x")])
        with self.assertRaises(ValueError):
            forest([parent, trace("other")], root="p")

    def test_nested_intervals_never_remove_elapsed_time(self):
        parent, left, right = trace("p"), trace("left","p"), trace("right","p")
        for t, spans in ((parent, [(1,20),(25,32)]), (left, [(4,9),(13,15)]),
                         (right, [(4,9),(7,7),(14,26)])):
            for n,(start,end) in enumerate(spans):
                turn = f"{t.thread}-{n}"
                event(t,"task_started",start,turn_id=turn)
                event(t,"task_complete",end,turn_id=turn)
        self.assertEqual(forest([parent,left])["active_ms"],26000)
        self.assertEqual(forest([right,parent,left])["active_ms"],31000)
        self.assertEqual(forest([left,right,parent])["active_ms"],31000)

    def test_all_short_interval_pairs_against_a_discrete_clock(self):
        clock = [(a,b) for a in range(6) for b in range(a,7)]
        t = trace()
        self.assertIsNone(forest([t])["active_ms"])
        for span in clock:
            for other in clock:
                t.intervals = [span,other]
                expected = len(set(range(*span)) | set(range(*other)))
                self.assertEqual(forest([t])["active_ms"],expected,(span,other))

    def test_structured_guardian_pascal_case_and_missing_predecessor(self):
        t = trace()
        event(t, "task_started", 1, turn_id="x")
        item = {"type":"CommandExecution", "id":"call", "exit_code":1}
        event(t, "item_completed", item=item)
        event(t, "item_completed", item=item)
        event(t, "item_completed", item={"type":"McpToolCall", "status":"failed", "error":"private"})
        add(t, "first", 1024, 800)
        event(t, "raw_response_completed", response_id="g", token_usage=values(250),
              guardian={"model":"codex-auto-review", "parent_turn_id":"x", "incomplete_error":None})
        add(t, "second", 8192, 0, previous_response_id="unavailable")
        event(t, "task_complete", 4, turn_id="x")
        event(t, "task_complete", 5, turn_id="x")
        report = forest([t])
        self.assertEqual(report["guardian_usage"]["total_tokens"],259)
        self.assertIsNone(report["subagent_usage"])
        agent, = report["agents"]
        self.assertEqual(agent["tool_failure_signals"],2)
        self.assertEqual(agent["active_ms"],3000)
        self.assertEqual(agent["completed_turns"],1)
        self.assertEqual(agent["coverage"]["duplicate_items"],1)
        self.assertEqual(agent["responses"][1]["parent_turn_id"],"x")
        self.assertEqual(agent["responses"][2]["transition"]["flags"],["missing_predecessor"])
        self.assertNotIn("private",json.dumps(report))

    def test_review_thread_and_positive_duplicate_cost_are_not_proof(self):
        parent, left, right = trace("p"), trace("left","p"), trace("right","p")
        review = ResponseTrace()
        review.observe("session_meta", dict(header("g","p"),thread_source="guardian_review"),None,0)
        for t in (left,right,review):
            event(t,"task_started",1,turn_id=t.thread)
            t.observe("response_item",{"type":"message","role":"user",
                      "content":[{"type":"input_text","text":"fixture"}]},None,2)
            add(t,t.thread,100)
            event(t,"task_complete",10,turn_id=t.thread,last_agent_message="same")
        report=forest([parent,left,right,review])
        self.assertEqual(report["roles"],{"root":1,"subagent":2,"guardian":1})
        self.assertEqual(report["guardian_usage"]["input_tokens"],100)
        self.assertEqual(report["subagent_usage"]["input_tokens"],200)
        hit,=report["duplicate_delegation_candidates"]
        self.assertEqual(hit["observed_tokens"],109)
        self.assertIsNone(hit["causal_waste"])
        self.assertIsNone(report["unnecessary_delegations_proven"])

    @staticmethod
    def mirrored_review():
        parent = trace("p")
        review = ResponseTrace()
        review.observe("session_meta", dict(header("g", "p"), thread_source="guardian_review"), None, 0)
        event(parent, "task_started", 1, turn_id="outer")
        event(review, "task_started", 2, turn_id="inner", root_turn_id="outer",
              turn_attribution={"parent_turn_id": "outer"})
        add(parent, "answer", 100)
        event(parent, "raw_response_completed", response_id="r", token_usage=values(250),
              guardian={"model": "same", "parent_turn_id": "outer"})
        add(review, "r", 250, turn_id="inner", root_turn_id="outer")
        return parent, review

    def test_one_guardian_charge_independent_of_order_or_selection(self):
        parent, review = self.mirrored_review()
        for traces in ([parent, review], [review, parent], [parent]):
            report = forest(traces)
            self.assertEqual(report["ambiguous_response_ids"], 0)
            self.assertEqual(report["mirrored_guardian_responses"], len(traces) - 1)
            self.assertEqual(report["guardian_usage"]["total_tokens"], 259)
            self.assertEqual(report["unique_usage"]["total_tokens"], 368)
            self.assertIsNone(report["subagent_usage"])
            root = next(r for r in report["agents"] if r["role"] == "root")
            self.assertEqual(root["coverage"]["mirrored_guardian_responses"], len(traces) - 1)
            self.assertEqual(root["usage"]["total_tokens"], 109 if len(traces) == 2 else 368)
        self.assertEqual(forest([review])["unique_usage"]["total_tokens"], 259)

    def test_unverified_guardian_identity_remains_ambiguous(self):
        for bad in ("parent", "session", "review_thread", "root_turn_id", "parent_turn",
                    "model", "usage", "invalid", "source", "third"):
            with self.subTest(bad=bad):
                parent, review = self.mirrored_review()
                traces = [parent, review]
                if bad == "third":
                    extra = trace("other")
                    add(extra, "r", 250)
                    traces.append(extra)
                elif bad in ("parent", "session", "review_thread"):
                    setattr(review, bad, None if bad != "review_thread" else False)
                elif bad == "usage":
                    review.rows["r"]["cached_input_tokens"] = 1
                elif bad == "parent_turn":
                    review.parent_turns.clear()
                elif bad == "invalid":
                    review.invalid.add("r")
                else:
                    review.rows["r"][bad] = "unknown"
                report = forest(traces)
                self.assertEqual(report["ambiguous_response_ids"], 1)
                self.assertEqual(report["mirrored_guardian_responses"], 0)
                self.assertEqual(report["unique_usage"]["total_tokens"], 109)
                self.assertIsNone(report["guardian_usage"])

    def test_read_only_native_tree_and_stale_edge(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "sessions"
            source.mkdir()
            state = root / "state.sqlite"
            with closing(sqlite3.connect(state)) as db:
                db.executescript("create table threads(id,rollout_path);"
                                 "create table thread_spawn_edges(parent_thread_id,child_thread_id,status);"
                                 "insert into thread_spawn_edges values('p','q','closed'),('p','absent','closed');")
                for tid, parent in (("p", None), ("q", "p")):
                    path = source / (tid+".jsonl")
                    doc = [("session_meta", header(tid, parent)), ("token_usage_record", response("r"+tid, 100))]
                    path.write_text("".join(json.dumps(dict(type=k, payload=p))+"\n" for k,p in doc))
                    db.execute("INSERT INTO threads VALUES(?,?)", (tid, str(path)))
                db.commit()
            original = state.read_bytes()
            report = query_responses("p", state=state, source_root=source, tree=True, db=root/"unused")
            self.assertEqual(report["missing_threads"], ["absent"])
            self.assertEqual(report["unique_usage"]["total_tokens"], 218)
            self.assertEqual(state.read_bytes(), original)
            self.assertFalse((root/"unused").exists())
            path.unlink()
            path.symlink_to(source/"p.jsonl")
            report = query_responses("p", state=state, source_root=source, tree=True, db=root/"unused")
            self.assertEqual(report["missing_threads"], ["absent", "q"])
            self.assertEqual(read_trace(source/"p.jsonl").thread, "p")
