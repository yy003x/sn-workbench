import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def render(spec):
    return "# Generated from spec/catalog.json; do not edit.\nITEMS = " + repr(spec["items"]) + "\n"


if __name__ == "__main__":
    spec = json.loads((ROOT / "spec/catalog.json").read_text())
    (ROOT / "generated/client.py").write_text(render(spec))
