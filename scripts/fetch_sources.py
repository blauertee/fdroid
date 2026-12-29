#!/usr/bin/env python3
"""Download and verify the APKs listed in sources/*.yml.

For each source file, the current revision and older revisions from its git
history are read newest first, and the APKs of up to KEEP distinct release tags
are downloaded into the output directory. Every APK is checked against the
sha256 recorded in the revision that listed it, and against the
applicationId the source file is named after.

sources/<appid>.yml lists an app's newest builds. An app with a stable channel
also has sources/stable/<appid>.yml. Its newest release then becomes
CurrentVersionCode in the metadata: fdroid marks every version above that as
"Beta", and F-Droid offers those only to phones that allow beta updates.
Without a stable file everything is stable. A revision's optional changelog is
written where fdroid reads "What's new" from.

A tag counts as one version even when its per-ABI APKs carry different
versionCodes (Flutter's --split-per-abi does that). Writes a JSON file
mapping each published applicationId to the tags, versionCodes and channels
that must appear in the generated index. The store listing (descriptions,
screenshots) is checked out from the app's own repo at the commit of the newest
stable release, or of the newest version while there is none.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import yaml
from fdroidserver.common import get_apk_id

KEYS = {"repo": str, "tag": str, "commit": str, "apks": list}
OPTIONAL_KEYS = {"changelog": str}
CHANGELOG_LOCALE = "en-US"
APPID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
COMMIT_RE = re.compile(r"^([0-9a-f]{40})?$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.apk$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class SourceError(Exception):
    pass


def validate(text, where):
    """Parse and strictly validate one revision of a source file."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise SourceError(f"{where}: not valid YAML: {e}")
    if not isinstance(data, dict):
        raise SourceError(f"{where}: top level must be a mapping")
    missing = sorted(set(KEYS) - set(data))
    unknown = sorted(set(data) - set(KEYS) - set(OPTIONAL_KEYS))
    if missing:
        raise SourceError(f"{where}: missing key(s): {', '.join(missing)}")
    if unknown:
        raise SourceError(f"{where}: unknown key(s): {', '.join(unknown)}")
    for key, typ in (KEYS | OPTIONAL_KEYS).items():
        if key in data and not isinstance(data[key], typ):
            raise SourceError(
                f"{where}: '{key}' must be a {typ.__name__}, "
                f"got {type(data[key]).__name__}")
    if not REPO_RE.match(data["repo"]):
        raise SourceError(f"{where}: 'repo' must look like owner/name")
    if data["tag"] and not TAG_RE.match(data["tag"]):
        raise SourceError(f"{where}: 'tag' has invalid characters")
    if not COMMIT_RE.match(data["commit"]):
        raise SourceError(f"{where}: 'commit' must be 40 lowercase hex chars or empty")
    if bool(data["tag"]) != bool(data["apks"]):
        raise SourceError(f"{where}: 'tag' and 'apks' must both be empty or both be set")
    names = set()
    for i, apk in enumerate(data["apks"]):
        if not isinstance(apk, dict) or set(apk) != {"name", "sha256"}:
            raise SourceError(f"{where}: apks[{i}] must have exactly 'name' and 'sha256'")
        if not isinstance(apk["name"], str) or not NAME_RE.match(apk["name"]):
            raise SourceError(f"{where}: apks[{i}].name is not a plain .apk file name")
        if not isinstance(apk["sha256"], str) or not SHA256_RE.match(apk["sha256"]):
            raise SourceError(f"{where}: apks[{i}].sha256 must be 64 lowercase hex chars")
        if apk["name"] in names:
            raise SourceError(f"{where}: apks[{i}].name is listed twice")
        names.add(apk["name"])
    return data


def history(path):
    """Yield (commit, text) for older revisions of path, newest first."""
    log = subprocess.run(
        ["git", "log", "--format=%H", "--", str(path)],
        check=True, capture_output=True, text=True).stdout.split()
    for commit in log:
        show = subprocess.run(["git", "show", f"{commit}:{path}"],
                              capture_output=True, text=True)
        if show.returncode == 0:
            yield commit[:12], show.stdout


