# Classifier contract

A classifier decides whether each unsorted hit (a search result that didn't
name its topic outright) is really about that topic. Classifiers are
registered under `classifiers` in config, and `prism.classifier` picks one;
with none picked, unsorted hits wait for you in the app.

```json
{"prism": {"classifier": "claude"},
 "classifiers": {"claude": {"module": "classifiers/command.py", "requires": {"cmd": ["claude"]},
                            "command": ["claude", "-p", "--restricted", "--tools", "", "--model", "haiku"]}}}
```

[command.py](command.py) pipes a prompt to any command-line model and reads
back a JSON list of item numbers, so a different model is a different
`command`: pentagon registers `claude`, `codex` and `ollama`. Give the model
no tools: the hits are text from other people, and the classifier only has
to answer. Optional settings: `batch` (hits per call, default 25) and
`timeout` (seconds, default 300).

A classifier of your own is a module with one function:

```python
def classify(items, settings):
    """items: dicts with topic, aliases, source, title, url, excerpt.
    settings: the classifier's config entry. Returns the 1-based numbers of
    the items that are about their topic. Raise on failure: the hits stay unsorted."""
```
