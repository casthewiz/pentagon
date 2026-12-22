"""Notion sweep: pages edited since the cursor whose titles match an alias, via the search API with an internal
integration token. Notion's API searches titles only, and only pages shared with the integration, and can't filter
by time, so it pages newest first back to the cursor."""
import json
import urllib.request


def title(page):
    for prop in page.get("properties", {}).values():
        if prop.get("type") == "title":
            return "".join(t.get("plain_text", "") for t in prop["title"])
    return "".join(t.get("plain_text", "") for t in page.get("title", []))  # databases


def parse(resp, since):
    if resp.get("object") == "error":
        raise RuntimeError(resp.get("message"))
    return [{"title": title(p), "url": p["url"], "excerpt": title(p), "at": p["last_edited_time"]}
            for p in resp["results"] if p["last_edited_time"] >= since]


def search(terms, since, limit, token):
    seen, items = set(), []
    for term in terms:
        body = {"query": term, "page_size": 100, "sort": {"direction": "descending", "timestamp": "last_edited_time"}}
        while True:
            req = urllib.request.Request("https://api.notion.com/v1/search", json.dumps(body).encode(),
                                         {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28",
                                          "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                resp = json.load(r)
            page = parse(resp, since)
            for it in page:
                if it["url"] not in seen:
                    seen.add(it["url"])
                    items.append(it)
            if len(page) < len(resp["results"]) or not resp.get("has_more"):  # reached the cursor, or the end
                break
            body["start_cursor"] = resp["next_cursor"]
    return items
