"""Notion sweep: pages edited since the cursor whose titles match an alias, via the search API with an internal
integration token. Notion's API searches titles only, and only pages shared with the integration."""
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
        body = {"query": term, "page_size": min(limit, 100), "sort": {"direction": "descending", "timestamp": "last_edited_time"}}
        req = urllib.request.Request("https://api.notion.com/v1/search", json.dumps(body).encode(),
                                     {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28",
                                      "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            for it in parse(json.load(r), since):
                if it["url"] not in seen:
                    seen.add(it["url"])
                    items.append(it)
    return items[:limit]
