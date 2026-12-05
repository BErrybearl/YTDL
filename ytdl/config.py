"""本地 TOML 配置的读取、校验与原子更新。"""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
import tomllib
from urllib.parse import urlsplit

from .contracts import AppConfig, CookieMode, MAX_CONCURRENCY, MIN_CONCURRENCY, get_state_dir


_LOCK = RLock()
_CHOICES = {
    "cookie_mode": tuple(mode.value for mode in CookieMode),
    "theme": ("system", "light", "dark"),
    "youtube_client": ("default", "android_vr", "tv", "ios", "mweb", "web_safari", "web_embedded"),
}


def validate_proxy_url(url: str) -> str:
    if not isinstance(url, str):
        raise ValueError("代理地址必须是字符串")
    url = url.strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port  # 访问端口时标准库才会校验其范围。
    except ValueError as exc:
        raise ValueError("代理主机或端口无效") from exc
    if parts.scheme not in ("http", "https", "socks5", "socks5h"):
        raise ValueError("代理协议仅支持 http、https、socks5 或 socks5h")
    if not host or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError("代理地址缺少主机或含有无效字符")
    return url


def _normalize(data: dict, *, reading: bool) -> AppConfig:
    values = AppConfig().to_dict()
    for key, default in values.items():
        if key not in data:
            continue
        value = data[key]
        if type(value) is not type(default) and not (
            isinstance(value, str) and isinstance(default, str)
        ):
            if reading:
                continue
            raise ValueError(f"配置项 {key} 的类型无效")
        if key == "concurrency":
            value = max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, value))
        elif key in _CHOICES:
            value = value.strip().lower()
            if value not in _CHOICES[key]:
                if reading:
                    continue
                raise ValueError(f"配置项 {key} 仅支持 {', '.join(_CHOICES[key])}")
        elif key == "proxy":
            value = validate_proxy_url(value)
        values[key] = value
    return AppConfig(**values)


def load_config(state_dir: Path | None = None) -> AppConfig:
    path = (state_dir or get_state_dir()) / "config.toml"
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except FileNotFoundError:
        return AppConfig()
    return _normalize(data, reading=True)


def _toml_value(value: str | bool | int) -> str:
    if isinstance(value, str):
        # JSON 的基本字符串转义适用于 TOML，另需转义 DEL。
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def save_config(cfg: AppConfig, state_dir: Path | None = None) -> AppConfig:
    cfg = _normalize(cfg.to_dict(), reading=False)
    directory = state_dir or get_state_dir()
    content = "".join(f"{k} = {_toml_value(v)}\n" for k, v in cfg.to_dict().items())
    with _LOCK:
        directory.mkdir(parents=True, exist_ok=True)
        temp = NamedTemporaryFile(mode="w", dir=directory, encoding="utf-8",
                                  newline="\n", delete=False)
        try:
            with temp:
                temp.write(content)
            os.replace(temp.name, directory / "config.toml")
        finally:
            Path(temp.name).unlink(missing_ok=True)
    return cfg


def update_config(patch: dict, state_dir: Path | None = None) -> AppConfig:
    if not isinstance(patch, dict):
        raise ValueError("配置更新必须是对象")
    directory = state_dir or get_state_dir()
    # 同一服务内的并发局部更新须覆盖完整的读、改、写过程。
    with _LOCK:
        values = load_config(directory).to_dict()
        for key in patch:
            if key not in values:
                raise ValueError(f"未知配置项 {key}")
        return save_config(_normalize(values | patch, reading=False), directory)
