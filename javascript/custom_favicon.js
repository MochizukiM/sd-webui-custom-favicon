/* 自定义 WebUI 网页图标（favicon）
 *
 * 本文件由扩展 sd-webui-custom-favicon 提供，会被注入到页面 <head> 中，
 * 因此能在页面首次渲染前就替换掉浏览器标签页图标。
 *
 * 逻辑：
 *   1. 立即挂上 /custom-favicon/icon（图片不存在时浏览器会自动回退到默认图标）；
 *   2. 向 /custom-favicon/status 询问当前状态，决定是否保留、更新或还原图标；
 *   3. 用 MutationObserver 持续看住 <head>：某些主题扩展（例如 sd-webui-lobe-theme
 *      用 react-helmet 在 DOMContentLoaded 后重新插入 favicon）会覆盖我们的图标，
 *      这里一旦发现有外来图标就立即重新接管，保证自定义图标始终生效；
 *   4. 设置页上传新图标后页面会派发 custom-favicon-update 事件，即时刷新。
 */
(function () {
  "use strict";

  var EVENT_NAME = "custom-favicon-update";
  var STATUS_PATH = "custom-favicon/status";
  var ICON_PATH = "custom-favicon/icon";
  var OWN_ATTR = "data-custom-favicon";

  var ICON_SELECTOR =
    'link[rel~="icon"], link[rel="shortcut icon"], ' +
    'link[rel="apple-touch-icon"], link[rel="apple-touch-icon-precomposed"]';

  // 兼容 --subpath 部署：以当前页面所在目录作为前缀
  var PREFIX = (function () {
    var path = window.location.pathname || "/";
    if (path.charAt(path.length - 1) === "/") {
      return path;
    }
    var index = path.lastIndexOf("/");
    return index >= 0 ? path.slice(0, index + 1) : "/";
  })();

  var active = false; // 服务端确认存在自定义图标且已启用
  var desiredUrl = null; // 当前应该生效的图标地址
  var desiredType = null;
  var savedNodes = []; // 首次接管时摘掉的原始图标，用于还原
  var queued = false;

  function head() {
    return document.head || document.documentElement;
  }

  function ownLinks() {
    return document.querySelectorAll("link[" + OWN_ATTR + '="1"]');
  }

  function isOwn(node) {
    return node.getAttribute(OWN_ATTR) === "1";
  }

  // 页面上所有「别人的」图标节点（gradio 自带的、主题扩展插进来的）
  function foreignLinks() {
    var nodes = document.querySelectorAll(ICON_SELECTOR);
    var list = [];
    for (var i = 0; i < nodes.length; i += 1) {
      if (!isOwn(nodes[i])) {
        list.push(nodes[i]);
      }
    }
    return list;
  }

  function addLink(rel, href, type) {
    var link = document.createElement("link");
    link.setAttribute("rel", rel);
    link.setAttribute("href", href);
    if (type) {
      link.setAttribute("type", type);
    }
    link.setAttribute(OWN_ATTR, "1");
    head().appendChild(link);
  }

  function dropOwn() {
    var links = ownLinks();
    for (var i = 0; i < links.length; i += 1) {
      if (links[i].parentNode) {
        links[i].parentNode.removeChild(links[i]);
      }
    }
  }

  // 目标状态是否已达成：只有我们自己的两个链接、地址正确、且没有外来图标
  function isSettled() {
    if (!desiredUrl) {
      return false;
    }
    var own = ownLinks();
    if (own.length !== 2) {
      return false;
    }
    for (var i = 0; i < own.length; i += 1) {
      if (own[i].getAttribute("href") !== desiredUrl) {
        return false;
      }
    }
    return foreignLinks().length === 0;
  }

  function applyIcon(url, type, remember) {
    desiredUrl = url;
    desiredType = type || null;

    if (isSettled()) {
      return;
    }

    // 只在第一次接管时记录原始图标；后续清理主题扩展插进来的节点不再记录，
    // 否则关闭自定义图标时会把它们又塞回去。
    var shouldRemember = remember && savedNodes.length === 0;
    var foreign = foreignLinks();

    for (var i = 0; i < foreign.length; i += 1) {
      var node = foreign[i];
      if (shouldRemember) {
        savedNodes.push({ node: node, parent: node.parentNode });
      }
      if (node.parentNode) {
        node.parentNode.removeChild(node);
      }
    }

    dropOwn();
    addLink("icon", url, desiredType);
    addLink("apple-touch-icon", url, desiredType);
  }

  function restoreDefault() {
    dropOwn();
    for (var i = 0; i < savedNodes.length; i += 1) {
      var item = savedNodes[i];
      try {
        (item.parent || head()).appendChild(item.node);
      } catch (error) {
        /* 忽略 */
      }
    }
    savedNodes = [];
    desiredUrl = null;
    desiredType = null;
  }

  function ensure() {
    if (!active || !desiredUrl || isSettled()) {
      return;
    }
    applyIcon(desiredUrl, desiredType, false);
  }

  function scheduleEnsure() {
    if (!active || queued) {
      return;
    }
    queued = true;

    var run = function () {
      queued = false;
      ensure();
    };
    var raf = window.requestAnimationFrame;
    if (typeof raf === "function") {
      raf(run);
    } else {
      setTimeout(run, 16);
    }
  }

  function watchHead() {
    if (typeof MutationObserver === "undefined") {
      return;
    }
    var target = head();
    if (!target) {
      return;
    }
    try {
      var observer = new MutationObserver(scheduleEnsure);
      observer.observe(target, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["href", "rel", "type", "sizes"],
      });
    } catch (error) {
      /* 忽略：没有 MutationObserver 时仍靠 5 秒轮询兜底 */
    }
  }

  function refresh() {
    var request;
    try {
      request = fetch(PREFIX + STATUS_PATH, { cache: "no-store" });
    } catch (error) {
      return;
    }

    request
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (data) {
        if (!data || !data.exists || !data.enabled) {
          active = false;
          restoreDefault();
          return;
        }
        active = true;
        applyIcon(PREFIX + ICON_PATH + "?v=" + (data.version || 0), data.mime, true);
      })
      .catch(function () {
        /* 状态接口不可用时保留当前图标 */
      });
  }

  // 首屏：先乐观地挂上，图标不存在则浏览器自动回退到 /favicon.ico
  applyIcon(PREFIX + ICON_PATH, null, true);
  watchHead();
  refresh();

  window.addEventListener(EVENT_NAME, refresh);
  window.addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) {
      refresh();
    }
  });

  // 兜底轮询：设置页里切换「启用」开关后无需刷新页面也能生效（开销极小，仅取一段 JSON）
  setInterval(function () {
    if (!document.hidden) {
      refresh();
    }
  }, 5000);
})();
