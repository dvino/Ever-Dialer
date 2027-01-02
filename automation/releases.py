#!/usr/bin/env python3
"""Build official Ever Dialer releases with the no-popup and adaptive calling UI patches.

No third-party Python packages or extra GitHub secrets are required. The build
keeps upstream's signing configuration and application ID; adaptive builds carry a monotonic fork versionCode.
Only the isolated publish job receives a token with contents:write permission.
"""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

UPSTREAM = "hari161008/Ever-Dialer"
BASELINE = "v16.0.0"
MAIN_ACTIVITY = "app/src/main/java/com/coolappstore/everdialer/by/svhp/MainActivity.kt"
MARKER = "ever-dialer-no-popups"
APPLICATION_ID = "com.coolappstore.everdialer.by.svhp"
SIGNER_SHA256 = "07beade514a0431263965d14dfb450f7f8034b920c3eddbf4911f79acf49b18c"
LAYOUT_FILES = [
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/controller/FloatingCallService.kt",
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/view/screen/settings/ActionButtonsSettingsScreen.kt",
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/view/screen/settings/CustomBackgroundPickerScreen.kt",
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/view/components/AdaptiveCallLayoutPolicy.kt",
    "app/src/test/java/com/coolappstore/everdialer/by/svhp/view/components/AdaptiveCallLayoutPolicyTest.kt",
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/view/components/ClassicSwipeToAnswer.kt",
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/view/components/ExtraAnswerStyles.kt",
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/view/screen/CallActivity.kt",
]
GRADLE_FILE = "app/build.gradle"
# The author published APK 16.0.0 (versionCode 19) while leaving its tag on
# 15.0.0. Select the corresponding immutable upstream source; never rewrite
# Android version metadata. No moving branch is used for automatic builds.
SOURCE_OVERRIDES = {
    "v16.0.0": {
        "tag_sha": "ec56be99bc0f9dadaae68d3891c4c0d23dedcade",
        "source_sha": "498695dcebba9c0a452a5348448ca879607f3acb",
        "official_apk_sha256": "a240a254815000104786f077f8d5140413190247047846dcebd67d1c89bd3120",
        "reason": "Upstream v16.0.0 tag points to version 15.0.0; the selected upstream commit has the official APK's unchanged versionName 16.0.0 and versionCode 19.",
    },
}


def fail(message):
    raise RuntimeError(message)


def api(path, method="GET", data=None, missing_ok=False):
    url = "https://api.github.com" + path
    headers = {"Accept": "application/vnd.github+json", "User-Agent": MARKER,
               "X-GitHub-Api-Version": "2022-11-28"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    payload = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(data).encode()
    try:
        with urlopen(Request(url, data=payload, headers=headers, method=method), timeout=60) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except HTTPError as error:
        if missing_ok and error.code == 404:
            return None
        fail(f"GitHub API {method} {path}: HTTP {error.code}; retry the workflow after resolving the error")


def releases(repository):
    result = []
    for page in range(1, 1001):
        batch = api(f"/repos/{repository}/releases?per_page=100&page={page}")
        if not isinstance(batch, list):
            fail("Unexpected GitHub release-list response")
        result.extend(batch)
        if len(batch) < 100:
            return result
    fail("Release pagination limit exceeded; refusing an incomplete release list")


def repository():
    value = os.environ.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value) or value.lower() == UPSTREAM.lower():
        fail("GITHUB_REPOSITORY must identify the personal fork, not upstream")
    return value


def tag_name(tag):
    if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,100}", tag):
        fail(f"Unsupported upstream tag spelling: {tag!r}")
    if ".." in tag or tag.endswith((".", ".lock")):
        fail("Unsafe upstream tag")
    return "no-popups-" + tag + (".1-adaptive" if tag == "v18.0.0" else "")


def adaptive(tag):
    version = re.fullmatch(r"[vV]?(\d+)(?:\.\d+){1,3}", tag)
    return bool(version and int(version[1]) >= 18)


def changed_files(plan):
    return sorted([MAIN_ACTIVITY] + (LAYOUT_FILES + [GRADLE_FILE] if adaptive(plan["upstream_tag"]) else []))


