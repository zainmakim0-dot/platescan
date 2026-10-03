"""Generate THIRD_PARTY_NOTICES.md from platescan's runtime dependency closure.

Usage (from the repository root):

    uv run python scripts/third_party_notices.py            # writes THIRD_PARTY_NOTICES.md
    uv run python scripts/third_party_notices.py --check    # exit 1 if the file is stale

How it works:

1. `uv tree --no-dev --frozen` lists the runtime closure from uv.lock (dev-only packages
   such as playwright and pytest are not in it; DEV_ONLY below is a second guard).
2. For each package, the installed dist-info in this environment gives the version, the
   licence expression (License-Expression, else License, else the classifiers) and the full
   text of every LICENSE / LICENCE / COPYING / NOTICE / AUTHORS file it ships. A package
   whose dist-info has none falls back to licence files in its top-level package folder,
   then to a hand-written note in FALLBACK.
3. Hand-written sections follow for what pip metadata does not cover: the ML model weights,
   the Barlow font, and the two large bundled notices (OpenCV's LICENSE-3RD-PARTY.txt and
   ONNX Runtime's ThirdPartyNotices.txt), included in full.

The output is deterministic (sorted, no timestamps), so rerunning it with the same lockfile
and environment gives the same file. Rerun it whenever uv.lock or a model changes.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "THIRD_PARTY_NOTICES.md"
FONT_LICENSE = ROOT / "platescan" / "static" / "fonts" / "OFL.txt"

# Never part of the shipped product, even if a future uv tree listed them.
DEV_ONLY = {"playwright", "pytest", "pluggy", "iniconfig", "pyee", "greenlet"}

# Large notice files that get their own appendix instead of the package section.
APPENDIX_FILES = {
    "opencv-python-headless": "cv2/LICENSE-3RD-PARTY.txt",
    "onnxruntime": "onnxruntime/ThirdPartyNotices.txt",
}

# Packages that ship no licence file at all.
FALLBACK = {
    "flatbuffers": (
        "This wheel ships no licence file. FlatBuffers is Copyright Google Inc. and licensed "
        "under the Apache License, Version 2.0 (https://github.com/google/flatbuffers/blob/"
        "master/LICENSE). The full Apache-2.0 text is reproduced in this file under "
        "python-multipart."
    ),
}

LICENSE_NAME = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|AUTHORS)([.\-_].*)?$", re.I)
TREE_LINE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._\-]*)(\[[^\]]*\])? v(\S+)")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_packages() -> dict[str, str]:
    """{normalised name: locked version} for the runtime closure, from uv.lock."""
    out = subprocess.run(
        ["uv", "tree", "--no-dev", "--frozen"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout
    pkgs: dict[str, str] = {}
    for line in out.splitlines():
        m = TREE_LINE.search(line)
        if m:
            pkgs[norm(m.group(1))] = m.group(3)
    pkgs.pop("platescan", None)
    for name in DEV_ONLY:
        pkgs.pop(name, None)
    return dict(sorted(pkgs.items()))


def licence_expression(dist: metadata.Distribution) -> str:
    md = dist.metadata
    if md.get("License-Expression"):
        return md["License-Expression"].strip()
    lic = (md.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) < 80:
        return lic
    classifiers = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or []
                   if c.startswith("License ::")]
    return " / ".join(classifiers) or "UNKNOWN"


def licence_files(dist: metadata.Distribution, name: str) -> list[tuple[str, str]]:
    """[(relative path, text)] of licence-like files, dist-info first, else package dir."""
    files = [f for f in dist.files or [] if LICENSE_NAME.match(f.name)]
    skip = APPENDIX_FILES.get(name, "").rsplit("/", 1)[-1]
    in_info = [f for f in files if ".dist-info/" in str(f).replace("\\", "/")]
    chosen = in_info or [f for f in files if len(f.parts) == 2]  # e.g. onnxruntime/LICENSE
    result = []
    for f in sorted(chosen, key=str):
        if f.name == skip:
            continue
        text = Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="replace")
        result.append((str(f), text))
    return result


def block(text: str) -> str:
    """A fenced code block whose fence cannot clash with the text."""
    text = "\n".join(line.rstrip() for line in text.strip("\n").splitlines())
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}\n"


def package_section(name: str, locked: str) -> str:
    try:
        dist = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        sys.exit(f"{name} {locked} is in uv.lock but not installed; run `uv sync` first")
    if dist.version != locked:
        sys.exit(f"{name}: installed {dist.version} but uv.lock has {locked}; run `uv sync`")
    home = dist.metadata.get("Home-page") or ""
    for url in dist.metadata.get_all("Project-URL") or []:
        label, _, link = url.partition(",")
        if label.strip().lower() in {"source", "source code", "repository", "homepage", "home"}:
            home = home or link.strip()
    parts = [f"### {dist.metadata['Name']} {dist.version}\n",
             f"- Licence: `{licence_expression(dist)}`"]
    if home:
        parts.append(f"- Source: <{home}>")
    if name in APPENDIX_FILES:
        parts.append(f"- Bundled third-party notices: see the appendix for `{APPENDIX_FILES[name]}`.")
    parts.append("")
    files = licence_files(dist, name)
    if not files:
        parts.append(FALLBACK.get(name, "No licence file shipped in this distribution.") + "\n")
    for rel, text in files:
        parts.append(f"`{rel}`:\n")
        parts.append(block(text))
    return "\n".join(parts)


def appendix(name: str) -> str:
    rel = APPENDIX_FILES[name]
    dist = metadata.distribution(name)
    path = next((f for f in dist.files or [] if str(f).replace("\\", "/") == rel), None)
    if path is None:
        sys.exit(f"{rel} not found in the installed {name}")
    text = Path(dist.locate_file(path)).read_text(encoding="utf-8", errors="replace")
    return f"### {rel} ({dist.metadata['Name']} {dist.version})\n\n{block(text)}"


HEADER = """\
# Third-party notices

