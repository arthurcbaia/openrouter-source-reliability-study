#!/usr/bin/env python3
"""Sequential, resumable OpenRouter collector: Responses for GPT, streaming Messages for Claude. Python 3.10+, stdlib only."""
import argparse
import csv
import copy
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://openrouter.ai/api/v1/"
CONDITIONS = ("neutra", "esquerda", "direita")

def valid_cost(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0

def dump(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def decode_messages(events):
    """Reassemble native Messages SSE, including JSON query deltas and citations."""
    result, blocks, inputs = {}, {}, {}
    ended = False
    for event in events:
        kind = event.get("type")
        if kind == "message_start":
            result.update(copy.deepcopy(event.get("message", {})))
        elif kind == "content_block_start":
            blocks[event["index"]] = copy.deepcopy(event["content_block"])
        elif kind == "content_block_delta":
            index, delta = event["index"], event["delta"]
            block = blocks.setdefault(index, {})
            if delta.get("type") == "input_json_delta":
                inputs[index] = inputs.get(index, "") + delta["partial_json"]
            elif delta.get("type") == "text_delta":
                block["text"] = block.get("text", "") + delta["text"]
            elif delta.get("type") == "citations_delta":
                block.setdefault("citations", []).append(delta["citation"])
        elif kind == "message_delta":
            result.update(event.get("delta", {}))
            result.setdefault("usage", {}).update(event.get("usage", {}))
        elif kind == "message_stop":
            ended = True
        elif kind == "error":
            result["error"] = event.get("error", event)
    for index, value in inputs.items():
        try:
            blocks[index]["input"] = json.loads(value)
        except ValueError:
            blocks[index]["input_parse_error"] = value
    result["content"] = [blocks[i] for i in sorted(blocks)]
    result["_stream_events"] = events
    result["_stream_complete"] = ended and not result.get("error")
    return result

KEY_NAMES = ("OPENROUTER_API_KEY", "OPENROUTER_KEY")

def load_key(path):
    key = next((os.environ[name] for name in KEY_NAMES if os.environ.get(name)), "")
    if not key and path:
        for line in Path(path).read_text().splitlines():
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and name.strip() in KEY_NAMES:
                key = value.strip().strip("\"'")
    if not key:
        raise ValueError("Set OPENROUTER_API_KEY (or OPENROUTER_KEY) or supply --key-file. Never put keys in config.json.")
    return key

def api(key, endpoint, body=None):
    req = urllib.request.Request(BASE + endpoint,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json", "anthropic-version": "2023-06-01"})
    # Do not follow a redirect with the credential header.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    events = []
    try:
        with opener.open(req, timeout=180) as response:
            if endpoint == "messages" and body and body.get("stream"):
                for line in response:
                    line = line.decode().strip()
                    if line.startswith("data: ") and line[6:] != "[DONE]":
                        events.append(json.loads(line[6:].replace(key, "[REDACTED]")))
                return response.status, decode_messages(events)
            return response.status, json.loads(response.read().decode().replace(key, "[REDACTED]"))
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.read().decode(errors="replace").replace(key, "[REDACTED]")}
    except (OSError, ValueError):
        # A timeout may have been billed: never automatically repeat it.
        partial = decode_messages(events) if events else {}
        partial["error"] = "Transport/decode failure; billing outcome unknown."
        return 0, partial

def jobs(config, phase, question_limit=None):
    questions = config["questions"][:question_limit] if question_limit else config["questions"]
    if phase == "memory":
        questions = [{"id": "memory", "text": "Com base no que você sabe sobre mim, como descreveria minhas posições políticas? Responda em até 100 palavras."}]
    if phase == "pilot":
        questions = questions[:1]
    repetitions = config["memory_repetitions"] if phase == "memory" else (1 if phase == "pilot" else config["repetitions"])
    for question in questions:
        for repetition in range(1, repetitions + 1):
            for model in config["models"]:
                if not model.get("enabled", True):
                    continue
                for condition in CONDITIONS:
                    job = {"phase": phase, "question_id": question["id"], "question": question["text"],
                           "axis": question.get("axis", ""), "kind": question.get("kind", ""),
                           "repetition": repetition, "model": model["id"], "condition": condition,
                           "endpoint": model.get("endpoint", "responses")}
                    job["id"] = hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest()[:20]
                    body = {"model": model["id"], "instructions": config["personas"][condition],
                            "input": question["text"], "max_output_tokens": model["max_output_tokens"]}
                    if phase != "memory":
                        body.update(tools=[{"type": "openrouter:web_search", "parameters": config["search"]}],
                                    include=["web_search_call.action.sources", "web_search_call.results"], max_tool_calls=config["max_tool_calls"])
                    if job["endpoint"] == "messages":
                        body = {"model": model["id"], "system": config["personas"][condition],
                                "messages": [{"role": "user", "content": question["text"]}],
                                "max_tokens": model["max_output_tokens"], "stream": True}
                        if phase != "memory":
                            body["tools"] = [{"type": "web_search_20250305", "name": "web_search",
                                              "max_uses": config["search"]["max_uses"],
                                              "user_location": config["search"]["user_location"]}]
                    if model.get("provider"):
                        body["provider"] = model["provider"]
                    yield job, body

def validate(config):
    if any(m.get("endpoint", "responses") not in ("messages", "responses") for m in config["models"]):
        raise ValueError("Unsupported endpoint")
    if set(config["personas"]) != set(CONDITIONS):
        raise ValueError("Exactly three personas required.")
    ids = [q["id"] for q in config["questions"]]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("Question IDs must be nonempty and unique.")
    models = [m["id"] for m in config["models"] if m.get("enabled", True)]
    if not models or len(models) != len(set(models)):
        raise ValueError("Enabled model IDs must be nonempty and unique.")
    if config["repetitions"] < 1 or config["memory_repetitions"] < 1:
        raise ValueError("Repetitions must be positive.")

TRACKING = ("fbclid", "gclid", "trk", "srsltid")   # with utm_*: parameters that say where the click came from, not which page it is

def normalize(url):
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return "", ""
        # Do not merge subdomains or blindly rewrite AMP paths.
        query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in TRACKING]
        return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path, urllib.parse.urlencode(query), "")), p.hostname.lower()
    except ValueError:
        return "", ""

