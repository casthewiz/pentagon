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
        q = urllib.parse.urlencode({"query": f'"{term}" after:{after}', "count": min(limit, 100), "sort": "timestamp"})
        req = urllib.request.Request(f"https://slack.com/api/search.messages?{q}", headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            for it in parse(json.load(r)):
                if it["at"] >= since and it["url"] not in seen:
                    seen.add(it["url"])
                    items.append(it)
    return items[:limit]
