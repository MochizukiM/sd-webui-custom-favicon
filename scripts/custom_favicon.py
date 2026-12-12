"""自定义 WebUI 网页图标（favicon）

用法：
    设置 -> 自定义网页图标 -> 上传一张图片（建议正方形 PNG）
    上传后会立即写入本扩展的 assets 目录，刷新页面即成为标签页图标。

设计要点：
    * 图标文件保存在扩展目录内，因此重启 WebUI 后依然生效；
    * 通过 FastAPI 路由 /custom-favicon/icon 提供图片，避免 Gradio 临时目录被清理；
    * 页面侧的替换逻辑在 javascript/custom_favicon.js 中，随 <head> 一同注入。
"""

from __future__ import annotations

import inspect
import json
import os
import traceback

import gradio as gr
from fastapi.responses import FileResponse, JSONResponse, Response

from modules import script_callbacks, shared

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

EXT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(EXT_DIR, "assets")
META_PATH = os.path.join(ASSETS_DIR, "meta.json")

OPT_ENABLED = "custom_favicon_enabled"
OPT_IMAGE = "custom_favicon_image"
IMAGE_ELEM_ID = f"setting_{OPT_IMAGE}"
SECTION = ("custom_favicon", "自定义网页图标 Favicon")

ICON_STEM = "icon"
MAX_EDGE = 512  # 生成图标的最长边，浏览器会自行缩放

MIME_BY_EXT = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

# 保存成功后通知页面立即刷新图标
REFRESH_JS = "() => { window.dispatchEvent(new Event('custom-favicon-update')); }"


def log(message: str) -> None:
    print(f"[custom-favicon] {message}")


# --------------------------------------------------------------------------- #
# gradio 4.40 兼容补丁
# --------------------------------------------------------------------------- #

# 该 WebUI 把 gradio 的 processing_utils.save_pil_to_cache 换成了自己的
# save_pil_to_file(pil_image, cache_dir, format)，但 gradio 4.40 的
# image_utils.format_image() 会多传一个 name=，于是 gr.Image(type="filepath")
# 一提交就报 "save_pil_to_file() got an unexpected keyword argument 'name'"。
# 这里包一层，只丢掉多余的关键字参数，行为与原函数保持一致。
_GRADIO_COMPAT_OK = False


def install_gradio_compat() -> bool:
    global _GRADIO_COMPAT_OK

    try:
        from gradio import processing_utils
    except Exception:
        log("无法导入 gradio.processing_utils，跳过兼容补丁")
        return False

    original = getattr(processing_utils, "save_pil_to_cache", None)
    if original is None:
        return False

    if getattr(original, "__custom_favicon_compat__", False):
        _GRADIO_COMPAT_OK = True
        return True

    try:
        params = inspect.signature(original).parameters
    except (TypeError, ValueError):
        params = {}

    if "name" in params:
        # 原生实现本来就支持 name，无需处理
        _GRADIO_COMPAT_OK = True
        return True

    def compat(im, cache_dir=None, name=None, format="png", **kwargs):
        return original(im, cache_dir=cache_dir, format=format, **kwargs)

    compat.__custom_favicon_compat__ = True
    compat.__wrapped__ = original

    try:
        processing_utils.save_pil_to_cache = compat
    except Exception:
        log("兼容补丁安装失败：\n" + traceback.format_exc())
        return False

    _GRADIO_COMPAT_OK = True
    log("已为 gradio 4.40 打上 save_pil_to_cache 兼容补丁")
    return True


def _image_component():
    """优先用带预览的 gr.Image；补丁装不上时退回 gr.File（没有预览，但不会踩坑）。

    image_mode 必须显式指定 "RGBA"：gradio 默认是 "RGB"，会在 preprocess 里
    先 convert("RGB")，透明 PNG 的 alpha 通道在传给我们之前就被抹掉了。
    """
    if _GRADIO_COMPAT_OK:
        return gr.Image, {
            "type": "filepath",
            "sources": ["upload"],
            "height": 220,
            "image_mode": "RGBA",
        }

    file_component = getattr(gr, "File", None)
    if file_component is not None:
        return file_component, {"file_count": "single", "type": "filepath"}

    return gr.Image, {
        "type": "filepath",
        "sources": ["upload"],
        "height": 220,
        "image_mode": "RGBA",
    }


