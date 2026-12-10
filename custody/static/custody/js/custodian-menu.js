
document.addEventListener("DOMContentLoaded", function () {

    const drawer = document.getElementById(
        "custodian-menu-drawer"
    );

    if (!drawer) return;

    const desktopButton = document.getElementById(
        "custodian-menu-open"
    );

    const bottomNav = document.querySelector(".bottom-nav");

    const closeButtons = drawer.querySelectorAll(
        "[data-close-custodian-menu]"
    );

    const closeButton = drawer.querySelector(
        "button[data-close-custodian-menu]"
    );

    let previousOverflow = "";
    let lastTrigger = null;

    function openMenu(trigger) {

        if (!drawer.hidden) return;

        lastTrigger = trigger;
        previousOverflow = document.body.style.overflow;

        drawer.hidden = false;
        drawer.classList.add("is-open");

        document.body.style.overflow = "hidden";

        if (trigger) {
            trigger.setAttribute("aria-expanded", "true");
        }

        if (closeButton) {
            closeButton.focus();
        }
    }

    function closeMenu() {

        drawer.classList.remove("is-open");
        drawer.hidden = true;

        document.body.style.overflow = previousOverflow;

        if (lastTrigger) {
            lastTrigger.setAttribute("aria-expanded", "false");
            lastTrigger.focus();
        }
    }

    // Desktop hamburger menu
    if (desktopButton) {
        desktopButton.addEventListener("click", function (event) {
            event.preventDefault();
            openMenu(desktopButton);
        });
    }

    // Mobile bottom navigation menu
    if (bottomNav) {

        bottomNav.querySelectorAll("a, button").forEach(function (item) {

            const label = (
                item.getAttribute("aria-label") || ""
            ).trim().toLowerCase();

            const text = item.textContent.trim().toLowerCase();

            if (
                text === "menu" ||
                label === "menu" ||
                label === "open menu"
            ) {

                item.setAttribute(
                    "aria-controls",
                    "custodian-menu-drawer"
                );

                item.setAttribute("aria-expanded", "false");

                item.addEventListener("click", function (event) {
                    event.preventDefault();
                    openMenu(item);
                });
            }
        });
    }

    // Close button and backdrop
    closeButtons.forEach(function (button) {
        button.addEventListener("click", closeMenu);
    });

    // Keyboard controls
    document.addEventListener("keydown", function (event) {

        if (drawer.hidden) return;

        if (event.key === "Escape") {
            closeMenu();
        }

        if (event.key === "Tab") {

            const focusable = drawer.querySelectorAll(
                "a[href], button:not([disabled])"
            );

            const first = focusable[0];
            const last = focusable[focusable.length - 1];

            if (!first || !last) return;

            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (
                !event.shiftKey &&
                document.activeElement === last
            ) {
                event.preventDefault();
                first.focus();
            }
        }
    });

});
