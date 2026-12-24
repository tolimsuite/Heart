from __future__ import annotations

from pathlib import Path

from app.core.config.settings import Settings
from app.infrastructure.providers.model_registry import load_model_registry

ROOT = Path(__file__).resolve().parents[2]


def _registry(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    return load_model_registry(settings)


def test_active_image_capability_codes_are_preserved_for_right_hand_localization(tmp_path, monkeypatch):
    registry = _registry(tmp_path, monkeypatch)
    image_caps = [
        (entry.model_name, definition)
        for entry in registry.models
        if entry.modality == "image" and entry.status == "active"
        for definition in entry.capability_definitions
        if definition.enabled
    ]
    assert len(image_caps) == 22
    # Heart keeps the provider route label in English; RightHand presents localized names.
    assert all(definition.label.startswith("Image API:") for _, definition in image_caps)
    assert {
        (entry.model_name, definition.code, definition.generate_mode)
        for entry in registry.models
        if entry.modality == "image" and entry.status == "active"
        for definition in entry.capability_definitions
        if definition.enabled
    } >= {
        ("hy-image-v3.5", "wand_hunyuan_image_generation_text_to_image", "text_to_image"),
        ("hy-image-v3.5", "wand_hunyuan_image_generation_image_to_image", "image_to_image"),
    }


def test_kling_image_resolution_and_aspect_choices_follow_official_capability_matrix(tmp_path, monkeypatch):
    # Official TokenHub Kling image guide (updated 2026-12-01):
    # https://cloud.tencent.com/document/product/1823/138803
    # v3/o1 offer 1K/2K; only v3-omni offers 4K. auto is only for o1/v3-omni with reference images.
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}

    def params(name: str) -> dict:
        return {
            item["name"]: item
            for item in by_model[name].capability_definitions[0].parameters
        }

    assert params("kling-image-o1")["resolution"]["choices"] == ["1k", "2k"]
    assert params("kling-image-v3")["resolution"]["choices"] == ["1k", "2k"]
    assert params("kling-image-v3-omni")["resolution"]["choices"] == ["1k", "2k", "4k"]
    assert params("kling-image-v3")["aspect_ratio"]["choices"] == [
        "16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "21:9",
    ]
    assert "auto" in params("kling-image-o1")["aspect_ratio"]["choices"]
    assert "auto" in params("kling-image-v3-omni")["aspect_ratio"]["choices"]


def test_yt_humanactor_schema_structures_logo_param_without_wire_rename(tmp_path, monkeypatch):
    registry = _registry(tmp_path, monkeypatch)
    entry = next(item for item in registry.models if item.model_name == "yt-video-humanactor")
    definition = entry.capability_definitions[0]
    params = {item["name"]: item for item in definition.parameters}
    assert set(params) == {
        "prompt", "audio_url", "image_url", "image_base64", "resolution",
        "frame_rate", "logo_add", "logo_param",
    }
    logo = params["logo_param"]
    assert logo.get("widget") != "hidden"
    props = {item["name"]: item for item in logo["properties"]}
    assert set(props) == {"logo_url", "logo_image", "logo_rect"}
    assert "widget" not in props["logo_url"]
    assert props["logo_image"]["widget"] == "hidden"
    rect = {item["name"]: item for item in props["logo_rect"]["properties"]}
    assert set(rect) == {"x", "y", "width", "height"}
    assert all(item["type"] == "integer" and not item["required"] for item in rect.values())
    assert params["image_base64"]["widget"] == "hidden"
    binding = definition.bindings[0]
    assert binding.api_suffix == "/api/video/submit"
    assert binding.task_query_suffix == "/api/video/query"
    assert binding.capability["referenceAudioRequiresGeneratedAudio"] is False
    assert binding.capability["referenceAudioRequired"] is True
    assert binding.capability["referenceAudioMaxFileSizeMb"] == 10


def test_p13_capability_codes_are_preserved_after_label_and_schema_cleanup(tmp_path, monkeypatch):
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    assert [item.code for item in by_model["hy-image-v3.5"].capability_definitions] == [
        "wand_hunyuan_image_generation_text_to_image",
        "wand_hunyuan_image_generation_image_to_image",
    ]
    assert [item.code for item in by_model["pixverse-video-v7"].capability_definitions] == [
        "wand_pixverse_text_to_video",
        "wand_pixverse_image_to_video",
        "wand_pixverse_reference_to_video",
    ]
    assert [item.code for item in by_model["wand-vega-video-1.0-rtc"].capability_definitions] == [
        "wand_vega_video_rtc_text_to_video",
        "wand_vega_video_rtc_image_to_video",
        "wand_vega_video_rtc_first_last_frame_to_video",
        "wand_vega_video_rtc_reference_to_video",
    ]
    assert [item.code for item in by_model["yt-video-humanactor"].capability_definitions] == [
        "wand_yt_video_humanactor_generation",
    ]


