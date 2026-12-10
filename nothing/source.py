"""Resolve an explicit NothingOSS release/ref to an immutable source commit."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
LATEST_RELEASE = "所选机型最新官方发布（运行时查询）"


def api(path):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "nothing-kernel-builder"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    for attempt in range(3):
        try:
            with urlopen(Request("https://api.github.com/" + path, headers=headers), timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2 ** attempt)


def git(*args, cwd=None):
    attempts = 3 if args[0] in ("fetch", "ls-remote") else 1
    for attempt in range(attempts):
        try:
            return subprocess.check_output(["git", *args], cwd=cwd, text=True, encoding="utf-8").strip()
        except subprocess.CalledProcessError:
            if attempt == attempts - 1:
                raise
            time.sleep(2 ** attempt)


def device_for(model):
    normalize = lambda value: re.sub(r"[^a-z0-9]", "", value.lower().replace("nothing", ""))
    if normalize(model) in ("phone1", "spacewar", "a063"):
        raise ValueError("Phone (1) uses a non-GKI 5.4 kernel; the upstream GKI patch stack does not support it.")
    devices = json.loads((ROOT / "nothing/devices.json").read_text(encoding="utf-8"))["devices"]
    for key, item in devices.items():
        if normalize(model) in {normalize(v) for v in [key, item["name"], *item["aliases"]]}:
            return {"id": key, **item}
    raise ValueError("Unknown/unsupported model. Supported: " + ", ".join(devices))


def remote_refs(repository):
    refs = {}
    output = git("ls-remote", "--heads", "--tags", "https://github.com/" + repository + ".git")
    for line in output.splitlines():
        sha, name = line.split()
        peeled = name.endswith("^{}")
        name = name.removesuffix("^{}")
        if name not in refs or peeled:
            refs[name] = sha
    return refs


def release_history(repository, branches):
    """Follow each branch's README release commits, including 'No update' releases.

    README introduction commits identify releases even when their commit titles
    omit the OS version. Old Android/Linux README history is not a device release.
    """
    releases = []
    details = {}
    for branch, head in branches.items():
        for page in range(1, 11):
            query = urlencode({"sha": head, "path": "README.md", "per_page": 100, "page": page})
            commits = api(f"repos/{repository}/commits?{query}")
            for commit in commits:
                sha = commit["sha"]
                if sha not in details:
                    details[sha] = api(f"repos/{repository}/commits/{sha}?per_page=100")
                detail = details[sha]
                files = detail.get("files", [])
                # Source import commits can change thousands of files. GitHub
                # paginates the file list separately from the commit history.
                for file_page in range(2, 31):
                    if any(file["filename"] == "README.md" for file in files) or len(files) % 100:
                        break
                    extra = api(f"repos/{repository}/commits/{sha}?per_page=100&page={file_page}")["files"]
                    if not extra:
                        break
                    files.extend(extra)
                if not any(file["filename"] == "README.md" for file in files):
                    raise ValueError(f"Cannot inspect README changes for {sha}; use an explicit source SHA.")
                added = []
                for file in files:
                    if file["filename"] != "README.md":
                        continue
                    if "patch" not in file:
                        raise ValueError(f"GitHub omitted README diff for {sha}; use an explicit source SHA.")
                    added = [line[1:] for line in file["patch"].splitlines()
                             if line.startswith("+") and not line.startswith("+++")]
                version_lines = [line for line in added if re.search(r"\b(?:NOS|OS)\b", line, re.I)
                                 and re.search(r"\d+\.\d+", line)]
                if version_lines:
                    releases.append({"branch": branch, "sha": sha, "versions": version_lines,
                                     "committed_at": commit["commit"].get("committer", {}).get("date", ""),
                                     "subject": commit["commit"]["message"].splitlines()[0]})
            if len(commits) < 100:
                break
        else:
            raise ValueError(f"Release history for {branch} exceeded 1000 README commits; choose a branch/SHA.")
    return releases


def select_release(releases, version):
    boundary = re.compile(r"(?<![A-Za-z0-9.])" + re.escape(version) + r"(?![A-Za-z0-9.])", re.I)
    matches = {}
    for release in releases:
        # Match only newly added release entries, never an old version still
        # mentioned in a newer cumulative README.
        if any(boundary.search(re.sub(r"\b(?:NOS|OS)[.\s]*", " ", line, flags=re.I))
               for line in release["versions"]):
            matches.setdefault(release["sha"], []).append(release)
    if len(matches) != 1:
        choices = "\n".join(f"  {row['branch']} {sha}: {'; '.join(row['versions'])}"
                            for sha, rows in matches.items() for row in rows)
        raise ValueError(f"Version {version!r} has {len(matches)} release commit matches. "
                         "Use --branch, a full build identifier or an official Git ref/SHA.\n" + choices)
    sha, rows = next(iter(matches.items()))
    return sha, rows[0]["branch"] + ":release:" + version


def device_branches(refs, pattern, requested=""):
    branches = {name.removeprefix("refs/heads/"): sha for name, sha in refs.items()
                if name.startswith("refs/heads/") and re.search(pattern, name.removeprefix("refs/heads/"), re.I)}
    if requested:
        requested = requested.removeprefix("refs/heads/")
        if requested not in branches:
            raise ValueError("Unknown official branch or branch belongs to another model. Available: " + ", ".join(branches))
        branches = {requested: branches[requested]}
    if not branches:
        raise ValueError("No official branches match this device profile; review the device branch mapping.")
    return branches


def belongs_to_branches(repository, sha, branches):
    if sha in branches.values():
        return True
    for head in set(branches.values()):
        try:
            comparison = api(f"repos/{repository}/compare/{sha}...{head}")
        except HTTPError as error:
            if error.code in (404, 409):
                continue
            raise
        if comparison["status"] in ("ahead", "identical"):
            return True
    return False


def resolve(repository, version, branch="", branch_pattern=".*"):
    """Resolve refs or release entries across every official branch."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/+\-]{0,180}", version):
        raise ValueError("Version must be an official Git branch/tag/SHA or an OS/build identifier (no spaces).")
    repo = "repos/" + repository
    refs = remote_refs(repository)
    branches = device_branches(refs, branch_pattern, branch)
    if re.fullmatch(r"[0-9a-fA-F]{40}", version):
        commit = api(f"{repo}/commits/{version}")
        if not belongs_to_branches(repository, commit["sha"], branches):
            raise ValueError("Requested source SHA is not an ancestor of a selected device branch.")
        return commit["sha"], version

    candidates = {}
    for name, sha in refs.items():
        short = re.sub(r"^refs/(heads|tags)/", "", name)
        if version in (name, short):
            candidates[name] = sha
    if len(set(candidates.values())) == 1:
        sha = next(iter(candidates.values()))
        selected_heads = [name.removeprefix("refs/heads/") for name in candidates if name.startswith("refs/heads/")]
        if selected_heads and not any(name in branches for name in selected_heads):
            raise ValueError("Requested branch belongs to another model or differs from source_branch.")
        if not belongs_to_branches(repository, sha, branches):
            raise ValueError("Requested ref does not belong to a selected device branch.")
        return sha, next(iter(candidates))
    if candidates:
        raise ValueError("Ambiguous branch/tag; use refs/heads/... or refs/tags/... explicitly.")

    return select_release(release_history(repository, branches), version)