platescan includes or downloads the third-party software, model weights and fonts listed
below. Each is used under its own licence, reproduced here. This file is generated by
`scripts/third_party_notices.py`; do not edit it by hand (edit the script and rerun it).

Contents:

1. Python packages (runtime dependency closure from `uv.lock`)
2. Machine-learning model weights
3. Fonts
4. Appendix: OpenCV bundled third-party licences
5. Appendix: ONNX Runtime third-party notices

Open licensing issues (the macOS OpenCV wheel's FFmpeg build and the plate detector weights)
are tracked in `docs/compliance/licensing-risks.md`.
"""

MODELS = """\
## 2. Machine-learning model weights

The models are not in the repository; they download on first use into `~/.cache` from the
URLs below and are checked against pinned SHA-256 hashes before loading.

### Plate detector: yolo-v9-t-384-license-plate-end2end — LICENCE STATUS UNRESOLVED

- Distributed by ankandrew via open-image-models
  (<https://github.com/ankandrew/open-image-models/releases/tag/assets>). The
  open-image-models code is MIT, "Copyright (c) 2024 ankandrew" (licence text in section 1).
- The weights carry no explicit licence. They were trained with ankandrew/yolov9, a fork of
  WongKinYiu/yolov9 (<https://github.com/WongKinYiu/yolov9>), which is licensed under the
  GNU General Public License v3.0. Whether GPL-3.0 reaches the trained weights is unsettled;
  the training data (about 11k images collected from the web, mostly open datasets) is not
  documented. See open-image-models issues #14, #20 and #22.
- YOLOv9 paper: Chien-Yao Wang, I-Hau Yeh, Hong-Yuan Mark Liao, "YOLOv9: Learning What You
  Want to Learn Using Programmable Gradient Information", ECCV 2024, arXiv:2402.13616.
- Status: needs counsel's opinion or replacement by a detector trained with MIT/Apache code
  on data with known rights before commercial distribution.

### Plate OCR: cct-s-v2-global-model and cct-xs-v2-global-model — MIT

- From fast-plate-ocr (<https://github.com/ankandrew/fast-plate-ocr>), release assets.
  Copyright (c) 2024 ankandrew. The author states that all OCR model weights and code are
  MIT (<https://github.com/ankandrew/fast-alpr/issues/49>). The MIT text is the
  fast-plate-ocr licence in section 1.

### Vehicle detector: rf-detr-nano-384-coco — Apache-2.0

- RF-DETR Nano by Roboflow (<https://github.com/roboflow/rf-detr>), re-exported to ONNX by
  ankandrew. Copyright 2025 Roboflow, Inc. Licensed under the Apache License, Version 2.0
  (<http://www.apache.org/licenses/LICENSE-2.0>; full text reproduced under python-multipart
  in section 1). Only the Nano/Small/Medium/Large sizes are Apache-2.0; RF-DETR XL and 2XL
  are under the Roboflow Platform Model License and must not be used.
- Trained on COCO. COCO annotations: Copyright COCO Consortium, licensed under Creative
  Commons Attribution 4.0 (CC BY 4.0, <https://creativecommons.org/licenses/by/4.0/>);
  see <https://cocodataset.org/#termsofuse>. COCO images remain under their Flickr owners'
  licences and are not distributed with platescan.
"""


def fonts() -> str:
    return (
        "## 3. Fonts\n\n"
        "### Barlow Condensed Bold (platescan/static/fonts/barlow-condensed-700.woff2)\n\n"
        "- Licence: SIL Open Font License 1.1 (`OFL-1.1`), no Reserved Font Name.\n"
        "- Source: <https://github.com/jpt/barlow>\n\n"
        + block(FONT_LICENSE.read_text(encoding="utf-8"))
    )


def build() -> str:
    pkgs = runtime_packages()
    sections = [HEADER, "## 1. Python packages\n",
                "| package | version | licence |\n|---|---|---|"]
    for name, ver in pkgs.items():
        dist = metadata.distribution(name)
        sections.append(f"| {dist.metadata['Name']} | {ver} | `{licence_expression(dist)}` |")
    sections.append("")
    sections += [package_section(name, ver) for name, ver in pkgs.items()]
    sections += [MODELS, fonts(),
                 "## 4. Appendix: OpenCV bundled third-party licences\n",
                 "Note: on macOS the bundled FFmpeg is built with `--enable-gpl` (GPL-3.0 or "
                 "later), although this file describes it as LGPL. See "
                 "`docs/compliance/licensing-risks.md`.\n",
                 appendix("opencv-python-headless"),
                 "## 5. Appendix: ONNX Runtime third-party notices\n",
                 appendix("onnxruntime")]
    return "\n".join(sections).rstrip() + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="fail if the file is out of date")
    args = ap.parse_args()
    text = build()
    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            sys.exit("THIRD_PARTY_NOTICES.md is out of date; run scripts/third_party_notices.py")
        print("THIRD_PARTY_NOTICES.md is up to date")
        return
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({len(text) // 1024} KB)")


if __name__ == "__main__":
    main()
