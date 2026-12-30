"""Web API 模块 — 灵犀 v2.2.0 配置面板后端

为插件自定义 Web 配置页面（pages/config/）提供 REST API 支持。

注册的路由（前缀：/astrbot_plugin_smart_wakeup/）：
- GET  /config                获取完整配置
- POST /config                保存完整配置
- GET  /config/schema         获取配置 schema（含默认值/类型/hint/分类）
- GET  /config/status         获取运行时状态（精力/心流/buffer/退让/统计）
- POST /config/reload         保存当前状态并提示重载
- GET  /config/presets        获取预设列表（内置 + 用户自定义）
- POST /config/preset/<name>  应用指定预设
- GET  /config/logs           获取最近 N 条日志
- POST /config/test_speak     触发测试发言（可选，依赖插件方法）
- POST /config/reset_state    重置指定群的状态

设计要点：
1. 路由前缀使用 PLUGIN_NAME 常量（与 metadata.yaml name 字段一致）
2. 所有 view_handler 为 async 函数，返回 Quart jsonify(...) Response
3. v1.9.0 配置源：plugin.config（AstrBotConfig 实例，框架管理）
4. 加载优先级：plugin.config > _conf_schema.json 默认值（回退用）
5. 错误处理：所有异常捕获并返回 JSON 错误响应，记录到 logger

依赖：
- quart（AstrBot 框架依赖）
- AstrBot Context.register_web_api（core/star/context.py L515）
"""

import os
import json
import time
import traceback
import inspect
from collections import deque
from typing import Any, Optional

from quart import jsonify, request

from astrbot.api import logger
from astrbot.api.star import StarTools

# ============================================================================
# 插件日志环形缓冲（v2.4.9 S4-2）
# 原实现探测 data/plugin.log 与 logs/plugin.log，但全插件无任何代码写这两个文件，
# 面板「日志」Tab 恒为空。
#
# v2.4.10 合规修复：原方案通过 Python logging.Handler 挂载到
# logging.getLogger() 捕获日志，被插件市场审查驳回（"logger 必须且只能
# 从 astrbot.api 导入，严禁使用标准 logging 模块"）。
# 现改为 proxy 代理模式：包装 astrbot.api 的 logger 对象，每条日志
# 同时写入环形缓冲并转发给真实 logger——全程零 import logging。
# ============================================================================

_LOG_RING: deque = deque(maxlen=500)
_proxied_modules: list = []


