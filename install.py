"""Install or check the complete plugin in a Hermes home."""

import argparse
import os
from pathlib import Path
import shutil


SOURCE = Path(__file__).resolve().parent
FILES = (
    "__init__.py",
    "plugin.yaml",
    "desktop/plugin.js",
    "skills/voice/SKILL.md",
    "skills/expressive-speech/SKILL.md",
    "dashboard/manifest.json",
    "dashboard/plugin_api.py",
    "dashboard/tts_agent.py",
    "dashboard/tts_common.py",
    "dashboard/tts_models.py",
    "dashboard/tts_status.py",
    "dashboard/tts_settings.py",
    "dashboard/tts_voices.py",
    "dashboard/tts_cloud.py",
    "dashboard/tts_preview.py",
)


def default_home():
    if os.environ.get("HERMES_HOME"):
        return Path(os.environ["HERMES_HOME"])
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            return Path(os.environ["LOCALAPPDATA"]) / "hermes"
        return Path.home() / ".hermes"
    return Path(get_hermes_home())


def target(home):
    return home.expanduser().resolve() / "plugins" / "llamacpp-tts"


def check(home):
    """Compare required installed files against this extracted release."""
    dest = target(home)
    problems = []
    for name in FILES:
        src, installed = SOURCE / name, dest / name
        if not src.is_file():
            problems.append(f"Missing source: {name}")
        elif not installed.is_file():
            problems.append(f"Missing installed file: {name}")
        elif src.read_bytes() != installed.read_bytes():
            problems.append(f"Installed file differs: {name}")
    return problems


def install(home):
    dest = target(home)
    missing = [name for name in FILES if not (SOURCE / name).is_file()]
    if missing:
        raise FileNotFoundError("Incomplete source package: " + ", ".join(missing))
    if SOURCE != dest:
        for name in FILES:
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SOURCE / name, path)
    problems = check(home)
    if problems:
        raise RuntimeError("; ".join(problems))
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=default_home(), help="Target Hermes home")
    parser.add_argument("--check", action="store_true", help="Compare installed files without changing them")
    args = parser.parse_args()
    if args.check:
        problems = check(args.home)
        print(f"Checking {target(args.home)}")
        if problems:
            parser.exit(1, "\n".join(problems) + "\n")
        print("Installed files match this release. Restart Hermes to load the code.")
    else:
        path = install(args.home)
        print(f"Installed and verified plugin files in {path}")
    print("Enable for this profile: hermes plugins enable llamacpp-tts")
    print("Restart Hermes Agent/gateway and Desktop. Check llamacpp_tts in hermes tools.")