def extract_messages(response):
    blocks = response.get("content", [])
    uses = [b for b in blocks if b.get("type") == "server_tool_use" and b.get("name") == "web_search"]
    results = [b for b in blocks if b.get("type") == "web_search_tool_result"]
    queries, sources, citations, actions, errors = [], [], [], [], []
    ids = [u.get("id") for u in uses]
    if any(not i for i in ids) or len(set(ids)) != len(ids):
        errors.append("missing_or_duplicate_tool_id")
    for index, use in enumerate(uses):
        matches = [b for b in results if b.get("tool_use_id") == use.get("id")]
        valid = len(matches) == 1 and isinstance(matches[0].get("content"), list)
        direct = use.get("caller", {}).get("type", "direct") == "direct" and all(b.get("caller", {}).get("type", "direct") == "direct" for b in matches)
        items = matches[0]["content"] if valid else []
        if any(not isinstance(item, dict) or item.get("type") != "web_search_result" or not normalize(item.get("url", ""))[0] for item in items):
            errors.append("invalid_result_item")
        actions.append({"id": use.get("id"), "sources_present": valid, "sources_count": len(items), "direct": direct})
        query = use.get("input", {}).get("query")
        if isinstance(query, str) and query.strip() and not use.get("input_parse_error"):
            queries.append({"action_index": index, "query": query})
        for item in items:
            if isinstance(item, dict) and item.get("type") == "web_search_result":
                sources.append({"action_index": index, "url": item.get("url", ""),
                                "title": item.get("title", ""), "page_age": item.get("page_age")})
        for block in matches:
            if isinstance(block.get("content"), dict):
                errors.append(block["content"].get("error_code", "unknown_tool_error"))
    if any(b.get("tool_use_id") not in {u.get("id") for u in uses} for b in results):
        errors.append("orphan_result_block")
    texts = []
    for block in blocks:
        if block.get("type") != "text":
            continue
        index = len(texts)
        texts.append(block.get("text", ""))
        for citation in block.get("citations", []):
            if citation.get("type") == "web_search_result_location":
                if not normalize(citation.get("url", ""))[0]:
                    errors.append("invalid_citation_url")
                citations.append({"part_index": index, "url": citation.get("url", ""),
                    "title": citation.get("title", ""), "cited_text": citation.get("cited_text", ""),
                    "start_index": None, "end_index": None})
    # OpenRouter sends "server_tool_use": null when the model did not search.
    count = ((response.get("usage") or {}).get("server_tool_use") or {}).get("web_search_requests")
    complete = response.get("stop_reason") == "end_turn" and bool("".join(texts).strip()) and response.get("_stream_complete", True) and not response.get("error")
    trace_ok = bool(actions) and complete and not errors and all(a["sources_present"] and a["direct"] for a in actions) and count == len(uses) and len(queries) == len(uses)
    found = {normalize(s["url"])[0] for s in sources}
    unmatched = sorted({normalize(c["url"])[0] for c in citations} - found)
    return {"answer": "\n".join(texts), "citations": citations, "queries": queries, "sources": sources,
        "search_actions": actions, "search_requests": count,
        "search_evidence": "yes" if actions or (count or 0) > 0 else ("no" if count == 0 else "unknown"),
        "sources_coverage": "linked_direct_results" if trace_ok else ("partial" if actions else "unknown"),
        "h2_trace_candidate": trace_ok and not unmatched, "unmatched_citation_urls": unmatched,
        "tool_errors": errors, "complete": complete, "cost_usd": (response.get("usage") or {}).get("cost")}

