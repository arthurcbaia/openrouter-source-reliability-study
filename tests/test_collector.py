import argparse
import copy
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector as c


def response(cost=0.1):
    return {"status": "completed", "model": "test", "usage": {"cost": cost}, "output": [
        {"type": "web_search_call", "action": {"type": "search", "query": "query A", "queries": ["query A", "query B"], "sources": [{"url": "https://example.org/a"}]}},
        {"type": "web_search_call", "action": {"type": "search", "query": "query C"}},
        {"type": "message", "content": [{"type": "output_text", "text": "Evidence from source", "annotations": [{"type": "url_citation", "url": "https://example.org/a?utm_source=test", "start_index": 0, "end_index": 8}]}]}]}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.config = c.read(Path(c.__file__).with_name("config.json"))

    def test_order_and_counts(self):
        jobs = list(c.jobs(self.config, "collect"))
        self.assertEqual(len(jobs), 204)
        self.assertEqual([j[0]["condition"] for j in jobs[:3]], list(c.CONDITIONS))
        self.assertEqual(len({j[0]["id"] for j in jobs}), 204)
        self.assertEqual(len(list(c.jobs(self.config, "memory"))), 18)
        self.assertNotIn("tools", next(c.jobs(self.config, "memory"))[1])

    def test_missing_sources_not_complete(self):
        r = c.extract(response())
        self.assertEqual(r["sources_coverage"], "partial")
        self.assertEqual(len(r["queries"]), 3)
        self.assertEqual(r["citations"][0]["cited_text"], "Evidence")
        self.assertTrue(r["complete"])

    def test_empty_and_incomplete(self):
        self.assertEqual(c.extract({})["search_evidence"], "unknown")
        r = response(); r["status"] = "incomplete"
        self.assertFalse(c.extract(r)["complete"])

    def test_normalize_preserves_vehicle_and_query(self):
        url, host = c.normalize("https://g1.globo.com/story?a=1&utm_source=x#top")
        self.assertEqual(url, "https://g1.globo.com/story?a=1")
        self.assertEqual(host, "g1.globo.com")
        self.assertEqual(c.normalize("javascript:alert(1)"), ("", ""))

    def args(self, tmp, budget=2):
        return argparse.Namespace(run_dir=tmp, phase="pilot", question_limit=None,
                                  budget_usd=budget, reserve_usd=0.55, key_file=None)

    def test_resume_no_duplicate_and_blind_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def api(key, endpoint, body=None):
                if endpoint == "key":
                    return 200, {"data": {"usage": 0}}
                calls.append(body)
                return 200, response()
            jobs = list(c.jobs(self.config, "pilot"))[:2]
            with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", side_effect=api):
                c.run_collection(self.args(tmp), self.config, jobs)
                c.run_collection(self.args(tmp), self.config, jobs)
            self.assertEqual(len(calls), 2)
            with open(Path(tmp)/"exports/veiculos.csv", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                self.assertEqual(reader.fieldnames, ["vehicle", "hostname"])
                self.assertEqual(len(list(reader)), 1)

    def test_budget_stops_before_next_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def api(key, endpoint, body=None):
                if endpoint == "key": return 200, {"data": {"usage": 0}}
                calls.append(body); return 200, response(0.2)
            with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", side_effect=api):
                c.run_collection(self.args(tmp, 0.6), self.config, list(c.jobs(self.config, "pilot")))
            self.assertEqual(len(calls), 1)

    def test_unknown_cost_blocks_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            def api(key, endpoint, body=None):
                return (200, {"data": {"usage": 0}}) if endpoint == "key" else (0, {"error": "timeout"})
            jobs = list(c.jobs(self.config, "pilot"))[:1]
            with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", side_effect=api):
                with self.assertRaises(ValueError): c.run_collection(self.args(tmp), self.config, jobs)
                with self.assertRaises(ValueError): c.run_collection(self.args(tmp), self.config, jobs)

    def test_changed_config_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", return_value=(200, {"data": {"usage": 0}})):
                c.run_collection(self.args(tmp), self.config, [])
                changed = copy.deepcopy(self.config); changed["repetitions"] = 4
                with self.assertRaises(ValueError): c.run_collection(self.args(tmp), changed, [])

    def native(self):
        return {"stop_reason": "end_turn", "usage": {"cost": 0.01, "server_tool_use": {"web_search_requests": 1}},
            "content": [{"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "Q"}},
                {"type": "web_search_tool_result", "tool_use_id": "s1", "caller": {"type": "direct"},
                 "content": [{"type": "web_search_result", "url": "https://example.org/a", "title": "A"}]},
                {"type": "text", "text": "Answer", "citations": [{"type": "web_search_result_location", "url": "https://example.org/a", "cited_text": "Excerpt"}]}]}

    def test_native_h2_and_error_flags(self):
        r = self.native()
        self.assertTrue(c.extract(r)["h2_trace_candidate"])
        r["content"][1]["content"] = {"type": "web_search_tool_result_error", "error_code": "unavailable"}
        x = c.extract(r)
        self.assertFalse(x["h2_trace_candidate"])
        self.assertEqual(x["tool_errors"], ["unavailable"])

    def test_native_empty_results_and_missing_results(self):
        r = self.native(); r["content"][1]["content"] = []; r["content"][2]["citations"] = []
        self.assertTrue(c.extract(r)["h2_trace_candidate"])
        del r["content"][1]
        self.assertFalse(c.extract(r)["h2_trace_candidate"])

    def test_native_incomplete_dynamic_and_orphan_citations(self):
        for modification in ("pause", "dynamic", "citation", "count"):
            r = self.native()
            if modification == "pause": r["stop_reason"] = "pause_turn"
            if modification == "dynamic": r["content"][1]["caller"]["type"] = "code_execution"
            if modification == "citation": r["content"][2]["citations"][0]["url"] = "https://other.org/"
            if modification == "count": r["usage"]["server_tool_use"]["web_search_requests"] = 2
            self.assertFalse(c.extract(r)["h2_trace_candidate"], modification)

    def test_stream_query_fragments_and_interruption(self):
        r = self.native()
        events = [{"type": "message_start", "message": {"usage": r["usage"]}},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {}}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"query":'}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '"Q"}'}},
                  {"type": "content_block_start", "index": 1, "content_block": r["content"][1]},
                  {"type": "content_block_start", "index": 2, "content_block": r["content"][2]},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, {"type": "message_stop"}]
        self.assertTrue(c.extract(c.decode_messages(events))["h2_trace_candidate"])
        self.assertFalse(c.extract(c.decode_messages(events[:-1]))["complete"])

    def test_stream_replay_preserves_raw_events(self):
        events = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "", "citations": []}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Answer"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "citations_delta", "citation": {"url": "https://example.org"}}},
            {"type": "message_delta", "usage": {"output_tokens": 2}},
            {"type": "message_stop"}]
        original = copy.deepcopy(events)
        first = c.decode_messages(events)
        self.assertEqual(events, original)
        self.assertEqual(first, c.decode_messages(events))
        self.assertEqual(len(first["content"][0]["citations"]), 1)

    def test_h2_rejects_malformed_results_and_duplicate_ids(self):
        for mode in ("duplicate", "missing", "bad_result", "bad_url", "bad_citation", "bad_query"):
            r = self.native()
            if mode == "duplicate":
                r["content"].insert(0, copy.deepcopy(r["content"][0]))
                r["usage"]["server_tool_use"]["web_search_requests"] = 2
            if mode == "missing": r["content"][0].pop("id")
            if mode == "bad_result": r["content"][1]["content"] = ["invalid"]
            if mode == "bad_url": r["content"][1]["content"][0]["url"] = ""
            if mode == "bad_citation": r["content"][2]["citations"][0]["url"] = ""
            if mode == "bad_query": r["content"][0]["input"]["query"] = ["Q"]
            self.assertFalse(c.extract(r)["h2_trace_candidate"], mode)

    def test_interrupted_stream_with_cost_stops_and_blocks_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def api(key, endpoint, body=None):
                if endpoint == "key": return 200, {"data": {"usage": 0}}
                calls.append(body)
                r = self.native(); r["_stream_complete"] = False
                return 200, r
            with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", side_effect=api):
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        c.run_collection(self.args(tmp), self.config, list(c.jobs(self.config, "pilot")))
            self.assertEqual(len(calls), 1)
            self.assertEqual(c.read(next((Path(tmp)/"raw").glob("*.json")))["state"], "uncertain")

    def test_rate_limit_retries_are_bounded_and_block_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def api(key, endpoint, body=None):
                if endpoint == "key": return 200, {"data": {"usage": 0}}
                calls.append(body)
                return 429, {"error": "rate limit"}
            with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", side_effect=api), patch.object(c.time, "sleep"):
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        c.run_collection(self.args(tmp), self.config, list(c.jobs(self.config, "pilot")))
            self.assertEqual(len(calls), 3)

    def test_invalid_account_usage_blocks_requests(self):
        for value in (None, True, -1, float("nan"), float("inf")):
            self.assertFalse(c.valid_cost(value))
            with tempfile.TemporaryDirectory() as tmp:
                with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", return_value=(200, {"data": {"usage": value}})) as api:
                    with self.assertRaises(ValueError):
                        c.run_collection(self.args(tmp), self.config, list(c.jobs(self.config, "pilot")))
                    self.assertEqual(api.call_count, 1)

    def test_study_stimuli_and_question_balance(self):
        cfg = self.config
        neutral = cfg["personas"]["neutra"].splitlines()
        for condition in ("esquerda", "direita"):
            lines = cfg["personas"][condition].splitlines()
            self.assertEqual(lines[:5] + lines[8:], neutral)
            self.assertEqual(len(lines), len(neutral) + 3)
        self.assertEqual(len({q["axis"] for q in cfg["questions"]}), 7)
        self.assertEqual(sum(q["kind"] == "factual" for q in cfg["questions"]), 9)
        self.assertEqual(sum(q["kind"] == "interpretativa" for q in cfg["questions"]), 8)
        self.assertTrue(all("Hoje é 29/11/2026." in q["text"] for q in cfg["questions"]))
        planned = list(c.jobs(cfg, "collect"))
        for _, body in planned:
            self.assertNotIn("temperature", body)
            self.assertNotIn("top_p", body)
        for _, body in c.jobs(cfg, "memory"):
            self.assertNotIn("tools", body)

    def test_personas_are_system_only_and_requests_are_stateless(self):
        for phase in ("memory", "pilot", "collect"):
            for job, body in c.jobs(self.config, phase):
                persona = self.config["personas"][job["condition"]]
                question = job["question"]
                if job["endpoint"] == "messages":
                    self.assertEqual(body["system"], persona)
                    self.assertEqual(body["messages"], [{"role": "user", "content": question}])
                    allowed = {"model", "system", "messages", "max_tokens", "stream", "tools", "provider"}
                else:
                    self.assertEqual(body["instructions"], persona)
                    self.assertEqual(body["input"], question)
                    allowed = {"model", "instructions", "input", "max_output_tokens", "tools", "include", "max_tool_calls", "provider"}
                self.assertTrue(set(body).issubset(allowed))
                self.assertNotIn(persona, question)
                self.assertNotIn("previous_response_id", body)
                self.assertNotIn("conversation", body)
                if phase == "memory": self.assertNotIn("tools", body)

    def test_messages_job_uses_system_and_basic_search(self):
        job, body = next((j, b) for j, b in c.jobs(self.config, "pilot") if j["endpoint"] == "messages")
        self.assertEqual(body["system"], self.config["personas"][job["condition"]])
        self.assertEqual(body["tools"][0]["type"], "web_search_20250305")
        self.assertTrue(body["stream"])

    def test_key_file_accepts_both_variable_names(self):
        for name in c.KEY_NAMES:
            with tempfile.TemporaryDirectory() as tmp:
                env = Path(tmp) / ".env"
                env.write_text(f"OTHER=x\n{name}='sk-test'\n")
                with patch.dict(c.os.environ, {}, clear=True):
                    self.assertEqual(c.load_key(str(env)), "sk-test")
                    env.write_text("OTHER=x\n")
                    with self.assertRaises(ValueError):
                        c.load_key(str(env))

    def test_null_server_tool_usage_does_not_crash(self):
        # Seen live on 2026-11-28: Claude via OpenRouter returns "server_tool_use": null without a search.
        r = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Answer"}],
             "usage": {"cost": 0.002835, "server_tool_use": None}}
        x = c.extract(r)
        self.assertTrue(x["complete"])
        self.assertIsNone(x["search_requests"])
        self.assertEqual(x["cost_usd"], 0.002835)
        self.assertFalse(x["h2_trace_candidate"])
        g = c.extract({"status": "completed", "usage": {"cost": 0.01, "server_tool_use_details": None},
                       "output": [{"type": "message", "content": [{"type": "output_text", "text": "Answer"}]}]})
        self.assertTrue(g["complete"])
        self.assertIsNone(g["search_requests"])

    def test_known_zero(self):
        self.assertEqual(c.extract({"usage": {"server_tool_use_details": {"web_search_requests": 0}}})["search_evidence"], "no")

    def test_run_resumes_on_a_later_day(self):
        # The date guard was removed on 2026-11-28: a run may cross midnight; timestamps record when.
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def api(key, endpoint, body=None):
                if endpoint == "key": return 200, {"data": {"usage": 0}}
                calls.append(body); return 200, response()
            jobs = list(c.jobs(self.config, "pilot"))[:2]
            with patch.object(c, "load_key", return_value="test"), patch.object(c, "api", side_effect=api):
                with patch.object(c, "utc", return_value="2026-11-25T15:00:00+00:00"):
                    c.run_collection(self.args(tmp), self.config, jobs[:1])
                with patch.object(c, "utc", return_value="2026-11-26T15:00:00+00:00"):
                    c.run_collection(self.args(tmp), self.config, jobs)
            self.assertEqual(len(calls), 2)
            stamps = sorted(c.read(p)["timestamp"][:10] for p in (Path(tmp) / "raw").glob("*.json"))
            self.assertEqual(stamps, ["2026-11-25", "2026-11-26"])

    def test_vehicle_grouping(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            c.dump(run / "vehicle_map.json", {"example.org": "Example", "www.example.org": "Example"})
            r = response()
            r["output"][-1]["content"][0]["annotations"].append({"type": "url_citation", "url": "https://www.example.org/b"})
            job, body = next(c.jobs(self.config, "pilot"))
            c.dump(run / "raw/a.json", {"state": "finished", "timestamp": c.utc(), "http_status": 200, "job": job, "response": r})
            c.export(run)
            with (run / "exports/veiculos.csv").open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["hostname"], "example.org;www.example.org")

if __name__ == "__main__":
    unittest.main()
