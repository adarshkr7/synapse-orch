"""Stands in for the gh program. Pull requests live in a JSON file next to a bare repository."""

import json
import subprocess
import sys
from pathlib import Path

place = Path(sys.argv[1])
args = sys.argv[2:]
store = place / "gh.json"
data = json.loads(store.read_text()) if store.exists() else {"prs": [], "issues": {}, "public": False, "permission": {}, "log": []}


def flag(name, default=None):
    return args[args.index(name) + 1] if name in args else default


def save():
    store.with_suffix(".new").write_text(json.dumps(data))
    store.with_suffix(".new").replace(store)


def head(pr):
    found = subprocess.run(["git", "rev-parse", "--verify", "-q", f"refs/heads/{pr['headRefName']}"], cwd=place / "github.git", capture_output=True, text=True).stdout.strip()
    if found and pr["state"] == "OPEN" and pr["headRefOid"] != found:
        pr["headRefOid"], pr["statusCheckRollup"] = found, []
    return pr


def fail(text):
    print(text, file=sys.stderr)
    raise SystemExit(1)


if (place / "offline").exists():
    fail("error connecting to api.github.com")
match args[:2]:
    case ["auth", "status"]:
        pass
    case ["pr", "list"]:
        found = [head(p) for p in data["prs"] if flag("--head") in (None, p["headRefName"]) and flag("--state") in ("all", p["state"].lower())]
        print(json.dumps(found))
    case ["pr", "view"]:
        print(json.dumps(head(next(p for p in data["prs"] if p["number"] == int(args[2])))))
    case ["pr", "create"]:
        if any(p["headRefName"] == flag("--head") and p["state"] == "OPEN" for p in data["prs"]):
            fail("a pull request for this branch already exists")
        number = len(data["prs"]) + 1
        data["prs"].append(head({
            "number": number, "state": "OPEN", "url": f"https://github.com/test/shop/pull/{number}", "headRefName": flag("--head"), "headRefOid": "",
            "statusCheckRollup": [], "title": flag("--title"), "body": sys.stdin.buffer.read().decode(),
        }))  # fmt: skip
        save()
    case ["pr", "edit"]:
        next(p for p in data["prs"] if p["number"] == int(args[2]))["body"] = sys.stdin.buffer.read().decode()
        save()
    case ["pr", "close"]:
        next(p for p in data["prs"] if p["number"] == int(args[2]))["state"] = "CLOSED"
        save()
    case ["run", "view"]:
        print("the failing line of the log")
    case ["repo", "view"]:
        print(json.dumps({"visibility": "PUBLIC" if data["public"] else "PRIVATE"}))
    case ["api", path] if "/issues/" in path:
        print(json.dumps(data["issues"][path.rsplit("/", 1)[1]]))
    case ["api", path] if "/collaborators/" in path:
        print(json.dumps({"permission": data["permission"].get(path.split("/")[-2], "read")}))
    case ["api", path] if "/branches/" in path:
        print(json.dumps({"protected": False}))
    case _:
        fail(f"unknown: {args}")
