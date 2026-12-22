"""A tiny provider switcher for tests: `fake_provider.py <state.json> state|switch <id>`."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    path = Path(sys.argv[1])
    state = json.loads(path.read_text(encoding="utf-8"))
    command = sys.argv[2]
    if command == "state":
        if state.get("fail_state"):
            print("the provider list is unavailable", file=sys.stderr)
            return 3
        print(json.dumps({"current": state["current"], "providers": state["providers"]}))
        return 0
    if command == "switch":
        if state.get("fail_switch"):
            print("the provider could not be changed", file=sys.stderr)
            return 4
        state["current"] = sys.argv[3]
        state["switches"] = [*state.get("switches", []), sys.argv[3]]
        path.write_text(json.dumps(state), encoding="utf-8")
        return 0
    print(f"unknown command {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