class _LogCaptureProxy:
    """包装 astrbot.api logger，日志同时写入环形缓冲供面板展示。

    不使用 logging 模块的任何类/函数，仅通过 __getattr__ 代理转发。
    """

    def __init__(self, real_logger):
        object.__setattr__(self, "_real", real_logger)

    def _capture(self, level: str, msg, *args, **kwargs):
        try:
            ts = time.strftime("%H:%M:%S")
            text = str(msg)
            if args:
                text = text % args if len(args) == 1 and isinstance(args[0], dict) else text
            _LOG_RING.append(f"[{ts}] [{level.upper()}] {text}")
        except Exception:
            pass

    def info(self, msg, *args, **kwargs):
        self._capture("INFO", msg, *args)
        object.__getattribute__(self, "_real").info(msg, *args, **kwargs)

    def warning(self, msg, *args, **kwargs):
        self._capture("WARNING", msg, *args)
        object.__getattribute__(self, "_real").warning(msg, *args, **kwargs)

    def error(self, msg, *args, **kwargs):
        self._capture("ERROR", msg, *args)
        object.__getattribute__(self, "_real").error(msg, *args, **kwargs)

    def debug(self, msg, *args, **kwargs):
        self._capture("DEBUG", msg, *args)
        object.__getattribute__(self, "_real").debug(msg, *args, **kwargs)

    def critical(self, msg, *args, **kwargs):
        self._capture("CRITICAL", msg, *args)
        object.__getattribute__(self, "_real").critical(msg, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_real"), name)


def install_log_capture(module_globals: dict):
    """将指定模块的 logger 替换为代理（捕获到环形缓冲）。

    Args:
        module_globals: 目标模块的 globals() 字典（如 main.py 的 globals()）
    """
    original = module_globals.get("logger")
    if original is None or isinstance(original, _LogCaptureProxy):
        return
    module_globals["logger"] = _LogCaptureProxy(original)
    _proxied_modules.append(module_globals)


def get_ring_logs(limit: int = 100):
    """读取环形缓冲内最近日志（时间正序）"""
    items = list(_LOG_RING)
    return items[-limit:] if limit and limit > 0 else items

# 插件名（与 metadata.yaml name 字段一致，用于路由前缀）
PLUGIN_NAME = "astrbot_plugin_smart_wakeup"

# 配置文件版本
CONFIG_VERSION = "2.4.11"


# ============================================================================
# Schema 与预设路径工具
# ============================================================================

def _get_schema_path(plugin_root: str) -> str:
    """获取 _conf_schema.json 路径"""
    return os.path.join(plugin_root, "_conf_schema.json")


def _get_user_presets_path() -> str:
    """获取用户自定义预设文件路径

    v2.0.1：迁移到 AstrBot 标准插件数据目录 data/plugin_data/<plugin_name>
    （插件市场合规要求；插件目录在市场更新时会被整体覆盖，用户数据不能放其中）。
    旧位置（插件目录 data/presets.json）由 _load_all_presets 做一次性只读回退。
    """
    return str(StarTools.get_data_dir(PLUGIN_NAME) / "presets.json")


def _schema_default(item):
    """Mirror AstrBot native recursive object defaults."""
    import copy
    typ = item.get("type")
    if typ == "object":
        return {key: _schema_default(child) for key, child in item.get("items", {}).items()}
    if typ in ("list", "template_list"):
        return copy.deepcopy(item.get("default") or [])
    return copy.deepcopy(item.get("default"))


def _extract_defaults_from_schema(plugin_root: str) -> dict:
    """从 _conf_schema.json 提取默认值

    Args:
        plugin_root: 插件根目录路径

    Returns:
        配置字典，结构为 {category_name: {item_name: default_value, ...}, ...}
    """
    schema_path = _get_schema_path(plugin_root)
    if not os.path.exists(schema_path):
        return {}

    try:
        with open(schema_path, "r", encoding="utf-8") as f:
            schema = json.load(f)
    except Exception as e:
        logger.warning(f"[smart_wakeup] 加载 _conf_schema.json 失败: {e}")
        return {}

    config = {}
    for category_name, category_def in schema.items():
        if not isinstance(category_def, dict):
            continue
        if category_def.get("type") != "object":
            continue
        items = category_def.get("items", {})
        if not isinstance(items, dict):
            continue
        category_config = {}
        for item_name, item_def in items.items():
            if not isinstance(item_def, dict):
                continue
            category_config[item_name] = _schema_default(item_def)
        config[category_name] = category_config
    return config


# ============================================================================
# 内置预设
# ============================================================================

BUILTIN_PRESETS = {
    "default": {
        "name": "默认配置",
        "description": "恢复到 schema 默认值，适用于通用场景",
        "config": None,  # None 表示使用 schema 默认值并保存到框架配置文件
    },
    "active_group": {
        "name": "活跃群配置",
        "description": "提高发言概率，降低冷却时间，适用于高活跃度群聊",
        "config": {
            "proactive_speak": {
                "proactive_enabled": True,
                "proactive_probability": 0.8,
                "proactive_cooldown": 1200,
                "proactive_daily_limit": 30,
            },
            "flow": {
                "flow_bystander_prob": 0.15,
                "flow_attentive_prob": 0.30,
                "flow_flow_prob": 0.50,
            },
            "energy": {
                "energy_decay_rate": 0.10,
                "energy_recovery_rate": 0.03,
            },
        },
    },
    "quiet_group": {
        "name": "安静群配置",
        "description": "降低发言概率，提高冷却时间，适用于低活跃度群聊",
        "config": {
            "proactive_speak": {
                "proactive_enabled": True,
                "proactive_probability": 0.4,
                "proactive_cooldown": 3600,
                "proactive_daily_limit": 10,
            },
            "flow": {
                "flow_bystander_prob": 0.05,
                "flow_attentive_prob": 0.15,
                "flow_flow_prob": 0.30,
            },
            "energy": {
                "energy_decay_rate": 0.20,
                "energy_recovery_rate": 0.01,
            },
        },
    },
}


def _load_all_presets(plugin_root: str) -> dict:
    """加载所有预设（内置 + 用户自定义）

    Args:
        plugin_root: 插件根目录路径

    Returns:
        预设字典 {preset_id: {name, description, config}, ...}
    """
    presets = dict(BUILTIN_PRESETS)
    user_presets_path = _get_user_presets_path()
    if not os.path.exists(user_presets_path):
        # v2.0.1 迁移：旧位置（插件目录 data/presets.json）一次性只读回退
        legacy_path = os.path.join(plugin_root, "data", "presets.json")
        if os.path.exists(legacy_path):
            user_presets_path = legacy_path
    if os.path.exists(user_presets_path):
        try:
            with open(user_presets_path, "r", encoding="utf-8") as f:
                presets.update(json.load(f))
        except Exception as e:
            logger.warning(f"[smart_wakeup] 加载用户预设失败: {e}")
    return presets


# ============================================================================
# 配置验证工具（v1.9.7 新增 M4）
# ============================================================================

def _validate_config_against_schema(plugin_root: str, config: dict) -> list:
    """基于 _conf_schema.json 验证配置项类型

    v1.9.7 新增 M4：POST /config 保存前验证配置项类型，
    防止前端传入错误类型的值（如 string 传给 int 字段）导致插件运行异常。

    验证规则：
    - int/float: 必须是 number（int 或 float），不接受 bool（Python 中 bool 是 int 子类）
    - bool: 必须是 bool
    - string: 必须是 str
    - list/template_list/object: 不做类型检查（结构复杂，前端已控制）
    - 数值范围：int/float 类型检查 min/max（若 schema 中定义了 min/max）

    Args:
        plugin_root: 插件根目录路径
        config: 待验证的配置字典

    Returns:
        错误列表，空列表表示验证通过。每个错误格式：
        "category.key: 期望 <type>, 实际 <actual_type>"
    """
    errors = []
    schema_path = _get_schema_path(plugin_root)
    if not os.path.exists(schema_path):
        return errors  # schema 不存在时跳过验证

    try:
        with open(schema_path, "r", encoding="utf-8") as f:
            schema = json.load(f)
    except Exception:
        return errors  # schema 加载失败时跳过验证

    def check(item, value, path):
        typ = item.get("type")
        if value is None and item.get("default", ...) is None:
            return
        valid = True
        if typ == "bool":
            valid = isinstance(value, bool)
        elif typ == "int":
            valid = isinstance(value, int) and not isinstance(value, bool)
        elif typ == "float":
            import math
            valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        elif typ in ("string", "text"):
            valid = isinstance(value, str)
        elif typ in ("list", "template_list"):
            valid = isinstance(value, list)
        elif typ == "object":
            valid = isinstance(value, dict)
        if not valid:
            errors.append(f"{path}: 期望 {typ}，实际 {type(value).__name__}")
            return
        if typ in ("int", "float"):
            if "min" in item and value < item["min"]:
                errors.append(f"{path}: 小于最小值 {item['min']}")
            if "max" in item and value > item["max"]:
                errors.append(f"{path}: 大于最大值 {item['max']}")
        elif typ == "object":
            for key, child in item.get("items", {}).items():
                if key in value:
                    check(child, value[key], f"{path}.{key}")
        elif typ == "template_list":
            templates = item.get("templates", {})
            for index, row in enumerate(value):
                row_path = f"{path}[{index}]"
                if not isinstance(row, dict):
                    errors.append(f"{row_path}: 期望模板对象")
                    continue
                marker = row.get("__template_key")
                if (marker is None or marker == '') and len(templates) == 1:
                    template = next(iter(templates.values()))
                else:
                    template = templates.get(marker) if isinstance(marker, str) else None
                if template is None:
                    errors.append(f"{row_path}: 无效模板类型")
                    continue
                check({"type": "object", "items": template.get("items", {})}, row, row_path)

    for category, items in config.items():
        category_schema = schema.get(category)
        if isinstance(category_schema, dict) and category_schema.get("type") == "object":
            check(category_schema, items, category)

    return errors


# ============================================================================
# 路由注册主函数
# ============================================================================

def register_web_apis(plugin, context):
    """向 AstrBot 注册所有 Web API 路由

    在插件 __init__ 末尾调用此函数：
        from modules.web_api import register_web_apis
        register_web_apis(self, context)

    Args:
        plugin: LingxiPlugin 实例（self）
        context: AstrBot Context 对象
    """
    # 获取插件根目录路径（main.py 所在目录）
    plugin_root = os.path.dirname(os.path.abspath(inspect.getfile(type(plugin))))

    # v2.4.10 合规修复：将 main.py 与本模块的 logger 包装为代理，
    # 日志同时进入环形缓冲（面板日志 Tab 读取）——不使用标准 logging 模块
    import sys as _sys
    _plugin_module = _sys.modules.get(type(plugin).__module__)
    if _plugin_module:
        install_log_capture(vars(_plugin_module))
    install_log_capture(globals())

    prefix = f"/{PLUGIN_NAME}"

    # ===== 配置管理 =====

    async def get_config():
        """GET /config - 获取完整配置

        v1.9.0 修复：直接从 plugin.config（AstrBotConfig 实例）读取框架管理的配置，
        而非 full_config.json，确保与 AstrBot 默认面板配置完全一致。
        """
        try:
            config_data = {}
            for key, val in dict(plugin.config).items():
                if key.startswith("_"):
                    continue  # 跳过框架内部字段
                config_data[key] = val
            return jsonify({"ok": True, "data": config_data})
        except Exception as e:
            logger.error(f"[smart_wakeup] GET /config 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    async def post_config():
        """POST /config - 保存完整配置

        v1.9.0 修复：通过 plugin.config.save_config() 保存到框架配置文件
        （data/config/astrbot_plugin_smart_wakeup_config.json），
        而非 full_config.json，确保与 AstrBot 默认面板配置一致。
        """
        try:
            new_config = await request.get_json(force=True, silent=True)
            if new_config is None:
                # v2.4.10：请求体非法 JSON 时明确返回 400（原 silent=False 抛出的
                # BadRequest 会被通用 except 误报成 500 服务器错误）
                return jsonify({"ok": False, "error": "请求体不是合法的 JSON 对象"}), 400
            if not isinstance(new_config, dict):
                return jsonify({"ok": False, "error": "配置必须是 JSON 对象"}), 400

            # 过滤掉前端特有字段（如 _meta），只保留配置分类
            clean_config = {}
            for key, val in new_config.items():
                if key.startswith("_"):
                    continue
                clean_config[key] = val

            # v2.4.8 防呆（issue #2）：空配置保存无意义，且曾是静默故障放大器——
            # 前端参数错位期间，面板以空载荷保存并得到"已保存并热生效"假成功。
            # 显式拒绝并留日志，让此类前端回归立刻可见，不再静默吞掉。
            if not clean_config:
                logger.warning(
                    "[smart_wakeup] POST /config 收到空配置，已拒绝保存"
                    "（正常情况下前端总是提交完整配置；空载荷通常意味着前端传参丢失）"
                )
                return jsonify({"ok": False, "error": "配置内容为空，未执行保存"}), 400

            # v1.9.7 新增 M4：基于 schema 的配置类型验证
            # 防止前端传入错误类型的值（如 string 传给 int 字段）导致插件运行异常
            validation_errors = _validate_config_against_schema(plugin_root, clean_config)
            if validation_errors:
                logger.warning(f"[smart_wakeup] 配置验证失败: {validation_errors}")
                return jsonify({
                    "ok": False,
                    "error": "配置验证失败",
                    "details": validation_errors
                }), 400

            # v1.9.6 修正：深度合并（category 级），避免前端发送部分配置时同级字段丢失
            # 原问题：save_config(clean_config) 的 self.update() 是浅合并，
            # 嵌套字典（如 proactive_speak）被整体替换，同级字段丢失。
            # 修复：与 post_preset 一致，先读取当前配置，再按 category 合并。
            # v2.4.10 加固：① 深拷贝隔离——原实现共享 plugin.config 内层引用，
            # save_config 写盘失败时内存配置已被污染且不回滚；② 仅接受 schema
            # 已知分类的白名单过滤，未知分类/键不落盘（version 不可被覆写）
            import copy as _copy
            current_config = {}
            for key, val in dict(plugin.config).items():
                if key.startswith("_") or key == "version":
                    continue
                current_config[key] = _copy.deepcopy(val)

            _known_categories = None
            _schema = None
            try:
                _schema = json.load(open(_get_schema_path(plugin_root), encoding="utf-8"))
                _known_categories = set(k for k, v in _schema.items() if isinstance(v, dict))
            except Exception:
                _known_categories = set(current_config.keys())

            for category, items in clean_config.items():
                if category not in _known_categories:
                    logger.warning(f"[smart_wakeup] POST /config 拒绝未知分类: {category}")
                    continue
                if category not in current_config:
                    current_config[category] = {}
                if isinstance(items, dict) and isinstance(current_config[category], dict):
                    known_items = _schema.get(category, {}).get("items", {}) if isinstance(_schema, dict) else current_config[category]
                    current_config[category].update(_copy.deepcopy({
                        key: val for key, val in items.items() if key in known_items
                    }))
                else:
                    current_config[category] = items

            plugin.config.save_config(current_config)
            logger.info(f"[smart_wakeup] 配置已通过 Web API 保存到框架配置文件")
            # v2.0.2：保存成功后由后端统一触发热重载，确保 __init__ 缓存刷新
            reloaded, reload_error = await _trigger_reload()
            return _reload_response("配置已保存", reloaded, reload_error)
        except Exception as e:
            logger.error(f"[smart_wakeup] POST /config 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    async def get_schema():
        """GET /config/schema - 获取配置 schema

        v1.9.7 修复 M8：在 schema 数据中注入 version 字段，
        供前端 schemaVersion 计算属性读取（原仅在外层返回，前端无法获取）。
        """
        try:
            schema_path = _get_schema_path(plugin_root)
            if not os.path.exists(schema_path):
                return jsonify({"ok": False, "error": "schema 文件不存在"}), 404
            with open(schema_path, "r", encoding="utf-8") as f:
                schema = json.load(f)
            # v1.9.7：注入版本号到 schema 数据，前端 schema.value.version 可读取
            schema["version"] = CONFIG_VERSION
            return jsonify({
                "ok": True,
                "data": schema,
                "version": CONFIG_VERSION,
            })
        except Exception as e:
            logger.error(f"[smart_wakeup] GET /config/schema 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    async def get_status():
        """GET /config/status - 获取运行时状态"""
        try:
            status = _build_runtime_status(plugin)
            return jsonify({"ok": True, "data": status})
        except Exception as e:
            logger.error(f"[smart_wakeup] GET /config/status 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    async def _trigger_reload():
        """v2.0.2：保存配置后由后端统一触发框架级热重载

        背景：插件在 __init__ 中将全部配置缓存为实例属性，仅写配置文件/内存
        不会刷新缓存——必须重载插件才真正生效（AstrBot 原生面板保存后即
        reload）。旧版面板依赖前端追加调 /config/reload，失败仅 console.warn，
        造成"显示保存成功但行为未变"；预设链路更是完全不重载。
        现统一由 post_config / post_preset 保存成功后自行调用本函数。

        Returns:
            (reloaded, reload_error)：是否重载成功 / 失败原因
        """
        reloaded, reload_error = False, None
        try:
            star_manager = getattr(context, "_star_manager", None)
            if star_manager and hasattr(star_manager, "reload"):
                success, err_msg = await star_manager.reload(PLUGIN_NAME)
                reloaded = bool(success)
                if not success and err_msg:
                    reload_error = err_msg
                    logger.warning(f"[smart_wakeup] 框架热重载返回失败: {err_msg}")
                else:
                    logger.info("[smart_wakeup] 框架热重载成功")
            else:
                reload_error = "框架未暴露 _star_manager，无法自动重载"
                logger.warning(f"[smart_wakeup] {reload_error}")
        except Exception as e:
            reload_error = str(e)
            logger.warning(f"[smart_wakeup] 框架热重载异常: {e}")
        return reloaded, reload_error

    def _reload_response(base_message: str, reloaded: bool, reload_error):
        """v2.0.2：构造带重载状态的保存响应"""
        if reloaded:
            msg = base_message + "，已热重载生效"
        else:
            err = f"（{reload_error}）" if reload_error else ""
            msg = base_message + f"，但热重载失败{err}——请在 AstrBot 原生面板手动重载插件"
        return jsonify({
            "ok": True,
            "message": msg,
            "reloaded": reloaded,
            "reload_error": reload_error,
        })

    async def post_reload():
        """POST /config/reload - 保存状态并触发框架级热重载

        v1.9.0 修复：通过 context._star_manager.reload() 触发框架级热重载，
        确保配置变更立即生效（包括 __init__ 中缓存的配置）。
        v2.0.2 起常规保存流程已内置重载，本端点保留用于手动触发。
        """
        try:
            # 1. 调用插件的 _save_proactive_state 保存持久化状态
            if hasattr(plugin, "_save_proactive_state"):
                plugin._save_proactive_state()
                logger.info("[smart_wakeup] 状态已通过 Web API 保存")

            # 2. 触发框架级热重载
            reloaded, reload_error = await _trigger_reload()

            return jsonify({
                "ok": True,
                "message": "状态已保存" + ("，框架热重载已触发" if reloaded else "，请通过 AstrBot Dashboard 手动重载插件"),
                "reloaded": reloaded,
                "reload_error": reload_error,
            })
        except Exception as e:
            logger.error(f"[smart_wakeup] POST /config/reload 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    # ===== 预设管理 =====

    async def get_presets():
        """GET /config/presets - 获取预设列表"""
        try:
            presets = _load_all_presets(plugin_root)
            preset_list = [
                {
                    "id": pid,
                    "name": p.get("name", pid),
                    "description": p.get("description", ""),
                    "is_builtin": pid in BUILTIN_PRESETS,
                }
                for pid, p in presets.items()
            ]
            return jsonify({"ok": True, "data": preset_list})
        except Exception as e:
            logger.error(f"[smart_wakeup] GET /config/presets 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    async def post_preset(name):
        """POST /config/preset/<name> - 应用指定预设

        v1.9.0 修复：通过 plugin.config.save_config() 保存到框架配置文件。
        """
        try:
            presets = _load_all_presets(plugin_root)
            if name not in presets:
                return jsonify({"ok": False, "error": f"预设 '{name}' 不存在"}), 404

            preset = presets[name]
            preset_config = preset.get("config")

            if preset_config is None:
                # "default" 预设：从 _conf_schema.json 提取默认值并保存到框架配置
                default_config = _extract_defaults_from_schema(plugin_root)
                # v2.4.9（S4-4）：默认预设同样过校验——预设链路此前完全绕过
                # _validate_config_against_schema，用户 presets.json 可注入错误类型/越界值
                validation_errors = _validate_config_against_schema(plugin_root, default_config)
                if validation_errors:
                    return jsonify({"ok": False, "error": "默认值校验失败",
                                    "details": validation_errors[:10]}), 400
                plugin.config.save_config(default_config)
                logger.info(f"[smart_wakeup] 已应用预设 '{name}'（恢复默认值）")
                # v2.0.2：应用预设同样触发热重载（此前预设链路完全不重载，永不生效）
                reloaded, reload_error = await _trigger_reload()
                return _reload_response(f"已应用预设 '{name}'（恢复默认值）", reloaded, reload_error)

            # 应用预设配置（深度合并到当前配置）
            # v1.9.0 修复：从 plugin.config 读取当前配置，而非 full_config.json
            current_config = {}
            for key, val in dict(plugin.config).items():
                if key.startswith("_"):
                    continue
                current_config[key] = val

            for category, items in preset_config.items():
                if category not in current_config or current_config[category] is None:
                    # v2.4.10：目标侧为 None（历史配置遗留空值）时初始化空 dict，
                    # 避免 None.update 抛 AttributeError 变 500
                    current_config[category] = {}
                if isinstance(items, dict) and isinstance(current_config[category], dict):
                    current_config[category].update(items)

            # v2.4.9（S4-4）：合并结果过 schema 校验，非法类型/越界值拒绝应用
            validation_errors = _validate_config_against_schema(plugin_root, current_config)
            if validation_errors:
                return jsonify({"ok": False, "error": "预设包含非法配置值，已拒绝应用",
                                "details": validation_errors[:10]}), 400

            # v1.9.0 修复：保存到框架配置文件，而非 full_config.json
            plugin.config.save_config(current_config)
            logger.info(f"[smart_wakeup] 已应用预设 '{name}'")
            # v2.0.2：应用预设同样触发热重载（此前预设链路完全不重载，永不生效）
            reloaded, reload_error = await _trigger_reload()
            return _reload_response(f"已应用预设 '{name}'", reloaded, reload_error)
        except Exception as e:
            logger.error(f"[smart_wakeup] POST /config/preset/<name> 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    # ===== 日志查看 =====

    async def get_logs():
        """GET /config/logs - 获取最近 N 条日志

        Query params:
            limit: 返回行数（1-1000，默认 100）
            level: 日志级别过滤（DEBUG/INFO/WARNING/ERROR，可选）
        """
        try:
            limit_str = request.args.get("limit", "100")
            try:
                limit = max(1, min(1000, int(limit_str)))
            except ValueError:
                limit = 100

            level = request.args.get("level", "").upper()

            # v2.4.9（S4-2）：改读插件日志环形缓冲——原实现探测的两个日志文件
            # 全插件无任何写入者，恒返回"无插件日志文件"
            logs = get_ring_logs(limit=limit)

            # 按级别过滤（简单字符串匹配）
            if level:
                logs = [l for l in logs if f"[{level}]" in l.upper() or f" {level} " in l.upper()]

            return jsonify({
                "ok": True,
                "data": logs,
                "count": len(logs),
                "message": "" if logs else "暂无插件日志（运行后产生）",
            })
        except Exception as e:
            logger.error(f"[smart_wakeup] GET /config/logs 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    # ===== 测试发言 =====

    async def post_test_speak():
        """POST /config/test_speak - 触发测试发言

        Body:
            group_id: str  目标群 ID（必填）
            topic: str     话题（可选）
        """
        try:
            body = await request.get_json(force=True, silent=True) or {}
            group_id = body.get("group_id")
            topic = body.get("topic", "")

            if not group_id:
                return jsonify({"ok": False, "error": "group_id 必填"}), 400

            # 检查插件是否实现了测试发言接口
            if not hasattr(plugin, "_trigger_test_speak"):
                return jsonify({
                    "ok": False,
                    "error": "插件未实现 _trigger_test_speak 方法",
                }), 501

            result = await plugin._trigger_test_speak(str(group_id), topic)
            return jsonify({"ok": True, "data": result})
        except Exception as e:
            logger.error(f"[smart_wakeup] POST /config/test_speak 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    # ===== 状态重置 =====

    async def post_reset_state():
        """POST /config/reset_state - 重置指定群的状态

        Body:
            group_id: str      目标群 ID（必填）
            types: list[str]   重置类型（可选，默认 ["all"]）
                可选值：all/energy/flow/buffer/proactive
        """
        try:
            body = await request.get_json(force=True, silent=True) or {}
            group_id = body.get("group_id")
            reset_types = body.get("types", ["all"])

            if not group_id:
                return jsonify({"ok": False, "error": "group_id 必填"}), 400

            if not isinstance(reset_types, list):
                return jsonify({"ok": False, "error": "types 必须是列表"}), 400

            reset_result = _reset_group_state(plugin, str(group_id), reset_types)
            return jsonify({"ok": True, "data": reset_result})
        except Exception as e:
            logger.error(f"[smart_wakeup] POST /config/reset_state 失败: {e}\n{traceback.format_exc()}")
            return jsonify({"ok": False, "error": str(e)}), 500

    # ===== 注册所有路由 =====

    routes = [
        # 配置管理
        (f"{prefix}/config", get_config, ["GET"], "获取完整配置"),
        (f"{prefix}/config", post_config, ["POST"], "保存完整配置"),
        (f"{prefix}/config/schema", get_schema, ["GET"], "获取配置 schema"),
        (f"{prefix}/config/status", get_status, ["GET"], "获取运行时状态"),
        (f"{prefix}/config/reload", post_reload, ["POST"], "保存状态并提示重载"),
        # 预设管理
        (f"{prefix}/config/presets", get_presets, ["GET"], "获取预设列表"),
        (f"{prefix}/config/preset/<name>", post_preset, ["POST"], "应用指定预设"),
        # 日志与调试
        (f"{prefix}/config/logs", get_logs, ["GET"], "获取最近日志"),
        (f"{prefix}/config/test_speak", post_test_speak, ["POST"], "触发测试发言"),
        (f"{prefix}/config/reset_state", post_reset_state, ["POST"], "重置指定群状态"),
    ]

    for route, handler, methods, desc in routes:
        context.register_web_api(route, handler, methods, desc)
        logger.info(f"[smart_wakeup] 已注册 Web API: {','.join(methods)} {route} - {desc}")


# ============================================================================
# 辅助函数：构建运行时状态
# ============================================================================

def _build_runtime_status(plugin) -> dict:
    """构建运行时状态数据

    汇总插件内存中的所有运行时状态，供 GET /config/status 端点返回。

    Args:
        plugin: LingxiPlugin 实例

    Returns:
        状态字典，结构见 v1.9.0 规划文档 5.4 节
    """
    groups_status = {}

    # 收集所有 group_id（取各状态字典的并集）
    state_dict_names = [
        "_msg_buffer",
        "_energy_states",
        "_flow_states",
        "_proactive_response_tracker",
        "_proactive_daily_count",
        "_proactive_last_speak",
        "_proactive_states",
        "_proactive_retreat",
    ]
    all_group_ids = set()
    for state_name in state_dict_names:
        state = getattr(plugin, state_name, {})
        if isinstance(state, dict):
            all_group_ids.update(state.keys())

    today_str = time.strftime("%Y-%m-%d")

    for group_id in all_group_ids:
        # 精力值
        energy_state = plugin._energy_states.get(group_id) if hasattr(plugin, "_energy_states") else None
        energy_value = getattr(energy_state, "energy", 1.0) if energy_state else 1.0

        # 心流状态
        flow_state = plugin._flow_states.get(group_id) if hasattr(plugin, "_flow_states") else None
        flow_state_enum = getattr(flow_state, "state", None) if flow_state else None
        flow_state_name = getattr(flow_state_enum, "name", "UNKNOWN") if flow_state_enum else "UNKNOWN"
        engagement = getattr(flow_state, "engagement", 0.0) if flow_state else 0.0
        conversation_turns = getattr(flow_state, "conversation_turns", 0) if flow_state else 0

        # 消息缓冲区
        msg_buffer = plugin._msg_buffer.get(group_id, []) if hasattr(plugin, "_msg_buffer") else []
        buffer_count = len(msg_buffer) if hasattr(msg_buffer, "__len__") else 0
        buffer_recent = []
        if hasattr(msg_buffer, "__iter__"):
            for msg in list(msg_buffer)[-5:]:  # 最近 5 条
                if isinstance(msg, (list, tuple)) and len(msg) >= 2:
                    buffer_recent.append({
                        "sender": str(msg[0]) if msg[0] else "",
                        "text": str(msg[1])[:100] if msg[1] else "",
                        "timestamp": msg[2] if len(msg) > 2 else 0,
                    })

        # 退让状态
        response_tracker = {}
        if hasattr(plugin, "_proactive_response_tracker"):
            response_tracker = plugin._proactive_response_tracker.get(group_id, {})
        retreat = {}
        if hasattr(plugin, "_proactive_retreat"):
            retreat = plugin._proactive_retreat.get(group_id, {})

        # 今日发言次数
        daily_count_dict = {}
        if hasattr(plugin, "_proactive_daily_count"):
            daily_count_dict = plugin._proactive_daily_count.get(group_id, {})
        today_count = daily_count_dict.get(today_str, 0)

        # 上次发言时间
        last_speak_ts = 0.0
        if hasattr(plugin, "_proactive_last_speak"):
            last_speak_ts = plugin._proactive_last_speak.get(group_id, 0.0)

        # AIF 状态
        aif_state = "PASSIVE_MONITORING"
        if hasattr(plugin, "_proactive_states"):
            aif_state = plugin._proactive_states.get(group_id, "PASSIVE_MONITORING")

        # 组装群组状态
        groups_status[str(group_id)] = {
            "energy": round(energy_value, 4),
            "flow_state": flow_state_name,
            "engagement": round(engagement, 4),
            "conversation_turns": conversation_turns,
            "buffer_count": buffer_count,
            "buffer_recent": buffer_recent,
            "last_speak": last_speak_ts,
            "consecutive_no_response": response_tracker.get("consecutive_no_response_count", 0),
            "cooldown_multiplier": response_tracker.get("cooldown_multiplier", 1.0),
            "today_speak_count": today_count,
            "aif_state": aif_state,
            "retreat_until": retreat.get("until", 0),
            "retreat_reason": retreat.get("reason", ""),
        }

    # 全局统计
    stats = getattr(plugin, "_stats", {})
    proactive_stats = getattr(plugin, "_proactive_stats", {})

    return {
        "version": CONFIG_VERSION,
        "timestamp": time.time(),
        "plugin_uptime": time.time() - stats.get("plugin_start_time", time.time()),
        "groups": groups_status,
        "global_stats": {
            "total_messages_recorded": stats.get("total_messages_recorded", 0),
            "total_wakeups": stats.get("total_wakeups", 0),
            "name_trigger_wakeups": stats.get("name_trigger_wakeups", 0),
            "probability_wakeups": stats.get("probability_wakeups", 0),
            "rescue_wakeups": stats.get("rescue_wakeups", 0),
            "total_tokens": stats.get("total_tokens", 0),
            "total_prompt_tokens": stats.get("total_prompt_tokens", 0),
            "total_completion_tokens": stats.get("total_completion_tokens", 0),
            "llm_call_count": stats.get("llm_call_count", 0),
            "plugin_start_time": stats.get("plugin_start_time", 0),
            "proactive_total_attempts": proactive_stats.get("total_attempts", 0),
            "proactive_total_success": proactive_stats.get("total_success", 0),
            "proactive_total_skip": proactive_stats.get("total_skip", 0),
            "proactive_total_retreats": proactive_stats.get("total_retreats", 0),
        },
        "proactive": {
            # v2.4.9（S4-3）：以任务存活状态判定——原 `is not None` 在调度器异常退出后
        # 仍显示"运行中"，与 /wakeup_proactive_status 口径对齐
        "is_running": bool(getattr(plugin, "_proactive_task", None) is not None and not plugin._proactive_task.done()),
            "enabled": getattr(plugin, "_proactive_enabled", False),
            "check_interval": getattr(plugin, "_proactive_check_interval", 600),
            "cooldown": getattr(plugin, "_proactive_cooldown", 1800),
            "daily_limit": getattr(plugin, "_proactive_daily_limit", 20),
        },
    }


# ============================================================================
# 辅助函数：重置群组状态
# ============================================================================

def _reset_group_state(plugin, group_id: str, reset_types: list) -> dict:
    """重置指定群的状态

    Args:
        plugin: LingxiPlugin 实例
        group_id: 群 ID
        reset_types: 重置类型列表，可选值 all/energy/flow/buffer/proactive

    Returns:
        重置结果字典 {group_id, reset: [...], saved: bool}
    """
    reset_result = {"group_id": group_id, "reset": [], "saved": False}
    reset_all = "all" in reset_types

    # 重置精力
    if reset_all or "energy" in reset_types:
        if hasattr(plugin, "_energy_states") and group_id in plugin._energy_states:
            try:
                energy_cls = type(plugin._energy_states[group_id])
                plugin._energy_states[group_id] = energy_cls()
                reset_result["reset"].append("energy")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 energy 失败: {e}")

    # 重置心流
    if reset_all or "flow" in reset_types:
        if hasattr(plugin, "_flow_states") and group_id in plugin._flow_states:
            try:
                flow_cls = type(plugin._flow_states[group_id])
                plugin._flow_states[group_id] = flow_cls()
                reset_result["reset"].append("flow")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 flow 失败: {e}")

    # 清空消息缓冲区
    if reset_all or "buffer" in reset_types:
        if hasattr(plugin, "_msg_buffer") and group_id in plugin._msg_buffer:
            try:
                plugin._msg_buffer[group_id].clear()
                reset_result["reset"].append("buffer")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 buffer 失败: {e}")

    # 重置主动发言相关状态
    if reset_all or "proactive" in reset_types:
        if hasattr(plugin, "_proactive_response_tracker") and group_id in plugin._proactive_response_tracker:
            try:
                plugin._proactive_response_tracker[group_id] = {
                    "speak_time": 0,
                    "checked": False,
                    "cooldown_multiplier": 1.0,
                    "consecutive_no_response_count": 0,
                }
                reset_result["reset"].append("proactive_tracker")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 proactive_tracker 失败: {e}")

        if hasattr(plugin, "_proactive_retreat") and group_id in plugin._proactive_retreat:
            try:
                del plugin._proactive_retreat[group_id]
                reset_result["reset"].append("retreat")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 retreat 失败: {e}")

        # v2.4.10：补齐重置遗漏的四项状态——原实现重置 all/proactive 后
        # 当日计数/上次发言时间/连跳计数/状态机原样保留，面板显示与实际脱节
        if hasattr(plugin, "_proactive_daily_count") and group_id in plugin._proactive_daily_count:
            try:
                del plugin._proactive_daily_count[group_id]
                reset_result["reset"].append("daily_count")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 daily_count 失败: {e}")

        if hasattr(plugin, "_proactive_last_speak") and group_id in plugin._proactive_last_speak:
            try:
                del plugin._proactive_last_speak[group_id]
                reset_result["reset"].append("last_speak")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 last_speak 失败: {e}")

        if hasattr(plugin, "_proactive_skip_streak") and group_id in plugin._proactive_skip_streak:
            try:
                del plugin._proactive_skip_streak[group_id]
                reset_result["reset"].append("skip_streak")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 skip_streak 失败: {e}")

        if hasattr(plugin, "_proactive_states") and group_id in plugin._proactive_states:
            try:
                del plugin._proactive_states[group_id]
                reset_result["reset"].append("proactive_state")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 proactive_state 失败: {e}")

        if hasattr(plugin, "_proactive_recent_openers") and group_id in plugin._proactive_recent_openers:
            try:
                plugin._proactive_recent_openers[group_id].clear()
                reset_result["reset"].append("openers")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 openers 失败: {e}")

        if hasattr(plugin, "_proactive_topic_history") and group_id in plugin._proactive_topic_history:
            try:
                plugin._proactive_topic_history[group_id].clear()
                reset_result["reset"].append("topic_history")
            except Exception as e:
                logger.warning(f"[smart_wakeup] 重置 topic_history 失败: {e}")

    # 保存持久化状态
    if hasattr(plugin, "_save_proactive_state"):
        try:
            plugin._save_proactive_state()
            reset_result["saved"] = True
        except Exception as e:
            reset_result["saved"] = False
            reset_result["save_error"] = str(e)
            logger.warning(f"[smart_wakeup] 保存状态失败: {e}")

    return reset_result