# --------------------------------------------------------------------------- #
# 文件读写
# --------------------------------------------------------------------------- #


def ensure_assets_dir() -> None:
    os.makedirs(ASSETS_DIR, exist_ok=True)


def read_meta() -> dict | None:
    """读取 meta.json；不存在或损坏时返回 None。"""
    try:
        with open(META_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def icon_path() -> str | None:
    """返回当前自定义图标的路径，没有则返回 None。

    meta.json 里记录了「当前生效的图标文件」：
      * 记录为具体文件名 -> 只认这个文件，避免旧图标删不掉时被误用；
      * 记录为 null      -> 用户已清空，直接视为没有图标；
      * 没有 meta.json   -> 退化为扫描目录（取最新的一个），兼容手动放文件的场景。
    """
    if not os.path.isdir(ASSETS_DIR):
        return None

    meta = read_meta()
    if meta is not None and "file" in meta:
        recorded = meta.get("file")
        if not recorded:
            return None
        full = os.path.join(ASSETS_DIR, os.path.basename(str(recorded)))
        return full if os.path.isfile(full) else None

    candidates = []
    for name in os.listdir(ASSETS_DIR):
        stem, ext = os.path.splitext(name)
        if stem == ICON_STEM and ext.lower() in MIME_BY_EXT:
            full = os.path.join(ASSETS_DIR, name)
            if os.path.isfile(full):
                candidates.append(full)

    if not candidates:
        return None

    return max(candidates, key=icon_version)


def write_meta(path: str | None) -> None:
    ensure_assets_dir()
    try:
        with open(META_PATH, "w", encoding="utf-8") as handle:
            json.dump(
                {"file": os.path.basename(path) if path else None},
                handle,
                ensure_ascii=False,
                indent=2,
            )
    except OSError:
        log("写入 meta.json 失败：\n" + traceback.format_exc())


def icon_version(path: str) -> int:
    try:
        return int(os.path.getmtime(path) * 1000)
    except OSError:
        return 0


def mime_for(path: str) -> str:
    return MIME_BY_EXT.get(os.path.splitext(path)[1].lower(), "image/png")


def normalize_path(value) -> str:
    """WebUI 有时会返回 "路径?修改时间" 形式，这里还原成真实路径。"""
    text = str(value)
    if os.path.isfile(text):
        return text
    if "?" in text:
        candidate = text.split("?", 1)[0]
        if os.path.isfile(candidate):
            return candidate
    return text


def is_managed(path: str) -> bool:
    """判断某个路径是否已经位于扩展的 assets 目录中。"""
    try:
        return os.path.dirname(os.path.abspath(path)) == os.path.abspath(ASSETS_DIR)
    except (TypeError, ValueError):
        return False


def _drop_old_icons(keep: str) -> None:
    for name in os.listdir(ASSETS_DIR):
        stem, _ = os.path.splitext(name)
        if stem != ICON_STEM:
            continue
        full = os.path.join(ASSETS_DIR, name)
        if os.path.abspath(full) != os.path.abspath(keep) and os.path.isfile(full):
            try:
                os.remove(full)
            except OSError:
                pass


def _save_raster(source: str) -> str:
    from PIL import Image, ImageOps

    target = os.path.join(ASSETS_DIR, ICON_STEM + ".png")
    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")

    with Image.open(source) as image:
        if getattr(image, "is_animated", False):
            image.seek(0)
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGBA")
        if max(image.size) > MAX_EDGE:
            image.thumbnail((MAX_EDGE, MAX_EDGE), resampling)
        image.save(target, format="PNG", optimize=True)

    return target


def _save_svg(source: str) -> str:
    with open(source, "r", encoding="utf-8", errors="ignore") as handle:
        content = handle.read()

    if "<svg" not in content.lower():
        raise ValueError("文件内容不是有效的 SVG")

    target = os.path.join(ASSETS_DIR, ICON_STEM + ".svg")
    with open(target, "w", encoding="utf-8") as handle:
        handle.write(content)

    return target


def store_icon(source: str) -> str:
    """把用户上传的图片转成网页图标并保存，返回保存后的路径。"""
    ensure_assets_dir()

    ext = os.path.splitext(source)[1].lower()
    if ext == ".svg":
        target = _save_svg(source)
    else:
        try:
            target = _save_raster(source)
        except Exception:
            # 没有扩展名或格式不被 Pillow 支持时，再按 SVG 试一次
            target = _save_svg(source)

    _drop_old_icons(target)
    write_meta(target)
    log(f"图标已更新：{target}")
    return target


def remove_icon() -> None:
    had_icon = icon_path() is not None

    # 先写「无图标」标记，这样即使下面的文件因为被浏览器占用而删不掉，
    # 图标也不会复活（旧文件会在下次上传时再尝试清理）。
    write_meta(None)

    if os.path.isdir(ASSETS_DIR):
        for name in os.listdir(ASSETS_DIR):
            stem, ext = os.path.splitext(name)
            if stem != ICON_STEM or ext.lower() not in MIME_BY_EXT:
                continue
            try:
                os.remove(os.path.join(ASSETS_DIR, name))
            except OSError:
                log(f"图标文件暂未能删除（可能被占用），已忽略：{name}")

    if had_icon:
        log("已删除自定义图标，恢复默认图标")


def icon_enabled() -> bool:
    return bool(getattr(shared.opts, OPT_ENABLED, True))


# --------------------------------------------------------------------------- #
# 设置页
# --------------------------------------------------------------------------- #


def _sanitize_stored_value() -> None:
    """配置文件里记录的路径可能已被删除，这里做个兜底。"""
    try:
        stored = shared.opts.data.get(OPT_IMAGE)
    except Exception:
        return

    if stored and not os.path.isfile(str(stored)):
        shared.opts.data[OPT_IMAGE] = None


def on_ui_settings() -> None:
    # 再确认一次兼容补丁（防止 WebUI 在扩展加载后又重新覆盖了 gradio 的函数）
    install_gradio_compat()
    _sanitize_stored_value()

    shared.opts.add_option(
        OPT_ENABLED,
        shared.OptionInfo(
            True,
            "启用自定义网页图标（取消勾选后点击「应用设置」可恢复默认图标）",
            section=SECTION,
        ),
    )

    component, component_args = _image_component()

    shared.opts.add_option(
        OPT_IMAGE,
        shared.OptionInfo(
            None,
            "网页图标图片（上传后点「应用设置」生效，建议正方形 PNG / SVG）",
            component=component,
            component_args=component_args,
            onchange=on_image_option_changed,
            section=SECTION,
        ),
    )


def on_image_change(value):
    """设置页里的图片变化（上传 / 编辑）时立刻落地为图标 —— 即时生效路径。"""
    if not value:
        return gr.update()

    path = normalize_path(value)
    if is_managed(path) or not os.path.isfile(path):
        return gr.update()

    try:
        target = store_icon(path)
    except Exception as error:
        log("保存图标失败：\n" + traceback.format_exc())
        try:
            gr.Warning(f"图标保存失败：{error}")
        except Exception:
            pass
        return gr.update()

    try:
        gr.Info("网页图标已更新")
    except Exception:
        pass

    # 把组件值换成扩展目录里的持久路径，这样「应用设置」保存下来也是有效路径
    return gr.update(value=target)


def on_image_option_changed() -> None:
    """「应用设置」时触发（opts 的 onchange）。

    这是保底路径：不管当前环境能不能挂载 gradio 事件，
    只要用户点了「应用设置」，上传的图片都会在这里落地成图标。
    """
    try:
        value = shared.opts.data.get(OPT_IMAGE)
    except Exception:
        return

    if not value:
        remove_icon()
        return

    path = normalize_path(value)
    if is_managed(path):
        return

    if not os.path.isfile(path):
        log(f"设置项指向的图片已不存在，已忽略：{value}")
        try:
            shared.opts.data[OPT_IMAGE] = None
        except Exception:
            pass
        return

    try:
        target = store_icon(path)
    except Exception:
        log("应用图标设置失败：\n" + traceback.format_exc())
        return

    # 换成持久路径，随后 opts.save() 会把有效路径写进 config.json
    try:
        shared.opts.data[OPT_IMAGE] = target
    except Exception:
        pass


def on_image_clear():
    remove_icon()
    try:
        gr.Info("已恢复默认网页图标")
    except Exception:
        pass
    return gr.update(value=None)


# 记录设置页的图片组件，以及即时事件是否已挂上
_STATE = {"component": None, "attached": False}


def _find_blocks(component):
    """沿 parent 链向上找到组件所属的 Blocks。

    gradio 4.40 里 `Blocks.__enter__` 只有在没有残留渲染上下文时才会把自己注册成
    `Context.root_block`。某些 WebUI / 扩展组合下该值为空，此时直接调用
    `component.change()` 会抛 "Cannot call change outside of a gradio.Blocks context"，
    这里临时把 root_block 指回正确的 Blocks 再注册事件。
    """
    node = getattr(component, "parent", None)
    depth = 0
    while node is not None and depth < 64:
        if isinstance(node, gr.Blocks):
            return node
        node = getattr(node, "parent", None)
        depth += 1
    return None


def _attach_events(component, blocks=None) -> bool:
    """给设置页的图片组件挂上「上传即生效」事件，返回是否挂载成功。"""
    try:
        from gradio.context import Context
    except Exception:
        return False

    target = blocks if blocks is not None else _find_blocks(component)
    previous = getattr(Context, "root_block", None)

    if target is not None:
        try:
            Context.root_block = target
        except Exception:
            target = None

    attached = False
    try:
        component.change(
            fn=on_image_change,
            inputs=[component],
            outputs=[component],
            show_progress="hidden",
            js=REFRESH_JS,
        )
        attached = True

        try:
            component.clear(
                fn=on_image_clear,
                inputs=None,
                outputs=[component],
                show_progress="hidden",
                js=REFRESH_JS,
            )
        except Exception:
            pass
    except Exception:
        attached = False
    finally:
        if target is not None:
            try:
                Context.root_block = previous
            except Exception:
                pass

    return attached


def on_after_component(component, **kwargs):
    if kwargs.get("elem_id") != IMAGE_ELEM_ID:
        return

    _STATE["component"] = component
    if not _STATE["attached"]:
        _STATE["attached"] = _attach_events(component)


# --------------------------------------------------------------------------- #
# HTTP 路由
# --------------------------------------------------------------------------- #


def api_status():
    current = icon_path()
    enabled = icon_enabled()

    if current is None:
        return JSONResponse(
            {"exists": False, "enabled": enabled, "version": 0, "mime": None},
            headers={"Cache-Control": "no-store"},
        )

    return JSONResponse(
        {
            "exists": True,
            "enabled": enabled,
            "version": icon_version(current),
            "mime": mime_for(current),
        },
        headers={"Cache-Control": "no-store"},
    )


def api_icon():
    current = icon_path()
    if current is None or not icon_enabled():
        return Response(status_code=404, headers={"Cache-Control": "no-store"})

    return FileResponse(
        current,
        media_type=mime_for(current),
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


def _attach_deferred(demo) -> None:
    """用启动时拿到的主 Blocks 再挂一次事件。

    有些环境里（例如其它扩展残留了 gradio 渲染上下文）设置页组件的 parent 链
    找不到它所属的 Blocks，`component.change()` 会抛
    "Cannot call change outside of a gradio.Blocks context"。
    这时借 on_app_started 传进来的 demo 当 root_block 重新挂载，
    并刷新一份配置，让前端下次加载页面时就能拿到这些事件。
    挂不上也完全不影响功能：上传的图片仍会在点「应用设置」时落地。
    """
    if _STATE["attached"]:
        return

    component = _STATE["component"]
    if component is None or demo is None:
        return

    if not _attach_events(component, blocks=demo):
        return

    _STATE["attached"] = True

    # 事件是在 launch 之后注册的，需要重新生成配置前端才认得
    try:
        demo.config = demo.get_config_file()
    except Exception:
        pass

    log("设置页即时生效事件已挂载")


def on_app_started(demo, app):
    _attach_deferred(demo)

    if app is None:
        return

    try:
        app.add_api_route("/custom-favicon/status", api_status, methods=["GET"])
        app.add_api_route("/custom-favicon/icon", api_icon, methods=["GET"])
        # 有些浏览器 / 收藏夹会直接请求 favicon.ico，这里也给一份
        app.add_api_route("/custom-favicon/favicon.ico", api_icon, methods=["GET"])
    except Exception:
        log("注册路由失败：\n" + traceback.format_exc())


ensure_assets_dir()
install_gradio_compat()
script_callbacks.on_ui_settings(on_ui_settings)
script_callbacks.on_after_component(on_after_component)
script_callbacks.on_app_started(on_app_started)
