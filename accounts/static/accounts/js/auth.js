/* ---------- Auth forms & Admin mode dialog ---------- */
(function () {
  "use strict";

  function initPasswordToggles() {
    document.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-toggle-password]");
      if (!btn) return;
      var wrapper = btn.closest(".input-field__inner");
      var input = wrapper ? wrapper.querySelector("input.input-field__control") : null;
      if (!input) return;

      var show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.setAttribute("aria-pressed", String(show));
      btn.setAttribute("aria-label", show ? "Hide password" : "Show password");

      var eye = btn.querySelector(".icon-eye");
      var eyeOff = btn.querySelector(".icon-eye-off");
      if (eye && eyeOff) {
        eye.hidden = show;
        eyeOff.hidden = !show;
      }
    });
  }

  function initPasswordRules() {
    document.querySelectorAll("[data-password-rules]").forEach(function (list) {
      var primarySel = list.getAttribute("data-password-primary");
      var confirmSel = list.getAttribute("data-password-confirm");
      var primary = primarySel ? document.querySelector(primarySel) : null;
      var confirm = confirmSel ? document.querySelector(confirmSel) : null;
      if (!primary) return;

      var lengthRule = list.querySelector('[data-rule="length"]');
      var numericRule = list.querySelector('[data-rule="numeric"]');
      var matchRule = list.querySelector('[data-rule="match"]');

      var update = function () {
        var val = primary.value || "";
        var confirmVal = confirm ? (confirm.value || "") : "";

        if (lengthRule) {
          lengthRule.classList.toggle("is-met", val.length >= 8);
        }
        if (numericRule) {
          numericRule.classList.toggle("is-met", val.length > 0 && !/^\d+$/.test(val));
        }
        if (matchRule) {
          var matched = val.length > 0 && confirmVal.length > 0 && val === confirmVal;
          var mismatch = confirmVal.length > 0 && val !== confirmVal;
          matchRule.classList.toggle("is-met", matched);
          matchRule.classList.toggle("is-mismatch", mismatch);
        }
      };

      primary.addEventListener("input", update);
      if (confirm) confirm.addEventListener("input", update);
      update();
    });
  }

  function initOtpCodeInputs(containerSelector, hiddenSelector, formSelector) {
    var container = document.querySelector(containerSelector);
    var hidden = document.querySelector(hiddenSelector);
    var form = document.querySelector(formSelector);
    if (!container || !hidden) return;

    var boxes = Array.prototype.slice.call(container.querySelectorAll(".code-input"));
    if (!boxes.length) return;

    var sync = function () {
      hidden.value = boxes.map(function (b) { return b.value; }).join("");
    };

    boxes.forEach(function (box, i) {
      box.addEventListener("input", function () {
        var digits = (box.value || "").replace(/\D/g, "");
        if (digits.length > 1) {
          for (var j = 0; j < digits.length && i + j < boxes.length; j += 1) {
            boxes[i + j].value = digits[j];
          }
          sync();
          boxes[Math.min(i + digits.length, boxes.length - 1)].focus();
          return;
        }
        box.value = digits;
        sync();
        if (box.value && boxes[i + 1]) boxes[i + 1].focus();
      });

      box.addEventListener("keydown", function (e) {
        if (e.key === "Backspace" && !box.value && boxes[i - 1]) boxes[i - 1].focus();
        if (e.key === "ArrowLeft" && boxes[i - 1]) boxes[i - 1].focus();
        if (e.key === "ArrowRight" && boxes[i + 1]) boxes[i + 1].focus();
      });

      box.addEventListener("paste", function (e) {
        var text = (e.clipboardData || window.clipboardData)
          .getData("text").replace(/\D/g, "").slice(0, boxes.length);
        if (!text) return;
        e.preventDefault();
        boxes.forEach(function (b, j) { b.value = text[j] || ""; });
        sync();
        boxes[Math.min(text.length, boxes.length - 1)].focus();
      });
    });

    if (form) form.addEventListener("submit", sync);
    sync();
  }

  function init() {
    initPasswordToggles();
    initPasswordRules();

    // Standalone Admin Mode toggle (by ID)
    var toggle = document.getElementById("toggle-password");
    var pw = document.getElementById("admin-password");
    if (toggle && pw && !toggle.hasAttribute("data-toggle-password")) {
      toggle.addEventListener("click", function () {
        var show = pw.type === "password";
        pw.type = show ? "text" : "password";
        toggle.setAttribute("aria-pressed", String(show));
        toggle.setAttribute("aria-label", show ? "Hide password" : "Show password");
      });
    }

    // OTP code inputs: Admin Mode + Password Reset Verify
    initOtpCodeInputs("#admin-mode-form .code-inputs", "#admin-code", "#admin-mode-form");
    initOtpCodeInputs("[data-code-inputs]", "#full-code", "#verify-form");

    // Admin Mode resend countdown (only present when the view passes resend_url)
    var timer = document.getElementById("resend-timer");
    var wait = document.getElementById("resend-wait");
    var link = document.getElementById("resend-link");
    if (timer && wait && link) {
      var left = 45;
      var tick = setInterval(function () {
        left -= 1;
        if (left <= 0) {
          clearInterval(tick);
          wait.hidden = true;
          link.hidden = false;
        } else {
          timer.textContent = "0:" + String(left).padStart(2, "0");
        }
      }, 1000);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
