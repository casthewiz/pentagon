"""Linear sweep: issues and comments updated since the cursor whose text contains an alias, via the GraphQL API
with a personal API key. Lists run newest first, so `last` takes the oldest."""
import json
import urllib.request

QUERY = """query($issues: IssueFilter, $comments: CommentFilter, $last: Int) {
  issues(filter: $issues, last: $last, orderBy: updatedAt) { nodes { identifier title url updatedAt description } }
  comments(filter: $comments, last: $last, orderBy: updatedAt) { nodes { body url updatedAt issue { identifier title } } }
}"""


def parse(resp):
    if resp.get("errors"):
        raise RuntimeError(resp["errors"][0].get("message"))
    data = resp["data"]
    return ([{"title": f"{i['identifier']} {i['title']}", "url": i["url"], "excerpt": i.get("description") or i["title"],
              "at": i["updatedAt"]} for i in data["issues"]["nodes"]]
            + [{"title": f"{c['issue']['identifier']} {c['issue']['title']} (comment)", "url": c["url"], "excerpt": c["body"],
                "at": c["updatedAt"]} for c in data["comments"]["nodes"] if c.get("issue")])


def search(terms, since, limit, token):
    contains = lambda field: [{field: {"containsIgnoreCase": t}} for t in terms]
    variables = {"last": limit,
                 "issues": {"updatedAt": {"gte": since}, "or": contains("title") + contains("description")},
                 "comments": {"updatedAt": {"gte": since}, "or": contains("body")}}
    req = urllib.request.Request("https://api.linear.app/graphql", json.dumps({"query": QUERY, "variables": variables}).encode(),
                                 {"Authorization": token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return parse(json.load(r))
