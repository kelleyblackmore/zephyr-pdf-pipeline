#!/usr/bin/env python3
"""Render exported Zephyr Scale test cases (JSON) to PDF procedures.

Reads exports/{KEY}.json files produced by sync.py, fills the HTML
template in templates/procedure.html.j2, and prints it to PDF with
WeasyPrint. Step fields are Zephyr rich text (HTML) and are placed into
the template verbatim, so tables, formatting, and localized inline
images survive without an HTML->LaTeX conversion step.

Call-to-test steps are inlined recursively (up to --max-depth) when the
referenced test case exists in the exports directory; otherwise they are
rendered as a reference.

Usage:
  render.py --all
  render.py exports/PROJ-T123.json exports/PROJ-T124.json
"""

import argparse
import datetime
import json
import pathlib
import subprocess
import sys

from jinja2 import Environment, FileSystemLoader, select_autoescape

HERE = pathlib.Path(__file__).parent


def load_export(exports_dir: pathlib.Path, key: str):
    path = exports_dir / f"{key}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def build_steps(tc: dict, exports_dir: pathlib.Path, max_depth: int,
                depth: int = 0, seen: tuple = ()):
    """Flatten testScript.steps into rows the template can iterate,
    inlining call-to-test steps."""
    rows = []
    for step in (tc.get("testScript") or {}).get("steps") or []:
        ref = step.get("testCaseKey")
        if not ref:
            rows.append({"kind": "step", "depth": depth, "step": step})
            continue
        called = load_export(exports_dir, ref)
        if called is None or depth >= max_depth or ref in seen:
            # unresolvable, too deep, or a reference cycle: render as a link
            rows.append({"kind": "reference", "depth": depth, "key": ref,
                         "name": called.get("name") if called else None})
            continue
        rows.append({"kind": "call-start", "depth": depth, "key": ref,
                     "name": called.get("name")})
        rows.extend(build_steps(called, exports_dir, max_depth,
                                depth + 1, seen + (tc.get("key"),)))
        rows.append({"kind": "call-end", "depth": depth, "key": ref})
    return rows


def git_revision(repo_dir: pathlib.Path) -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=repo_dir,
            capture_output=True, text=True, check=True,
        ).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def render_one(json_path: pathlib.Path, exports_dir: pathlib.Path,
               out_dir: pathlib.Path, env: Environment, context: dict,
               max_depth: int) -> pathlib.Path:
    from weasyprint import HTML  # imported late: needs system pango libs

    tc = json.loads(json_path.read_text(encoding="utf-8"))
    script = tc.get("testScript") or {}
    html = env.get_template("procedure.html.j2").render(
        tc=tc,
        script_type=script.get("type", "STEP_BY_STEP"),
        script_text=script.get("text"),
        rows=build_steps(tc, exports_dir, max_depth),
        custom_fields=tc.get("customFields") or {},
        **context,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / (json_path.stem + ".pdf")
    # base_url = exports dir so localized <img src="attachments/..."> resolve
    HTML(string=html, base_url=str(exports_dir) + "/").write_pdf(pdf_path)
    return pdf_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*",
                        help="export JSON files to render")
    parser.add_argument("--all", action="store_true",
                        help="render every export in the exports directory")
    parser.add_argument("--exports", default=str(HERE / "exports"),
                        help="exports directory (default: ./exports)")
    parser.add_argument("--out", default=str(HERE / "pdfs"),
                        help="output directory (default: ./pdfs)")
    parser.add_argument("--max-depth", type=int, default=3,
                        help="max call-to-test inlining depth (default: 3)")
    args = parser.parse_args()

    exports_dir = pathlib.Path(args.exports)
    out_dir = pathlib.Path(args.out)

    if args.all:
        targets = sorted(p for p in exports_dir.glob("*.json")
                         if not p.name.startswith("_"))
    else:
        targets = [pathlib.Path(f) for f in args.files]
    if not targets:
        print("nothing to render (pass files or --all)", file=sys.stderr)
        return 2

    env = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=select_autoescape(["html", "j2"]),
    )
    context = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc)
                        .strftime("%Y-%m-%d %H:%M UTC"),
        "revision": git_revision(HERE),
    }

    failures = 0
    for path in targets:
        if not path.exists():
            print(f"skip (missing): {path}", file=sys.stderr)
            failures += 1
            continue
        try:
            pdf = render_one(path, exports_dir, out_dir, env, context,
                             args.max_depth)
            print(f"rendered {path.name} -> {pdf}")
        except Exception as exc:  # keep going; report all failures at the end
            print(f"FAILED {path.name}: {exc}", file=sys.stderr)
            failures += 1

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
