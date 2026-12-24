"""Conversations use the existing scanner queue. Each reply stores only its own inputs."""

import json
from unicodedata import category

from common import encode

QUESTION_LIMIT = 1200
CONTEXT_TURNS = 6
PAGE_TURNS = 20
FOLLOWUPS = "kind='chat' AND json_extract(input,'$.analysis_id')=?"


def question_text(value, required=False):
    if not isinstance(value, str) or any(
        c not in "\r\n\t" and category(c) in {"Cc", "Cs"} for c in value
    ):
        raise ValueError("Dotaz musí být prostý text.")
    value = value.strip()
    if required and not value:
        raise ValueError("Napište otázku k analýze.")
    if len(value) > QUESTION_LIMIT:
        raise ValueError(f"Dotaz může mít nejvýše {QUESTION_LIMIT} znaků.")
    return value


def analysis(db, key):
    if not isinstance(key, str):
        raise ValueError("Neplatný identifikátor analýzy.")
    row = db.execute("SELECT rowid AS seq,* FROM jobs WHERE id=? AND kind!='chat'", (key,)).fetchone()
    if not row:
        raise ValueError("Analýza nebyla nalezena.")
    return row


def turns(db, key, limit, before=2**63 - 1):
    return db.execute(
        f"SELECT rowid AS seq,* FROM jobs WHERE {FOLLOWUPS} AND rowid<? ORDER BY rowid DESC LIMIT ?",
        (key, before, limit),
    ).fetchall()


def check_previous(db, root, previous_id, question, iq_event_id=None, raw_paths=None):
    """Serialize replies to one analysis, including concurrent submissions from another tab."""
    last = next(iter(turns(db, root["id"], 1)), root)
    if last["id"] != previous_id:
        data = json.loads(last["input"])
        if (
            last["kind"] == "chat"
            and data["previous_id"] == previous_id
            and data["question"] == question
            and data.get("iq_summary", {}).get("event_id") == iq_event_id
            and data.get("raw_paths", []) == (raw_paths or [])
        ):
            return last["id"]  # An identical request can safely be retried after a network error.
        raise ValueError("Chat se mezitím změnil. Před odesláním si přečtěte poslední odpověď.")
    if last["state"] != "done":
        raise ValueError("Nejdřív počkejte na odpověď AI.")


def saved_evidence(db, key, base):
    """Keep earlier numerical findings usable when the underlying minute files have expired."""
    known = {}
    for data in [base, *(json.loads(r["input"]) for r in turns(db, key, CONTEXT_TURNS))]:
        for item in data.get("frequency_data", []):
            if item["current"]:
                known[(round(item["from_mhz"] * 1e6), round(item["to_mhz"] * 1e6))] = item
    return known


def thread(store, key, before=2**63 - 1):
    with store.lock:
        root = analysis(store.db, key)
        recent = turns(store.db, key, PAGE_TURNS + 1, before)

    def message(row):
        data = json.loads(row["input"])
        return {
            **{
                k: row[k]
                for k in (
                    "id",
                    "seq",
                    "created",
                    "state",
                    "attempt",
                    "error",
                    "due",
                    "finished",
                    "backend",
                    "elapsed",
                )
            },
            "question": data.get("question"),
            "iq_summary": data.get("iq_summary"),
            "raw_sources": data.get("raw_sources", []),
            "raw_result": data.get("raw_result"),
            "frequency_data": data.get("frequency_data", []),
            "result": json.loads(row["result"]) if row["result"] else None,
        }

    base = json.loads(root["input"])
    bands = sorted({r["band"] for r in base["measurements"]})
    return {
        "id": root["id"],
        "kind": root["kind"],
        "start": root["start"],
        "end": root["end"],
        "bands": bands,
        "iq_events": store.iq.options(root["start"], root["end"], bands),
        "original": message(root),
        "replies": [message(row) for row in reversed(recent[:PAGE_TURNS])],
        "has_older": len(recent) > PAGE_TURNS,
    }


def model_input(db, job):
    """Rebuild a bounded context from the immutable original and completed replies only."""
    data = json.loads(job["input"])
    if job["kind"] != "chat":
        return data
    key = data["analysis_id"]
    root = analysis(db, key)
    base = json.loads(root["input"])
    previous = turns(db, key, CONTEXT_TURNS + 1, job["seq"])
    context = {
        "original_kind": root["kind"],
        "original_question": base.pop("question", None),
        "original_result": json.loads(root["result"]),
        "earlier_replies_omitted": len(previous) > CONTEXT_TURNS,
        "recent": [
            {"question": json.loads(row["input"])["question"], "answer": json.loads(row["result"])}
            for row in reversed(previous[:CONTEXT_TURNS])
        ],
    }
    # Keep the last numerical selection for references such as "and when was its peak?".
    if "frequency_data" not in data:
        last = db.execute(
            f"""SELECT json_extract(input,'$.frequency_data') FROM jobs WHERE {FOLLOWUPS}
                AND rowid<? AND json_type(input,'$.frequency_data')='array'
                ORDER BY rowid DESC LIMIT 1""",
            (key, job["seq"]),
        ).fetchone()
        if last:
            data["frequency_data"] = json.loads(last[0])
    base.update(kind="chat", question=data["question"], conversation=context)
    base.pop("raw_paths", None)
    if "raw_sources" in data:
        base.pop("raw_result", None)
        base.pop("iq_summary", None)
        base["raw_sources"] = data["raw_sources"]
        if "raw_result" in data:
            base["raw_result"] = data["raw_result"]
    else:
        for row in previous[:CONTEXT_TURNS]:
            last_raw = json.loads(row["input"])
            if "raw_result" in last_raw:
                base["raw_result"] = last_raw["raw_result"]
                base["raw_sources"] = last_raw["raw_sources"]
                break
        if "raw_result" in base:
            base["raw_from_history"] = True
        else:
            base.pop("raw_sources", None)
    if "iq_summary" in data:
        base["iq_summary"] = data["iq_summary"]
    elif "raw_sources" not in data:
        # A follow-up can refer to an earlier calculation without opening the raw recording again.
        for row in previous[:CONTEXT_TURNS]:
            if summary := json.loads(row["input"]).get("iq_summary"):
                base["iq_summary"] = summary
                break
        if "iq_summary" in base:
            base["iq_summary_from_history"] = True
    if "frequency_data" in data:
        base["frequency_data"] = data["frequency_data"]
    # Leave room for the envelope under the worker's 256 kB read limit, even with multi-byte text.
    while context["recent"] and len(encode(base).encode()) > 240_000:
        context["recent"].pop(0)
        context["earlier_replies_omitted"] = True
    return base
