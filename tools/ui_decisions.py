#!/usr/bin/env python3
"""Every current decision on a topic in full, newest first: what a worker reads before it starts (D-567).

    python3 tools/ui_decisions.py [TOPIC ...] > FILE      # default topics: ui dashboard; other topics can be passed

A title can mislead (D-176) and a hand-picked list leaves things out, so UI workers get all UI decisions whole.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import store  # noqa: E402

LEFT_OUT = re.compile(r"^- \*\*(Type|Date|Source|Status):\*\*.*\n?", re.M)


def text(conn, topics) -> str:
    marks = ",".join("?" * len(topics))
    rows = conn.execute(
        "SELECT * FROM decisions WHERE state IN ('active', 'partial') AND id IN"
        f" (SELECT decision_id FROM decision_topics WHERE topic IN ({marks}))", list(topics)).fetchall()
    rows.sort(key=lambda r: (r["id"][0] == "D", int(r["id"][2:])), reverse=True)
    out = [f"# All {len(rows)} current decisions on {', '.join(topics)} in full, newest first.",
           "Where two differ, the newer one holds. The owner's own words go before the title."]
    for r in rows:
        head = f"{r['id']} ({(r['date'] or '')[:16]}, by {r['author']}" + (
            ", partly replaced by newer ones)" if r["state"] == "partial" else ")")
        body = LEFT_OUT.sub("", re.sub(r"\A### .*\n", "", r["body"])).strip()
        out.append(f"\n## {head} {r['title']}\n{body}")
        for link in conn.execute("SELECT * FROM decision_links WHERE from_id = ? OR to_id = ?", (r["id"], r["id"])):
            out.append(f"(link: {link['from_id']} {link['kind']} {link['to_id']})")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    sys.stdout.write(text(store.connect(), sys.argv[1:] or ["ui", "dashboard"]))
