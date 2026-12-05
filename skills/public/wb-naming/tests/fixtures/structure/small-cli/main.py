import json
from pathlib import Path
import sys

from report import count_by


def main(argv):
    settings = json.loads(Path(__file__).with_name("settings.json").read_text())
    rows = json.loads(Path(argv[0]).read_text())
    print(json.dumps(count_by(rows, settings["field"]), sort_keys=True))


if __name__ == "__main__":
    main(sys.argv[1:])
