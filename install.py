"""Copy the plugin into a Hermes home without touching settings or voice data."""

import argparse
import os
from pathlib import Path
import shutil


def default_home():
    if os.environ.get("HERMES_HOME"):
        return Path(os.environ["HERMES_HOME"])
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "hermes"
    return Path.home() / ".hermes"


def install(home):
    src = Path(__file__).resolve().parent
    dest = home.expanduser().resolve() / "plugins" / "llamacpp-tts"
    if src == dest:
        return dest
    files = [src / "__init__.py", src / "plugin.yaml", src / "desktop/plugin.js",
             src / "skills/llamacpp-tts/SKILL.md", src / "dashboard/manifest.json",
             *sorted((src / "dashboard").glob("*.py"))]
    for path in files:
        target = dest / path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=default_home(), help="Target Hermes home")
    path = install(parser.parse_args().home)
    print(f"Installed plugin and bundled skill in {path}")
    print("Enable for this profile: hermes plugins enable llamacpp-tts")
    print("Restart Hermes Desktop and enable llama.cpp TTS under Capabilities > Plugins.")
