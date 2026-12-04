// "Check pods" dialog (partials/_pod_check_dialog.html), shared by
// Deployment Manifests and the Deployment Runs detail page.
// PodCheck.opener() returns (manifestIds) => void, or null when this page
// has no dialog (no deployment.check permission). It queues a read-only
// check, then polls it until done. Cluster text goes in as text, never HTML.
window.PodCheck = {
  opener() {
    const modal = document.getElementById("pod-check-modal");
    if (!modal) return null;
    const contentEl = document.getElementById("pod-check-content");
    const signal = pageSignal();
    let current = 0; // a newer check (or closing) stops the older one's polling

    function el(tag, className, text) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    }

    function resultBlock(result) {
      const block = el("div", "flex flex-col gap-0.5 border-t border-base-200 pt-2 first:border-t-0 first:pt-0");
      const head = el("div", "flex items-center gap-2");
      const dot = { success: "status-dot-success", failed: "status-dot-error" }[result.status];
      head.append(dot ? el("span", `status-dot ${dot}`) : el("span", "loading loading-spinner loading-xs"));
      head.append(el("span", "font-medium", `${result.manifest} on ${result.server}`));
      block.append(head);
      block.append(el("div", "pl-6 text-xs text-base-content/70", result.message || "Checking..."));
      result.workloads.forEach((w) => {
        const line = `${w.kind} ${w.name}: ${w.ready} of ${w.desired} ready${w.pod_problem ? ` (${w.pod_problem})` : ""}`;
        block.append(el("div", "pl-6 font-mono text-[0.7rem] text-base-content/60", line));
      });
      return block;
    }

    function poll(url, token) {
      if (token !== current || !modal.open) return;
      fetch(url, { signal })
        .then((r) => {
          if (!r.ok) throw new Error();
          return r.json();
        })
        .then((data) => {
          if (token !== current) return;
          contentEl.replaceChildren();
          if (data.error) contentEl.append(el("div", "text-error", data.error));
          data.results.forEach((result) => contentEl.append(resultBlock(result)));
          if (data.status === "queued" || data.status === "running") setTimeout(() => poll(url, token), 2000);
        })
        .catch(() => {
          if (!signal.aborted) contentEl.textContent = "Couldn't read the check. Try again.";
        });
    }

    modal.addEventListener("close", () => {
      current += 1;
    });

    return (manifestIds) => {
      const token = ++current;
      showLoading(contentEl, "Checking the pods on each server...");
      modal.showModal();
      const body = new URLSearchParams();
      manifestIds.forEach((id) => body.append("manifest_ids", id));
      fetch(modal.dataset.startUrl, {
        method: "POST",
        headers: { "X-CSRFToken": modal.dataset.csrf, "Content-Type": "application/x-www-form-urlencoded" },
        body,
        signal,
      })
        .then((r) => r.json())
        .then((data) => {
          if (!data.ok) throw new Error(data.error || "Couldn't start the check. Try again.");
          poll(data.status_url, token);
        })
        .catch((error) => {
          if (!signal.aborted) contentEl.textContent = error.message || "Couldn't start the check. Try again.";
        });
    };
  },
};
