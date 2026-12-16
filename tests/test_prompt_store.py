from __future__ import annotations

import json

import pytest

from notistalker.ai import AiSettings, compile_system_prompt
from notistalker.prompt_store import (
    append_prompt_history,
    build_prompt_export,
    make_prompt_preset,
    normalize_prompt_presets,
    normalize_prompt_snapshot,
    parse_prompt_import,
    render_system_prompt,
    snapshot_from_settings,
)


def test_prompt_inputs_are_priority_ordered_and_shortened():
    settings = AiSettings(
        soul_prompt="Bạn là cô giáo kiên nhẫn, xưng 'cô' và gọi người học là 'em'.",
        memory_prompt="Khóa học khai giảng ngày 20/12, học phí 900k.",
        system_prompts={"chat_output": "OUTPUT_TÙY_CHỈNH"},
    )
    prompt = compile_system_prompt(settings)

    persona = prompt.index("### [NHÂN CÁCH BẮT BUỘC")
    knowledge = prompt.index("### [TRI THỨC NỀN")
    scope = prompt.index("### [RANH GIỚI")
    output = prompt.index("OUTPUT_TÙY_CHỈNH")
    assert persona < knowledge < scope < output
    assert "Bạn là cô giáo kiên nhẫn" in prompt
    assert "Khóa học khai giảng ngày 20/12" in prompt
    assert "OUTPUT_TÙY_CHỈNH" in prompt
    assert "### [HỢP ĐỒNG ĐẦU RA]" not in prompt


def test_system_prompt_override_and_reset():
    settings = AiSettings(system_prompts={"search_planner": "PLAN {{question}}"})
    assert render_system_prompt("search_planner", settings.system_prompts, question="giá vàng") == "PLAN giá vàng"
    assert render_system_prompt("search_planner") != "PLAN"


def test_ai_settings_round_trip_preserves_prompt_library():
    snapshot = normalize_prompt_snapshot(
        {
            "soulPrompt": "Nhân cách riêng",
            "memoryPrompt": "Tri thức riêng",
            "scopePrompt": "Quy tắc riêng",
            "systemPrompts": {"chat_output": "Đầu ra riêng"},
        }
    )
    preset = make_prompt_preset("Bộ riêng", snapshot)
    history = append_prompt_history([], snapshot, "Lưu thay đổi prompt")
    settings = AiSettings(
        soul_prompt=snapshot["soulPrompt"],
        memory_prompt=snapshot["memoryPrompt"],
        scope_prompt=snapshot["scopePrompt"],
        system_prompts=snapshot["systemPrompts"],
        prompt_presets=[preset],
        prompt_history=history,
        active_prompt_preset=preset["id"],
    )
    restored = AiSettings.from_dict(settings.to_dict())
    assert restored.soul_prompt == "Nhân cách riêng"
    assert restored.memory_prompt == "Tri thức riêng"
    assert restored.scope_prompt == "Quy tắc riêng"
    assert restored.system_prompts == {"chat_output": "Đầu ra riêng"}
    assert restored.prompt_presets[0]["id"] == preset["id"]
    assert restored.prompt_history[0]["label"] == "Lưu thay đổi prompt"
    assert restored.active_prompt_preset == preset["id"]


def test_prompt_export_import_round_trip_and_validation():
    settings = AiSettings(soul_prompt="Soul A", memory_prompt="Tri thức A")
    preset = make_prompt_preset("Bộ A", snapshot_from_settings(settings))
    payload = build_prompt_export(snapshot_from_settings(settings), [preset])
    parsed = parse_prompt_import(json.dumps(payload, ensure_ascii=False))
    assert parsed["snapshot"]["soulPrompt"] == "Soul A"
    assert parsed["snapshot"]["memoryPrompt"] == "Tri thức A"
    assert normalize_prompt_presets(parsed["presets"])[0]["name"] == "Bộ A"
    with pytest.raises(ValueError):
        parse_prompt_import("{}")
    with pytest.raises(ValueError):
        parse_prompt_import({"format": "khác", "prompts": payload["prompts"]})


def test_prompt_history_deduplicates_consecutive_snapshot():
    snapshot = normalize_prompt_snapshot({"soulPrompt": "Một"})
    first = append_prompt_history([], snapshot, "Lần 1")
    second = append_prompt_history(first, snapshot, "Lần 2")
    assert len(second) == 1
