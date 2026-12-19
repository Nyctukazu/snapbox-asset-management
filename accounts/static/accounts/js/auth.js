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
      btn.classList.toggle("is-revealed", show);
      btn.classList.remove("is-blinking");
      void btn.offsetWidth;
      btn.classList.add("is-blinking");
    });
  }

  function initPasswordRules() {
    var DIGIT_RE = /\d/;
    var SPECIAL_RE = /[^A-Za-z0-9\s]/;

    document.querySelectorAll("[data-password-rules]").forEach(function (list) {
      var primarySel = list.getAttribute("data-password-primary");
      var confirmSel = list.getAttribute("data-password-confirm");
      var maxLen = parseInt(list.getAttribute("data-password-max") || "128", 10);
      var primary = primarySel ? document.querySelector(primarySel) : null;
      var confirm = confirmSel ? document.querySelector(confirmSel) : null;
      if (!primary) return;

      var lengthRule = list.querySelector('[data-rule="length"]');
      var digitRule = list.querySelector('[data-rule="digit"]');
      var specialRule = list.querySelector('[data-rule="special"]');
      var matchRule = list.querySelector('[data-rule="match"]');
      var form = list.closest("form");
      var clientError = list.nextElementSibling && list.nextElementSibling.hasAttribute("data-password-client-error")
        ? list.nextElementSibling
        : (form ? form.querySelector("[data-password-client-error]") : null);

      var clearClientError = function () {
        if (clientError) {
          clientError.textContent = "";
          clientError.hidden = true;
        }
      };

      var evaluate = function () {
        var val = primary.value || "";
        var confirmVal = confirm ? (confirm.value || "") : "";
        var hasLength = val.length >= 8 && val.length <= maxLen;
        var tooLong = val.length > maxLen;
        var hasDigit = DIGIT_RE.test(val);
        var hasSpecial = SPECIAL_RE.test(val);
        var matched = val.length > 0 && confirmVal.length > 0 && val === confirmVal;
        var mismatch = confirmVal.length > 0 && val !== confirmVal;

        if (lengthRule) {
          lengthRule.classList.toggle("is-met", hasLength);
          lengthRule.classList.toggle("is-mismatch", tooLong);
        }
        if (digitRule) {
          digitRule.classList.toggle("is-met", hasDigit);
        }
        if (specialRule) {
          specialRule.classList.toggle("is-met", hasSpecial);
        }
        if (matchRule) {
          matchRule.classList.toggle("is-met", matched);
          matchRule.classList.toggle("is-mismatch", mismatch);
        }

        return {
          val: val,
          confirmVal: confirmVal,
          hasLength: hasLength,
          tooLong: tooLong,
          hasDigit: hasDigit,
          hasSpecial: hasSpecial,
          matched: matched,
        };
      };

      var update = function () {
        clearClientError();
        evaluate();
      };

      primary.addEventListener("input", update);
      if (confirm) confirm.addEventListener("input", update);
      if (form) {
        form.addEventListener("submit", function (e) {
          var state = evaluate();
          var message = "";
          var focusTarget = primary;
          if (state.val.length < 8) {
            message = "Password must be at least 8 characters long.";
          } else if (state.tooLong) {
            message = "Password must be at most " + maxLen + " characters long.";
          } else if (!state.hasDigit) {
            message = "Password must contain at least 1 digit.";
          } else if (!state.hasSpecial) {
            message = "Password must contain at least 1 special character.";
          } else if (confirm && state.val !== state.confirmVal) {
            message = "Passwords don't match.";
            focusTarget = confirm;
          }
          if (message) {
            e.preventDefault();
            if (clientError) {
              clientError.textContent = message;
              clientError.hidden = false;
            }
            if (focusTarget) focusTarget.focus();
          }
        });
      }
      evaluate();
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

  var REGISTER_DRAFT_KEY = "snapbox.register.draft";
  var REGISTER_DRAFT_FIELDS = ["first_name", "last_name", "email"];

  function clearRegisterDraft() {
    try {
      sessionStorage.removeItem(REGISTER_DRAFT_KEY);
    } catch (err) {
      // Ignore storage errors (private mode / disabled storage).
    }
  }

  function initRegisterDraft() {
    var form = document.querySelector("form[data-register-draft]");
    if (!form) {
      if (/\/(login|register\/verify)\/?$/.test(window.location.pathname)) {
        clearRegisterDraft();
      }
      return;
    }

    var saveDraft = function () {
      try {
        var payload = {};
        REGISTER_DRAFT_FIELDS.forEach(function (name) {
          var field = form.querySelector('[name="' + name + '"]');
          if (field) payload[name] = field.value || "";
        });
        sessionStorage.setItem(REGISTER_DRAFT_KEY, JSON.stringify(payload));
      } catch (err) {
        // Ignore storage errors.
      }
    };

    try {
      var raw = sessionStorage.getItem(REGISTER_DRAFT_KEY);
      if (raw) {
        var saved = JSON.parse(raw);
        REGISTER_DRAFT_FIELDS.forEach(function (name) {
          var field = form.querySelector('[name="' + name + '"]');
          if (field && !field.value && typeof saved[name] === "string") {
            field.value = saved[name];
          }
        });
      }
    } catch (err) {
      // Ignore storage errors.
    }

    REGISTER_DRAFT_FIELDS.forEach(function (name) {
      var field = form.querySelector('[name="' + name + '"]');
      if (field) field.addEventListener("input", saveDraft);
    });

    // Run after initPasswordRules so prevented submits keep the draft intact.
    form.addEventListener("submit", function (e) {
      if (!e.defaultPrevented) {
        clearRegisterDraft();
      }
    });
  }

  function initTermsModal() {
    var modal = document.getElementById("terms-modal");
    var triggers = document.querySelectorAll("[data-open-terms-modal]");
    if (!modal || !triggers.length) return;

    var closeBtn = modal.querySelector("button[data-terms-close]");
    var acceptBtn = modal.querySelector("[data-terms-accept]");
    var declineBtn = modal.querySelector("[data-terms-decline]");
    var closeTargets = modal.querySelectorAll("[data-terms-close]");
    var termsCheckbox = document.querySelector('input[name="terms"]');
    var lastTrigger = null;

    var closeModal = function () {
      modal.hidden = true;
      document.body.style.overflow = "";
      if (lastTrigger && typeof lastTrigger.focus === "function") {
        lastTrigger.focus();
      }
    };

    var openModal = function (trigger) {
      lastTrigger = trigger;
      modal.hidden = false;
      document.body.style.overflow = "hidden";
      if (closeBtn) closeBtn.focus();
    };

    triggers.forEach(function (link) {
      link.addEventListener("click", function (e) {
        if (
          e.defaultPrevented ||
          e.button !== 0 ||
          e.ctrlKey ||
          e.metaKey ||
          e.shiftKey ||
          e.altKey
        ) {
          return;
        }
        e.preventDefault();
        openModal(link);
      });
    });

    closeTargets.forEach(function (el) {
      el.addEventListener("click", closeModal);
    });

    if (acceptBtn) {
      acceptBtn.addEventListener("click", function () {
        if (termsCheckbox) {
          termsCheckbox.checked = true;
          termsCheckbox.dispatchEvent(new Event("change", { bubbles: true }));
        }
        closeModal();
      });
    }

    if (declineBtn) {
      declineBtn.addEventListener("click", function () {
        if (termsCheckbox) {
          termsCheckbox.checked = false;
          termsCheckbox.dispatchEvent(new Event("change", { bubbles: true }));
        }
        closeModal();
      });
    }

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !modal.hidden) {
        closeModal();
      }
    });
  }

  function init() {
    initPasswordToggles();
    initPasswordRules();
    initRegisterDraft();
    initTermsModal();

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