def latest_release(device):
    repository = device["repository"]
    branches = device_branches(remote_refs(repository), device["branch_pattern"])
    device_names = {name.lower() for name in device["device_names"]}
    candidates = []
    for release in release_history(repository, branches):
        for line in release["versions"]:
            os_version = re.search(r"\b(?:NOS|OS)[.\s]*(\d+(?:\.[0-9a-z]+)+)", line, re.I)
            if not os_version:
                continue
            build = re.search(r"\(([A-Za-z0-9][A-Za-z0-9._/+\-]+)\)", line)
            version = build[1] if build else os_version[1]
            if build and re.split(r"[-_]", version)[0].lower() not in device_names:
                continue
            number = tuple(map(int, re.findall(r"\d+", os_version[1])))
            date = re.search(r"[-_](\d{8}|\d{6})[-_]\d{4}", version)
            build_date = date[1] if date else ""
            if len(build_date) == 6:
                build_date = "20" + build_date
            rank = number, build_date, release["committed_at"], version, release["branch"], release["sha"]
            candidates.append(rank)
    for _, _, _, version, branch, sha in sorted(set(candidates), reverse=True):
        if re.search(device["readme_pattern"], raw_file(repository, sha, "README.md"), re.I):
            return version, sha, f"{branch}:release:{version}"
    raise ValueError("No official release matches the selected device. Choose an official ref or SHA.")


