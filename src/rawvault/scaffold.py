"""Create a disabled feed declaration and its independently loaded adapter."""

import pathlib

import rawvault.config


def new_feed(
    root: pathlib.Path,
    feed_id: str,
    pattern: rawvault.config.FeedPattern = "direct_file",
) -> tuple[pathlib.Path, pathlib.Path]:
    """Create missing feed files without overwriting an existing adapter."""
    if not rawvault.config.FEED_ID_PATTERN.fullmatch(feed_id):
        raise rawvault.config.ConfigError("Invalid feed ID")
    config_dir = root / "config/feeds"
    code_dir = root / "src/rawvault/feeds"
    config_path = config_dir / f"{feed_id}.yaml"
    code_path = code_dir / f"{feed_id}.py"
    config_template = config_dir / "_template.yaml"
    code_template = code_dir / "_template.py"
    if config_path.exists() or code_path.exists():
        raise FileExistsError(f"An adapter or declaration exists for {feed_id}")
    yaml_text = (
        config_template.read_text(encoding="utf-8")
        .replace("feed_id: sample_feed", f"feed_id: {feed_id}", 1)
        .replace("pattern: direct_file", f"pattern: {pattern}", 1)
    )
    code_text = code_template.read_text(encoding="utf-8")
    created: list[pathlib.Path] = []
    try:
        for path, contents in (
            (code_path, code_text),
            (config_path, yaml_text),
        ):
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                created.append(path)
                stream.write(contents)
    except OSError:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    return config_path, code_path
