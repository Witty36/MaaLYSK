from importlib import import_module

ACTION_MODULES = ("general", "ocr_report", "bounty_hunt",
                  "orbit", "orbit_wave", "battle", "battle_team", "battle_database", "battle_roster", "battle_cores",
                  "stargazing")


def register_all() -> None:
    for module_name in ACTION_MODULES:
        import_module(f"custom.action.{module_name}")


__all__ = ["register_all"]