def test_kling_v25_v26_official_conditional_rules_are_declared(tmp_path, monkeypatch):
    # Official TokenHub Kling video guide, updated 2026-11-26:
    # V2.6 first+last only 720p; audio=native only 1080p; V2.5 Turbo first+last only 1080p.
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}

    def definition(name: str, code: str) -> dict:
        item = next(d for d in by_model[name].capability_definitions if d.code == code)
        return next(rule for rule in item.rules if rule.get('label', '').startswith('Official limit'))

    v25 = definition('kling-video-v2.5-turbo', 'wand_kling_image_to_video')
    assert v25['conditions'] == [{'field': 'materials.imageCount', 'operator': 'gte', 'value': 2}]
    assert v25['actions'] == [{'field': 'settings.resolution', 'operator': 'choices', 'value': ['1080p']}]

    v26i = by_model['kling-video-v2.6'].capability_definitions
    image_rules = next(d for d in v26i if d.code == 'wand_kling_image_to_video').rules
    assert any(r['conditions'] == [{'field': 'materials.imageCount', 'operator': 'gte', 'value': 2}] and r['actions'][0]['value'] == ['720p'] for r in image_rules)
    assert any(r['conditions'] == [{'field': 'settings.audio', 'operator': 'eq', 'value': 'native'}] and r['actions'][0]['value'] == ['1080p'] for r in image_rules)
    text_rules = next(d for d in v26i if d.code == 'wand_kling_text_to_video').rules
    assert any(r['conditions'] == [{'field': 'settings.audio', 'operator': 'eq', 'value': 'native'}] and r['actions'][0]['value'] == ['1080p'] for r in text_rules)


def test_hy_image_allow_auto_multi_only_without_generation_mode_and_tiers(tmp_path, monkeypatch):
    # Official Hy image guide updated 2026-12-16: allow_auto_multi is ignored when generation_mode
    # is explicitly set; preview offers 1K/1.5K(default)/2K, non-preview 1K/2K(default).
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    nonpreview = by_model['hy-image-v3.5']
    modes_by_cap = {}
    for definition in nonpreview.capability_definitions:
        params = {item['name']: item for item in definition.parameters}
        modes_by_cap[definition.code] = params['generation_mode']['choices']
        assert any(
            r['conditions'] == [{'field': 'generation_mode', 'operator': 'present'}]
            and r['actions'] == [{'field': 'allow_auto_multi', 'operator': 'forbidden'}]
            for r in definition.rules
        )
    assert 'single_realistic' in modes_by_cap['wand_hunyuan_image_generation_text_to_image']
    assert 'single_local_edit' not in modes_by_cap['wand_hunyuan_image_generation_text_to_image']
    assert 'single_local_edit' in modes_by_cap['wand_hunyuan_image_generation_image_to_image']
    assert 'single_realistic' not in modes_by_cap['wand_hunyuan_image_generation_image_to_image']
    preview = by_model['hy-image-v3.5-preview'].capability_definitions[0]
    preview_params = {item['name']: item for item in preview.parameters}
    preview_choices = preview_params['generate_max_pixels']['choices']
    assert preview_choices == [1048576, 2359296, 4194304]
    assert preview_params['generate_max_pixels']['defaultValue'] == 2359296


def test_seedream_background_auto_only_v55(tmp_path, monkeypatch):
    # Official Seedream image guide updated 2026-11-13: background 'auto' is only
    # supported by seedream-image-v5.5; v5.0-pro and v5.0-flash allow transparent/opaque.
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    for name in ('seedream-image-v5.0-pro', 'seedream-image-v5.0-flash'):
        params = {p['name']: p for p in by_model[name].capability_definitions[0].parameters}
        assert params['background']['choices'] == ['transparent', 'opaque']
    v55 = {p['name']: p for p in by_model['seedream-image-v5.5'].capability_definitions[0].parameters}
    assert v55['background']['choices'] == ['transparent', 'opaque', 'auto']


def test_seedream_custom_wh_capability_enabled_for_three_active_models(tmp_path, monkeypatch):
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    for name in ('seedream-image-v5.0-flash', 'seedream-image-v5.0-pro', 'seedream-image-v5.5'):
        binding = by_model[name].capability_definitions[0].bindings[0]
        assert binding.capability.get('allowCustomWH') is True


