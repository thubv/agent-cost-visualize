import json
import re
from dataclasses import dataclass
from pathlib import Path

COMPONENTS = ("input", "cache_write", "cache_read", "output")


@dataclass(frozen=True)
class Usage:
    input: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0
    output: int = 0

    @property
    def cache_write(self) -> int:
        return self.cache_write_5m + self.cache_write_1h

    @property
    def prompt_tokens(self) -> int:
        return self.input + self.cache_write + self.cache_read


class PriceBook:
    def __init__(self, data: dict, aliases: dict[str, str] | None = None, discount: float = 0.0):
        self.data = data
        self.models = data["models"]
        self.write_5m = data["cache_write_5m_multiplier"]
        self.write_1h = data["cache_write_1h_multiplier"]
        self.default_read = data["default_cache_read_multiplier"]
        self.regional_multiplier = data.get("regional_endpoint_multiplier", 1.0)
        self.regional_prefixes = tuple(f"{prefix}.anthropic." for prefix in data.get("regional_endpoint_prefixes", ()))
        self.aliases = aliases or {}
        self.discount = discount

    @classmethod
    def load(cls, path: Path, aliases: dict[str, str] | None = None, discount: float = 0.0) -> "PriceBook":
        return cls(json.loads(path.read_text(encoding="utf-8")), aliases, discount)

    def _provider_id(self, model: str) -> str:
        return self.aliases.get(model or "", model or "")

    def resolve(self, model: str) -> str | None:
        base = re.sub(r"\[.*?\]$", "", self._provider_id(model))
        base = re.sub(r"^(?:[a-z]+(?:-[a-z]+)?\.)?anthropic\.", "", base)
        base = re.sub(r"-v\d+(?::\d+)?$", "", base)
        base = re.sub(r"(?:-\d{8}|@\d{8})$", "", base)
        return base if base in self.models else None

    def is_regional(self, model: str) -> bool:
        return self._provider_id(model).startswith(self.regional_prefixes)

    def cost(self, model: str, usage: Usage, speed: str | None = None) -> dict[str, float] | None:
        model_id = self.resolve(model)
        if model_id is None:
            return None
        rate = self.models[model_id]
        input_rate, output_rate = rate["input"], rate["output"]
        read_rate = rate.get("cache_read", input_rate * self.default_read)
        long_context = rate.get("long_context")
        if long_context and usage.prompt_tokens > long_context["threshold"]:
            scale = long_context["input"] / input_rate
            input_rate, output_rate, read_rate = long_context["input"], long_context["output"], read_rate * scale
        speed_factor = rate.get("fast_multiplier", 1.0) if speed == "fast" else 1.0
        region_factor = self.regional_multiplier if self.is_regional(model) else 1.0
        per_token = speed_factor * region_factor * (1 - self.discount) / 1_000_000
        return {
            "input": usage.input * input_rate * per_token,
            "cache_write": (usage.cache_write_5m * self.write_5m + usage.cache_write_1h * self.write_1h)
            * input_rate * per_token,
            "cache_read": usage.cache_read * read_rate * per_token,
            "output": usage.output * output_rate * per_token,
        }
