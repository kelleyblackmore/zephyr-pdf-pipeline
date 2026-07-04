# Zephyr Scale → PDF pipeline

Automation that exports test cases/procedures from **Zephyr Scale Data
Center** (the TM4J/ATM API at `{jira}/rest/atm/1.0/`) into versioned JSON
files, then renders them into printable PDF procedures.

```
Zephyr Scale DC ──sync.py──▶ exports/{KEY}.json ──render.py──▶ pdfs/{KEY}.pdf
                              (committed to git)                (committed to git)
```

Committing the JSON at export time is the versioning mechanism: the ATM API
only returns the *latest* test case version, so the git history of
`exports/` is the durable record, and a PR touching
`exports/PROJ-T123.json` tells reviewers exactly which procedure changed
before its PDF is reprinted.

## Components

| Path | Purpose |
|---|---|
| `sync.py` | TQL search (paginated, 200/page) → fetch each test case → write `exports/{KEY}.json` with sorted keys for stable diffs. Downloads inline images into `exports/attachments/` and rewrites `<img src>` to local paths so rendering never needs Jira access. Follows call-to-test references and exports those test cases too. |
| `render.py` | Fills `templates/procedure.html.j2` and prints to PDF with WeasyPrint. Handles `STEP_BY_STEP`, `PLAIN_TEXT`, and `BDD` scripts; inlines call-to-test steps recursively (`--max-depth`, cycle-safe), falling back to a rendered reference when the called test isn't exported. |
| `templates/procedure.html.j2` | Print layout: metadata header (status/owner/labels + all `customFields`), objective, preconditions, steps table with repeating header row, inlined-procedure banners, execution sign-off block, page headers/footers with git revision. |
| `examples/` | Fixture test cases used to smoke-test the renderer in CI without Jira access. |
| `.github/workflows/zephyr-pdf.yml` | The automation (see below). |

Zephyr step fields are rich text (HTML) — the renderer goes HTML template →
WeasyPrint rather than pandoc → LaTeX, so embedded tables, formatting, and
images pass through without a lossy conversion step, and CI needs no TeX
toolchain.

## CI workflow

**Sync** (nightly on weekdays, or *Run workflow* in the Actions tab):

1. Runs `sync.py --tql "$ZEPHYR_TQL" --prune`.
2. Re-renders only the PDFs whose export JSON actually changed (or
   everything, with the `full_rebuild` input); deletes PDFs whose source
   export disappeared.
3. Opens a PR (`zephyr-sync` branch) containing the changed JSON + PDFs for
   review.

**Verify** (on pull requests): smoke-tests the renderer
against the bundled examples, renders any exports the PR changed, and
uploads the PDFs as a build artifact.

Note: PRs opened by the sync job use `GITHUB_TOKEN`, which does not trigger
the verify workflow on them — that's a GitHub Actions rule, not a bug. The
sync job already rendered those PDFs itself.

## Setup

1. **Secrets** (repo Settings → Secrets and variables → Actions):
   - `JIRA_BASE_URL` — e.g. `https://jira.example.com`
   - `JIRA_PAT` — personal access token for a service account
     (sent as `Authorization: Bearer`, needs read access to the project and
     its attachments)
2. **Repository variable** `ZEPHYR_TQL` — the query selecting what to
   export, e.g. `projectKey = "PROJ" AND folder = "/Procedures"`.

## Running locally

```sh
pip install -r requirements.txt
# WeasyPrint needs pango: apt install libpango-1.0-0 libpangoft2-1.0-0
#                         (macOS: brew install pango)

export JIRA_BASE_URL=https://jira.example.com
export JIRA_PAT=...

python sync.py --project PROJ --folder "/Procedures"
python render.py --all                      # everything
python render.py exports/PROJ-T123.json   # one procedure

# try it without Jira, using the bundled fixtures:
python render.py --exports examples --out /tmp/pdfs \
  examples/DEMO-T1.json
```

## Notes & limitations

- **Old test case versions**: some Zephyr Scale DC releases can't serve
  historical test case bodies. If you need the exact version executed in a
  cycle, look at the test run items (`GET /rest/atm/1.0/testrun/{key}`),
  which pin `testCaseVersion`, and check out the export from the matching
  commit in this repo's history.
- **Images** on hosts other than the Jira base URL (and `data:` URIs) are
  left untouched; only Jira-hosted attachments are localized.
- `exports/` is machine-generated — edit test cases in Zephyr, not the JSON.