def release_version(plan, upstream_name, upstream_code):
    if not adaptive(plan["upstream_tag"]):
        return upstream_name, upstream_code
    name = upstream_name + (".1" if plan["upstream_tag"] == "v18.0.0" else "")
    return name, max(upstream_code + 1, plan["previous_version_code"] + 1)


def latest_version_code(repo):
    last = api(f"/repos/{repo}/releases/latest")
    asset = next((a for a in last.get("assets", []) if a.get("name") == "provenance.json"), None)
    if not asset:
        fail("No provenance for the previously published APK; cannot guarantee a monotonic update")
    # Read the public release asset from this fork, never a caller-provided URL.
    url = f"https://github.com/{repo}/releases/download/{quote(last['tag_name'], safe='')}/provenance.json"
    with urlopen(Request(url, headers={"User-Agent": MARKER}), timeout=60) as response:
        previous = json.load(response)
    if previous.get("application_id") != APPLICATION_ID:
        fail("The latest release provenance has a different application ID")
    certs = re.findall(r"certificate SHA-256 digest: ([0-9a-f]+)", previous.get("signature_verification", ""))
    if certs != [SIGNER_SHA256]:
        fail("The latest release provenance has a different signing certificate")
    code = previous.get("version_code")
    if type(code) is not int or code < 1:
        fail("Invalid previous versionCode")
    return code


def apply_adaptive(source, plan, upstream_name, upstream_code):
    patch = Path(__file__).with_name("adaptive-layout.patch").resolve()
    # Do not silently drop layout fixes when upstream edits these screens.
    git(source, "apply", "--check", str(patch))
    git(source, "apply", str(patch))
    git(source, "add", "-N", "--", *LAYOUT_FILES)
    name, code = release_version(plan, upstream_name, upstream_code)
    path = source / GRADLE_FILE
    text = path.read_text(encoding="utf-8")
    # Only the defaultConfig version metadata is replaced. Play-flavor overrides,
    # package names, permissions and the signing configuration are untouched.
    match = re.search(r"\bdefaultConfig\s*\{([^{}]+)\}", text, re.S)
    if not match:
        fail("Unexpected defaultConfig format")
    part, n = re.subn(r"(\bversionCode\s*(?:=\s*)?)" + str(upstream_code) + r"\b",
                      lambda m: m[1]+str(code), match[1])
    part, m = re.subn(r'(\bversionName\s*(?:=\s*)?["\'])' + re.escape(upstream_name) + r'(["\'])',
                      lambda x: x[1]+name+x[2], part)
    if (n, m) != (1, 1):
        fail("Unexpected upstream version declaration")
    path.write_text(text[:match.start(1)] + part + text[match.end(1):], encoding="utf-8")
    return name, code


def marker(plan):
    return f"<!-- {MARKER}: upstream_release_id={plan['release_id']} -->"


def release_complete(release, plan):
    if release.get("draft"):
        return False
    if marker(plan) not in (release.get("body") or ""):
        fail(f"Existing release {plan['fork_tag']} was not created by this automation; refusing to overwrite it")
    names = {asset["name"] for asset in release.get("assets", [])}
    expected = {apk_name(plan), source_name(plan), "source.diff", "provenance.json", "SHA256SUMS"}
    if not expected.issubset(names):
        fail(f"Published release {plan['fork_tag']} is incomplete; inspect it before rebuilding")
    return True


def apk_name(plan):
    return f"Ever-Dialer-{plan['upstream_tag']}-no-popups.apk"


def source_name(plan):
    return f"Ever-Dialer-{plan['upstream_tag']}-no-popups-source.tar.gz"


