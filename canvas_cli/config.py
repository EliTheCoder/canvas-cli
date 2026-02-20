from __future__ import annotations

import json
import os
from pathlib import Path

import typer
from rich.console import Console

from .models import CanvasConfig


def config_file() -> Path:
    config_root = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_root) if config_root else Path.home() / ".config"
    return base / "canvas-cli" / "config.json"


def load_config() -> CanvasConfig | None:
    path = config_file()
    if not path.exists():
        return None

    data = json.loads(path.read_text())
    token = data.get("token") or data.get("access_token")
    base_url = data.get("base_url")
    if not token or not base_url:
        return None

    return CanvasConfig(
        base_url=base_url,
        token=token,
        display_name=data.get("display_name"),
        host=data.get("host"),
        ignored_assignments=set(data.get("ignored_assignments", [])),
        last_ls_rows=data.get("last_ls_rows", {}),
    )


def save_config(config: CanvasConfig) -> None:
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "base_url": config.base_url,
                "token": config.token,
                "display_name": config.display_name,
                "host": config.host,
                "ignored_assignments": sorted(config.ignored_assignments),
                "last_ls_rows": config.last_ls_rows,
            },
            indent=2,
        )
    )


def require_config(console: Console) -> CanvasConfig:
    config = load_config()
    if config is None:
        console.print("Not logged in. Run [bold]canvas login[/bold] first.", style="red")
        raise typer.Exit(code=1)
    return config
