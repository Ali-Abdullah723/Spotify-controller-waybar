#!/usr/bin/env python3
"""Install or remove the Spotify controls for Waybar.

    ./install.py                 install
    ./install.py --uninstall     remove

Needs only the Python standard library. Edits are additive and marked, so
uninstalling removes exactly what was added.
"""

import argparse
import glob
import json
import os
import re
import shutil
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
GROUP = "group/spotify"
SIDES = ("left", "center", "right")
BACKUP_SUFFIX = ".spotify-controls.bak"
PROC = Path("/proc")
SYSTEM_DIR = Path("/etc/xdg/waybar")

JSON_BEGIN = "/* >>> spotify-controls >>> */"
JSON_END = "/* <<< spotify-controls <<< */"
CSS_BEGIN = JSON_BEGIN
CSS_END = JSON_END
LIST_ENTRY = f'/* spotify-controls */ "{GROUP}"'

TOKEN = re.compile(
    r'(?P<comment>//[^\n]*|/\*.*?\*/)|(?P<string>"(?:\\.|[^"\\])*")|(?P<punct>[{}\[\],:])',
    re.S,
)


class InstallError(Exception):
    pass


# --- Reading and editing the config (JSON with comments) --------------------

def tokens(text):
    """Yield (text, start, end) for strings and punctuation, skipping comments."""
    for m in TOKEN.finditer(text):
        if m.lastgroup != "comment":
            yield m.group(), m.start(), m.end()


def parse(text):
    """Parse JSON the way Waybar does: comments, trailing commas and \\x escapes are fine."""
    def clean(m):
        if m.lastgroup == "comment":
            return " "
        return re.sub(r"\\(x|.)", lambda e: r"\u00" if e[1] == "x" else e[0], m.group(), flags=re.S)

    text = TOKEN.sub(clean, text)
    text = re.sub(r'(?P<string>"(?:\\.|[^"\\])*")|,\s*(?P<close>[}\]])',
                  lambda m: m["string"] or m["close"], text)
    # strict=False: Waybar accepts raw control characters in strings
    return json.loads(text, strict=False)


def parse_bars(text, path):
    """Return the bars in a config: one object, or a list of them."""
    try:
        config = parse(text)
    except ValueError as e:
        raise InstallError(f"could not parse {path}: {e}")
    bars = config if isinstance(config, list) else [config]
    if not bars or not all(isinstance(bar, dict) for bar in bars):
        raise InstallError(f"{path} is not a Waybar config")
    return bars


def scan_bars(text):
    """Locate each bar: [{"start": pos, "lists": {key: (pos, [(string, end), ...])}}, ...]"""
    toks = list(tokens(text))
    bar_depth = 1 if toks and toks[0][0] == "[" else 0
    bars, depth = [], 0
    for i, (tok, _, end) in enumerate(toks):
        if tok in "{[":
            if tok == "{" and depth == bar_depth:
                bars.append({"start": end, "lists": {}})
            depth += 1
        elif tok in "}]":
            depth -= 1
        elif (depth == bar_depth + 1 and tok.startswith('"')
              and [t[0] for t in toks[i + 1:i + 3]] == [":", "["]):
            items = []
            for item, _, item_end in toks[i + 3:]:
                if item == "]":
                    break
                if item.startswith('"'):
                    items.append((parse(item), item_end))
            bars[-1]["lists"][parse(tok)] = (toks[i + 2][2], items)
    return bars


def uses_group(text):
    """True if spotify is listed as a module, as opposed to only being defined."""
    toks = [t[0] for t in tokens(text)] + [""]
    return any(tok == f'"{GROUP}"' and after != ":" for tok, after in zip(toks, toks[1:]))


def add_to_config(text, index, key, path):
    """Add the modules to one bar of a config, and the group to its `key` list."""
    bars = parse_bars(text, path)
    bar = scan_bars(text)[index]
    snippet = (SRC / "spotify.jsonc").read_text(encoding="utf-8").strip("\n")
    names = []
    new = text
    if key in bar["lists"]:
        pos, items = bar["lists"][key]
        names = [name for name, _ in items]
        # Next to the taskbar when there is one, otherwise at the end of the list.
        at = names.index("wlr/taskbar") + 1 if "wlr/taskbar" in names else len(names)
        entry = LIST_ENTRY
        if items:
            pos, entry = items[at - 1][1], ", " + LIST_ENTRY
        names.insert(at, GROUP)
        new = text[:pos] + entry + text[pos:]
    else:
        names = [GROUP]
        snippet += f'\n  "{key}": [{LIST_ENTRY}],'
    start = bar["start"]
    new = f"{new[:start]}\n{JSON_BEGIN}\n{snippet}\n{JSON_END}{new[start:]}"

    # Never write a config that differs from the original in any other way.
    expected = list(bars)
    expected[index] = {**bars[index], **parse("{" + snippet + "}"), key: names}
    if key in bars[index] and key not in bar["lists"] or parse_bars(new, path) != expected:
        raise InstallError(f"could not edit {path} safely; nothing was changed. "
                           'See "Manual installation" in README.md.')
    return new


