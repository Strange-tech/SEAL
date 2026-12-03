"""Load the OS-level settings needed by BaseAgent and its child processes."""

import os
import platform


_ENV_NAMES = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "MODEL")


def _load_windows_environment():
    import winreg

    stored = {}
    for hive, path in (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ):
        values = {}
        try:
            with winreg.OpenKey(hive, path) as key:
                for name in _ENV_NAMES:
                    try:
                        value, kind = winreg.QueryValueEx(key, name)
                    except OSError:
                        continue
                    if kind == winreg.REG_EXPAND_SZ:
                        value = winreg.ExpandEnvironmentStrings(value)
                    if isinstance(value, str) and value.strip():
                        values[name] = value
        except OSError:
            continue

        if len(values) == len(_ENV_NAMES):
            # An already open terminal can hold an older copy of these values.
            # Load the saved profile as a unit so its endpoint and key stay paired.
            os.environ.update(values)
            return

        for name, value in values.items():
            stored.setdefault(name, value)

    for name, value in stored.items():
        if not os.environ.get(name):
            os.environ[name] = value


def load_runtime_environment() -> str:
    """Return the platform label and load the saved Windows settings."""
    system = platform.system()
    if system == "Windows":
        _load_windows_environment()
        return "Windows"
    if system == "Darwin":
        return "macOS"
    if system == "Linux":
        try:
            release = platform.freedesktop_os_release()
        except OSError:
            return "Linux"
        return release.get("NAME") or "Linux"
    return system or "Unknown"