def test_hidream_edit_reference_count_is_one_to_six(tmp_path, monkeypatch):
    # Official HiDream image guide updated 2026-11-10: edit accepts 1-6 reference images.
    registry = _registry(tmp_path, monkeypatch)
    entry = next(e for e in registry.models if e.model_name == 'hidream-image-o1-1.5-edit')
    cap = entry.capability_definitions[0].bindings[0].capability
    assert cap['minReferenceImages'] == 1
    assert cap['maxReferenceImages'] == 6


def test_vidu_image_reference_limit_and_auto_rule(tmp_path, monkeypatch):
    # Official Vidu image guide updated 2026-10-12: images 0-7; aspect_ratio auto
    # means match the first input image and is only meaningful for reference-to-image.
    registry = _registry(tmp_path, monkeypatch)
    entry = next(e for e in registry.models if e.model_name == 'vidu-image-q2')
    definition = entry.capability_definitions[0]
    assert definition.bindings[0].capability['maxReferenceImages'] == 7
    rule = next(r for r in definition.rules if r['label'].startswith('Official limit'))
    assert rule['conditions'] == [{'field': 'materials.imageCount', 'operator': 'eq', 'value': 0}]
    assert rule['actions'] == [{'field': 'aspect_ratio', 'operator': 'choices', 'value': ['16:9', '9:16', '1:1', '3:4', '4:3', '21:9', '2:3', '3:2']}]


def test_hy_skip_llm_single_mode_rules(tmp_path, monkeypatch):
    # Official Hy image guide updated 2026-12-16: skip_llm requires an explicitly
    # specified generation_mode and supports only the single_ image modes.
    registry = _registry(tmp_path, monkeypatch)
    entry = next(e for e in registry.models if e.model_name == 'hy-image-v3.5')
    for definition in entry.capability_definitions:
        labels = [r['label'] for r in definition.rules]
        assert 'Official limit: skip_llm requires an explicitly selected single-image generation_mode' in labels
        assert 'Official limit: skip_llm only supports explicitly selected single_ image modes' in labels
        choices = next(r for r in definition.rules if r['label'].endswith('single_ image modes'))['actions'][0]['value']
        if definition.code == 'wand_hunyuan_image_generation_text_to_image':
            assert choices == ['single_realistic', 'single_non_realistic']
        else:
            assert choices == ['single_non_local_edit', 'single_local_edit']


def test_wand_vega_image_prompt_limit_and_reference_count(tmp_path, monkeypatch):
    # Official WAND image guide updated 2026-12-11: prompt up to 32000 chars, input up to 10 images.
    registry = _registry(tmp_path, monkeypatch)
    for name in ('wand-vega-image-lite', 'wand-vega-image-flash', 'wand-vega-image-pro', 'wand-vega-image-1.5-pro'):
        entry = next(e for e in registry.models if e.model_name == name)
        definition = entry.capability_definitions[0]
        assert definition.bindings[0].capability['maxReferenceImages'] == 10
        assert definition.bindings[0].capability['maxPromptCharacters'] == 32000
        prompt = next(p for p in definition.parameters if p['name'] == 'prompt')
        assert '32000' in prompt['description']
        assert '8192' not in prompt['description']


def test_vidu_q4_preview_hides_ineffective_q2_q3_fields(tmp_path, monkeypatch):
    # Official Vidu video guide updated 2026-10-12: q4-preview only supports image-to-video
    # and reference-to-video; bgm and movement_amplitude are explicitly ineffective.
    registry = _registry(tmp_path, monkeypatch)
    entry = next(e for e in registry.models if e.model_name == 'vidu-video-q4-preview')
    for definition in entry.capability_definitions:
        names = {p['name'] for p in definition.parameters}
        assert 'bgm' not in names
        assert 'movement_amplitude' not in names


def test_vidu_q3_hides_ineffective_q2_fields(tmp_path, monkeypatch):
    # Official Vidu video guide: q3 series supports smart cutting and audio; q2 series
    # supports bgm/movement_amplitude; detailed tables mark bgm (q3 series) and
    # movement_amplitude (q2, q3, q4-preview) as ineffective for q3.
    registry = _registry(tmp_path, monkeypatch)
    for name in ('vidu-video-q3', 'vidu-video-q3-pro', 'vidu-video-q3-turbo'):
        entry = next(e for e in registry.models if e.model_name == name)
        for definition in entry.capability_definitions:
            names = {p['name'] for p in definition.parameters}
            assert 'bgm' not in names
            assert 'movement_amplitude' not in names


