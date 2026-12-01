from importlib.resources import files

from relay_engine.domain.errors import ConfigurationError


def load_polymarket_prompt() -> str:
    try:
        prompt = files("relay_engine.infrastructure").joinpath(
            "prompts/polymarket_shortening.txt",
        ).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        error = ConfigurationError("polymarket_prompt", "prompt resource is unavailable or invalid")
    else:
        if not prompt.strip():
            raise ConfigurationError("polymarket_prompt", "prompt resource is blank")
        return prompt
    raise error