def raw_file(repository, sha, name, optional=False):
    url = f"https://raw.githubusercontent.com/{repository}/{sha}/{name}"
    for attempt in range(3):
        try:
            with urlopen(url, timeout=30) as response:
                return response.read().decode("utf-8")
        except HTTPError as error:
            if optional and error.code == 404:
                return ""
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2 ** attempt)


CONFIGS = ("build.config.constants", "build.config.common")


def parse_build_metadata(makefile, configs):
    numbers = []
    for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL"):
        match = re.search(r"^" + key + r"\s*=\s*(\d+)\s*$", makefile, re.M)
        if not match:
            raise ValueError("Missing kernel version field: " + key)
        numbers.append(match[1])
    configs = "\n".join(configs)
    branches = set(re.findall(r"^BRANCH=['\"]?(android\d+)-(\d+\.\d+)", configs, re.M))
    if len(branches) != 1:
        raise ValueError("Cannot uniquely determine Android GKI base from Nothing build.config files.")
    android, base = branches.pop()
    if base != ".".join(numbers[:2]):
        raise ValueError("Kernel Makefile and build.config BRANCH disagree.")
    clang = re.search(r"^CLANG_VERSION=['\"]?(r[0-9]+[a-z0-9]*)", configs, re.M)
    if not clang:
        clang = re.search(r"/clang-(r[0-9]+[a-z0-9]*)/bin", configs)
    if not clang:
        raise ValueError("Nothing source does not declare a supported Clang version.")
    generations = set(re.findall(r"^KMI_GENERATION=['\"]?(\d+)", configs, re.M))
    if len(generations) != 1:
        raise ValueError("Cannot uniquely determine KMI_GENERATION from Nothing build.config files.")
    return {"android_version": android, "kernel_version": base,
            "sub_level": numbers[2], "clang_version": clang[1], "kmi_generation": generations.pop()}


def checkout(device, sha, destination):
    destination = Path(destination)
    if destination.exists():
        raise ValueError("Source destination already exists: " + str(destination))
    destination.mkdir(parents=True)
    git("init", str(destination))
    git("remote", "add", "origin", "https://github.com/" + device["repository"] + ".git", cwd=destination)
    git("fetch", "--depth=1", "origin", sha, cwd=destination)
    git("checkout", "--detach", "FETCH_HEAD", cwd=destination)
    if git("rev-parse", "HEAD", cwd=destination) != sha:
        raise ValueError("Checked-out commit differs from resolved NothingOSS commit.")
    metadata = parse_build_metadata(
        (destination / "Makefile").read_text(encoding="utf-8"),
        [(destination / name).read_text(encoding="utf-8") for name in CONFIGS if (destination / name).is_file()],
    )
    release_notes = (destination / "README.md").read_text(encoding="utf-8")
    if not re.search(device["readme_pattern"], release_notes, re.I):
        raise ValueError("This source commit's release notes do not identify the selected device.")
    if metadata["kernel_version"] != device["kernel"]:
        raise ValueError("This official ref uses a different kernel base; update the device profile first.")
    if not (destination / "arch/arm64/configs/gki_defconfig").is_file():
        raise ValueError("This source release has no gki_defconfig; a device-specific build recipe is required.")
    return metadata


