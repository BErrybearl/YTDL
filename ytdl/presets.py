"""下载预设与输出文件名预览。"""

from __future__ import annotations

from copy import deepcopy
from pathlib import PureWindowsPath
import re
from typing import TYPE_CHECKING
from uuid import uuid4

from .contracts import DownloadOptions, Preset

if TYPE_CHECKING:
    from .db import Database


def _builtin(key: str, name: str, description: str, **options) -> Preset:
    return Preset(key, name, description, True, DownloadOptions(preset_id=key, **options))


BUILTIN_PRESETS: list[Preset] = [
    _builtin("video_1080p_mp4", "1080p MP4（推荐）", "嵌入中英字幕、封面与章节。",
             subtitles=True, embed_subtitles=True),
    _builtin("video_4k_mkv", "4K 最佳画质 MKV", "最高 2160p，保留字幕与章节。",
             container="mkv", max_height=2160, subtitles=True, embed_subtitles=True),
    _builtin("video_720p_fast", "720p 轻量 MP4", "最高 720p，优先下载已合成的 MP4。",
             max_height=720, format_expr="b[height<=720][ext=mp4]/bv[height<=720]+ba/b[height<=720]",
             embed_thumbnail=False, embed_metadata=False, embed_chapters=False),
    _builtin("audio_mp3_320", "MP3 320k", "导出 320 kbps 音频，嵌入封面与元数据。",
             mode="audio", audio_quality="320K"),
    _builtin("audio_podcast_m4a", "播客 M4A", "兼容常用播放器，保留播客章节。",
             mode="audio", audio_format="m4a"),
    _builtin("audio_lossless_flac", "无损音频 FLAC", "使用 FLAC 无损编码保存源音频。",
             mode="audio", audio_format="flac"),
]
_BUILTIN_IDS = {preset.id for preset in BUILTIN_PRESETS}


def get_all_presets(db: Database) -> list[Preset]:
    custom = [p for p in db.list_presets() if p.id not in _BUILTIN_IDS]
    return deepcopy(BUILTIN_PRESETS) + custom


def get_preset_by_id(db: Database, preset_id: str) -> Preset | None:
    for preset in BUILTIN_PRESETS:
        if preset.id == preset_id:
            return deepcopy(preset)
    return next((p for p in db.list_presets() if p.id == preset_id), None)


def save_custom_preset(db: Database, payload: dict) -> Preset:
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("预设名称不能为空")
    key = payload.get("id")
    if key is not None and not isinstance(key, str):
        raise ValueError("预设 ID 必须为文本")
    key = (key or "").strip() or uuid4().hex
    if key in _BUILTIN_IDS:
        raise ValueError("不能覆盖内置预设")
    options = payload.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("下载选项必须为对象")
    preset = Preset.from_dict({**payload, "id": key, "name": name.strip(), "builtin": False})
    preset.options.preset_id = key
    if preset.options.output_template is not None:
        valid, message = validate_output_template(preset.options.output_template)
        if not valid:
            raise ValueError(message)
    return db.upsert_preset(preset)


def remove_custom_preset(db: Database, preset_id: str) -> bool:
    if preset_id in _BUILTIN_IDS:
        raise ValueError("不能删除内置预设")
    return db.delete_preset(preset_id)


_SAMPLE = {
    "title": "山间的一天", "id": "demo123", "ext": "mp4", "uploader": "旅行手记",
    "channel": "旅行频道", "upload_date": "20250118", "playlist": "山川纪行",
    "playlist_title": "山川纪行", "playlist_index": 1, "autonumber": 1,
    "duration": 360, "height": 1080, "width": 1920, "resolution": "1920x1080",
}
# 限制格式宽度，避免预览因异常宽度生成过大的字符串。
_TOKEN = re.compile(r"%%|%\((\w+)\)(0?\d{0,2}[sd])")


def validate_output_template(template: str) -> tuple[bool, str]:
    if not isinstance(template, str) or not template.strip():
        return False, "输出模板不能为空"
    path = PureWindowsPath(template)
    if path.anchor or ".." in path.parts:
        return False, "输出模板必须使用相对路径，且不能包含上级目录"
    if "%" in _TOKEN.sub("", template):
        return False, "占位符格式错误"
    for token in _TOKEN.finditer(template):
        if token.group(1):
            return True, ""
    return False, "输出模板至少需要一个合法占位符"


def preview_filename(template: str, sample: dict | None = None) -> str:
    valid, message = validate_output_template(template)
    if not valid:
        raise ValueError(message)
    values = {**_SAMPLE, **(sample or {})}

    def render(match: re.Match) -> str:
        field, fmt = match.groups()
        if field is None:
            return "%"
        value = values.get(field, "NA")
        if fmt.endswith("d"):
            try:
                value = int(value)
            except (ValueError, TypeError, OverflowError):
                return "NA"
        return ("%" + fmt) % value

    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", _TOKEN.sub(render, template)).rstrip(" .")
    if re.match(r"^(?:CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]) *(?:\.|$)", name, re.I):
        name = "_" + name
    return name or "_"
