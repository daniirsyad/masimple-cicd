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

  // --- Run detail page (workflows/run.html) — polls run_status() and
  // re-renders the whole step table each tick, since steps' WorkflowStepRun
  // rows only start existing once the orchestrator actually reaches them
  // (see workflow.worker._start_step), not all up front. Stops once the
  // run reaches a terminal status. ---
  const runPage = document.getElementById("workflow-run-page");
  if (!runPage) return;

  const statusUrl = runPage.dataset.statusUrl;
  const statusBadge = document.getElementById("run-status-badge");
  const stepsTableBody = document.getElementById("workflow-run-steps-body");

  const TERMINAL_STATUSES = ["success", "failed", "completed_with_failures", "skipped"];
  // Twin of STATUS_WORDS in app/utils/status_words.py (the status_word filter).
  const STATUS_WORDS = {
    success: "Succeeded",
    failed: "Failed",
    partial_failure: "Partly failed",
    completed_with_failures: "Finished with failures",
    running: "Running",
    queued: "Queued",
    waiting: "Waiting its turn",
    skipped: "Skipped",
    awaiting_review: "Waiting for review",
  };

  // The "Awaiting Review" panel (workflows/run.html) is server-rendered
  // once, outside #workflow-run-steps-body, so it never gets wiped by
  // poll()'s innerHTML replacement below — but that also means it can't
  // appear on its own once a step transitions into "awaiting_review" while
  // this page is already open. Reload once, the first time that happens,
  // rather than re-implementing the whole review form in JS.
  let hadAwaitingReview = runPage.dataset.hasAwaitingReview === "true";

  function badgeClass(status) {
    if (status === "success") return "badge-success";
    if (status === "failed" || status === "completed_with_failures") return "badge-error";
    if (status === "awaiting_review") return "badge-warning";
    return "badge-info";
  }

  function renderStepRun(stepRun) {
    const row = document.createElement("tr");
    row.className = "workflow-step-run-row";
    row.dataset.stepRunId = stepRun.id;

    const [typeBadgeClass, typeLabel] = {
      build: ["badge-primary", "Build"],
      check: ["badge-secondary", "Check"],
    }[stepRun.step_type] || ["badge-info", "Deploy"];

    let detailsHtml = "";
    if (stepRun.error) {
      detailsHtml += `<span class="text-error"></span>`;
    }
    if (stepRun.link) {
      detailsHtml += `<a class="link link-primary"></a>`;
    }

    row.innerHTML = `
      <td></td>
      <td><span class="badge ${typeBadgeClass} badge-sm">${typeLabel}</span></td>
      <td><span class="step-run-status badge badge-sm ${badgeClass(stepRun.status)}"></span></td>
      <td class="step-run-details text-xs">${detailsHtml}</td>
    `;

    row.children[0].textContent = stepRun.step_order + 1;
    row.querySelector(".step-run-status").textContent = STATUS_WORDS[stepRun.status] || stepRun.status;
    if (stepRun.error) {
      row.querySelector(".step-run-details .text-error").textContent = stepRun.error;
    }
    if (stepRun.link) {
      const link = row.querySelector(".step-run-details a");
      link.href = stepRun.link.url;
      link.textContent = stepRun.link.label;
    }
    const dotClasses = { success: "status-dot-success", failed: "status-dot-error" };
    (stepRun.check_results || []).forEach((result) => {
      const line = document.createElement("div");
      line.className = "flex items-baseline gap-1.5";
      const dot = document.createElement("span");
      dot.className = `status-dot shrink-0 ${dotClasses[result.status] || ""}`;
      const text = document.createElement("span");
      text.textContent = `${result.manifest} on ${result.server}: ${result.message || "Checking..."}`;
      line.append(dot, text);
      row.querySelector(".step-run-details").append(line);
    });

    return row;
  }

  // Captured once: a poll still chained after leaving the page sees it aborted and stops.
  const signal = pageSignal();
  function poll() {
    fetch(statusUrl, { signal })
      .then((response) => response.json())
      .then((data) => {
        const nowAwaitingReview = data.step_runs.some((stepRun) => stepRun.status === "awaiting_review");
        if (nowAwaitingReview && !hadAwaitingReview) {
          refreshPage();
          return;
        }
        hadAwaitingReview = nowAwaitingReview;
        // A waiting run's notes (what it waits for, why it was skipped) are
        // server-rendered: reload once when it starts or is skipped.
        if (runPage.dataset.initialStatus === "waiting" && data.status !== "waiting") {
          refreshPage();
          return;
        }

        statusBadge.textContent = STATUS_WORDS[data.status] || data.status;
        statusBadge.className = `badge ${badgeClass(data.status)}`;

        stepsTableBody.innerHTML = "";
        data.step_runs
          .sort((a, b) => a.step_order - b.step_order)
          .forEach((stepRun) => stepsTableBody.appendChild(renderStepRun(stepRun)));

        if (!TERMINAL_STATUSES.includes(data.status)) {
          setTimeout(poll, 2000);
        }
      })
      .catch(() => {
        if (!signal.aborted) setTimeout(poll, 2000);
      });
  }

  poll();
});
