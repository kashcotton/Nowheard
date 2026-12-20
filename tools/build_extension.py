from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "extension"
OUT = ROOT / "dist"
GECKO = {"id": "extension@nowheard.pages.dev", "strict_min_version": "128.0"}


def manifest(browser: str) -> dict:
    data = json.loads((SOURCE / "manifest.json").read_text())
    if browser == "firefox":
        data.pop("minimum_chrome_version")
        data["background"] = {"scripts": ["read.js", "sites.js", "background.js"]}
        data["browser_specific_settings"] = {"gecko": GECKO}
    return data


def build(browser: str) -> Path:
    folder = OUT / f"nowheard-{browser}"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(SOURCE, folder, ignore=shutil.ignore_patterns(".*"))
    (folder / "manifest.json").write_text(json.dumps(manifest(browser), indent=2) + "\n")
    with zipfile.ZipFile(OUT / f"nowheard-{browser}.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(folder))
    return folder


if __name__ == "__main__":
    for name in ("chrome", "firefox"):
        print(build(name).relative_to(ROOT))
