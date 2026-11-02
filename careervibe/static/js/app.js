(function () {
  "use strict";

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

  document.addEventListener("submit", function (event) {
    var form = event.target;
    var message = form.getAttribute("data-confirm");
    if (message && !window.confirm(message)) {
      event.preventDefault();
    }
  });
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

  document.querySelectorAll(".meter__fill[data-width]").forEach(function (fill) {
    var value = Number(fill.dataset.width) || 0;
    fill.style.width = Math.max(0, Math.min(100, value)) + "%";
  });
})();
