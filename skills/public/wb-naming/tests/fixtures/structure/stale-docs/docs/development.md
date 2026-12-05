# Current workflow

Run `python3 cli.py` to print the number of enabled catalog items. Update
`spec/catalog.json`, run `python3 tools/generate.py`, then check the generated diff
and run `python3 -m unittest discover -s tests`. The current project has no web UI
or deployment script. The checked-in generated file can become stale.
