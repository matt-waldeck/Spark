from .base import GameModule
from .pokemon import POKEMON

# Add new games here. The core app only talks to this registry.
GAMES: dict[str, GameModule] = {g.key: g for g in (POKEMON,)}


def get_game(key: str) -> GameModule:
    return GAMES[key]
