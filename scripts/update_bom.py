#!/usr/bin/env python3
"""Black Duck BOM Component Updater.

Reads an Excel (.xlsx) or CSV file of components and, for each row, runs the
authenticate -> GET component -> modify fields -> PUT full object flow against
both the confirmed BOM (/components) and Match Review (/review-components).

Input columns (header row):
    ComponentName, ComponentVersion, AttributionStatement, IncludeInNoticeFile, Dev. Tool/Excluded

Runs as a dry run by default. Pass --apply to write changes to Black Duck.

Environment variables (CLI args take precedence):
    BLACKDUCK_URL         Black Duck base URL, e.g. https://example.app.blackduck.com
    BLACKDUCK_PROJECT_ID  Project id (GUID)
    BLACKDUCK_VERSION_ID  Version id (GUID)
    BLACKDUCK_API_TOKEN   Black Duck API token (required; never logged)

Exit codes: 0 success, 1 one or more rows failed, 2 configuration/input error.
"""

import argparse
import os
import sys

import pandas as pd
import requests

USER_ACCEPT = "application/vnd.blackducksoftware.user-4+json"
BOM_ACCEPT = "application/vnd.blackducksoftware.bill-of-materials-6+json"
TIMEOUT = 30
BATCH_SIZE = 50


def read_rows(path):
    if path.lower().endswith(".csv"):
        df = pd.read_csv(path, dtype=str, encoding="utf-8-sig").fillna("")
    else:
        df = pd.read_excel(path, dtype=str).fillna("")
    rows = []
    for record in df.to_dict(orient="records"):
        row = {str(k).strip(): str(v).strip() for k, v in record.items()}
        if any(row.values()):
            rows.append(row)
    return rows


