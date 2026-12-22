"""Slack sweep: messages since the cursor that mention an alias, via search.messages with a user token
(xoxp-, search:read scope), which searches what that user can see."""
import json
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone


def parse(resp):
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error", "slack error"))
    return [{"title": f"#{m['channel'].get('name', '?')}" + (f" · {m['username']}" if m.get("username") else ""),
             "url": m["permalink"], "excerpt": m["text"],
             "at": datetime.fromtimestamp(float(m["ts"]), timezone.utc).isoformat(timespec="seconds")}
            for m in resp["messages"]["matches"]]


def search(terms, since, limit, token):
    after = (datetime.fromisoformat(since) - timedelta(days=1)).date()  # Slack's after: is a whole, exclusive day
    seen, items = set(), []
    for term in terms:  # search.messages has no OR, so one query per alias
        found, page = 0, 1
        while True:  # oldest first; the day before since can fill pages, so page until limit hits since, or the end
            q = urllib.parse.urlencode({"query": f'"{term}" after:{after}', "count": limit, "sort": "timestamp",
                                        "sort_dir": "asc", "page": page})
            req = urllib.request.Request(f"https://slack.com/api/search.messages?{q}", headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                resp = json.load(r)
            for it in parse(resp):
                if it["at"] >= since and it["url"] not in seen:
                    seen.add(it["url"])
                    items.append(it)
                    found += 1
            if found >= limit or page >= resp["messages"].get("paging", {}).get("pages", 1):
                break
            page += 1
    return items