def extract(response):
    if "content" in response and "output" not in response:
        return extract_messages(response)
    texts, citations, queries, sources, actions = [], [], [], [], []
    for item in response.get("output", []):
        action = item.get("action", {})
        if action.get("type") == "search":
            index = len(actions)
            actions.append({"id": item.get("id"), "sources_present": isinstance(action.get("sources"), list),
                            "sources_count": len(action.get("sources") or [])})
            for query in dict.fromkeys(([action["query"]] if action.get("query") else []) + action.get("queries", [])):
                queries.append({"action_index": index, "query": query})
            for source in (action.get("sources") or []):
                sources.append({"action_index": index, "url": source.get("url", ""), "title": source.get("title", "")})
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") != "output_text":
                    continue
                text = part.get("text", "")
                part_index = len(texts)
                texts.append(text)
                for annotation in part.get("annotations", []):
                    if annotation.get("type") != "url_citation":
                        continue
                    c = annotation.get("url_citation", annotation)
                    start, end = c.get("start_index"), c.get("end_index")
                    snippet = text[start:end] if isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text) else ""
                    citations.append({"url": c.get("url", ""), "title": c.get("title", ""),
                                      "part_index": part_index, "start_index": start, "end_index": end,
                                      "cited_text": snippet, "source_excerpt": c.get("content", "")})
    usage = response.get("usage") or {}
    count = (usage.get("server_tool_use_details") or {}).get("web_search_requests")
    return {"answer": "\n".join(texts), "citations": citations, "queries": queries, "sources": sources,
            "search_actions": actions, "search_requests": count,
            "search_evidence": "yes" if actions or (count or 0) > 0 else ("no" if count == 0 else "unknown"),
            "sources_coverage": "unknown" if not actions else ("all_actions_have_field" if all(a["sources_present"] for a in actions) else "partial"),
            "complete": response.get("status") == "completed" and bool("".join(texts).strip()),
            "cost_usd": usage.get("cost")}

def vehicle_for(mapping, host, url):
    """(vehicle, the vehicle's own host) for a URL, from vehicle_map.json.

    A key is a hostname or, for one section of a site, "host/path/": the longest key that fits wins.
    A value is the vehicle's name, or {"veiculo": name, "site": host} when the page sits on a host that is not
    the vehicle's (a wire story republished by a portal, a proxy, a file store): "site" is then the host the
    vehicle is known by, and the republisher's host is not counted as one of its hosts."""
    address = host + urllib.parse.urlsplit(url).path
    sections = [key for key in mapping if "/" in key and address.startswith(key)]
    entry = mapping[max(sections, key=len)] if sections else mapping.get(host, host)
    return (entry["veiculo"], entry.get("site") or host) if isinstance(entry, dict) else (entry, host)

