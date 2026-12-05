"""Scoped registration composition preserves contracts and fails closed."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from apps.workspace import config_store
from apps.agent import skill_scope, skill_governance


class SkillConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.registry = self.root / 'configs/skills.yaml'
        self.fragment = 'demo/skills/example/config/workbench.yaml'
        self.item = {'enabled': True, 'structure': {'scope': 'project', 'project': 'demo', 'dependencies': []},
                     'projects': ['demo'], 'owner': 'example',
                     'data': {'input': {'facts': '@shared:facts'}, 'process': {'run_journal': '<repo>/runs/<project>/example'}}}
        self.manifest = {'schema_version': 4, 'config_sources': ['demo/confs/shared.yaml', self.fragment], 'control_plane': {}}
        self.write('configs/projects/demo.yaml', {'title': 'Demo'})
        self.write('demo/confs/shared.yaml', {'shared_paths': {'facts': '<repo>/<project>/knowledge'}})
        self.write(self.fragment, {'skills': {'example': self.item}})
        self.write('configs/skills.yaml', self.manifest)

    def write(self, relative, payload):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding='utf-8')
        return path

    def test_preserves_read_write_boundaries_and_provenance(self):
        result = config_store.load_skill_registry(self.registry)
        item = result.data['skills']['example']
        self.assertEqual('<repo>/<project>/knowledge', item['data']['input']['facts'])
        self.assertNotIn('facts', item['data']['process'])
        self.assertEqual(3, len(result.sources))
        self.assertNotIn('shared_paths', result.data)
        self.assertEqual(self.root / self.fragment, config_store.skill_registration_path('example', self.registry))
        identity = skill_scope.load_identities(self.registry, root=self.root)['example']
        self.assertEqual(self.root / 'demo/skills/example', identity.source)

    def test_overrides_are_validated_without_writing(self):
        old = (self.root / self.fragment).read_text()
        candidate = copy.deepcopy(self.item)
        candidate['enabled'] = False
        result = config_store.load_skill_registry(self.registry, overrides={self.fragment: yaml.safe_dump({'skills': {'example': candidate}})})
        self.assertFalse(result.data['skills']['example']['enabled'])
        self.assertEqual(old, (self.root / self.fragment).read_text())

    def test_missing_duplicate_nested_and_escaping_sources_fail(self):
        for refs in (['demo/confs/missing.yaml'], [self.fragment, self.fragment], ['../outside.yaml'], ['/tmp/foreign.yaml'], ['demo/confs/nested.yaml']):
            with self.subTest(refs=refs):
                self.write('demo/confs/nested.yaml', {'config_sources': [self.fragment]})
                self.write('configs/skills.yaml', {**self.manifest, 'config_sources': refs})
                with self.assertRaises((config_store.ConfigStoreError, FileNotFoundError)):
                    config_store.load_skill_registry(self.registry)

    def test_unknown_shared_path_and_duplicate_fields_fail(self):
        self.item['data']['input']['facts'] = '@shared:missing'
        self.write(self.fragment, {'skills': {'example': self.item}})
        with self.assertRaisesRegex(config_store.ConfigStoreError, 'shared path'):
            config_store.load_skill_registry(self.registry)
        self.item['data']['input']['facts'] = '@shared:facts'
        self.write(self.fragment, {'skills': {'example': self.item}})
        self.write('configs/skills.yaml', {**self.manifest, 'skills': {'example': self.item}})
        with self.assertRaisesRegex(config_store.ConfigStoreError, 'duplicate'):
            config_store.load_skill_registry(self.registry)

    def test_wrong_owner_duplicate_yaml_and_aliases_fail(self):
        source = self.root / self.fragment
        for text in ('skills:\n  other: {}\n', 'skills: {}\nskills: {}\n', 'skills: &cycle\n  example: *cycle\n'):
            with self.subTest(text=text):
                source.write_text(text)
                with self.assertRaises(config_store.ConfigStoreError):
                    config_store.load_skill_registry(self.registry)

    def test_symlink_and_unknown_project_fail(self):
        source = self.root / self.fragment
        source.unlink()
        source.symlink_to(self.root / 'demo/confs/shared.yaml')
        with self.assertRaisesRegex(config_store.ConfigStoreError, 'symlink'):
            config_store.load_skill_registry(self.registry)
        (self.root / 'configs/projects/demo.yaml').unlink()
        with self.assertRaisesRegex(config_store.ConfigStoreError, 'unregistered project'):
            config_store.load_skill_registry(self.registry)

    def test_no_machine_local_registry_override(self):
        self.write('configs/local/skills.yaml', {'skills': {'example': {'enabled': False}}})
        with patch.object(config_store, 'CONFIG_ROOT', self.root / 'configs'), patch.object(config_store, 'LOCAL_CONFIG_ROOT', self.root / 'configs/local'):
            result = config_store.load_config('skills')
        self.assertTrue(result.data['skills']['example']['enabled'])
        with patch.object(config_store, 'CONFIG_ROOT', self.root / 'configs'):
            self.assertEqual(result.data, config_store.load_config('/skills.yaml').data)

    def test_invalid_fragment_shape_and_source_scope_fail(self):
        for payload in ({'control_plane': []}, {'skills': {'example': {'structure': {'scope': 'public'}}}}):
            with self.subTest(payload=payload):
                self.write(self.fragment, payload)
                with self.assertRaises(config_store.ConfigStoreError):
                    config_store.load_skill_registry(self.registry)

    def test_dependency_write_updates_only_physical_owner(self):
        source = self.root / 'demo/skills/example'
        (source / 'SKILL.md').write_text('---\nname: example\ndescription: Example\n---\n')
        self.manifest['skills'] = {'wb-shared': {'enabled': True, 'structure': {'scope': 'public', 'dependencies': []}}}
        self.write('configs/skills.yaml', self.manifest)
        dependency = self.root / 'skills/public/wb-shared'
        dependency.mkdir(parents=True)
        (dependency / 'SKILL.md').write_text('---\nname: wb-shared\ndescription: Shared\n---\n')
        before = self.registry.read_bytes()
        with patch.object(skill_governance, '_refresh_generated_views'):
            skill_governance.set_dependencies('example', ('wb-shared',), root=self.root, allow_write=True)
        self.assertEqual(before, self.registry.read_bytes())
        self.assertEqual(['wb-shared'], config_store.load_skill_registry(self.registry).data['skills']['example']['structure']['dependencies'])

    def test_live_sources_are_unique_and_project_skills_are_colocated(self):
        loaded = config_store.load_skill_registry()
        self.assertTrue(loaded.data['skills'])
        self.assertEqual(len(loaded.sources), len(set(loaded.sources)))
        for identity in skill_scope.load_identities().values():
            if identity.scope == 'project':
                self.assertEqual(identity.source, skill_scope.ROOT / identity.project / 'skills' / identity.name)
            self.assertTrue((identity.source / 'SKILL.md').is_file())

    def test_split_registration_move_and_failure_rollback(self):
        source = self.root / 'demo/skills/example'
        (source / 'SKILL.md').write_text('---\nname: example\ndescription: Example\n---\n')
        self.write('configs/projects/other.yaml', {'title': 'Other'})
        self.manifest['control_plane'] = {'projections': {'home_envs': []}}
        self.write('configs/skills.yaml', self.manifest)
        before = {p: p.read_bytes() for p in (self.registry, self.root / self.fragment)}
        with patch.object(skill_governance, 'sync_projections', side_effect=RuntimeError('injected sync failure')):
            with self.assertRaisesRegex(RuntimeError, 'injected'):
                skill_governance.move_scope('example', 'project', project='other', root=self.root, home=self.root / 'home', allow_write=True)
        for path, content in before.items():
            self.assertEqual(content, path.read_bytes())
        self.assertTrue(source.is_dir())
        self.assertFalse((self.root / 'other/skills/example').exists())
        with patch.object(skill_governance, 'sync_projections'):
            skill_governance.move_scope('example', 'project', project='other', root=self.root, home=self.root / 'home', allow_write=True)
        self.assertFalse(source.exists())
        result = config_store.load_skill_registry(self.registry)
        self.assertEqual(['other'], result.data['skills']['example']['projects'])
        self.assertEqual(self.root / 'other/skills/example/config/workbench.yaml', config_store.skill_registration_path('example', self.registry))

    def test_training_checks_owner_fragment_before_any_projection_write(self):
        candidate = copy.deepcopy(self.item)
        candidate['enabled'] = False
        with self.assertRaisesRegex(skill_governance.SkillGovernanceError, 'training cannot'):
            skill_governance.training_projection_preview({self.fragment: yaml.safe_dump({'skills': {'example': candidate}})}, root=self.root)
