# Generation boundary

`spec/catalog.json` owns the fixed catalog. `tools/generate.py` renders
`generated/client.py`; generated code is checked in, never edited manually.
Preserve the public `python3 cli.py` entry. No network or database is required.
