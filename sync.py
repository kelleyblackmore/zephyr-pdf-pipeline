#!/usr/bin/env python3
"""Export Zephyr Scale (Data Center) test cases to versioned JSON files.

Talks to the TM4J/ATM REST API at {JIRA_BASE_URL}/rest/atm/1.0/ using a
personal access token (Bearer auth). Each test case is written to
exports/{KEY}.json with sorted keys so that git diffs are stable and a
change to exports/PROJ-T123.json tells reviewers exactly which procedure
changed.

Inline images in rich-text fields are downloaded into exports/attachments/
and their <img src> rewritten to the local relative path, so PDFs can be
rendered later without Jira access. Call-to-test references are followed
and the referenced test cases exported too, so the renderer can inline
their steps.

Environment:
  JIRA_BASE_URL  e.g. https://jira.example.com
  JIRA_PAT       personal access token for the service account
"""

import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
from urllib.parse import unquote, urlparse

import requests

PAGE_SIZE = 200  # ATM API caps maxResults at 200

# HTML fields that can contain inline <img> tags
TESTCASE_HTML_FIELDS = ("objective", "precondition")
STEP_HTML_FIELDS = ("description", "testData", "expectedResult")

IMG_SRC_RE = re.compile(r'(<img\b[^>]*?\bsrc=")([^"]+)(")', re.IGNORECASE)


class ZephyrClient:
    def __init__(self, base_url: str, token: str):
        self.jira_base = base_url.rstrip("/")
        self.api_base = self.jira_base + "/rest/atm/1.0"
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"

    def search_keys(self, tql: str):
        """Yield test case keys matching a TQL query, following pagination."""
        start = 0
        while True:
            resp = self.session.get(
                f"{self.api_base}/testcase/search",
                params={"query": tql, "startAt": start,
                        "maxResults": PAGE_SIZE, "fields": "key"},
                timeout=60,
            )
            resp.raise_for_status()
            page = resp.json()
            for item in page:
                yield item["key"]
            if len(page) < PAGE_SIZE:
                return
            start += PAGE_SIZE

    def test_case(self, key: str) -> dict:
        resp = self.session.get(f"{self.api_base}/testcase/{key}", timeout=60)
        resp.raise_for_status()
        return resp.json()

    def download(self, url: str, dest: pathlib.Path) -> None:
        resp = self.session.get(url, timeout=120)
        resp.raise_for_status()
        dest.write_bytes(resp.content)


def attachment_filename(url: str) -> str:
    """Stable local filename for an attachment URL: short hash + basename."""
    basename = unquote(pathlib.PurePosixPath(urlparse(url).path).name) or "attachment"
    basename = re.sub(r"[^A-Za-z0-9._-]", "_", basename)
    digest = hashlib.sha1(url.encode()).hexdigest()[:10]
    return f"{digest}-{basename}"


def localize_images(html: str, client: ZephyrClient,
                    attachments_dir: pathlib.Path) -> str:
    """Download <img> sources into attachments_dir and rewrite src to a
    relative path. External images on other hosts are left untouched."""
    if not html or "<img" not in html.lower():
        return html

    def replace(match: re.Match) -> str:
        src = match.group(2)
        if src.startswith("attachments/"):
            return match.group(0)  # already localized on a previous run
        if src.startswith("/"):
            url = client.jira_base + src
        elif src.startswith(client.jira_base):
            url = src
        else:
            return match.group(0)  # data: URI or foreign host — leave as-is
        name = attachment_filename(url)
        dest = attachments_dir / name
        if not dest.exists():
            attachments_dir.mkdir(parents=True, exist_ok=True)
            try:
                client.download(url, dest)
            except requests.RequestException as exc:
                print(f"  warning: could not fetch image {url}: {exc}",
                      file=sys.stderr)
                return match.group(0)
        return f"{match.group(1)}attachments/{name}{match.group(3)}"

    return IMG_SRC_RE.sub(replace, html)


def localize_test_case(tc: dict, client: ZephyrClient,
                       attachments_dir: pathlib.Path) -> None:
    for field in TESTCASE_HTML_FIELDS:
        if tc.get(field):
            tc[field] = localize_images(tc[field], client, attachments_dir)
    script = tc.get("testScript") or {}
    if script.get("text"):
        script["text"] = localize_images(script["text"], client, attachments_dir)
    for step in script.get("steps") or []:
        for field in STEP_HTML_FIELDS:
            if step.get(field):
                step[field] = localize_images(step[field], client,
                                              attachments_dir)


def called_test_keys(tc: dict):
    """Keys of test cases referenced by call-to-test steps."""
    for step in (tc.get("testScript") or {}).get("steps") or []:
        if step.get("testCaseKey"):
            yield step["testCaseKey"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tql",
                        help='full TQL query, e.g. \'projectKey = "PROJ" AND '
                             'folder = "/Procedures"\' (overrides --project/--folder)')
    parser.add_argument("--project", help="project key for the default query")
    parser.add_argument("--folder", help='folder path, e.g. "/Procedures"')
    parser.add_argument("--out", default=str(pathlib.Path(__file__).parent / "exports"),
                        help="output directory (default: exports)")
    parser.add_argument("--prune", action="store_true",
                        help="delete export files for test cases no longer "
                             "matched by the query")
    args = parser.parse_args()

    base_url = os.environ.get("JIRA_BASE_URL")
    token = os.environ.get("JIRA_PAT")
    if not base_url or not token:
        print("error: JIRA_BASE_URL and JIRA_PAT must be set", file=sys.stderr)
        return 2

    if args.tql:
        tql = args.tql
    elif args.project:
        tql = f'projectKey = "{args.project}"'
        if args.folder:
            tql += f' AND folder = "{args.folder}"'
    else:
        print("error: pass --tql or --project [--folder]", file=sys.stderr)
        return 2

    client = ZephyrClient(base_url, token)
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    attachments_dir = out_dir / "attachments"

    print(f"searching: {tql}")
    matched = list(client.search_keys(tql))
    print(f"{len(matched)} test case(s) matched")

    exported: dict[str, dict] = {}
    queue = list(matched)
    while queue:
        key = queue.pop(0)
        if key in exported:
            continue
        print(f"fetching {key}")
        tc = client.test_case(key)
        localize_test_case(tc, client, attachments_dir)
        exported[key] = tc
        for ref in called_test_keys(tc):
            if ref not in exported:
                print(f"  call-to-test reference -> {ref}")
                queue.append(ref)

    for key, tc in exported.items():
        path = out_dir / f"{key}.json"
        path.write_text(json.dumps(tc, indent=2, sort_keys=True,
                                   ensure_ascii=False) + "\n",
                        encoding="utf-8")

    index = [
        {
            "key": key,
            "name": tc.get("name"),
            "status": tc.get("status"),
            "folder": tc.get("folder"),
            "updatedOn": tc.get("updatedOn"),
            "matchedQuery": key in set(matched),
        }
        for key, tc in sorted(exported.items())
    ]
    (out_dir / "_index.json").write_text(
        json.dumps(index, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8")

    if args.prune:
        keep = set(exported)
        for path in out_dir.glob("*-*.json"):
            if path.stem not in keep:
                print(f"pruning {path.name}")
                path.unlink()

    print(f"wrote {len(exported)} export(s) to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