def test_minimax_image_edits_reference_count_is_one_to_sixteen(tmp_path, monkeypatch):
    # Official Minimax image guide updated 2026-11-13: edits images 1-16.
    registry = _registry(tmp_path, monkeypatch)
    for name in ('minimax-image-h3', 'minimax-image-h3-highspeed'):
        entry = next(e for e in registry.models if e.model_name == name)
        edit = next(d for d in entry.capability_definitions if d.code == 'wand_minimax_image_edits')
        cap = edit.bindings[0].capability
        assert cap['minReferenceImages'] == 1
        assert cap['maxReferenceImages'] == 16


def test_vidu_video_audio_capability_flag_matches_official_q3_q4_support(tmp_path, monkeypatch):
    # Official Vidu video guide updated 2026-10-13: q3 series and q4-preview
    # support synchronized audio output; q2 series is not an audio-output model.
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    for name in ('vidu-video-q3', 'vidu-video-q3-pro', 'vidu-video-q3-turbo', 'vidu-video-q4-preview'):
        entry = by_model[name]
        assert entry.capabilities.supports_audio is True, name
        audio_caps = [
            definition.code
            for definition in entry.capability_definitions
            if definition.enabled and any(p['name'] == 'audio' for p in definition.parameters)
        ]
        assert audio_caps, name
    for name in ('vidu-video-q2', 'vidu-video-q2-pro', 'vidu-video-q2-turbo', 'vidu-image-q2'):
        assert by_model[name].capabilities.supports_audio is False, name


def test_vidu_q2_hides_audio_fields_unsupported_by_official_guide(tmp_path, monkeypatch):
    # Official Vidu video guide updated 2026-10-13: synchronized audio is
    # q3-series/q4-preview only; q2-series models use bgm instead.
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    for name in ('vidu-video-q2', 'vidu-video-q2-pro', 'vidu-video-q2-turbo'):
        entry = by_model[name]
        for definition in entry.capability_definitions:
            if not definition.enabled:
                continue
            params = {p['name'] for p in definition.parameters}
            assert 'audio' not in params, (name, definition.code)
            assert 'audio_type' not in params, (name, definition.code)
            assert 'bgm' in params, (name, definition.code)
            for binding in definition.bindings:
                mapped = {
                    value
                    for mapping in (binding.mappings or [])
                    for value in (mapping.source, mapping.target)
                }
                assert 'audio' not in mapped, (name, definition.code)
                assert 'audio_type' not in mapped, (name, definition.code)

    # Q3 capabilities retain their official synchronized-audio parameters.
    for name in ('vidu-video-q3-pro', 'vidu-video-q3-turbo'):
        entry = by_model[name]
        text = next(d for d in entry.capability_definitions if d.code == 'wand_vidu_text_to_video')
        assert {'audio', 'audio_type'} <= {p['name'] for p in text.parameters}


def test_vidu_style_hidden_where_official_guide_says_ineffective(tmp_path, monkeypatch):
    # Official Vidu video guide updated 2026-10-13 marks `style` as ineffective
    # for the q2 and q3 series; only their text-to-video capability declared it.
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    for name in ('vidu-video-q2', 'vidu-video-q3-pro', 'vidu-video-q3-turbo'):
        text = next(
            d for d in by_model[name].capability_definitions if d.code == 'wand_vidu_text_to_video'
        )
        params = {p['name'] for p in text.parameters}
        assert 'style' not in params, name
        assert 'duration' in params and 'aspect_ratio' in params, name
        for binding in text.bindings:
            mapped = {
                value
                for mapping in (binding.mappings or [])
                for value in (mapping.source, mapping.target)
            }
            assert 'style' not in mapped, name
    for entry in registry.models:
        for definition in entry.capability_definitions:
            assert all(p['name'] != 'style' for p in definition.parameters), (
                entry.model_name, definition.code)


def test_pixverse_video_models_expose_official_audio_switch_capability(tmp_path, monkeypatch):
    # Official PixVerse video guide updated 2026-12-17 lists generate_audio_switch
    # on text/image/start-end/reference interfaces for all five video models.
    registry = _registry(tmp_path, monkeypatch)
    names = {
        'pixverse-video-v7',
        'pixverse-video-v5.6',
        'pixverse-video-v6.0',
        'pixverse-video-v6.0-max',
        'pixverse-video-c1',
    }
    entries = [entry for entry in registry.models if entry.model_name in names]
    assert {entry.model_name for entry in entries} == names
    for entry in entries:
        assert entry.capabilities.supports_audio is True, entry.model_name
        enabled = [definition for definition in entry.capability_definitions if definition.enabled]
        assert enabled, entry.model_name
        for definition in enabled:
            assert any(p['name'] == 'generate_audio_switch' for p in definition.parameters), (
                entry.model_name, definition.code)