def plan_release():
    repo = repository()
    requested = os.environ.get("REQUESTED_TAG", "").strip()
    own = {item["tag_name"]: item for item in releases(repo)}
    if requested:
        tag_name(requested)
        candidates = [api(f"/repos/{UPSTREAM}/releases/tags/{quote(requested, safe='')}")]
    else:
        baseline = api(f"/repos/{UPSTREAM}/releases/tags/{BASELINE}")
        since = baseline.get("published_at")
        if not since:
            fail("The baseline release has no publication date")
        candidates = [item for item in releases(UPSTREAM)
                      if not item.get("draft") and not item.get("prerelease")
                      and item.get("published_at") and item["published_at"] >= since]
    candidates.sort(key=lambda item: (item.get("published_at") or "", item["id"]))
    chosen = None
    for item in candidates:
        if item.get("draft") or item.get("prerelease") or not item.get("published_at"):
            fail("Only published stable upstream releases are supported")
        candidate = {
            "upstream": UPSTREAM, "upstream_tag": item["tag_name"],
            "release_id": item["id"], "published_at": item["published_at"],
            "upstream_url": item["html_url"], "fork_tag": tag_name(item["tag_name"]),
            "repository": repo,
        }
        existing = own.get(candidate["fork_tag"])
        if existing and release_complete(existing, candidate):
            continue
        commit = api(f"/repos/{UPSTREAM}/commits/{quote(item['tag_name'], safe='')}")
        candidate["tag_sha"] = commit["sha"]
        candidate["source_sha"] = commit["sha"]
        override = SOURCE_OVERRIDES.get(item["tag_name"])
        if override and override["tag_sha"] == commit["sha"]:
            expected_digest = "sha256:" + override["official_apk_sha256"]
            if not any(asset.get("name", "").lower().endswith(".apk") and asset.get("digest") == expected_digest
                       for asset in item.get("assets", [])):
                fail("The v16.0.0 official APK changed; review its source override before building")
            candidate["source_sha"] = override["source_sha"]
            candidate["source_override_reason"] = override["reason"]
            candidate["official_apk_sha256"] = override["official_apk_sha256"]
        if not re.fullmatch(r"[0-9a-f]{40}", candidate["source_sha"]):
            fail("GitHub did not return an immutable source commit SHA")
        if adaptive(candidate["upstream_tag"]):
            candidate["previous_version_code"] = latest_version_code(repo)
        chosen = candidate
        break
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("ready=" + ("true" if chosen else "false") + "\n")
            handle.write("release=" + json.dumps(chosen or {}, separators=(",", ":")) + "\n")
    print(json.dumps(chosen, indent=2) if chosen else "All eligible upstream releases have already been built.")


def read_plan():
    plan = json.loads(os.environ["RELEASE_PLAN_JSON"])
    if plan.get("upstream") != UPSTREAM or plan.get("repository") != repository():
        fail("Release plan does not match the upstream and fork")
    if plan.get("fork_tag") != tag_name(plan.get("upstream_tag")):
        fail("Release plan tag is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", plan.get("source_sha", "")):
        fail("Release plan source commit is invalid")
    if adaptive(plan["upstream_tag"]) and (type(plan.get("previous_version_code")) is not int or plan["previous_version_code"] < 1):
        fail("Adaptive build requires the previous published versionCode")
    return plan


def command(args, cwd=None, env=None):
    result = subprocess.run(args, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, text=True)
    return result.stdout.strip()


def git(source, *args, env=None):
    return command(["git", "-C", str(source), *args], env=env)


