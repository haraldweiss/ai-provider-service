#!/usr/bin/env python3
"""Create host-specific task model aliases from deploy/ollama/profiles.json.

Usage: apply_profiles.py <macbook|mini> [profiles.json]

Each alias reuses the already installed source weights and inherits its
template, system prompt and unmodified parameters. Existing aliases are
backed up so a failed or partial update can restore them.
"""

import datetime
import json
import os
import pathlib
import subprocess
import sys
import urllib.request

OLLAMA_BIN = "/opt/homebrew/bin/ollama"
API = "http://[::1]:11434"
FIELDS = ("name", "source", "task")


def api(path, payload=None):
    url = API + path
    if payload is None:
        request = urllib.request.Request(url)
    else:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def parse_parameters(value):
    result = {}
    for line in str(value or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            result[parts[0]] = parts[1].strip()
    return result


def same_value(actual, expected):
    try:
        return float(actual) == float(expected)
    except (TypeError, ValueError):
        return str(actual).strip() == str(expected).strip()


def format_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def safe_name(name):
    return name.replace(":", "_").replace("/", "_")


def main():
    if len(sys.argv) not in (2, 3):
        raise SystemExit("usage: apply_profiles.py <macbook|mini> [profiles.json]")
    host = sys.argv[1]
    profiles_path = (
        pathlib.Path(sys.argv[2])
        if len(sys.argv) == 3
        else pathlib.Path(__file__).resolve().parent / "profiles.json"
    )
    document = json.loads(profiles_path.read_text(encoding="utf-8"))
    profiles = document.get("profiles", {}).get(host)
    if not isinstance(profiles, list) or not profiles:
        raise SystemExit("no profiles for host %r in %s" % (host, profiles_path))
    names = [entry.get("name") for entry in profiles]
    if len(names) != len(set(names)) or not all(names):
        raise SystemExit("profile names must be unique and non-empty")

    tags = {m["name"] for m in api("/api/tags").get("models", [])}
    sources = {}
    for entry in profiles:
        name = entry["name"]
        source = entry["source"]
        if source not in tags:
            raise SystemExit("source model not installed for %s: %s" % (name, source))
        if source not in sources:
            sources[source] = api("/api/show", {"model": source})

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = (
        pathlib.Path.home()
        / "Library"
        / "Application Support"
        / "ai-provider-service"
        / "ollama-backups"
        / ("profiles-" + stamp)
    )
    backup.mkdir(parents=True, mode=0o700)
    backup.chmod(0o700)
    env = os.environ.copy()
    env["OLLAMA_HOST"] = "http://[::1]:11434"

    def show(model):
        return api("/api/show", {"model": model})

    def remove(model):
        return subprocess.run(
            [OLLAMA_BIN, "rm", model], capture_output=True, text=True, env=env, timeout=120
        )

    def create(model, modelfile):
        return subprocess.run(
            [OLLAMA_BIN, "create", model, "-f", str(modelfile)],
            capture_output=True,
            text=True,
            env=env,
            timeout=600,
        )

    existed = {}
    touched = []
    for entry in profiles:
        name = entry["name"]
        source = entry["source"]
        params = {key: value for key, value in entry.items() if key not in FIELDS}
        modelfile = backup / (safe_name(name) + ".Modelfile")
        lines = ["FROM " + source]
        lines.extend("PARAMETER %s %s" % (k, format_value(v)) for k, v in params.items())
        modelfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
        existed[name] = name in tags
        if existed[name]:
            (backup / (safe_name(name) + ".previous.Modelfile")).write_text(
                show(name).get("modelfile", ""), encoding="utf-8"
            )

    try:
        for entry in profiles:
            name = entry["name"]
            source = entry["source"]
            params = {key: value for key, value in entry.items() if key not in FIELDS}
            touched.append(name)
            result = create(name, backup / (safe_name(name) + ".Modelfile"))
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip()
                raise RuntimeError("ollama create failed for %s: %s" % (name, detail))
            info = show(name)
            actual_params = parse_parameters(info.get("parameters"))
            for key, expected in params.items():
                if key not in actual_params or not same_value(actual_params[key], expected):
                    raise RuntimeError(
                        "parameter mismatch for %s/%s: got %r, expected %r"
                        % (name, key, actual_params.get(key), expected)
                    )
            for field in ("system", "template"):
                if info.get(field) != sources[source].get(field):
                    raise RuntimeError(
                        "%s not preserved from %s for alias %s" % (field, source, name)
                    )
    except Exception as exc:
        failures = []
        for name in reversed(touched):
            try:
                if existed.get(name):
                    previous = backup / (safe_name(name) + ".previous.Modelfile")
                    restored = create(name, previous)
                    if restored.returncode != 0:
                        failures.append("restore %s: %s" % (name, restored.stderr.strip()))
                else:
                    try:
                        show(name)
                    except Exception:
                        continue
                    removed = remove(name)
                    if removed.returncode != 0:
                        failures.append("remove %s: %s" % (name, removed.stderr.strip()))
            except Exception as rollback_exc:
                failures.append("rollback %s: %s" % (name, rollback_exc))
        if failures:
            raise RuntimeError(
                "profile application failed (%s) and rollback was incomplete: %s"
                % (exc, "; ".join(failures))
            ) from exc
        raise

    receipt = {
        "host": host,
        "profiles": [
            {"name": entry["name"], "source": entry["source"]}
            for entry in profiles
            if not existed[entry["name"]]
        ],
        "updated": [name for name in existed if existed[name]],
        "backup": str(backup),
    }
    (backup / "applied.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
