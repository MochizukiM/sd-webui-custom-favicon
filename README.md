# sd-webui-custom-favicon

在 WebUI 的「设置」里上传一张图片，替换浏览器标签页 / 书签的图标。

适用于 `sd-webui-forge-classic` 及 A1111 系 WebUI。

## 功能

- 设置页直接上传，图标立即生效，不用改代码、不用碰 `html/` 目录
- 支持 PNG / JPG / WebP / GIF / BMP / ICO / SVG；位图统一转为 PNG 并压到 512px 以内，SVG 原样保留
- 透明 PNG 的 alpha 通道完整保留
- 图标保存在扩展自己的 `assets/` 目录，重启 WebUI 后依然生效
- 支持 `--subpath` 部署
- 可随时关闭，恢复官方默认图标
- 不会被主题扩展（如 sd-webui-lobe-theme）后插入的 favicon 覆盖

## 安装

把 `sd-webui-custom-favicon` 放进 WebUI 根目录的 `extensions/` 下，然后重启 WebUI（或 设置 → Reload UI）。

```
cd <WebUI 根目录>/extensions
git clone https://github.com/MochizukiM/sd-webui-custom-favicon.git
```

无额外依赖，Pillow 由 WebUI 自带。

## 使用

1. 打开 `设置`，左侧找到 **自定义网页图标 Favicon**
2. 上传一张图片（建议正方形，256×256 或 512×512）
3. 点页面顶部的 **「应用设置」**（图标已立刻变化时可跳过），再 `Ctrl + F5` 刷新
4. 恢复默认：清空图片，或取消勾选「启用自定义网页图标」，再点「应用设置」

## 兼容性

- 目标环境：`sd-webui-forge-classic`（Gradio 4.40）
- 同样适用于 A1111 1.10+ 等保留 `script_callbacks` 与 `javascript/` 自动注入机制的 WebUI
- 内置 gradio 4.40 的 `save_pil_to_cache` 签名兼容处理，无需手动配置

## 目录

```
sd-webui-custom-favicon/
├── scripts/custom_favicon.py       # 设置项、图标处理、HTTP 接口
├── javascript/custom_favicon.js    # 页面侧替换 favicon
└── assets/                         # 保存的图标（运行时生成）
```

## 许可

MIT
