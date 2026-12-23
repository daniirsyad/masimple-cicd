onPageReady(() => {
  // --- Workflows index page (workflows/index.html) — polls statuses() and
  // reloads once a workflow's latest-run status actually changes, same
  // "only reload on a real state change" pattern as images-status.js
  // (rather than re-rendering the whole table client-side, which would
  // duplicate index.html's Jinja markup — badge classes, links, dashes —
  // in JS too). ---
  const workflowsIndexPage = document.getElementById("workflows-index-page");
  if (workflowsIndexPage) {
    const indexStatusUrl = workflowsIndexPage.dataset.statusUrl;
    let lastIndexSnapshot = null;

    function pollIndexStatuses() {
      fetch(indexStatusUrl, { signal: pageSignal() })
        .then((response) => response.json())
        .then((data) => {
          const snapshot = JSON.stringify(data);
          if (lastIndexSnapshot !== null && snapshot !== lastIndexSnapshot) {
            refreshPage();
            return;
          }
          lastIndexSnapshot = snapshot;
        })
        .catch(() => {});
    }
    pollIndexStatuses();
    pageInterval(pollIndexStatuses, 5000);
  }

  // --- Run in order (workflows/index.html): ticking a workflow gives it the
  // next number, which is its place in the run order; unticking moves the
  // ones after it up. The bar lists the order; its Run button opens the
  // confirm dialog, where the order can still be dragged, and that form
  // posts workflow_ids in order to run_in_order(). The ticks are kept in
  // sessionStorage so a status refresh (refreshPage) doesn't lose them. ---
  const runBar = document.querySelector(".wf-run-bar");
  if (runBar) {
    const STORE_KEY = "workflows:run-order";
    const nameOf = new Map(
      [...document.querySelectorAll(".wf-pick")].map((button) => [button.dataset.workflowId, button.dataset.name])
    );
    let picked = JSON.parse(sessionStorage.getItem(STORE_KEY) || "[]").filter((id) => nameOf.has(id));

    const chip = (number, name) => {
      const li = document.createElement("li");
      li.className = "wf-run-chip";
      const badge = document.createElement("span");
      badge.className = "wf-run-chip-number";
      badge.textContent = number;
      li.append(badge, name);
      return li;
    };

    function render() {
      sessionStorage.setItem(STORE_KEY, JSON.stringify(picked));
      document.querySelectorAll(".wf-pick").forEach((button) => {
        const name = button.dataset.name;
        const number = picked.indexOf(button.dataset.workflowId) + 1;
        button.textContent = number ? String(number) : "";
        button.setAttribute("aria-pressed", number ? "true" : "false");
        button.setAttribute(
          "aria-label",
          number ? `Untick ${name}, number ${number} in the run order` : `Tick ${name} to add it to the run order`
        );
        button.closest("tr").classList.toggle("is-picked", !!number);
      });
      runBar.classList.toggle("hidden", picked.length === 0);
      document.getElementById("wf-run-bar-list").replaceChildren(
        ...picked.map((id, index) => chip(index + 1, nameOf.get(id)))
      );
      document.getElementById("wf-run-bar-run").textContent =
        picked.length === 1 ? "Run 1 workflow" : `Run ${picked.length} in order`;
    }

    document.querySelectorAll(".wf-pick").forEach((button) => {
      button.addEventListener("click", () => {
        const id = button.dataset.workflowId;
        picked = picked.includes(id) ? picked.filter((other) => other !== id) : [...picked, id];
        render();
      });
    });

    document.querySelectorAll(".wf-pick-group").forEach((button) => {
      button.addEventListener("click", () => {
        const ids = [...button.closest(".workflow-group").querySelectorAll(".wf-pick")].map((b) => b.dataset.workflowId);
        picked = [...picked, ...ids.filter((id) => !picked.includes(id))];
        render();
      });
    });

    document.getElementById("wf-run-bar-clear").addEventListener("click", () => {
      picked = [];
      render();
    });

    const modal = document.getElementById("run-in-order-modal");
    const modalList = document.getElementById("run-in-order-list");
    const dragHandle =
      '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M9 6h.01M9 12h.01M9 18h.01M15 6h.01M15 12h.01M15 18h.01"/></svg>';

    function syncModalTitle() {
      const count = modalList.children.length;
      document.getElementById("run-in-order-title").textContent =
        count === 1 ? "Run 1 workflow" : `Run ${count} workflows in order`;
      document.getElementById("run-in-order-submit").textContent = count === 1 ? "Run it" : `Run ${count} in order`;
    }

    document.getElementById("wf-run-bar-run").addEventListener("click", () => {
      modalList.replaceChildren(
        ...picked.map((id) => {
          const li = document.createElement("li");
          li.className = "wf-order-item";
          li.innerHTML = `<span class="drag-handle cursor-grab text-base-content/40" title="Drag to change the order">${dragHandle}</span><span class="row-order wf-run-chip-number"></span><span class="flex-1 font-semibold"></span><input type="hidden" name="workflow_ids">`;
          li.children[2].textContent = nameOf.get(id);
          li.children[3].value = id;
          return li;
        })
      );
      syncModalTitle();
      modal.showModal();
    });

    if (typeof Sortable !== "undefined") {
      new Sortable(modalList, {
        handle: ".drag-handle",
        animation: 150,
        onEnd: () => {
          // The dialog's order becomes the picked order too.
          picked = [...modalList.querySelectorAll("input[name=workflow_ids]")].map((input) => input.value);
          render();
        },
      });
    }

    // Once submitted, the ticks have done their job.
    modal.querySelector("form").addEventListener("submit", () => sessionStorage.removeItem(STORE_KEY));

    render();
  }
});
