#!/usr/bin/env python3
"""Fail unless the generated index lists every expected app version.

Each must be on its channel, so that a nightly never reaches phones that did
not ask for beta updates, and have its changelog.
"""

import json
import sys
from pathlib import Path

repo, expected_file = Path(sys.argv[1]), Path(sys.argv[2])
expected = json.loads(expected_file.read_text())
index = json.loads((repo / "index-v2.json").read_text())
packages = index.get("packages", {})

errors = []
for appid, versions in expected.items():
    listed = {v["manifest"]["versionCode"]: v
              for v in packages.get(appid, {}).get("versions", {}).values()}
    for v in versions:
        for code in v["versionCodes"]:
            if code not in listed:
                errors.append(f"{appid} versionCode {code} ({v['tag']}) "
                              f"missing from index-v2.json (has {sorted(listed)})")
                continue
            channels = listed[code].get("releaseChannels", [])
            if channels != ([] if v["channel"] == "stable" else [v["channel"]]):
                errors.append(f"{appid} versionCode {code} ({v['tag']}) should be "
                              f"{v['channel']} but has release channels {channels}")
            if v["changelog"] and not listed[code].get("whatsNew"):
                errors.append(f"{appid} versionCode {code} ({v['tag']}) has no changelog")
unexpected = sorted(set(packages) - set(expected))
if unexpected:
    errors.append(f"unexpected apps in index: {', '.join(unexpected)}")

for e in errors:
    print(f"::error::{e}", file=sys.stderr)
if errors:
    sys.exit(1)
print(f"index OK: {sum(len(v) for v in expected.values())} release(s) "
      f"of {len(expected)} app(s)")
