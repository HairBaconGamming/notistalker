from __future__ import annotations

from typing import Any

THINKING_MODES = frozenset({"auto", "enabled", "disabled"})
THINKING_EFFORTS: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
THINKING_EFFORT_SET = frozenset(THINKING_EFFORTS)
THINKING_EFFORT_LABELS: dict[str, str] = {
    "none": "Không suy luận",
    "minimal": "Rất thấp",
    "low": "Thấp",
    "medium": "Trung bình",
    "high": "Cao",
    "xhigh": "Rất cao",
    "max": "Tối đa",
}
_EFFORT_ALIASES: dict[str, str] = {
    "off": "none",
    "disabled": "none",
    "no": "none",
    "min": "minimal",
    "minimum": "minimal",
    "extra high": "xhigh",
    "extra_high": "xhigh",
    "extra-high": "xhigh",
    "x-high": "xhigh",
    "very high": "xhigh",
    "maximum": "max",
    "maximal": "max",
    "maxium": "max",
}
_OPENAI_FULL_EFFORTS = list(THINKING_EFFORTS)


def normalize_thinking_mode(value: Any) -> str:
    mode = str(value or "auto").strip().casefold()
    return mode if mode in THINKING_MODES else "auto"


def normalize_thinking_effort(value: Any) -> str:
    raw = " ".join(str(value or "medium").strip().casefold().replace("_", " ").split())
    effort = _EFFORT_ALIASES.get(raw, raw)
    return effort if effort in THINKING_EFFORT_SET else "medium"


def _ordered_efforts(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple, set, frozenset)):
        return []
    normalized = {normalize_thinking_effort(item) for item in values}
    return [effort for effort in THINKING_EFFORTS if effort in normalized]


def _efforts(metadata: dict[str, Any]) -> list[str]:
    reasoning = metadata.get("reasoning") if isinstance(metadata.get("reasoning"), dict) else {}
    values = (
        metadata.get("supported_efforts")
        or metadata.get("supportedEfforts")
        or reasoning.get("supported_efforts")
        or reasoning.get("supportedEfforts")
        or []
    )
    return _ordered_efforts(values)


def _openai_efforts(model: str) -> list[str]:
    name = str(model or "").strip().casefold()
    if not name:
        return []
    if "gpt-5-pro" in name:
        return ["high"]
    if "gpt-5.1-codex-max" in name:
        return ["none", "low", "medium", "high", "xhigh"]
    if any(token in name for token in ("gpt-5.2", "gpt-5.4", "gpt-5.5", "gpt-5.6")):
        return ["none", "low", "medium", "high", "xhigh"]
    if "gpt-6" in name:
        return list(THINKING_EFFORTS)
    if "gpt-5.1" in name:
        return ["none", "low", "medium", "high"]
    if "gpt-5" in name:
        return ["minimal", "low", "medium", "high"]
    if name.startswith(("o1", "o3", "o4")) or "reasoning" in name:
        return ["low", "medium", "high"]
    return []


def _gemini_effort(effort: str) -> str:
    if effort == "minimal":
        return "low"
    if effort in {"xhigh", "max"}:
        return "high"
    return effort