def fetch_version(appid, src, where, tmp):
    """Download and verify one revision's APKs.

    Returns [(versionCode, versionName, name, file)].
    """
    files = []
    for apk in src["apks"]:
        url = (f"https://github.com/{src['repo']}/releases/download/"
               f"{src['tag']}/{apk['name']}")
        dest = tmp / f"{src['tag']}-{apk['name']}"
        print(f"  downloading {url}")
        with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        if digest != apk["sha256"]:
            raise SourceError(f"{where}: sha256 mismatch for {apk['name']}: "
                              f"expected {apk['sha256']}, got {digest}")
        got_id, code, version = get_apk_id(str(dest))
        if got_id != appid:
            raise SourceError(f"{where}: {apk['name']} is {got_id}, not {appid}")
        files.append((int(code), version, apk["name"], dest))
    return files


def fetch_listing(appid, src, listings):
    """Check out the app's fastlane store listing at the source commit.

    fdroid update reads build/<appid>/fastlane/metadata/android/<locale>/, so
    the listing always matches the commit the newest APKs were built from.
    """
    if not src["commit"]:
        print(f"::warning::{appid}: no commit in source file, no store listing")
        return
    dest = listings / appid
    url = f"https://github.com/{src['repo']}.git"
    steps = [
        ["init", "--quiet", str(dest)],
        ["-C", str(dest), "remote", "add", "origin", url],
        ["-C", str(dest), "sparse-checkout", "set", "fastlane/metadata/android"],
        ["-C", str(dest), "fetch", "--quiet", "--depth", "1",
         "--filter=blob:none", "origin", src["commit"]],
        ["-C", str(dest), "checkout", "--quiet", "FETCH_HEAD"],
    ]
    for step in steps:
        run = subprocess.run(["git", *step], capture_output=True, text=True)
        if run.returncode != 0:
            print(f"::warning::{appid}: store listing not fetched from "
                  f"{src['repo']}@{src['commit'][:12]}: {run.stderr.strip()}")
            shutil.rmtree(dest, ignore_errors=True)
            return
    if not (dest / "fastlane/metadata/android").is_dir():
        print(f"::warning::{appid}: {src['repo']}@{src['commit'][:12]} "
              "has no fastlane/metadata/android")
        return
    print(f"  store listing from {src['repo']}@{src['commit'][:12]}")


def keep_versions(appid, path, keep, taken, tmp, out):
    """Download up to `keep` releases listed by path's revisions, newest first.

    versionCodes in `taken` are already published by the other channel.
    Returns [{"src", "versions": {versionCode: versionName}}].
    """
    current = validate(path.read_text(), str(path))
    if not current["tag"]:
        print(f"{path}: empty tag, nothing to publish yet")
        return []
    kept, seen_tags = [], set()
    revisions = [("working tree", path.read_text())] + list(history(path))
    for rev, text in revisions:
        if len(kept) == keep:
            break
        where = f"{path} @ {rev}"
        try:
            src = validate(text, where)
        except SourceError as e:
            print(f"  skipping old revision: {e}")
            continue
        if not src["tag"] or src["tag"] in seen_tags:
            continue
        seen_tags.add(src["tag"])
        try:
            files = fetch_version(appid, src, where, tmp)
        except urllib.error.HTTPError as e:
            if not kept:
                raise SourceError(f"{where}: download failed: {e}")
            print(f"::warning::{appid}: skipping old release {src['tag']}: {e}")
            continue
        versions = {code: name for code, name, _, _ in files}
        if len(versions) != len(files):
            raise SourceError(f"{where}: two APKs share a versionCode")
        used = taken | {c for k in kept for c in k["versions"]}
        if clash := sorted(set(versions) & used):
            if not kept:
                raise SourceError(f"{where}: versionCode(s) {clash} already used")
            print(f"  skipping {src['tag']}: versionCode(s) {clash} already kept")
            continue
        kept.append({"src": src, "versions": versions})
        for code, _, name, f in files:
            shutil.move(f, out / f"{appid}_{code}_{name}")
        print(f"  kept {src['tag']} (versionCodes {sorted(versions)})")
    if len(kept) < keep:
        print(f"::warning::{path}: only {len(kept)} of {keep} versions available")
    return kept


