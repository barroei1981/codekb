"""Set an environment variable and rebuild the config from it, undone at teardown."""

import src.core.config as config_module


def set_env_and_reload_config(monkeypatch, name: str, value: str | None) -> None:
    """Set (or, for None, remove) ``name``, then reload the config singleton.

    The singleton is swapped through ``monkeypatch`` so the manager that was live
    before the test is restored once the environment is restored.
    """
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(config_module, "_config_manager", None)
    config_module.get_config_manager().load_configuration()
