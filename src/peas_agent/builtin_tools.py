"""每個 agent 自己的內建工具。

`peas-agent-tools` 把專案根、workspace、網路和生圖的設定放在整個程式共用的變數。這裡替每個 agent
記住它自己的設定，並在它的工具執行時才套用。需要不同設定的工具會互相等待；其他的可以同時執行。
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from peas_agent_tools import (
    ToolSettings,
    VisionAnalyzer,
    configure,
    configure_image,
    configure_web,
    get_builtin_tools,
    get_settings,
)
from peas_agent_tools import config as _paths_module
from peas_agent_tools import tools_config as _tools_config_module
from peas_agent_tools import vcr_image as _image_module
from peas_agent_tools import web as _web_module

_PATH_SETTINGS = ("project_root", "workspace", "package_dir")
_ALL_SETTINGS = (*_PATH_SETTINGS, "web", "image")

# 每個工具執行時會讀的共用設定。exec 和 read_image 不在這裡等：它們可能跑很久，
# 所以改成把專案根和逾時直接寫進參數（見 _pin_arguments）。
_SETTINGS_USED: dict[str, tuple[str, ...]] = {
    "read_file": _PATH_SETTINGS,
    "write_file": _PATH_SETTINGS,
    "edit_file": _PATH_SETTINGS,
    "list_dir": _PATH_SETTINGS,
    "exec": (),
    "read_image": (),
    "generate_image": ("project_root", "image"),
    "web_search": ("web",),
    "web_fetch": ("web",),
}

# 套件裡共用的變數。套件沒有公開的方法可以讀回或還原它們。
_SHARED_VARIABLES = (
    (_paths_module, "_EXPLICIT_SETTINGS"),
    (_web_module, "_WEB_SETTINGS"),
    (_image_module, "_IMAGE_SETTINGS"),
    (_tools_config_module, "_CONFIG_APPLIED"),
    (_tools_config_module, "_EXPLICIT_CONFIGURE"),
)


# True：正在執行宿主的 agent 的工具，所以套件看不到環境變數。
_environment_hidden: ContextVar[bool] = ContextVar("environment_hidden", default=False)


class _ToolEnvironment(Mapping[str, str]):
    """網頁和生圖工具看到的環境變數。`os.environ` 本身不變，所以別的 agent 不受影響。"""

    @staticmethod
    def _visible() -> Mapping[str, str]:
        return {} if _environment_hidden.get() else os.environ

    def __getitem__(self, name: str) -> str:
        return self._visible()[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._visible())

    def __len__(self) -> int:
        return len(self._visible())


# 這兩個模組只用 os 讀環境變數裡的金鑰、位址和模型；套件沒有別的方法可以關掉它。
for _module in (_web_module, _image_module):
    _module.os = SimpleNamespace(environ=_ToolEnvironment())


def _save_shared() -> list[Any]:
    return [getattr(module, name) for module, name in _SHARED_VARIABLES]


def _restore_shared(saved: list[Any]) -> None:
    for (module, name), value in zip(_SHARED_VARIABLES, saved, strict=True):
        setattr(module, name, value)


class _SharedSettings:
    """讓需要相同設定的工具同時執行，需要不同設定的工具互相等待。"""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._active: list[dict[str, Any]] = []
        self._before: list[Any] = []

    @contextmanager
    def use(self, needed: dict[str, Any]) -> Iterator[None]:
        with self._changed:
            self._changed.wait_for(
                lambda: all(
                    active[name] == needed[name]
                    for active in self._active
                    for name in active.keys() & needed.keys()
                )
            )
            if not self._active:
                self._before = _save_shared()
            self._apply(needed)
            self._active.append(needed)
        try:
            yield
        finally:
            with self._changed:
                self._active = [a for a in self._active if a is not needed]
                if not self._active:
                    _restore_shared(self._before)
                self._changed.notify_all()

    @contextmanager
    def alone(self) -> Iterator[None]:
        """沒有工具正在使用共用設定時才執行；執行中也不讓工具開始使用。"""
        with self._changed:
            self._changed.wait_for(lambda: not self._active)
            yield

    @staticmethod
    def _apply(needed: dict[str, Any]) -> None:
        paths = {name: needed[name] for name in _PATH_SETTINGS if name in needed}
        if paths:
            configure(replace(get_settings(), **paths))
        if "web" in needed:
            _web_module._WEB_SETTINGS = needed["web"]
        if "image" in needed:
            _image_module._IMAGE_SETTINGS = needed["image"]


_shared = _SharedSettings()


class BuiltinTools:
    """一個 agent 的內建工具，以及它們執行時要用的設定。"""

    def __init__(
        self, tools: list[Any], settings: ToolSettings, web: Any, image: Any, *, from_host: bool
    ) -> None:
        self.tools = tools
        self._from_host = from_host
        self._settings = settings
        self._values = {
            **{name: getattr(settings, name) for name in _PATH_SETTINGS},
            "web": web,
            "image": image,
        }

    def __contains__(self, tool: Any) -> bool:
        return any(tool is own for own in self.tools)

    def invoke(self, tool: Any, args: dict[str, Any]) -> str:
        """用這個 agent 的設定執行 `tool`。"""
        args, relabel = self._pin_arguments(tool.name, args)
        used = _SETTINGS_USED.get(tool.name, _ALL_SETTINGS)
        token = _environment_hidden.set(self._from_host)
        try:
            with _shared.use({name: self._values[name] for name in used}):
                return relabel(str(tool.invoke(args)))
        finally:
            _environment_hidden.reset(token)

    def _pin_arguments(
        self, name: str, args: dict[str, Any]
    ) -> tuple[dict[str, Any], Callable[[str], str]]:
        """把相對路徑和預設逾時換成這個 agent 的值；回傳的函式把訊息裡的路徑換回原樣。"""
        pinned = dict(args)
        path_name = {"exec": "cwd", "read_image": "path"}.get(name)
        if path_name is None:
            return pinned, lambda output: output
        if name == "exec" and pinned.get("timeout") is None:
            pinned["timeout"] = self._settings.exec_default_timeout
        given = pinned.get(path_name)
        if name == "exec" and not given:
            pinned["cwd"] = str(self._settings.project_root)
            return pinned, lambda output: output
        if not isinstance(given, str):
            return pinned, lambda output: output
        full = str(resolve_under(self._settings.project_root, given))
        pinned[path_name] = full

        def relabel(output: str) -> str:
            if output.startswith(("Error", "[read_image:")):
                return output.replace(full, given, 1)
            return output

        return pinned, relabel


def resolve_under(project_root: Path, path: str) -> Path:
    """絕對路徑直接用；相對路徑以 `project_root` 為基準。"""
    raw = Path(path)
    return (raw if raw.is_absolute() else project_root / raw).expanduser().resolve()


def build_builtin_tools(
    *,
    config: dict[str, Any],
    settings: ToolSettings,
    names: Sequence[str] | None,
    vision_analyzer: VisionAnalyzer,
    from_host: bool,
) -> BuiltinTools:
    """建立一個 agent 的內建工具。`names` 是 None 時用預設的全部工具。

    `from_host` 表示 `config` 由宿主交付：不讀 `peas-tools.json`，不用環境變數的金鑰，
    也不留下共用設定。
    """
    include = None if names is None else list(dict.fromkeys(names))
    with _shared.alone():
        saved = _save_shared()
        done = False
        try:
            configure(settings)
            configure_web(config)
            if from_host:
                configure_image(config)
                # 套件第一次使用時會讀專案根的 peas-tools.json；宿主的設定不要被它蓋掉。
                _tools_config_module._CONFIG_APPLIED = True
            tools = get_builtin_tools(include=include, vision_analyzer=vision_analyzer)
            if from_host:
                tools = _check_host_keys(tools, listed=include is not None)
            built = BuiltinTools(
                tools,
                get_settings(),
                _web_module._WEB_SETTINGS,
                _image_module._IMAGE_SETTINGS,
                from_host=from_host,
            )
            done = True
            return built
        finally:
            if from_host or not done:
                _restore_shared(saved)


def _check_host_keys(tools: list[Any], *, listed: bool) -> list[Any]:
    """套件在沒有金鑰時會改用環境變數。宿主沒有交付時，不要走到那一步。"""
    names = {tool.name for tool in tools}
    if "generate_image" in names and not _image_module._IMAGE_SETTINGS.api_key.strip():
        if listed:
            raise RuntimeError("宿主沒有交付 generate_image 的金鑰（tools.image.apiKey）。")
        tools = [tool for tool in tools if tool.name != "generate_image"]
    search = _web_module._WEB_SETTINGS.search
    if (
        "web_search" in names
        and search.provider.strip().lower() in {"brave", "tavily"}
        and not search.api_key.strip()
    ):
        raise RuntimeError("宿主沒有交付 web_search 的金鑰（tools.web.search.apiKey）。")
    return tools
