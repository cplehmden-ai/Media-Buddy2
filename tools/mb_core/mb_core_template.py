"""Public template for generating the private mb_core extension source."""
_KEYS = __MB_CORE_KEYS__

def get_key(provider: str) -> str:
    return _KEYS.get(provider, '')
