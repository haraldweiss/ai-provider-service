#!/usr/bin/env python3
"""Consolidate macOS Ollama launchd jobs and apply the tuned runtime policy.

Usage: apply_runtime.py <stage-dir>

The stage directory must contain profiles.json (for the runtime block) and
update.sh (installed as the canonical updater helper). A timestamped backup
with the previous plists, helper and launchd state is written under
~/Library/Application Support/ai-provider-service/ollama-backups/.
"""

import datetime
import json
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import time
import urllib.request

OWNER = "com.wolfini.ollama-serve"
UPDATER = "de.wolfinisoftware.ollama-autoupdate"
DUPLICATE_CANDIDATES = (
    "sh.brew.ollama",
    "com.haraldweiss.ollama",
    "de.wolfini.ollama-env",
    "com.wolfinisoftware.ollama-update",
)
HEALTH_URL = "http://[::1]:11434/api/version"


def run(args, check=True):
    result = subprocess.run(args, capture_output=True, text=True)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            "command failed (%d): %s%s"
            % (result.returncode, " ".join(args), ": " + detail if detail else "")
        )
    return result


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    os.umask(0o077)
    if len(sys.argv) != 2:
        raise SystemExit("usage: apply_runtime.py <stage-dir>")

    stage = pathlib.Path(sys.argv[1]).resolve()
    policy = json.loads((stage / "profiles.json").read_text(encoding="utf-8"))["runtime"]
    require(isinstance(policy, dict) and policy, "profiles.json has an empty runtime block")

    home = pathlib.Path.home()
    agents = home / "Library" / "LaunchAgents"
    domain = "gui/" + str(os.getuid())
    backup_root = (
        home
        / "Library"
        / "Application Support"
        / "ai-provider-service"
        / "ollama-backups"
    )
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = backup_root / stamp
    backup.mkdir(parents=True, mode=0o700)
    backup.chmod(0o700)

    def loaded(label):
        return run(["/bin/launchctl", "print", domain + "/" + label], check=False).returncode == 0

    def disabled_states():
        return run(["/bin/launchctl", "print-disabled", domain], check=False).stdout

    def was_disabled(label, text):
        return bool(re.search(r'"' + re.escape(label) + r'"\s*=>\s*true', text))

    primary = agents / (OWNER + ".plist")
    update = agents / (UPDATER + ".plist")
    require(primary.exists(), "missing canonical plist: %s" % primary)
    require(update.exists(), "missing updater plist: %s" % update)
    primary_data = plistlib.loads(primary.read_bytes())
    update_data = plistlib.loads(update.read_bytes())
    require(primary_data.get("Label") == OWNER, "unexpected label in %s" % primary)
    require(update_data.get("Label") == UPDATER, "unexpected label in %s" % update)

    helper = home / "bin" / "ai-provider-ollama-update.sh"
    helper.parent.mkdir(exist_ok=True)
    helper_existed = helper.exists()

    managed = [OWNER, UPDATER]
    for label in DUPLICATE_CANDIDATES:
        path = agents / (label + ".plist")
        if path.exists() or loaded(label):
            managed.append(label)

    old_global = {}
    for key in policy:
        old_global[key] = run(["/bin/launchctl", "getenv", key], check=False).stdout.strip()
    old_disabled = disabled_states()
    state = {}
    for label in managed:
        path = agents / (label + ".plist")
        if path.exists():
            shutil.copy2(path, backup / path.name)
        state[label] = {
            "loaded": loaded(label),
            "disabled": was_disabled(label, old_disabled),
            "plist_existed": path.exists(),
        }
    if helper_existed:
        shutil.copy2(helper, backup / helper.name)
    (backup / "state.json").write_text(
        json.dumps({"jobs": state, "global": old_global}, indent=2), encoding="utf-8"
    )

    logs = home / "Library" / "Logs" / "ai-provider-ollama"
    logs.mkdir(parents=True, exist_ok=True)
    env = primary_data.setdefault("EnvironmentVariables", {})
    env.update({key: str(value) for key, value in policy.items()})
    primary_data.pop("Program", None)
    primary_data["StandardOutPath"] = str(logs / "server.log")
    primary_data["StandardErrorPath"] = str(logs / "server.err")
    primary_data["ThrottleInterval"] = 30
    update_data.pop("Program", None)
    update_data["ProgramArguments"] = ["/bin/bash", str(helper)]
    update_data["StandardOutPath"] = str(logs / "update-launchd.log")
    update_data["StandardErrorPath"] = str(logs / "update-launchd.err")
    update_data["RunAtLoad"] = False

    def write_file(path, data, mode):
        tmp = path.with_name(path.name + ".tmp-" + str(os.getpid()))
        tmp.write_bytes(data)
        tmp.chmod(mode)
        os.replace(tmp, path)

    def unload(label):
        target = domain + "/" + label
        if not loaded(label):
            return
        run(["/bin/launchctl", "bootout", target])
        deadline = time.monotonic() + 10
        while loaded(label) and time.monotonic() < deadline:
            time.sleep(0.25)
        require(not loaded(label), "launchd job did not unload: " + label)

    def start_job(path, label):
        target = domain + "/" + label
        run(["/bin/launchctl", "enable", target])
        last_result = None
        for _ in range(10):
            if loaded(label):
                return
            last_result = run(["/bin/launchctl", "bootstrap", domain, str(path)], check=False)
            if last_result.returncode == 0 or loaded(label):
                return
            time.sleep(1)
        detail = ((last_result.stderr or last_result.stdout) if last_result else "").strip()
        raise RuntimeError("launchctl bootstrap failed for %s: %s" % (label, detail))

    def restart(path, label):
        unload(label)
        start_job(path, label)

    def wait_ready():
        deadline = time.monotonic() + 30
        last_problem = "canonical service has no PID"
        while time.monotonic() < deadline:
            details = run(
                ["/bin/launchctl", "print", domain + "/" + OWNER], check=False
            ).stdout
            pid_match = re.search(r"^\s*pid = (\d+)", details, re.M)
            if pid_match is not None:
                pid = pid_match.group(1)
                listeners = run(
                    ["/usr/sbin/lsof", "-nP", "-iTCP:11434", "-sTCP:LISTEN"],
                    check=False,
                ).stdout
                if re.search(r"\bollama\s+" + re.escape(pid) + r"\b", listeners):
                    try:
                        with urllib.request.urlopen(HEALTH_URL, timeout=2) as response:
                            return pid, json.load(response)
                    except Exception as exc:
                        last_problem = str(exc)
                else:
                    last_problem = "port 11434 is not owned by canonical Ollama PID " + pid
            time.sleep(1)
        raise RuntimeError("Ollama did not return after reload: " + last_problem)

    def rollback():
        failures = []

        def attempt(name, action):
            try:
                action()
            except Exception as exc:
                failures.append("%s: %s" % (name, exc))

        for label in managed:
            saved = backup / (label + ".plist")
            if saved.exists():
                path = agents / (label + ".plist")
                mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
                attempt("restore plist " + label, lambda p=path, s=saved, m=mode: write_file(p, s.read_bytes(), m))
        if helper_existed:
            saved_helper = backup / helper.name
            attempt("restore update helper", lambda: write_file(helper, saved_helper.read_bytes(), 0o700))
        else:
            attempt("remove update helper", lambda: helper.unlink() if helper.exists() else None)
        for key, value in old_global.items():
            if value:
                attempt(
                    "restore env " + key,
                    lambda k=key, v=value: run(["/bin/launchctl", "setenv", k, v]),
                )
            else:
                attempt(
                    "unset env " + key,
                    lambda k=key: run(["/bin/launchctl", "unsetenv", k]),
                )

        def restore_job(label, state_entry):
            path = agents / (label + ".plist")
            target = domain + "/" + label
            if state_entry["loaded"]:
                require(path.exists(), "cannot restore missing plist for " + label)
                restart(path, label)
                if state_entry["disabled"]:
                    run(["/bin/launchctl", "disable", target])
            else:
                unload(label)
                action = "disable" if state_entry["disabled"] else "enable"
                run(["/bin/launchctl", action, target])

        if state[OWNER]["loaded"]:
            attempt("restart canonical service", lambda: restore_job(OWNER, state[OWNER]))
            attempt("verify canonical health", wait_ready)
        else:
            attempt(
                "stop canonical service",
                lambda: run(["/bin/launchctl", "bootout", domain + "/" + OWNER])
                if loaded(OWNER)
                else None,
            )
        for label in managed:
            if label == OWNER:
                continue
            attempt("restore job " + label, lambda lb=label: restore_job(lb, state[lb]))
        return failures

    try:
        helper_bytes = (stage / "update.sh").read_bytes()
        primary_bytes = plistlib.dumps(primary_data, fmt=plistlib.FMT_XML)
        update_bytes = plistlib.dumps(update_data, fmt=plistlib.FMT_XML)
        staged_helper = backup / (helper.name + ".staged")
        staged_helper.write_bytes(helper_bytes)
        staged_primary = backup / "primary.staged.plist"
        staged_update = backup / "updater.staged.plist"
        staged_primary.write_bytes(primary_bytes)
        staged_update.write_bytes(update_bytes)
        run(["/bin/bash", "-n", str(staged_helper)])
        run(["/usr/bin/plutil", "-lint", str(staged_primary), str(staged_update)])

        for label in DUPLICATE_CANDIDATES:
            if label not in managed:
                continue
            run(["/bin/launchctl", "disable", domain + "/" + label])
            if loaded(label):
                run(["/bin/launchctl", "bootout", domain + "/" + label])

        write_file(helper, helper_bytes, 0o700)
        write_file(primary, primary_bytes, 0o644)
        write_file(update, update_bytes, 0o644)
        for key, value in policy.items():
            run(["/bin/launchctl", "setenv", key, str(value)])
        restart(primary, OWNER)
        pid, version = wait_ready()
        for label in managed:
            if label not in (OWNER, UPDATER):
                require(not loaded(label), "duplicate launchd job still loaded: " + label)
        restart(update, UPDATER)
        require(loaded(OWNER), "canonical service is not loaded after restart")
        require(loaded(UPDATER), "updater is not loaded after restart")
        result = {
            "owner": OWNER,
            "pid": int(pid),
            "version": version,
            "policy": policy,
            "disabled_duplicates": [
                label for label in managed if label not in (OWNER, UPDATER)
            ],
            "backup": str(backup),
        }
        (backup / "applied.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))
    except Exception as exc:
        failures = rollback()
        if failures:
            raise RuntimeError(
                "application failed (%s) and rollback was incomplete: %s"
                % (exc, "; ".join(failures))
            ) from exc
        print("Runtime configuration restored after failed verification", file=sys.stderr)
        raise


if __name__ == "__main__":
    main()
