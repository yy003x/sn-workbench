"""Offline OpenAPI export from current source; no network or persistent API state."""
import json
import sys


def main():
    from apps.api.main import app
    json.dump(app.openapi(), sys.stdout, ensure_ascii=False, sort_keys=True, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