def select_menu_release(device, label):
    if label == LATEST_RELEASE:
        return latest_release(device)
    catalog = json.loads((ROOT / "nothing/releases.json").read_text(encoding="utf-8"))
    entries = [entry for entry in catalog["entries"] if entry["label"] == label]
    if len(entries) != 1:
        raise ValueError("未找到该官方发布条目，请重新选择源码版本。")
    entry = entries[0]
    if entry["model"] != device["id"] or entry["repository"] != device["repository"]:
        raise ValueError(f"所选源码版本与 {device['name']} 不匹配，请选择对应机型的条目。")
    version = entry["version"]
    sha, _ = resolve(device["repository"], entry["sha"], entry["branch"], device["branch_pattern"])
    return version, sha, f"{entry['branch']}:release:{version}"


def resolve_plan(source):
    model, separator, label = source.partition(" | ")
    if separator:
        device = device_for(model)
        version, sha, ref = select_menu_release(device, label)
    else:
        parts = source.split(maxsplit=1)
        if not parts:
            raise ValueError("Enter a device such as phone-2, optionally followed by a version, ref or SHA.")
        device = device_for(parts[0])
        if len(parts) == 1:
            version, sha, ref = latest_release(device)
        else:
            version = parts[1].strip()
            sha, ref = resolve(device["repository"], version, branch_pattern=device["branch_pattern"])
    repository = device["repository"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Invalid NothingOSS commit SHA")
    metadata = parse_build_metadata(
        raw_file(repository, sha, "Makefile"),
        [raw_file(repository, sha, name, optional=True) for name in CONFIGS],
    )
    if metadata["kernel_version"] != device["kernel"]:
        raise ValueError("This official ref uses a different kernel base; update its device profile first.")
    return {"device": device, "requested_version": version, "source_ref": ref, "source_sha": sha, **metadata}


def build_settings(inputs):
    name = inputs.get("version", "").strip()
    if name and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", name):
        raise ValueError("自定义版本名需以英文字母或数字开头，最多 32 位，可含点、下划线和连字符。")
    value = inputs.get("build_time", "").strip()
    if value in ("", "N", "n"):
        return {"version_name": name, "build_time": ""}
    value = " ".join(value.split())
    for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%a %b %d %H:%M:%S UTC %Y"):
        try:
            parsed = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if value[:3].isalpha() and value[:3] != parsed.strftime("%a"):
            break
        return {"version_name": name, "build_time": parsed.strftime("%a %b %d %H:%M:%S UTC %Y")}
    raise ValueError("构建时间无效，请使用 YYYY-MM-DD HH:MM:SS UTC。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("resolve").add_argument("source", help="Device alias and optional official version/ref/SHA")
    commands.add_parser("checkout")
    args = parser.parse_args()
    if args.command == "resolve":
        plan = resolve_plan(args.source)
        if os.environ.get("GITHUB_OUTPUT"):
            outputs = {key: plan[key] for key in ("android_version", "kernel_version", "sub_level")}
            outputs["kernel_full"] = f"{plan['kernel_version']}.{plan['sub_level']}"
            outputs["os_patch_level"] = "NothingOSS"
            plan.update(display_sub="", os_patch_level=outputs["os_patch_level"])
            outputs["plan"] = json.dumps(plan, separators=(",", ":"))
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
                for key, value in outputs.items():
                    handle.write(f"{key}={value}\n")
    else:
        plan = json.loads(os.environ["NOTHING_PLAN"])
        inputs = json.loads(os.environ["BUILD_INPUTS"])
        device = device_for(plan["device"]["id"])
        if device != plan["device"] or not re.fullmatch(r"[0-9a-f]{40}", plan["source_sha"]):
            raise ValueError("Invalid NothingOSS source plan")
        plan["build_settings"] = build_settings(inputs)
        plan["patch_inputs"] = {key: inputs[key] for key in (
            "ksu_variant", "ksu_mode", "enable_susfs", "use_kpm", "droidspaces", "droidspaces_ntsync",
            "use_zram", "use_bbg", "use_net_enhance", "use_rekernel", "use_nomount", "cve_2026_43499_patch",
        )}
        metadata = checkout(device, plan["source_sha"], Path(os.environ["KERNEL_ROOT"]) / "common")
        if any(plan[key] != value for key, value in metadata.items()):
            raise ValueError("NothingOSS checkout differs from the resolved build metadata")
        Path("nothing-plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(plan, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