def authenticate(session, base_url, token):
    resp = session.post(
        f"{base_url}/api/tokens/authenticate",
        headers={"Authorization": f"token {token}", "Accept": USER_ACCEPT},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    bearer = resp.json().get("bearerToken")
    if not bearer:
        raise RuntimeError("Authentication succeeded but no bearerToken was returned.")
    return bearer


def ensure_connection(session, base_url, token, bearer):
    try:
        resp = session.get(
            f"{base_url}/api/current-user",
            headers={"Authorization": f"Bearer {bearer}", "Accept": USER_ACCEPT},
            timeout=TIMEOUT,
        )
        if resp.status_code == 200:
            return bearer
    except requests.RequestException:
        pass
    print("  [connection] refreshing token...")
    return authenticate(session, base_url, token)


def get_paged(session, url, bearer, limit, source):
    headers = {"Authorization": f"Bearer {bearer}", "Accept": BOM_ACCEPT}
    items, offset = [], 0
    while True:
        resp = session.get(url, headers=headers,
                           params={"limit": limit, "offset": offset}, timeout=TIMEOUT)
        resp.raise_for_status()
        body = resp.json()
        page = body.get("items", [])
        for item in page:
            item["source"] = source
        items.extend(page)
        total = body.get("totalCount", len(items))
        if len(page) < limit or len(items) >= total:
            return items
        offset += limit


def find_component(components, name, version):
    name = (name or "").strip().lower()
    version = (version or "").strip().lower()
    for comp in components:
        if comp.get("componentName", "").strip().lower() != name:
            continue
        if not version or comp.get("componentVersionName", "").strip().lower() == version:
            return comp
    return None


def parse_bool(value):
    v = (value or "").strip().lower()
    if v in ("true", "yes", "y", "1"):
        return True
    if v in ("false", "no", "n", "0"):
        return False
    return None


def apply_updates(payload, row):
    changes = []
    attribution = (row.get("AttributionStatement") or "").strip()
    if attribution and attribution != (payload.get("attributionStatement") or "").strip():
        payload["attributionStatement"] = attribution
        changes.append("attributionStatement set")

    notice = parse_bool(row.get("IncludeInNoticeFile"))
    if notice is not None:
        payload["inAttributionReport"] = notice
        changes.append(f"inAttributionReport={notice}")

    if parse_bool(row.get("Dev. Tool/Excluded")):
        payload["usages"] = ["DEV_TOOL_EXCLUDED"]
        changes.append("usages=['DEV_TOOL_EXCLUDED']")
    return changes


def parse_args():
    p = argparse.ArgumentParser(description="Update Black Duck BOM components from an Excel/CSV file.")
    p.add_argument("--input", required=True, help="Path to the .xlsx or .csv input file")
    p.add_argument("--url", default=os.getenv("BLACKDUCK_URL", ""))
    p.add_argument("--project-id", default=os.getenv("BLACKDUCK_PROJECT_ID", ""))
    p.add_argument("--version-id", default=os.getenv("BLACKDUCK_VERSION_ID", ""))
    p.add_argument("--apply", action="store_true", help="Write changes (default is dry run)")
    p.add_argument("--results", default="", help="Optional path for a results CSV")
    return p.parse_args()


def main():
    args = parse_args()
    token = os.getenv("BLACKDUCK_API_TOKEN", "")
    base_url = args.url.rstrip("/")

    missing = [n for n, v in (("--url/BLACKDUCK_URL", base_url),
                              ("--project-id/BLACKDUCK_PROJECT_ID", args.project_id),
                              ("--version-id/BLACKDUCK_VERSION_ID", args.version_id),
                              ("BLACKDUCK_API_TOKEN", token)) if not v]
    if missing:
        print(f"Missing configuration: {', '.join(missing)}", file=sys.stderr)
        return 2
    if not base_url.startswith("https://"):
        print("Black Duck URL must use https://", file=sys.stderr)
        return 2
    if not os.path.isfile(args.input):
        print(f"Input file not found: {args.input}", file=sys.stderr)
        return 2

    rows = read_rows(args.input)
    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"Mode: {mode} | rows: {len(rows)}")

    session = requests.Session()
    bearer = authenticate(session, base_url, token)
    version_url = f"{base_url}/api/projects/{args.project_id}/versions/{args.version_id}"
    components = get_paged(session, f"{version_url}/components", bearer, 100, "BOM")
    components += get_paged(session, f"{version_url}/review-components", bearer, 1000, "MATCH_REVIEW")
    print(f"Fetched {len(components)} components (BOM + Match Review)\n")

    results = []

    def log(status, name, version, details=""):
        results.append({"Status": status, "Component": name, "Version": version, "Details": details})
        print(f"  {status:<5} | {name[:35]:<35} | {version[:15]:<15} | {details}")

    for start in range(0, len(rows), BATCH_SIZE):
        bearer = ensure_connection(session, base_url, token, bearer)
        for row in rows[start:start + BATCH_SIZE]:
            name = row.get("ComponentName", "")
            version = row.get("ComponentVersion", "")
            comp = find_component(components, name, version)
            if not comp:
                log("SKIP", name, version, "not found in BOM or Match Review")
                continue
            source = comp.get("source", "BOM")
            href = comp.get("_meta", {}).get("href")
            if not href:
                log("SKIP", name, version, f"[{source}] no update href")
                continue
            try:
                headers = {"Authorization": f"Bearer {bearer}", "Accept": BOM_ACCEPT}
                resp = session.get(href, headers=headers, timeout=TIMEOUT)
                resp.raise_for_status()
                payload = resp.json()
                payload.pop("_meta", None)
                changes = apply_updates(payload, row)
                if not changes:
                    log("SKIP", name, version, f"[{source}] nothing to update")
                    continue
                details = f"[{source}] " + ", ".join(changes)
                if not args.apply:
                    log("DRY", name, version, details)
                    continue
                for attempt in (1, 2):
                    try:
                        put = session.put(href, json=payload, timeout=TIMEOUT, headers={
                            "Authorization": f"Bearer {bearer}",
                            "Accept": BOM_ACCEPT, "Content-Type": BOM_ACCEPT})
                        put.raise_for_status()
                        break
                    except (requests.ConnectionError, requests.Timeout):
                        if attempt == 2:
                            raise
                        bearer = ensure_connection(session, base_url, token, bearer)
                log("OK", name, version, details)
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else "?"
                log("FAIL", name, version, f"[{source}] HTTP {status}")
            except requests.RequestException as exc:
                log("FAIL", name, version, f"[{source}] connection error: {type(exc).__name__}")

    summary = pd.DataFrame(results)
    counts = summary["Status"].value_counts().to_dict() if not summary.empty else {}
    print(f"\nDone ({mode}). ok={counts.get('OK', 0)} dry={counts.get('DRY', 0)} "
          f"skipped={counts.get('SKIP', 0)} failed={counts.get('FAIL', 0)}")
    if args.results:
        summary.to_csv(args.results, index=False, encoding="utf-8-sig")
        print(f"Results written to {args.results}")
    return 1 if counts.get("FAIL") else 0


if __name__ == "__main__":
    sys.exit(main())
