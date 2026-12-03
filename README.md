# Black Duck BOM Updater Agent

A GitHub Copilot custom agent for VS Code that updates Black Duck BOM components (attribution statement, notice-file inclusion, Dev. Tool/Excluded usage) from an Excel or CSV file. Covers both confirmed BOM and Match Review components. Always dry-runs first and asks before writing.

## Install

1. Clone this repo, or copy `.github/agents/blackduck-bom-updater.agent.md` and `scripts/` into your own repo.
2. `pip install -r requirements.txt`
3. Set your token in your own terminal (never commit it):
   - PowerShell: `$env:BLACKDUCK_API_TOKEN = "<token>"`
   - bash: `export BLACKDUCK_API_TOKEN=<token>`
4. In VS Code Copilot Chat, pick **Black Duck BOM Updater** from the agent picker.

## Input format

See [examples/sample_input.csv](examples/sample_input.csv):

| Column | Black Duck field |
| --- | --- |
| `ComponentName` | match key |
| `ComponentVersion` | match key (blank = match by name only) |
| `AttributionStatement` | `attributionStatement` |
| `IncludeInNoticeFile` | `inAttributionReport` |
| `Dev. Tool/Excluded` | `usages = ["DEV_TOOL_EXCLUDED"]` when true |

Blank cells keep the existing Black Duck value.

## Run the script directly

```sh
python scripts/update_bom.py --input file.xlsx --url https://<your-instance>.app.blackduck.com \
  --project-id <guid> --version-id <guid>            # dry run
python scripts/update_bom.py ... --apply             # write changes
```

### Options

| Argument | Env variable | Description |
| --- | --- | --- |
| `--input` | — | Path to `.xlsx` or `.csv` input file (required) |
| `--url` | `BLACKDUCK_URL` | Black Duck base URL (must be `https://`) |
| `--project-id` | `BLACKDUCK_PROJECT_ID` | Project GUID |
| `--version-id` | `BLACKDUCK_VERSION_ID` | Project version GUID |
| — | `BLACKDUCK_API_TOKEN` | API token (environment only, never logged) |
| `--apply` | — | Write changes. Without it, the script only previews (dry run) |
| `--results` | — | Optional path to write a results CSV |

Project and version GUIDs are in the Black Duck URL of the project version page:
`https://<instance>/api/projects/<project-id>/versions/<version-id>/components`

## How it works

### Agent workflow

1. The agent collects the input file, URL, project ID and version ID.
2. It checks that `BLACKDUCK_API_TOKEN` is set, without displaying it.
3. It validates the input file's column headers.
4. It runs the script as a **dry run** and summarizes the result (DRY / SKIP / FAIL).
5. It asks for your approval.
6. Only after approval does it rerun with `--apply` to write changes.

### Script flow

```mermaid
flowchart TD
    A[Read .xlsx / .csv rows] --> B[POST /api/tokens/authenticate<br/>API token -> bearer token]
    B --> C[GET .../components<br/>confirmed BOM, paged]
    B --> D[GET .../review-components<br/>Match Review, paged]
    C --> E[Combined component list]
    D --> E
    E --> F{For each row:<br/>match by name + version}
    F -->|"not found"| S[SKIP]
    F -->|"found"| G[GET component href<br/>full current object]
    G --> H[Apply non-empty cells]
    H -->|"no changes"| S
    H -->|"dry run"| R[DRY]
    H -->|"--apply"| P[PUT full object back]
    P --> O[OK / FAIL]
```

Details:

- **Authentication:** The API token is exchanged for a short-lived bearer token. The connection is checked once per batch of 50 rows (`GET /api/current-user`), and the script re-authenticates if the token has expired.
- **Matching:** Names and versions are compared case-insensitively. Rows with no `ComponentVersion` match the first component with that name. Confirmed BOM entries are searched before Match Review items.
- **Update:** The script GETs the full component object, changes only the fields with non-empty cells, and PUTs the whole object back, as the Black Duck API requires. A dropped connection during PUT is retried once.
- **Output:** Each row prints as `OK`, `DRY`, `SKIP` or `FAIL` with a reason, followed by totals. Use `--results` to save this as CSV.
- **Exit codes:** `0` = success, `1` = one or more rows failed, `2` = configuration or input error.

## Security

- The token is read only from the `BLACKDUCK_API_TOKEN` environment variable. It is never printed, logged or written to disk.
- Only `https://` URLs are accepted.
- `.gitignore` excludes `*.xlsx` and `*.csv` (except `examples/`), so project data is not committed.
- The default mode is dry run. Writes require `--apply`, and the agent asks for approval before using it.

## License

MIT
