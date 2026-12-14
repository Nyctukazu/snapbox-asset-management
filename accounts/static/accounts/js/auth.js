/* ---------- Admin mode dialog ---------- */
(function () {
  "use strict";

  function init() {
    // Step 1: show / hide password
    var toggle = document.getElementById("toggle-password");
    var pw = document.getElementById("admin-password");
    if (toggle && pw) {
      toggle.addEventListener("click", function () {
        var show = pw.type === "password";
        pw.type = show ? "text" : "password";
        toggle.setAttribute("aria-pressed", String(show));
        toggle.setAttribute("aria-label", show ? "Hide password" : "Show password");
      });
    }

    // Step 2: six digit boxes -> hidden "code" input
    var hidden = document.getElementById("admin-code");
    var form = document.getElementById("admin-mode-form");
    if (hidden && form) {
      var boxes = Array.prototype.slice.call(form.querySelectorAll(".code-input"));
      var sync = function () {
        hidden.value = boxes.map(function (b) { return b.value; }).join("");
      };

      boxes.forEach(function (box, i) {
        box.addEventListener("input", function () {
          box.value = box.value.replace(/\D/g, "").slice(-1);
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
            .getData("text").replace(/\D/g, "").slice(0, 6);
          if (!text) return;
          e.preventDefault();
          boxes.forEach(function (b, j) { b.value = text[j] || ""; });
          sync();
          boxes[Math.min(text.length, 5)].focus();
        });
      });

      form.addEventListener("submit", sync);

      // Resend countdown (only present when the view passes resend_url)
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
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();