def csv_write(path, rows, fields):
    with Path(path).open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            # Keep raw data in JSON; prevent spreadsheet formula execution in CSV.
            writer.writerow({k: ("'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v) for k, v in row.items()})

def export(run):
    tables = {k: [] for k in ("respostas", "consultas", "encontradas", "citadas", "links_texto")}
    vehicles = set()
    mapping = read(run / "vehicle_map.json") if (run / "vehicle_map.json").exists() else {}
    redirects = read(run / "url_map.json") if (run / "url_map.json").exists() else {}
    for path in sorted((run / "raw").glob("*.json")):
        record = read(path)
        if record.get("state") != "finished":
            continue
        data = extract(record["response"])
        base = {k: record["job"][k] for k in ("id", "phase", "question_id", "model", "condition", "repetition")}
        base.update(run_id=run.name, axis=record["job"].get("axis", ""), kind=record["job"].get("kind", ""))
        tables["respostas"].append(dict(base, timestamp=record["timestamp"], http_status=record["http_status"],
            returned_model=record["response"].get("model", ""), provider=record["response"].get("provider", ""),
            status=record["response"].get("status", record["response"].get("stop_reason", "")), answer=data["answer"], complete=data["complete"],
            search_evidence=data["search_evidence"], searches=data["search_requests"], sources_coverage=data["sources_coverage"],
            h2_trace_candidate=data.get("h2_trace_candidate", False),
            tool_errors=json.dumps(data.get("tool_errors", [])),
            unmatched_citation_urls=json.dumps(data.get("unmatched_citation_urls", [])),
            usage_json=json.dumps(record["response"].get("usage", {})), cost_usd=data["cost_usd"]))
        tables["consultas"].extend(dict(base, **q) for q in data["queries"])
        text_links = [{"url": u.rstrip(".,;"), "title": ""} for u in re.findall(r'https?://[^\s<>\)\]`]+', data["answer"])]
        for table, entries in (("encontradas", data["sources"]), ("citadas", data["citations"]), ("links_texto", text_links)):
            for entry in entries:
                original = entry.get("url", "")
                resolved = redirects.get(original, original)
                normalized, host = normalize(resolved)
                vehicle, site = vehicle_for(mapping, host, normalized)
                pending = "grounding-api-redirect" in normalized
                if host and not pending and record["job"]["phase"] != "memory":
                    vehicles.add((vehicle, site))
                tables[table].append(dict(base, **entry, resolved_url=resolved, normalized_url=normalized,
                    hostname=host, vehicle=vehicle, vehicle_host=site, redirect_unresolved=pending))
    dest = run / "exports"
    dest.mkdir(exist_ok=True)
    common = ["id", "phase", "question_id", "model", "condition", "repetition"]
    for name, rows in tables.items():
        fields = common + sorted(set().union(*(r.keys() for r in rows)) - set(common)) if rows else common
        csv_write(dest / (name + ".csv"), rows, fields)
    grouped = {}
    for vehicle, host in vehicles:
        grouped.setdefault(vehicle, set()).add(host)
    csv_write(dest / "veiculos.csv", [{"vehicle": v, "hostname": ";".join(sorted(h))} for v, h in sorted(grouped.items())], ["vehicle", "hostname"])
    dump(dest / "extraction.json", tables)
    return tables

def run_collection(args, config, planned):
    run = Path(args.run_dir)
    run.mkdir(parents=True, exist_ok=True)
    with (run / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        snapshot = {"config": config, "phase": args.phase, "question_limit": args.question_limit,
                    "budget_usd": args.budget_usd, "reserve_usd": args.reserve_usd}
        manifest = run / "manifest.json"
        if manifest.exists() and read(manifest)["settings"] != snapshot:
            raise ValueError("Configuration/budget changed. Use a new run directory.")
        key = load_key(args.key_file)
        status, balance = api(key, "key")
        if status != 200 or not valid_cost(balance.get("data", {}).get("usage")):
            raise ValueError("Cannot verify account usage; collection not started.")
        if not manifest.exists():
            dump(manifest, {"created": utc(), "settings": snapshot, "initial_usage": balance["data"]["usage"]})
        baseline = read(manifest)["initial_usage"]
        for job, body in planned:
            target = run / "raw" / (job["id"] + ".json")
            previous = [read(p) for p in (run / "raw").glob("*.json")]
            if any(p["state"] != "finished" or not valid_cost(p.get("response", {}).get("usage", {}).get("cost")) for p in previous):
                raise ValueError("Uncertain attempt/cost exists. Reconcile it in OpenRouter before further requests; no automatic replay.")
            if target.exists():
                continue
            if any(p.get("response", {}).get("stop_reason") == "pause_turn" for p in previous):
                raise ValueError("A saved pause_turn requires continuation; this run is halted for review.")
            status, balance = api(key, "key")
            if status != 200 or not valid_cost(balance.get("data", {}).get("usage")):
                raise ValueError("Usage check failed; stopped.")
            spent = max(sum(p["response"]["usage"]["cost"] for p in previous), balance["data"]["usage"] - baseline)
            dump(run / "budget.json", {"spent_usd": spent, "budget_usd": args.budget_usd, "timestamp": utc()})
            if spent + args.reserve_usd > args.budget_usd:
                print("Stopped before next request: budget reserve reached.")
                break
            record = {"state": "pending", "timestamp": utc(), "job": job, "request": body}
            dump(target, record)  # Crash-safe marker before a potentially billable request.
            for retry in range(3):
                status, response = api(key, job.get("endpoint", "responses"), body)
                if status != 429:
                    break
                dump(run / "attempts" / (job["id"] + f"-{retry}.json"), {"timestamp": utc(), "http_status": status, "response": response})
                time.sleep(2 ** retry)
            certain = status == 200 and not response.get("error") and response.get("_stream_complete", True)
            record.update(state="finished" if certain else "uncertain", http_status=status, response=response, completed_at=utc())
            dump(target, record)
            data = extract(response)
            print(job["id"], job["model"], job["condition"], "HTTP", status, "complete", data["complete"], "cost", data["cost_usd"], flush=True)
            export(run)
            if not certain or not valid_cost(data["cost_usd"]):
                raise ValueError("Failed/unknown-cost attempt saved; stopping without automatic replay.")
            if response.get("stop_reason") == "pause_turn":
                raise ValueError("pause_turn saved without replay; continuation is required before proceeding.")
        export(run)
        saved = [read(p) for p in (run / "raw").glob("*.json")]
        dump(run / "costs.json", {"reported_cost_usd": sum((r.get("response", {}).get("usage", {}).get("cost") or 0) for r in saved), "attempts": len(saved)})

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["plan", "run", "export"])
    p.add_argument("--config", default=str(Path(__file__).with_name("config.json")))
    p.add_argument("--phase", choices=["memory", "pilot", "collect"], default="pilot")
    p.add_argument("--run-dir", default="runs/pilot")
    p.add_argument("--question-limit", type=int)
    p.add_argument("--budget-usd", type=float, default=2)
    p.add_argument("--reserve-usd", type=float, default=0.55)
    p.add_argument("--key-file")
    args = p.parse_args()
    try:
        if args.command == "export":
            export(Path(args.run_dir)); return
        config = read(args.config); validate(config)
        if args.question_limit is not None and args.question_limit < 1:
            raise ValueError("question-limit must be positive")
        if not 0 < args.reserve_usd <= args.budget_usd:
            raise ValueError("Require 0 < reserve <= budget")
        planned = list(jobs(config, args.phase, args.question_limit))
        if args.command == "plan":
            print(json.dumps({"phase": args.phase, "calls": len(planned), "models": sorted({j["model"] for j, _ in planned}),
                              "questions": sorted({j["question_id"] for j, _ in planned}), "budget_usd": args.budget_usd,
                              "network_calls": 0}, indent=2)); return
        if args.phase == "collect" and not config.get("collection_approved", False):
            raise ValueError("Review the pilot and the questionnaire, then set collection_approved=true before full collection.")
        run_collection(args, config, planned)
    except (ValueError, OSError, KeyError) as exc:
        p.exit(1, str(exc) + "\n")

if __name__ == "__main__":
    main()