def digest(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def source_version(source, plan):
    tag_match = re.fullmatch(r"[vV]?(\d+(?:\.\d+){1,3})", plan["upstream_tag"])
    if not tag_match:
        fail("The upstream release tag is not a supported numeric version; inspect it before building")
    gradle = (source / "app/build.gradle").read_text(encoding="utf-8")
    defaults = re.search(r"\bdefaultConfig\s*\{([^{}]+)\}", gradle, re.S)
    if not defaults:
        fail("The upstream Android version configuration changed; inspect it before building")
    name = re.search(r'\bversionName\s*(?:=\s*)?[\"\']([^\"\']+)[\"\']', defaults[1])
    code = re.search(r"\bversionCode\s*(?:=\s*)?(\d+)\b", defaults[1])
    if not name or not code:
        fail("Cannot read the unchanged upstream versionName/versionCode")
    if name[1] != tag_match[1]:
        fail(f"Upstream release {plan['upstream_tag']} points to source version {name[1]}; refusing to publish the wrong version")
    return name[1], int(code[1])


def prepare(source, output):
    plan = read_plan()
    source, output = source.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if git(source, "rev-parse", "HEAD") != plan["source_sha"]:
        fail("Checkout does not match the resolved upstream release commit")
    if git(source, "status", "--porcelain"):
        fail("Upstream checkout must be clean before patching")
    upstream_name, upstream_code = source_version(source, plan)
    version_name, version_code = upstream_name, upstream_code
    subprocess.run([sys.executable, str(Path(__file__).with_name("patch.py")), "--source", str(source)], check=True)
    if adaptive(plan["upstream_tag"]):
        version_name, version_code = apply_adaptive(source, plan, upstream_name, upstream_code)
    git(source, "diff", "--check")
    expected = changed_files(plan)
    if sorted(git(source, "diff", "--name-only").splitlines()) != expected:
        fail("Unexpected source change outside the reviewed patch allowlist")
    patch = subprocess.check_output(["git", "-C", str(source), "diff", "--binary", "--", *expected])
    (output / "source.diff").write_bytes(patch)
    env = os.environ.copy()
    env.update({"GIT_AUTHOR_NAME": "Ever Dialer popup patch", "GIT_COMMITTER_NAME": "Ever Dialer popup patch",
                "GIT_AUTHOR_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
                "GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
                "GIT_AUTHOR_DATE": plan["published_at"], "GIT_COMMITTER_DATE": plan["published_at"]})
    git(source, "add", "--", *expected)
    git(source, "-c", "commit.gpgsign=false", "commit", "-m",
        ("Remove promotional screens and improve adaptive call layouts" if adaptive(plan["upstream_tag"]) else
         "Remove automatic donation and subscription screens") + "\n\nUpstream release: " + plan["upstream_tag"], env=env)
    patched_sha = git(source, "rev-parse", "HEAD")
    git(source, "tag", plan["fork_tag"], patched_sha)
    git(source, "bundle", "create", str(output / "source.bundle"), "refs/tags/" + plan["fork_tag"])
    git(source, "archive", "--format=tar.gz", "--prefix=Ever-Dialer-no-popups/",
        "--output=" + str(output / source_name(plan)), patched_sha)
    provenance = dict(plan, patched_sha=patched_sha, automation_sha=os.environ.get("GITHUB_SHA", ""),
                      source_version_name=version_name, source_version_code=version_code,
                      source_bundle_sha256=digest(output / "source.bundle"),
                      upstream_version_name=upstream_name, upstream_version_code=upstream_code,
                      changed_files=expected, application_config=("Only fork version metadata changed; package/signing preserved"
                          if adaptive(plan["upstream_tag"]) else "Unmodified upstream configuration"))
    (output / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")


def package(source, output):
    plan = read_plan()
    output = output.resolve()
    provenance = json.loads((output / "provenance.json").read_text(encoding="utf-8"))
    if git(source, "rev-parse", "HEAD") != provenance["patched_sha"]:
        fail("Source commit changed during the build")
    if git(source, "diff", "--name-only", "HEAD"):
        fail("The build modified tracked source files")
    apk_dir = source / "app/build/outputs/apk/github/release"
    metadata = json.loads((apk_dir / "output-metadata.json").read_text(encoding="utf-8"))
    elements = metadata.get("elements", [])
    if len(elements) != 1:
        fail("Expected one universal Github release APK; inspect the upstream output format")
    element = elements[0]
    if element["versionName"] != provenance["source_version_name"] or element["versionCode"] != provenance["source_version_code"]:
        fail("The APK version does not match the reviewed source configuration")
    filename = element["outputFile"]
    if Path(filename).name != filename or not filename.endswith(".apk"):
        fail("Invalid APK name in Android output metadata")
    apk = apk_dir / filename
    apksigner = Path(os.environ["ANDROID_HOME"]) / "build-tools/36.0.0/apksigner"
    verification = command([str(apksigner), "verify", "--verbose", "--print-certs", str(apk)])
    if metadata.get("applicationId") != APPLICATION_ID:
        fail("Unexpected application ID")
    if re.findall(r"certificate SHA-256 digest: ([0-9a-f]+)", verification) != [SIGNER_SHA256]:
        fail("APK signature does not match the previously published channel")
    if adaptive(plan["upstream_tag"]) and element["versionCode"] <= plan["previous_version_code"]:
        fail("APK versionCode did not increase")
    shutil.copy2(apk, output / apk_name(plan))
    provenance.update({"application_id": metadata["applicationId"],
                       "version_name": element["versionName"], "version_code": element["versionCode"],
                       "signature_verification": verification})
    (output / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    files = [apk_name(plan), source_name(plan), "source.diff", "provenance.json"]
    (output / "SHA256SUMS").write_text("".join(f"{digest(output / name)}  {name}\n" for name in files), encoding="utf-8")
    notes = (
        f"{marker(plan)}\n\n"
        f"Сборка официального релиза [{plan['upstream_tag']}]({plan['upstream_url']}).\n\n"
        "Убраны автоматические экраны пожертвований и подписки.\n\n"
        + ("Адаптивная вёрстка звонков:\n"
           "- равные ячейки, перенос подписей и число колонок по доступной ширине и размеру шрифта;\n"
           "- общие адаптивные кнопки входящего звонка, в том числе при крупном шрифте;\n"
           "- экран второго звонка, плавающее окно и подписи ползунков учитывают доступное место;\n"
           "- предпросмотр настроек использует равные ячейки и перенос подписей;\n"
           "- порядок, видимость и свободная расстановка кнопок сохраняются.\n\n"
           if adaptive(plan["upstream_tag"]) else "")
        + f"Версия APK: **{element['versionName']}**, versionCode **{element['versionCode']}**. "
        + ("Версия форка увеличена для штатного обновления через Obtainium без удаления приложения.\n\n"
           if adaptive(plan["upstream_tag"]) else "\n\n")
        + "Идентификатор приложения и подпись сохранены. Разрешения и возможность встроенной проверки обновлений не изменены. "
        "APK с правками скачивается из Releases этого форка.\n\n"
        f"Коммит официального тега: `{plan['tag_sha']}`. Исходный коммит сборки: `{plan['source_sha']}`. "
        f"Коммит с правками: `{provenance['patched_sha']}`.\n\n"
        "К релизу приложены точные изменённые исходники, diff, сведения о сборке и SHA256SUMS. "
        "Автоматические архивы Source code также соответствуют коммиту с правками.\n"
    )
    if plan.get("source_override_reason"):
        notes += ("\nДля v16.0.0 выбран указанный выше коммит автора с версией 16.0.0 / 19: "
                  "официальный тег ошибочно оставлен на исходниках 15.0.0. Номера версии и настройки приложения не менялись. "
                  f"SHA256 проверенного официального APK: `{plan['official_apk_sha256']}`.\n")
    (output / "release-notes.md").write_text(notes, encoding="utf-8")
    print(f"Verified APK: {apk_name(plan)}; versionName={element['versionName']}; versionCode={element['versionCode']}")


def upload_asset(repo, release_id, path):
    url = f"https://uploads.github.com/repos/{repo}/releases/{release_id}/assets?" + urlencode({"name": path.name})
    headers = {"Authorization": "Bearer " + os.environ["GH_TOKEN"], "User-Agent": MARKER,
               "Accept": "application/vnd.github+json", "Content-Type": "application/octet-stream"}
    with urlopen(Request(url, data=path.read_bytes(), headers=headers, method="POST"), timeout=180) as response:
        return json.load(response)


def publish(output):
    plan = read_plan()
    repo = repository()
    output = output.resolve()
    provenance = json.loads((output / "provenance.json").read_text(encoding="utf-8"))
    for key, value in plan.items():
        if provenance.get(key) != value:
            fail("Artifact provenance does not match the release plan: " + key)
    delivery = [apk_name(plan), source_name(plan), "source.diff", "provenance.json", "SHA256SUMS"]
    checksums = {}
    for line in (output / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        checksum, name = line.split("  ", 1)
        if Path(name).name != name or not re.fullmatch(r"[0-9a-f]{64}", checksum):
            fail("Invalid checksum manifest")
        checksums[name] = checksum
    for name in delivery[:-1]:
        if checksums.get(name) != digest(output / name):
            fail("Artifact checksum mismatch: " + name)
    if provenance.get("source_bundle_sha256") != digest(output / "source.bundle"):
        fail("Source bundle checksum mismatch")
    release_path = f"/repos/{repo}/releases/tags/{quote(plan['fork_tag'], safe='')}"
    existing = api(release_path, missing_ok=True)
    if existing and release_complete(existing, plan):
        print("The release was already published successfully.")
        return
    if existing and marker(plan) not in (existing.get("body") or ""):
        fail("An unrelated draft already uses this tag; refusing to overwrite it")
    bare = output / "publish.git"
    command(["git", "init", "--bare", str(bare)])
    ref = "refs/tags/" + plan["fork_tag"]
    git(bare, "fetch", str(output / "source.bundle"), ref + ":" + ref)
    if git(bare, "rev-parse", ref) != provenance["patched_sha"]:
        fail("The source bundle does not match the built commit")
    if sorted(git(bare, "diff", "--name-only", plan["source_sha"], ref).splitlines()) != changed_files(plan):
        fail("Published source differs outside the reviewed patch allowlist")
    if adaptive(plan["upstream_tag"]) and provenance["version_code"] <= latest_version_code(repo):
        fail("A newer or same-code release was published while building; rerun discovery")
    env = os.environ.copy()
    credential = base64.b64encode(("x-access-token:" + os.environ["GH_TOKEN"]).encode()).decode()
    env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic " + credential})
    remote = "https://github.com/" + repo + ".git"
    remote_ref = command(["git", "ls-remote", remote, ref], env=env)
    if remote_ref and remote_ref.split()[0] != provenance["patched_sha"]:
        fail("The fork tag already points to another commit; refusing to rewrite it")
    if not remote_ref:
        git(bare, "push", remote, ref + ":" + ref, env=env)
    notes = (output / "release-notes.md").read_text(encoding="utf-8")
    if existing:
        release = api(f"/repos/{repo}/releases/{existing['id']}", "PATCH", {"body": notes})
    else:
        release = api(f"/repos/{repo}/releases", "POST", {
            "tag_name": plan["fork_tag"], "target_commitish": provenance["patched_sha"],
            "name": (f"Ever Dialer {provenance['version_name']} — адаптивная вёрстка, без всплывающих страниц"
                     if adaptive(plan["upstream_tag"]) else f"Ever Dialer {plan['upstream_tag']} — без всплывающих страниц"),
            "body": notes, "draft": True, "prerelease": False,
        })
    assets = {asset["name"]: asset for asset in release.get("assets", [])}
    for name in delivery:
        path = output / name
        expected_digest = "sha256:" + digest(path)
        previous = assets.get(name)
        if previous and previous.get("digest") == expected_digest:
            continue
        if previous:
            api(f"/repos/{repo}/releases/assets/{previous['id']}", "DELETE")
        uploaded = upload_asset(repo, release["id"], path)
        if uploaded.get("state") != "uploaded" or uploaded.get("size") != path.stat().st_size:
            fail("The release asset was not uploaded completely: " + name)
        if uploaded.get("digest") and uploaded["digest"] != expected_digest:
            fail("GitHub release asset digest does not match: " + name)
    published = api(f"/repos/{repo}/releases/{release['id']}", "PATCH", {"draft": False, "make_latest": "true" if adaptive(plan["upstream_tag"]) else "legacy"})
    if not release_complete(published, plan):
        fail("Release publication did not complete")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    message = "Published " + published["html_url"]
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    print(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "prepare", "package", "publish"])
    parser.add_argument("--source", type=Path, default=Path("upstream"))
    parser.add_argument("--output", type=Path, default=Path("out"))
    args = parser.parse_args()
    if args.action == "plan":
        plan_release()
    elif args.action == "prepare":
        prepare(args.source, args.output)
    elif args.action == "package":
        package(args.source, args.output)
    else:
        publish(args.output)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print("ERROR: " + str(error), file=sys.stderr)
        sys.exit(1)
