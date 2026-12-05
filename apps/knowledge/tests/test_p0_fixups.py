from __future__ import annotations

import copy
import json
import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch

from apps.knowledge import cli, config, lifecycle, pdf_ingest, processing
from apps.knowledge.reranking import rerank_results, warm_reranker
from apps.knowledge.retrieval_defaults import DEFAULT_MODES
from apps.knowledge import vectoring
from apps.knowledge.vectoring import vector_index_exists
from apps.workspace.config_layers import load_document
from apps.workspace.config_store import load_config


def _write_kb_entry(path: Path, *, slug: str, title: str = "Entry", domain: str = "book") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "---",
                f"title: {title}",
                f"slug: {slug}",
                f"domain: {domain}",
                "tags: []",
                "---",
                "",
                "body",
                "",
            ]
        ),
        encoding="utf-8",
    )


class LifecycleP0FixupsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.kb_root = Path(self.tmp.name) / "knowledge"
        self.original_kb_root = lifecycle.KB_ROOT
        lifecycle.KB_ROOT = self.kb_root
        self.journal_patch = patch.object(lifecycle, "_record_lifecycle_events")
        self.journal_patch.start()

    def tearDown(self) -> None:
        self.journal_patch.stop()
        lifecycle.KB_ROOT = self.original_kb_root
        self.tmp.cleanup()

    def test_promote_rejects_source_package_index(self) -> None:
        package_dir = self.kb_root / "inbox" / "pdf-batch"
        _write_kb_entry(package_dir / "index.md", slug="pdf-batch")
        (package_dir / "assets").mkdir(parents=True)
        (package_dir / "manifest.json").write_text("{}", encoding="utf-8")

        result = lifecycle.promote("pdf-batch", "book")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "source_package_requires_curation")
        self.assertTrue((package_dir / "index.md").exists())
        self.assertFalse((self.kb_root / "domains" / "book" / "pdf-batch.md").exists())

    def test_promote_keeps_single_file_behavior(self) -> None:
        source = self.kb_root / "inbox" / "note.md"
        _write_kb_entry(source, slug="note")

        result = lifecycle.promote("note", "book")

        self.assertTrue(result["ok"])
        self.assertFalse(source.exists())
        self.assertTrue((self.kb_root / "domains" / "book" / "note.md").exists())

    def test_archive_marks_index_stale(self) -> None:
        source = self.kb_root / "domains" / "book" / "note.md"
        _write_kb_entry(source, slug="note")

        result = lifecycle.archive("note")

        self.assertTrue(result["ok"])
        self.assertTrue(result["index_stale"])
        self.assertFalse(source.exists())
        self.assertTrue((self.kb_root / "archive" / "book" / "note.md").exists())


class RetrievalDefaultsTest(unittest.TestCase):
    def test_cli_mode_fallback_uses_single_default(self) -> None:
        self.assertEqual(cli._parse_modes(""), list(DEFAULT_MODES))
        self.assertEqual(cli._parse_modes(None), list(DEFAULT_MODES))
        self.assertEqual(cli._parse_modes([]), list(DEFAULT_MODES))

    def test_cli_mode_parser_accepts_config_list(self) -> None:
        self.assertEqual(cli._parse_modes(["str", "fts"]), ["str", "fts"])

    def test_index_refresh_marks_stale_on_vector_failure(self) -> None:
        with (
            patch("apps.knowledge.cli._run_rebuild", return_value={"ok": True, "entry_count": 1}),
            patch("apps.knowledge.cli._rebuild_existing_vector_index", return_value={"ok": False, "error": "boom"}),
        ):
            result = cli._refresh_indexes_after_source_change()

        self.assertTrue(result["index_stale"])
        self.assertFalse(result["vector"]["ok"])

    def test_vector_index_exists_ignores_lancedb_manifest_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vector_dir = Path(tmp) / "vector"
            (vector_dir / "__manifest" / "_versions").mkdir(parents=True)
            cfg = {
                "paths": {"vector_dir": str(vector_dir)},
                "retrieval": {"vector": {"table_preference": ["chunks", "items"]}},
            }
            self.assertFalse(vector_index_exists(cfg))

            (vector_dir / "chunks.lance").mkdir()
            self.assertTrue(vector_index_exists(cfg))

    def test_high_profile_uses_isolated_vector_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vector_root = Path(tmp) / "vector"
            resolved_root = vector_root.resolve()
            medium = {"model_profile": "medium", "paths": {"vector_dir": str(vector_root)}}
            high = {"model_profile": "high", "paths": {"vector_dir": str(vector_root)}}

            self.assertEqual(vectoring.vector_index_dir(medium), resolved_root)
            self.assertEqual(vectoring.vector_index_dir(high), resolved_root / "high")