def channel_of(appid, release, stable_codes):
    """"Beta" if the release is newer than the stable one, else "stable".

    fdroid compares each APK with one versionCode per app, so a release whose
    ABIs fall on both sides of it would be Beta on some phones only.
    """
    codes = sorted(release["versions"])
    if not stable_codes or codes[-1] < min(stable_codes):
        return "stable"
    if codes[0] > max(stable_codes):
        return "Beta"
    raise SourceError(
        f"{appid}: versionCodes {codes} of {release['src']['tag']} are neither "
        f"all above nor all below the stable release's {sorted(stable_codes)}")


def write_stable_metadata(appid, stable, metadata):
    """Set the app's current version and add its changelogs.

    fdroid takes a version's changelog from
    <metadata>/<appid>/<locale>/changelogs/<versionCode>.txt, and only for
    versions listed in Builds.
    """
    file = metadata / f"{appid}.yml"
    data = yaml.safe_load(file.read_text())
    if managed := sorted({"CurrentVersion", "CurrentVersionCode", "Builds"} & set(data)):
        raise SourceError(f"{file}: {', '.join(managed)} come(s) from the stable source")
    code, name = max(stable[0]["versions"].items())
    data["CurrentVersion"] = name
    data["CurrentVersionCode"] = code
    data["Builds"] = [
        {"versionName": n, "versionCode": c}
        for c, n in sorted(v for k in stable for v in k["versions"].items())]
    file.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    changelogs = metadata / appid / CHANGELOG_LOCALE / "changelogs"
    for release in stable:
        if text := release["src"].get("changelog", "").strip():
            changelogs.mkdir(parents=True, exist_ok=True)
            for c in release["versions"]:
                (changelogs / f"{c}.txt").write_text(text + "\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--sources", type=Path, default=Path("sources"))
    p.add_argument("--metadata", type=Path, required=True,
                   help="scratch copy of metadata/; stable versions are written to it")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--expected", type=Path, required=True)
    p.add_argument("--listings", type=Path, required=True)
    p.add_argument("--keep", type=int, default=2, help="releases per channel")
    args = p.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    expected = {}
    stable_sources = args.sources / "stable"
    if orphans := sorted({f.name for f in stable_sources.glob("*.yml")}
                         - {f.name for f in args.sources.glob("*.yml")}):
        raise SourceError(f"{stable_sources}: no newest builds in {args.sources} "
                          f"for {', '.join(orphans)}")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        for path in sorted(args.sources.glob("*.yml")):
            appid = path.stem
            if not APPID_RE.match(appid):
                raise SourceError(f"{path}: file name is not an applicationId")
            if not (args.metadata / f"{appid}.yml").is_file():
                raise SourceError(f"{path}: no {args.metadata}/{appid}.yml")
            print(f"{appid}:")
            stable_path = stable_sources / path.name
            stable = []
            if stable_path.is_file():
                stable = keep_versions(appid, stable_path, args.keep, set(), tmp, args.out)
            taken = {c for k in stable for c in k["versions"]}
            newest = keep_versions(appid, path, args.keep, taken, tmp, args.out)
            if not stable and not newest:
                continue

            stable_codes = set(stable[0]["versions"]) if stable else set()
            expected[appid] = [
                {"tag": k["src"]["tag"], "versionCodes": sorted(k["versions"]),
                 "channel": "stable",
                 "changelog": bool(k["src"].get("changelog", "").strip())}
                for k in stable
            ] + [
                {"tag": k["src"]["tag"], "versionCodes": sorted(k["versions"]),
                 "channel": channel_of(appid, k, stable_codes),
                 "changelog": False}
                for k in newest]
            if stable:
                write_stable_metadata(appid, stable, args.metadata)
            fetch_listing(appid, (stable or newest)[0]["src"], args.listings)

    args.expected.write_text(json.dumps(expected, indent=2) + "\n")


if __name__ == "__main__":
    try:
        main()
    except SourceError as e:
        print(f"::error::{e}", file=sys.stderr)
        sys.exit(1)