def remove_from_config(text, path):
    new = re.sub(rf"\n{re.escape(JSON_BEGIN)}\n.*?{re.escape(JSON_END)}", "", text, flags=re.S)
    new = re.sub(rf"(?:, )?{re.escape(LIST_ENTRY)}", "", new)
    if new != text:
        parse_bars(new, path)
    return new


# --- Editing the stylesheet -------------------------------------------------

def add_to_css(text):
    snippet = (SRC / "spotify.css").read_text(encoding="utf-8").strip("\n")
    return f"{text}\n{CSS_BEGIN}\n{snippet}\n{CSS_END}\n"


def remove_from_css(text):
    return re.sub(rf"\n{re.escape(CSS_BEGIN)}\n.*?{re.escape(CSS_END)}\n", "", text, flags=re.S)


# --- Finding files, by the same rules as Waybar -----------------------------

def user_dir():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "waybar"


def config_dirs():
    custom = os.environ.get("WAYBAR_CONFIG_DIR")
    dirs = [Path(custom)] if custom else []
    return dirs + [user_dir(), Path.home() / ".config/waybar", Path.home() / "waybar", SYSTEM_DIR]


def default_config():
    return next((d / name for d in config_dirs() for name in ("config", "config.jsonc")
                 if (d / name).is_file()), None)


def default_styles():
    """style.css plus the light and dark variants Waybar may pick instead."""
    styles = []
    for d in config_dirs():
        for name in ("style-light.css", "style-dark.css", "style.css"):
            if (d / name).is_file() and d / name not in styles:
                styles.append(d / name)
        if (d / "style.css").is_file():
            break
    return styles


def running_bars():
    """Return the distinct (config, style) pairs that running Waybars were started with."""
    found = []
    for proc in PROC.glob("[0-9]*"):
        try:
            if (proc.stat().st_uid != os.getuid()
                    or (proc / "comm").read_text().strip() not in ("waybar", ".waybar-wrapped")):
                continue
            argv = (proc / "cmdline").read_bytes().decode(errors="surrogateescape").split("\0")
            cwd = Path(os.readlink(proc / "cwd"))
        except OSError:
            continue  # it exited, or is not ours to read
        pair = []
        for short, long in (("-c", "--config"), ("-s", "--style")):
            value = None
            for i, arg in enumerate(argv[:-1]):
                if arg in (short, long):
                    value = argv[i + 1]
                elif arg.startswith(long + "="):
                    value = arg.partition("=")[2]
            pair.append(cwd / value if value else None)
        if tuple(pair) not in found:
            found.append(tuple(pair))
    return found


def find_files(config, style):
    """Return (config, [styles]), filling in whatever was not given."""
    if not (config and style):
        bars = [bar for bar in running_bars()
                if not config or (bar[0] and bar[0].resolve() == config.resolve())]
        if len(bars) > 1:
            listing = "\n".join(f"  --config {c or default_config()} --style {s or 'style.css'}"
                                for c, s in bars)
            raise InstallError("several Waybars are running. Choose one by passing both "
                               f"--config and --style:\n{listing}")
        if bars:
            config, style = config or bars[0][0], style or bars[0][1]
    config = config or default_config()
    styles = [style] if style else default_styles()
    if not config or not styles:
        raise InstallError("no Waybar config and style.css found. "
                           "Pass them with --config and --style.")
    for path in (config, *styles):
        if not path.is_file():
            raise InstallError(f"{path} does not exist")
    return config, styles


def included_files(bar):
    """Return the files a bar includes directly."""
    names = bar.get("include", [])
    files = []
    for name in [names] if isinstance(names, str) else names:
        name = os.path.expanduser(os.path.expandvars(name))
        for base in (Path.cwd(), *config_dirs()):
            matches = [Path(p) for p in sorted(glob.glob(str(base / name))) if Path(p).is_file()]
            if matches:
                files += matches
                break
    return files


def config_tree(path, bar, seen=()):
    """Yield (path, bar) for a bar and everything it includes, in Waybar's order."""
    yield path, bar
    for file in included_files(bar):
        if file.resolve() not in seen:
            seen = (*seen, file.resolve())
            yield from config_tree(file, parse_bars(read(file), file)[0], seen)


