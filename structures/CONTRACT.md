# Structure contract

A structure is the shape another party's document has: a PRD, a tech spec, an
RFC, a DACI. Each is one markdown file, `~/.pentagon/structures/<name>.md`.
They stay out of this repo, which is public: a template is its owner's.

````markdown
# Decision record

## From
- origin: https://example.com/templates/decision
- captured: 2026-12-28

## Sections
| Section | Filled by |
| --- | --- |
| Status | dossier |
| Driver | Product |
| Context | dossier |
| Options | nobody |
| Pros | dossier |
| Decision | Approver |

## Publish
A page in the Decisions database, `Status` set to Draft.

## Template
Status:

| Field | Value |
| --- | --- |
| Driver | Who is driving the decision? |

## Context
*Why is this decision needed now?*

## Options

**Pros**

*What speaks for each option?*

## Decision
*Filled in by the approver, with the date.*
````

- **From**: where the template is (a URL or a path) and the day it was captured.
- **Sections**: every part a reader would miss, in the template's order and words.
  A label is a whole heading, toggle title, first cell of a table row, bold
  lead-in, or database property. Case, emphasis and a trailing colon don't
  count; any other difference does.
- **Filled by**: `dossier` when findings can answer it; `nobody` when it only
  has to be there (it holds other sections, or a status); otherwise whoever owns it, as the template names them.
- **Publish**: where a finished one goes, and what to set there.
- **Template**: the document as its owner wrote it, prompts included, to the end
  of the file. If it lives in a database, put the properties a writer sets
  first, one `Name:` line each.

`pentagon.py structure list` says what's wrong with each file.

## What `output check` requires

- Every section, in order. Extra ones are fine.
- In a `dossier` section, a link to one of the dossier's findings, or
  `Not in the dossier`.
- In a section someone else fills, `Waiting on <who>`. It may keep its prompts
  for them.
- No other text left from the template, and no link that isn't a finding's.

It can't tell whether a link supports the sentence it's on. That's still
the writer's job.