def resolve_thinking_capability(provider: str, model: str = "", metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    meta = metadata if isinstance(metadata, dict) else {}
    prov = str(provider or "").strip().casefold()
    name = str(model or "").strip().casefold()
    supported_parameters = meta.get("supported_parameters")
    parameters = [str(item).casefold() for item in supported_parameters] if isinstance(supported_parameters, list) else []
    metadata_efforts = _efforts(meta)
    cap = {
        "supported": False,
        "can_enable": False,
        "can_disable": False,
        "efforts": metadata_efforts,
        "style": "",
        "reason": "Provider/model chưa xác nhận hỗ trợ thinking.",
    }

    if prov == "gemini":
        parts = name.split("-")
        version = parts[1].split(".") if len(parts) > 1 else []
        try:
            major = int(version[0])
            minor = int(version[1]) if len(version) > 1 else 0
        except (ValueError, IndexError):
            major = minor = 0
        if (major == 2 and minor >= 5) or major >= 3:
            cap.update(
                supported=True,
                can_enable=True,
                can_disable=major == 2 and "pro" not in name,
                efforts=["low", "medium", "high"],
                style="gemini-level" if major >= 3 else "gemini-budget",
                reason="",
            )
        return cap

    if prov == "deepseek":
        supported = any(token in name for token in ("deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4"))
        cap.update(
            supported=supported,
            can_enable=supported,
            can_disable=supported,
            style="thinking-type",
            efforts=["low", "medium", "high"],
        )
    elif prov == "zai":
        supported = "glm-5" in name or "glm-6" in name
        forced = "5.3-flash" in name
        cap.update(
            supported=supported,
            can_enable=supported,
            can_disable=supported and not forced,
            style="thinking-type",
            efforts=["low", "high"] if forced else ["low", "medium", "high"],
        )
    elif prov == "openai":
        supported = name.startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")) or "reasoning" in name
        efforts = metadata_efforts or _openai_efforts(name) or ["low", "medium", "high"]
        cap.update(
            supported=supported,
            can_enable=supported,
            can_disable=supported and "none" in efforts,
            style="reasoning-effort",
            efforts=efforts,
        )
    elif prov == "custom":
        # Custom endpoints are OpenAI-compatible in this app. The model may or may not
        # accept reasoning_effort; the request layer retries without it on a 400/422.
        cap.update(
            supported=True,
            can_enable=True,
            can_disable=True,
            style="reasoning-effort",
            efforts=metadata_efforts or list(THINKING_EFFORTS),
            reason="",
        )
    elif prov == "groq":
        supported = any(token in name for token in ("gpt-oss", "deepseek-r1", "reasoning")) or ("qwen" in name and "3" in name)
        cap.update(
            supported=supported,
            can_enable=supported,
            can_disable=supported and "qwen" in name,
            style="reasoning-effort",
            efforts=metadata_efforts or ["low", "medium", "high"],
        )
    elif prov == "openrouter":
        reasoning = meta.get("reasoning") if isinstance(meta.get("reasoning"), dict) else {}
        supported = bool(reasoning) or "reasoning" in parameters
        mandatory = reasoning.get("mandatory") is True
        cap.update(
            supported=supported,
            can_enable=supported,
            can_disable=supported and not mandatory,
            style="openrouter-reasoning",
            efforts=metadata_efforts or ["low", "medium", "high"],
        )
    elif prov == "ollama":
        capabilities = meta.get("capabilities")
        supported = (isinstance(capabilities, list) and "thinking" in capabilities) or "reasoning_effort" in parameters or bool(meta.get("thinking"))
        cap.update(
            supported=supported,
            can_enable=supported,
            can_disable=supported,
            style="reasoning-effort",
            efforts=metadata_efforts or ["low", "medium", "high"],
        )

    if cap["supported"]:
        cap["reason"] = ""
    return cap


def _nearest_supported_effort(effort: str, efforts: list[str]) -> str:
    if not efforts:
        return effort
    if effort in efforts:
        return effort
    order = {name: index for index, name in enumerate(THINKING_EFFORTS)}
    target = order.get(effort, order["medium"])
    return min(efforts, key=lambda name: abs(order.get(name, target) - target))


def build_thinking_request(
    provider: str,
    model: str,
    mode: Any = "auto",
    effort: Any = "medium",
    *,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    normalized_mode = normalize_thinking_mode(mode)
    normalized_effort = normalize_thinking_effort(effort)
    capability = resolve_thinking_capability(provider, model, metadata)
    result = {
        "mode": normalized_mode,
        "effort": normalized_effort,
        "capability": capability,
        "gemini": {},
        "openai": {},
        "warnings": [],
        "omit_temperature": False,
        "use_max_completion_tokens": False,
    }
    if normalized_mode == "auto":
        return result

    enable = normalized_mode == "enabled"
    prov = str(provider or "").strip().casefold()
    style = capability["style"]
    efforts = list(capability["efforts"])
    reason = ""
    if not capability["supported"]:
        reason = capability["reason"]
    elif enable and not capability["can_enable"]:
        reason = "Model không cho phép bật thinking theo cấu hình này."
    elif not enable and not capability["can_disable"]:
        reason = "Model bắt buộc thinking hoặc không hỗ trợ tắt thinking."
    if reason:
        result["warnings"].append(f"{reason} Tham số thinking đã được bỏ qua; request vẫn tiếp tục.")
        return result

    effective_effort = normalized_effort
    if enable and efforts and normalized_effort not in efforts:
        if style in {"gemini-budget", "gemini-level", "thinking-type"}:
            effective_effort = _gemini_effort(normalized_effort)
            if effective_effort not in efforts:
                effective_effort = _nearest_supported_effort(effective_effort, efforts)
        elif normalized_effort in {"xhigh", "max"} and "xhigh" in efforts:
            effective_effort = "xhigh"
        else:
            effective_effort = _nearest_supported_effort(normalized_effort, efforts)
    result["effort"] = effective_effort

    if style == "gemini-budget":
        budgets = {"none": 0, "minimal": 1024, "low": 1024, "medium": 8192, "high": 24576, "xhigh": 24576, "max": 24576}
        result["gemini"] = {
            "thinkingConfig": {
                "thinkingBudget": budgets.get(effective_effort, 8192) if enable else 0
            }
        }
    elif style == "gemini-level":
        if enable:
            result["gemini"] = {"thinkingConfig": {"thinkingLevel": _gemini_effort(effective_effort).upper()}}
    elif style == "thinking-type":
        if not enable or effective_effort == "none":
            result["openai"] = {"thinking": {"type": "disabled"}}
        else:
            result["openai"] = {
                "thinking": {"type": "enabled"},
                "reasoning_effort": effective_effort,
            }
    elif style == "openrouter-reasoning":
        reasoning: dict[str, Any] = {"enabled": enable and effective_effort != "none", "exclude": True}
        if reasoning["enabled"]:
            reasoning["effort"] = effective_effort
        result["openai"] = {"reasoning": reasoning}
    elif style == "reasoning-effort":
        if enable:
            result["openai"] = {"reasoning_effort": effective_effort}
        elif "none" in efforts:
            result["openai"] = {"reasoning_effort": "none"}
        else:
            result["warnings"].append(
                "Model không hỗ trợ tắt thinking bằng tham số; tham số thinking đã được bỏ qua."
            )

    result["omit_temperature"] = (
        normalized_mode == "enabled"
        and effective_effort != "none"
        and prov in {"openai", "deepseek", "custom"}
    )
    result["use_max_completion_tokens"] = prov == "openai"
    return result
