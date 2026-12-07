(() => {
  const openBtn = document.getElementById("ds-open-modal");
  const backdrop = document.getElementById("ds-modal-backdrop");
  const closeBtn = document.getElementById("ds-close-modal");
  const cancelBtn = document.getElementById("ds-cancel-modal");
  const confirmBtn = document.getElementById("ds-confirm-modal");
  const toastBtn = document.getElementById("ds-trigger-toast");
  const toastSlot = document.getElementById("ds-live-toast-slot");

  function closeModal() {
    if (backdrop) {
      backdrop.hidden = true;
    }
    if (openBtn) {
      openBtn.focus();
    }
  }

  if (openBtn && backdrop) {
    openBtn.addEventListener("click", () => {
      backdrop.hidden = false;
      if (closeBtn) {
        closeBtn.focus();
      }
    });
  }

  [closeBtn, cancelBtn, confirmBtn].forEach((btn) => {
    if (btn) {
      btn.addEventListener("click", closeModal);
    }
  });

  if (backdrop) {
    backdrop.addEventListener("click", (ev) => {
      if (ev.target === backdrop) {
        closeModal();
      }
    });
  }

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && backdrop && !backdrop.hidden) {
      closeModal();
    }
  });

  if (toastBtn && toastSlot) {
    toastBtn.addEventListener("click", () => {
      toastSlot.textContent = "";
      const toast = document.createElement("div");
      toast.className = "toast toast-info";

      const body = document.createElement("div");
      body.className = "toast-body";
      const wrap = document.createElement("div");
      const title = document.createElement("div");
      title.className = "toast-title";
      title.textContent = "Design system toast";
      const desc = document.createElement("div");
      desc.className = "toast-desc";
      desc.textContent = "Announced politely via aria-live without blocking focus.";
      wrap.append(title, desc);
      body.appendChild(wrap);

      const dismiss = document.createElement("button");
      dismiss.type = "button";
      dismiss.className = "btn btn-ghost";
      dismiss.textContent = "Dismiss";
      dismiss.addEventListener("click", () => {
        toastSlot.textContent = "";
      });

      toast.append(body, dismiss);
      toastSlot.appendChild(toast);
    });
  }
})();
