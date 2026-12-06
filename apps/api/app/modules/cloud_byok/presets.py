from app.modules.ai_providers import PROVIDERS
from app.services.llm.types import ApiFormat


def provider_presets():
    items = [{
        "preset_vendor": item["id"], "display_name": item["label"], "base_url": item["baseUrl"],
        "api_format": ApiFormat.ANTHROPIC if item["id"] == "anthropic" else ApiFormat.OPENAI_COMPATIBLE,
        "default_model": item["complexModel"], "available_models": item["models"],
        "key_url": item["keyUrl"], "capabilities": {"vision": item["id"] in {"openai", "anthropic"}, "json_mode": True, "reasoning": False},
    } for item in PROVIDERS]
    items.append({"preset_vendor": "gemini", "display_name": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com",
                  "api_format": ApiFormat.GEMINI, "default_model": "gemini-2.5-flash", "available_models": ["gemini-2.5-flash"],
                  "key_url": "https://aistudio.google.com/apikey", "capabilities": {"vision": True, "json_mode": True, "reasoning": True}})
    return items
