(function () {
  "use strict";

  var TOAST_TTL = 6000;
  var ICONS = {
    success: "M20 6 9 17l-5-5",
    error: "M12 9v4m0 4h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z",
    warning: "M12 9v4m0 4h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z",
    info: "M12 16v-4m0-4h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z"
  };

  function prefersReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function toastStack() {
    var stack = document.getElementById("toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "toast-stack";
      stack.className = "toast-stack";
      stack.setAttribute("role", "status");
      stack.setAttribute("aria-live", "polite");
      document.body.appendChild(stack);
    }
    return stack;
  }

  function dismissToast(node) {
    if (!node || node.classList.contains("is-leaving")) {
      return;
    }
    node.classList.add("is-leaving");
    window.setTimeout(function () {
      if (node.parentNode) {
        node.parentNode.removeChild(node);
      }
    }, prefersReducedMotion() ? 0 : 220);
  }

  function createToast(tone, message) {
    var box = document.createElement("div");
    box.className = "toast toast--" + (tone || "info");
    box.dataset.tone = tone || "info";

    var icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("class", "toast__icon");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("width", "18");
    icon.setAttribute("height", "18");
    icon.setAttribute("aria-hidden", "true");
    icon.setAttribute("fill", "none");
    icon.setAttribute("stroke", "currentColor");
    icon.setAttribute("stroke-width", "1.8");
    icon.setAttribute("stroke-linecap", "round");
    icon.setAttribute("stroke-linejoin", "round");
    var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", ICONS[tone] || ICONS.info);
    icon.appendChild(path);

    var text = document.createElement("div");
    text.className = "toast__text";
    text.textContent = message;

    var close = document.createElement("button");
    close.type = "button";
    close.className = "toast__close";
    close.setAttribute("aria-label", "Закрыть уведомление");
    close.innerHTML = "&times;";
    close.addEventListener("click", function () {
      dismissToast(box);
    });

    var bar = document.createElement("span");
    bar.className = "toast__bar";

    box.appendChild(icon);
    box.appendChild(text);
    box.appendChild(close);
    box.appendChild(bar);
    toastStack().appendChild(box);

    var timer = window.setTimeout(function () {
      dismissToast(box);
    }, TOAST_TTL);
    box.addEventListener("mouseenter", function () {
      window.clearTimeout(timer);
    });
    return box;
  }

  var api = window.CareerVibe || (window.CareerVibe = {});
  api.toast = function (message, tone) {
    if (!message) {
      return null;
    }
    return createToast(tone, String(message));
  };

  function adoptServerFlashes() {
    var stack = document.querySelector(".flash-stack");
    if (!stack) {
      return;
    }
    stack.classList.add("flash-stack--toast");
    var flashes = stack.querySelectorAll(".flash");
    Array.prototype.forEach.call(flashes, function (flash) {
      var tone = "info";
      ["success", "error", "warning", "info"].forEach(function (name) {
        if (flash.classList.contains("flash--" + name)) {
          tone = name;
        }
      });
      var text = flash.textContent.replace(/\s+/g, " ").trim();
      if (text) {
        createToast(tone, text);
      }
      flash.parentNode.removeChild(flash);
    });
    stack.parentNode.removeChild(stack);
  }

  function setBusy(form, busy) {
    form.setAttribute("aria-busy", busy ? "true" : "false");
    var buttons = form.querySelectorAll("button[type='submit'], input[type='submit']");
    Array.prototype.forEach.call(buttons, function (button) {
      if (busy) {
        if (!button.dataset.originalHtml) {
          button.dataset.originalHtml = button.innerHTML;
        }
        button.disabled = true;
        button.classList.add("is-loading");
        button.innerHTML = '<span class="spinner" aria-hidden="true"></span><span>' +
          (button.dataset.loadingLabel || "Отправляем") + "</span>";
      } else if (button.dataset.originalHtml) {
        button.disabled = false;
        button.classList.remove("is-loading");
        button.innerHTML = button.dataset.originalHtml;
        delete button.dataset.originalHtml;
      }
    });
  }

  function showProgress() {
    var bar = document.getElementById("page-progress");
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "page-progress";
      bar.className = "page-progress";
      bar.setAttribute("aria-hidden", "true");
      document.body.appendChild(bar);
    }
    bar.classList.add("is-active");
  }

  function hideProgress() {
    var bar = document.getElementById("page-progress");
    if (bar) {
      bar.classList.remove("is-active");
    }
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    var message = form.getAttribute("data-confirm");
    if (message && !window.confirm(message)) {
      event.preventDefault();
      return;
    }
    if (form.getAttribute("data-no-loading") !== "true") {
      setBusy(form, true);
      showProgress();
    }
  });

  window.addEventListener("pageshow", function () {
    hideProgress();
    Array.prototype.forEach.call(document.querySelectorAll("form[aria-busy='true']"), function (form) {
      setBusy(form, false);
    });
  });

  document.addEventListener("click", function (event) {
    var link = event.target.closest ? event.target.closest("a[href]") : null;
    if (!link) {
      return;
    }
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return;
    }
    var target = link.getAttribute("target");
    if (target && target !== "_self") {
      return;
    }
    var href = link.getAttribute("href") || "";
    if (!href || href.charAt(0) === "#" || href.indexOf("mailto:") === 0 || href.indexOf("tel:") === 0) {
      return;
    }
    if (link.host && link.host !== window.location.host) {
      return;
    }
    if (link.getAttribute("download") !== null || link.dataset.noProgress === "true") {
      return;
    }
    showProgress();
  });

  window.addEventListener("beforeunload", hideProgress);

  var toggle = document.querySelector("[data-nav-toggle]");
  var nav = document.getElementById("site-nav");

  if (toggle && nav) {
    toggle.addEventListener("click", function () {
      var open = nav.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && nav.classList.contains("is-open")) {
        nav.classList.remove("is-open");
        toggle.setAttribute("aria-expanded", "false");
        toggle.focus();
      }
    });
  }

  var accountInputs = document.querySelectorAll("input[name='account']");
  var employerBlocks = document.querySelectorAll("[data-employer-only]");

  function syncAccount() {
    if (!accountInputs.length) {
      return;
    }
    var checked = document.querySelector("input[name='account']:checked");
    var isEmployer = checked && checked.value === "employer";
    employerBlocks.forEach(function (block) {
      block.hidden = !isEmployer;
    });
  }

  accountInputs.forEach(function (input) {
    input.addEventListener("change", syncAccount);
  });
  syncAccount();

  document.querySelectorAll(".chart__bar[data-height]").forEach(function (bar) {
    var height = Number(bar.dataset.height) || 0;
    bar.style.height = (height > 0 ? Math.min(100, height) : 0) + "%";
  });

  document.querySelectorAll(".meter__fill[data-width]").forEach(function (fill) {
    var value = Number(fill.dataset.width) || 0;
    fill.style.width = Math.max(0, Math.min(100, value)) + "%";
  });

  adoptServerFlashes();
})();