class ModelRegistryContractTest(unittest.TestCase):
    def test_medium_and_high_profiles_list_all_supported_models(self) -> None:
        profiles = config.model_profiles()

        self.assertEqual(set(profiles), {"medium", "high"})
        expected_models = {
            "ocr_detector",
            "ocr_recognizer",
            "ocr_classifier",
            "vision",
            "embedding",
            "audio_transcript",
            "reranker",
        }
        for profile in profiles.values():
            self.assertEqual(set(profile), expected_models | {"enabled"})
            self.assertIsInstance(profile["enabled"], list)
            self.assertTrue(set(profile["enabled"]).issubset(expected_models))
            for name in expected_models:
                self.assertIsInstance(profile[name], str)
                self.assertTrue(profile[name])

    def test_selected_profile_expands_to_uniform_runtime_registry(self) -> None:
        expected_models = {
            "ocr_detector",
            "ocr_recognizer",
            "ocr_classifier",
            "vision",
            "embedding",
            "audio_transcript",
            "reranker",
        }
        for profile_name in ("medium", "high"):
            profile = config.model_profiles()[profile_name]
            registry = config.model_registry(profile_name)
            self.assertEqual(set(registry), expected_models)
            for name, model in registry.items():
                self.assertEqual(model, {
                    "name": profile[name],
                    "enabled": name in profile["enabled"],
                })

    def test_hardware_profiles_keep_the_approved_model_assignments(self) -> None:
        profiles = config.model_profiles()

        self.assertEqual(profiles["medium"]["ocr_detector"], "PP-OCRv6-small")
        self.assertEqual(profiles["medium"]["embedding"], "BAAI/bge-base-zh-v1.5")
        self.assertEqual(profiles["medium"]["vision"], "Qwen/Qwen2.5-VL-3B-Instruct")
        self.assertEqual(profiles["high"]["ocr_detector"], "PP-OCRv6-medium")
        self.assertEqual(profiles["high"]["embedding"], "BAAI/bge-large-zh-v1.5")
        self.assertEqual(profiles["high"]["vision"], "Qwen/Qwen2.5-VL-7B-Instruct")
        self.assertEqual(profiles["high"]["reranker"], "BAAI/bge-reranker-v2-m3")

    def test_runtime_defaults_load_models_from_registry(self) -> None:
        effective = config.default_config("high")

        self.assertEqual(effective["model_profile"], "high")
        self.assertEqual(effective["models"], config.model_registry("high"))

    def test_model_profile_selection_prefers_explicit_then_environment_then_default(self) -> None:
        # 本机 configs/local/knowledge-models.yaml 可能覆盖 profile，测试只断言
        # tracked 层的默认值，因此用 include_local=False 隔离本机层。
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(config.project_scope, "dotenv_value", return_value=None),
            patch.object(
                config,
                "load_config",
                lambda name, **kwargs: load_config(name, include_local=False),
            ),
        ):
            self.assertEqual(config.model_profile(), "medium")
            os.environ[config.MODEL_PROFILE_ENV] = "high"
            self.assertEqual(config.model_profile(), "high")
            self.assertEqual(config.model_profile("medium"), "medium")

    def test_layered_runtime_config_reports_app_and_global_sources(self) -> None:
        effective = config.layered_runtime_config()

        self.assertEqual(effective.data["profile"], "medium")
        self.assertEqual([source.layer for source in effective.sources], ["tracked"])
        self.assertEqual(effective.sources[0].path, "configs/knowledge.yaml")

    def test_model_profile_uses_root_dotenv_as_machine_default(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(config.project_scope, "dotenv_value", return_value="high"),
        ):
            self.assertEqual(config.model_profile(), "high")
            self.assertEqual(config.model_profile("medium"), "medium")

    def test_cli_model_profile_argument_sets_runtime_selection(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(cli.project_scope, "active_project_id", return_value="baigong"),
            patch.object(cli, "cmd_status", return_value=0) as status,
        ):
            result = cli.main(["--model-profile", "high", "status"])
            self.assertEqual(os.environ.get(config.MODEL_PROFILE_ENV), "high")
            status.assert_called_once()

        self.assertEqual(result, 0)

    def test_all_configuration_files_validate(self) -> None:
        config.validate_configuration()

    def test_process_environment_overrides_machine_runtime_only(self) -> None:
        payload = copy.deepcopy(config.layered_runtime_config().data)
        with patch.dict(
            os.environ,
            {
                "WB_KNOWLEDGE_MODEL_CACHE_DIR": ".cache/test-knowledge-models",
                "WB_KNOWLEDGE_AUDIO_TRANSCRIPT_DEVICE": "cpu",
                "WB_KNOWLEDGE_HF_DISABLE_XET": "false",
            },
            clear=True,
        ):
            effective = config._apply_env_overrides(payload)

        self.assertEqual(effective["processing"]["audio_transcript"]["device"], "cpu")
        self.assertFalse(effective["retrieval"]["reranker"]["disable_xet"])
        self.assertTrue(effective["storage"]["model_cache_dir"].endswith(".cache/test-knowledge-models"))

    def test_missing_shared_model_config_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "knowledge-models.yaml"
            with patch.object(config, "MODEL_CONFIG_PATH", missing):
                with self.assertRaisesRegex(ValueError, "knowledge model config not found"):
                    config.model_registry()

    def test_model_registry_rejects_missing_model(self) -> None:
        payload = load_document(config.MODEL_CONFIG_PATH)
        payload["medium"].pop("reranker")

        with tempfile.TemporaryDirectory() as tmp:
            model_path = Path(tmp) / "knowledge-models.yaml"
            model_path.write_text(json.dumps(payload), encoding="utf-8")
            with patch.object(config, "MODEL_CONFIG_PATH", model_path):
                with self.assertRaisesRegex(ValueError, "missing=.*reranker"):
                    config.model_registry()

    def test_model_registry_rejects_extra_model_fields(self) -> None:
        payload = load_document(config.MODEL_CONFIG_PATH)
        payload["medium"]["embedding_type"] = "sentence-transformer"

        with tempfile.TemporaryDirectory() as tmp:
            model_path = Path(tmp) / "knowledge-models.yaml"
            model_path.write_text(json.dumps(payload), encoding="utf-8")
            with patch.object(config, "MODEL_CONFIG_PATH", model_path):
                with self.assertRaisesRegex(ValueError, "extra=.*embedding_type"):
                    config.model_registry()

    def test_model_profile_rejects_unknown_enabled_consumer(self) -> None:
        payload = load_document(config.MODEL_CONFIG_PATH)
        payload["medium"]["enabled"].append("unknown")

        with tempfile.TemporaryDirectory() as tmp:
            model_path = Path(tmp) / "knowledge-models.yaml"
            model_path.write_text(json.dumps(payload), encoding="utf-8")
            with patch.object(config, "MODEL_CONFIG_PATH", model_path):
                with self.assertRaisesRegex(ValueError, "unknown=.*unknown"):
                    config.model_profiles()

    def test_effective_model_settings_derive_runtime_metadata(self) -> None:
        effective = config.default_config("medium")
        embedding = config.effective_model_settings(effective, "embedding")

        self.assertEqual(embedding["version"], config.model_registry("medium")["embedding"]["name"])
        self.assertEqual(embedding["type"], "sentence-transformer")
        self.assertTrue(embedding["enabled"])
        self.assertIn("normalize_embeddings", embedding)

    def test_runtime_consumers_use_model_enabled_switches(self) -> None:
        expected = {
            "ocr_det": "ocr_detector",
            "ocr_rec": "ocr_recognizer",
            "ocr_cls": "ocr_classifier",
            "vision": "vision",
            "embedding": "embedding",
            "audio_transcript": "audio_transcript",
            "reranker": "reranker",
        }

        for profile_name in ("medium", "high"):
            effective = config.default_config(profile_name)
            for runtime_name, config_name in expected.items():
                self.assertEqual(
                    config.configured_model(effective, runtime_name)["enabled"],
                    effective["models"][config_name]["enabled"],
                )

    def test_duplicate_domain_mapping_is_rejected(self) -> None:
        payload = {"mappings": copy.deepcopy(config.layered_runtime_config().data["sources"])}
        payload["mappings"].append(copy.deepcopy(payload["mappings"][0]))

        with self.assertRaisesRegex(ValueError, "duplicate domain mapping"):
            config.validate_mapping_config(payload)

    def test_duplicate_tokenizer_terms_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "terms.txt"
            path.write_text("kb-runtime\nKB-RUNTIME\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "duplicate knowledge"):
                config._validated_word_list(path, label="test")

    def test_tokenizer_files_are_owned_by_runtime_defaults(self) -> None:
        settings = config.tokenizer_settings()

        self.assertEqual(settings["user_dict"], config.CONF_DIR / "jieba-domain-terms.txt")
        self.assertEqual(settings["stopwords"], config.CONF_DIR / "fts-stopwords.txt")

    def test_knowledge_conf_has_no_duplicate_sync_owner(self) -> None:
        self.assertFalse((config.CONF_DIR / "sync").exists())

    def test_processor_versions_record_the_uniform_registry(self) -> None:
        effective = config.default_config("high")

        versions = processing.processor_versions(effective)

        self.assertEqual(versions["model_profile"], "high")
        self.assertEqual(versions["models"], config.model_registry("high"))
        self.assertEqual(
            versions["ocr_runtime"]["stages"]["cls"],
            config.configured_model(effective, "ocr_cls"),
        )

    def test_ocr_stage_parameters_come_from_models_registry(self) -> None:
        cfg = config.default_config()
        runtime = cfg["processing"]["ocr"]
        enum_types = {"EngineType": object, "ModelType": object, "OCRVersion": object}

        expected = {"Det": "ocr_det", "Rec": "ocr_rec", "Cls": "ocr_cls"}
        for stage, name in expected.items():
            params = processing._rapidocr_stage_params(
                stage,
                runtime,
                config.configured_model(cfg, name),
                lang_enum=object,
                enums=enum_types,
            )
            expected_model = config.configured_model(cfg, name)
            self.assertEqual(params[f"{stage}.ocr_version"], expected_model["version"])
            self.assertEqual(params[f"{stage}.model_type"], expected_model["type"])

    def test_vector_write_is_recorded_by_wb_knowledge(self) -> None:
        with (
            patch("apps.knowledge.vectoring.active_project_id", return_value="baigong"),
            patch("apps.knowledge.vectoring.run_journal.record_configured_writes") as record,
        ):
            vectoring._record_vector_write(Path("baigong/knowledge/index/vector"), model="BAAI/test", row_count=12)

        record.assert_called_once_with(
            skill="sn-knowledge",
            project_id="baigong",
            targets=[Path("baigong/knowledge/index/vector")],
            metadata={"kind": "knowledge_vector_index", "model": "BAAI/test", "row_count": 12},
        )

    def test_installed_embedding_model_is_loaded_from_local_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            snapshot = cache_dir / "models--BAAI--bge-base-zh-v1.5" / "snapshots" / "revision"
            snapshot.mkdir(parents=True)
            (snapshot / "modules.json").write_text("[]", encoding="utf-8")

            self.assertTrue(
                vectoring._cached_embedding_model_exists(cache_dir, "BAAI/bge-base-zh-v1.5")
            )
            self.assertFalse(
                vectoring._cached_embedding_model_exists(cache_dir, "BAAI/bge-small-zh-v1.5")
            )

    def test_image_policy_switches_do_not_duplicate_model_switches(self) -> None:
        cfg = config.default_config()
        cfg["processing"]["image"] = {"use_ocr": False, "use_vision": False}
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / "sample.png"
            image_path.write_bytes(b"not-a-real-image")
            with (
                patch("apps.knowledge.processing._image_size", return_value={}),
                patch("apps.knowledge.processing._rapidocr_text") as ocr,
                patch("apps.knowledge.processing._vision_summary") as vision,
            ):
                result = processing.process_file(image_path, cfg=cfg)

        ocr.assert_not_called()
        vision.assert_not_called()
        self.assertEqual(result["content"]["ocr_text"], "")
        self.assertEqual(result["content"]["visual_summary"], "")

    def test_pdf_policy_maps_to_image_processing_without_enabled_field(self) -> None:
        cfg = config.default_config()
        pdf_cfg = pdf_ingest._pdf_config(cfg)

        image_cfg = pdf_ingest._image_processing_config(cfg, pdf_cfg)

        self.assertTrue(image_cfg["processing"]["image"]["use_ocr"])
        self.assertFalse(image_cfg["processing"]["image"]["use_vision"])
        self.assertEqual(image_cfg["models"], cfg["models"])

    def test_disabled_reranker_accepts_empty_config(self) -> None:
        self.assertFalse(warm_reranker({})["enabled"])
        results, status = rerank_results("query", [], {})
        self.assertEqual(results, [])
        self.assertFalse(status["enabled"])


if __name__ == "__main__":
    unittest.main()
