(() => {
  for (const form of document.querySelectorAll(".admin-user-roles-form")) {
    const superInput = form.querySelector('input[data-role-name="Super Admin"]');
    const roleAdminInput = form.querySelector('input[data-role-name="Role Admin"]');
    const userAdminInput = form.querySelector('input[data-role-name="User Admin"]');
    if (!superInput) continue;

    superInput.addEventListener("change", () => {
      if (!superInput.checked) return;
      if (roleAdminInput) roleAdminInput.checked = false;
      if (userAdminInput) userAdminInput.checked = false;
    });

    for (const limitedInput of [roleAdminInput, userAdminInput]) {
      if (!limitedInput) continue;
      limitedInput.addEventListener("change", () => {
        if (limitedInput.checked) superInput.checked = false;
      });
    }
  }
})();