def all_config_files(config):
    files = [config]
    for bar in parse_bars(read(config), config):
        files += [path for path, _ in config_tree(config, bar) if path not in files]
    return files


def bar_has_group(config, number):
    bars = parse_bars(read(config), config)
    if not 1 <= number <= len(bars):
        raise InstallError(f"--bar must be between 1 and {len(bars)} for {config}")
    return any(GROUP in (bar.get(f"modules-{side}") or [])
               for _, bar in config_tree(config, bars[number - 1]) for side in SIDES)


def choose_target(config, key, number):
    """Return (file, bar index) to edit. The list may live in an included file."""
    bars = parse_bars(read(config), config)
    for index in range(len(bars)) if number is None else [number - 1]:
        for path, bar in config_tree(config, bars[index]):
            if key in bar:
                return path, index if path == config else 0
    return config, (number or 1) - 1  # no such list yet: create it


# --- Reading and writing files ----------------------------------------------

def read(path):
    # newline="" keeps the file's own line endings
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def write_all(changes):
    """Write {path: text}, backing up existing files. Returns the paths written."""
    planned = {}
    for path, text in changes.items():
        # Waybar's system-wide defaults are copied to the user's folder, not edited.
        dest = user_dir() / path.name if path.parent == SYSTEM_DIR else path
        planned[dest] = text
        if dest.exists() and not os.access(dest, os.W_OK):
            raise InstallError(f"{dest} is read-only; nothing was changed. If a tool such as "
                               'Home Manager generates it, see "Manual installation" in README.md.')
    for dest, text in planned.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.copyfile(dest, f"{dest}{BACKUP_SUFFIX}")
        # Writing in place keeps permissions and follows symlinked dotfiles.
        with open(dest, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    return list(planned)


def check_dependencies():
    packages = {"waybar": "waybar", "playerctl": "playerctl", "setpriv": "util-linux"}
    missing = [pkg for cmd, pkg in packages.items() if not shutil.which(cmd)]
    if missing:
        raise InstallError("please install these packages first: " + ", ".join(missing))


# --- Commands ---------------------------------------------------------------

def install(config, styles, side, number):
    check_dependencies()
    changes = {}
    texts = [read(path) for path in all_config_files(config)]
    if number is None:
        present = any(uses_group(text) for text in texts)
    else:
        present = bar_has_group(config, number)
    if not present:
        key = f"modules-{side}"
        target, index = choose_target(config, key, number)
        changes[target] = add_to_config(read(target), index, key, target)
    elif not any(LIST_ENTRY in text for text in texts):
        print(f"The controls were already added by hand to {config}; nothing was changed.")
        return []
    # Also restores the styling if, say, a theme change replaced the stylesheet.
    for style in styles:
        css = read(style)
        if CSS_BEGIN not in css:
            changes[style] = add_to_css(css)
    return write_all(changes)


def uninstall(config, styles):
    changes = {}
    for path in all_config_files(config):
        changes[path] = remove_from_config(read(path), path)
    for style in styles:
        changes[style] = remove_from_css(read(style))
    return write_all({path: text for path, text in changes.items() if text != read(path)})


def main(argv=None):
    parser = argparse.ArgumentParser(description="Spotify controls for Waybar")
    parser.add_argument("--uninstall", action="store_true", help="remove the controls")
    parser.add_argument("--side", choices=SIDES, default="left",
                        help="which part of the bar to use (default: left)")
    parser.add_argument("--bar", type=int, metavar="N",
                        help="which bar to use, if the config defines several (1 is the first)")
    parser.add_argument("--config", type=Path, help="Waybar config file (default: auto-detect)")
    parser.add_argument("--style", type=Path, help="Waybar stylesheet (default: auto-detect)")
    args = parser.parse_args(argv)
    try:
        config, styles = find_files(args.config, args.style)
        print("Using", *(f"  {path}" for path in (config, *styles)), sep="\n")
        if args.uninstall:
            written = uninstall(config, styles)
        else:
            written = install(config, styles, args.side, args.bar)
    except (InstallError, OSError, UnicodeDecodeError) as e:
        sys.exit(f"Error: {e}")
    if not written:
        print("Nothing to change.")
        return
    print("Removed from" if args.uninstall else "Installed. Updated",
          *(f"  {path}" for path in written), sep="\n")
    print(f"Backups end in {BACKUP_SUFFIX}\n\nReload Waybar to apply it:\n  pkill -USR2 -x waybar")


if __name__ == "__main__":
    main()
