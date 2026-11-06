from typing import Protocol


class SecretProvider(Protocol):
    def get(self, name: str) -> str: ...
