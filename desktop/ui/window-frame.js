function mountWindowFrame({ window: kind, origin, recovery, recoveryAppearance, stylesheet }) {
  if (window.top !== window) return;
  if (recovery && location.href === "chrome-error://chromewebdata/") {
    location.replace(recovery);
    return;
  }
  if (location.origin !== origin && location.href !== recovery) return;
  if (location.href === recovery && recoveryAppearance) {
    window.finboardDesktopRecoveryAppearance = recoveryAppearance;
  }

  const research = kind === "research";
  const webview = window.chrome?.webview;
  if (research ? !webview : kind !== "management") return;
  const headerSelector = "[data-finboard-workbench-header], #root > .h-dvh > div > header, .workbench-unavailable > .topbar";

  function mount(header, initialMaximized = false) {
    const core = window.__TAURI__?.core;
    if ((!research && !core) || document.querySelector("finboard-window-frame")) return;

    const layout = new CSSStyleSheet();
    layout.replaceSync(`
      :root[data-finboard-window] {
        --finboard-window-button-width: 44px;
        --finboard-window-controls-width: calc(3 * var(--finboard-window-button-width));
        --finboard-window-controls-height: 34px;
        --finboard-window-controls-inset: 8px;
      }
      ${research ? `
      :is(${headerSelector}) {
        padding-right: var(--finboard-window-controls-inset);
        gap: .25rem;
        app-region: drag;
        -webkit-app-region: drag;
      }
      :is(${headerSelector}) :is(button, a, input, select, [role="button"], finboard-window-frame) {
        app-region: no-drag;
        -webkit-app-region: no-drag;
      }
      :is(${headerSelector}) > :first-child,
      :is(${headerSelector}) > :first-child > div {
        min-width: 0;
        overflow: hidden;
      }
      :is(${headerSelector}) > :first-child > button,
      :is(${headerSelector}) > :last-child { flex: none; }
      @media (max-width: 550px) {
        :root[data-finboard-window] { --finboard-window-button-width: 36px; }
        :is([data-finboard-workbench-help], #root > .h-dvh > div > header > :last-child > button:first-child:nth-last-child(3)) {
          width: 32px;
          padding-inline: 0;
          font-size: 0;
        }
        [data-finboard-workbench-help] > span { display: none; }
      }` : ""}
    `);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, layout];
    document.documentElement.dataset.finboardWindow = kind;

    const frame = document.createElement("finboard-window-frame");
    if (research) frame.dataset.placement = "inline";
    const shadow = frame.attachShadow({ mode: "open" });
    const chrome = new CSSStyleSheet();
    chrome.replaceSync(stylesheet);
    shadow.adoptedStyleSheets = [chrome];
    shadow.innerHTML = `
      <span class="error" role="status" hidden></span>
      <div class="controls" role="group">
        <button type="button" data-action="minimize"></button>
        <button type="button" data-action="toggle_maximize"></button>
        <button type="button" data-action="close"></button>
      </div>`;
    const controls = shadow.querySelector(".controls");
    const maximize = shadow.querySelector('[data-action="toggle_maximize"]');
    const error = shadow.querySelector(".error");
    const buttons = [...shadow.querySelectorAll("button")];
    const copy = {
      zh: { group: "窗口控制", minimize: "最小化", toggle_maximize: "最大化", restore: "还原", close: "关闭", error: "窗口操作未完成" },
      en: { group: "Window controls", minimize: "Minimize", toggle_maximize: "Maximize", restore: "Restore", close: "Close", error: "Window action failed" },
    };

    function localize() {
      const labels = document.documentElement.lang.toLowerCase().startsWith("en") ? copy.en : copy.zh;
      controls.setAttribute("aria-label", labels.group);
      for (const button of buttons) {
        const action = button === maximize && button.dataset.maximized === "true"
          ? "restore" : button.dataset.action;
        button.setAttribute("aria-label", labels[action]);
        button.title = labels[action];
      }
      error.textContent = labels.error;
    }

    function update(maximized) {
      maximize.dataset.maximized = String(maximized);
      localize();
    }

    async function perform(action) {
      try {
        error.hidden = true;
        if (research) {
          webview.postMessage(`finboard-window:${action}`);
        } else {
          const maximized = await core.invoke("desktop_window_action", { action });
          if (typeof maximized === "boolean") update(maximized);
        }
      } catch {
        error.hidden = false;
      }
    }

    for (const button of buttons) {
      button.addEventListener("click", () => perform(button.dataset.action));
    }
    // 窗口控制独立于页面弹层。点击窗口按钮时保留内容区焦点。
    frame.addEventListener("pointerdown", (event) => event.stopPropagation());
    controls.addEventListener("mousedown", (event) => {
      if (event.button === 0) event.preventDefault();
    });
    let resizeTimer;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => perform("is_maximized"), 90);
    });

    update(initialMaximized);
    new MutationObserver(localize).observe(document.documentElement, { attributeFilter: ["lang"] });
    if (research) {
      webview.addEventListener("message", ({ data }) => {
        if (data === "finboard-window:failed") error.hidden = false;
        if (data === "finboard-window:normal" || data === "finboard-window:maximized") {
          update(data === "finboard-window:maximized");
        }
      });
      const tools = header.classList.contains("topbar") ? header : header.lastElementChild;
      tools.append(frame);
    } else {
      document.addEventListener("mousedown", (event) => {
        const target = event.target;
        if (event.buttons !== 1 || !(target instanceof Element) || !target.matches(".topbar")) return;
        perform(event.detail === 2 ? "toggle_maximize" : "start_dragging");
      });
      const skipLink = document.querySelector(".skip-link");
      if (skipLink) skipLink.after(frame);
      else document.body.prepend(frame);
      perform("is_maximized");
    }
  }

  function onReady() {
    if (!research) {
      mount();
      return;
    }
    function receive({ data }) {
      if (data !== "finboard-window:normal" && data !== "finboard-window:maximized") return;
      webview.removeEventListener("message", receive);
      const observer = new MutationObserver(findHeader);
      function findHeader() {
        const header = document.querySelector(headerSelector);
        if (!header) return;
        observer.disconnect();
        mount(header, data === "finboard-window:maximized");
      }
      observer.observe(document.body, { childList: true, subtree: true });
      findHeader();
    }
    webview.addEventListener("message", receive);
    webview.postMessage("finboard-window:is_maximized");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", onReady, { once: true });
  } else {
    onReady();
  }
}