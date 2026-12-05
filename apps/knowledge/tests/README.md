# KB Runtime Tests

最小验证：

```bash
python3 -m compileall -q apps/knowledge
python3 -m unittest apps.knowledge.tests.test_curation apps.knowledge.tests.test_p0_fixups apps.knowledge.tests.test_mirror_sync
apps/knowledge/cmd/kb-runtime --project all status --json
apps/knowledge/cmd/kb-runtime --project baigong search --query workbench --json
```
