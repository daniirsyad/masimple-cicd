// Helm charts from a Git repository: the status line that says what a chart
// deploys ("Deploys web 1.2.0 from main at commit abc1234, ..."), shared by
// the Helm Charts page's Add/Edit dialogs and the manifest form's Chart step.
// Each check fetches the repository, so it runs on change, never per key.
window.GitChart = (() => {
  function inspect(params) {
    const query = new URLSearchParams(params).toString();
    return fetch(`/helm-charts/git/inspect?${query}`, { signal: pageSignal() })
      .then((response) => response.json())
      .catch((err) => (err.name === "AbortError" ? null : { ok: false, error: "Couldn't reach the server. Try again." }));
  }

  function mono(text) {
    const span = document.createElement("span");
    span.className = "font-mono";
    span.textContent = text;
    return span;
  }

  // tone: "success" | "warning" | "error" | "busy"; parts: strings or nodes.
  function show(statusEl, tone, parts) {
    const tones = {
      success: ["bg-success/10", "bg-success"],
      warning: ["bg-warning/15", "bg-warning"],
      error: ["bg-error/10", "bg-error"],
      busy: ["bg-base-200/60 text-base-content/70", ""],
    };
    const [box, dot] = tones[tone];
    const line = document.createElement("div");
    line.className = `flex items-start gap-2 rounded-lg px-3 py-2 text-sm ${box}`;
    const marker = document.createElement("span");
    marker.className = tone === "busy" ? "loading loading-spinner loading-xs mt-0.5 shrink-0" : `mt-1.5 inline-block h-2 w-2 shrink-0 rounded-full ${dot}`;
    const text = document.createElement("div");
    text.append(...parts);
    line.append(marker, text);
    statusEl.replaceChildren(line);
    statusEl.classList.remove("hidden");
  }

  function showBusy(statusEl, what) {
    show(statusEl, "busy", [`Reading ${what}...`]);
  }

  // onPickFolder(folder): offered as links when the folder holds no chart
  // but others on the branch do; omitted where there's no folder to set.
  function showResult(statusEl, data, ref, onPickFolder) {
    if (!data) return;
    if (!data.ok) {
      show(statusEl, "error", [data.error]);
      return;
    }
    const chart = data.chart;
    if (chart) {
      show(statusEl, "success", [
        "Deploys ", mono(`${chart.name} ${chart.version}`.trim()), " from ", mono(ref), " at commit ",
        mono(chart.commit), `, “${chart.subject}”, ${chart.when}.`,
      ]);
      return;
    }
    const parts = [data.error];
    if (onPickFolder && data.charts.length) {
      parts.push(" Charts on this branch: ");
      data.charts.forEach((folder, index) => {
        const link = document.createElement("button");
        link.type = "button";
        link.className = "link font-mono";
        link.textContent = folder || "(repository root)";
        link.addEventListener("click", () => onPickFolder(folder));
        parts.push(link, index < data.charts.length - 1 ? ", " : ".");
      });
    }
    show(statusEl, data.charts.length ? "warning" : "error", parts);
  }

  function fillDatalist(datalist, values) {
    if (!datalist) return;
    datalist.replaceChildren(...values.map((value) => Object.assign(document.createElement("option"), { value })));
  }

  // The Helm Charts page's Add/Edit dialogs: suggestions for branch/tag and
  // folder from the repository, and the status line, after each change.
  function wireForm(form) {
    const repo = form.querySelector(".git-chart-repo");
    const ref = form.querySelector(".git-chart-ref");
    const path = form.querySelector(".git-chart-path");
    const status = form.querySelector(".git-chart-status");
    let latest = 0;

    async function check() {
      if (!repo.value) {
        status.classList.add("hidden");
        return;
      }
      const request = ++latest;
      showBusy(status, repo.options[repo.selectedIndex].text);
      const data = await inspect({ repository_id: repo.value, ref: ref.value, path: path.value });
      if (request !== latest || !data) return; // a newer check is running
      if (data.ok) {
        fillDatalist(form.querySelector(".git-chart-refs"), data.refs);
        fillDatalist(form.querySelector(".git-chart-paths"), data.charts);
        if (!path.value && data.chart) path.value = data.chart.path;
      }
      showResult(status, data, ref.value.trim(), (folder) => {
        path.value = folder;
        check();
      });
    }

    [repo, ref, path].forEach((input) => input.addEventListener("change", check));
    // An Edit dialog, or one reopened after a failed save, checks once opened.
    const dialog = form.closest("dialog");
    if (repo.value && dialog) {
      new MutationObserver(() => {
        if (dialog.open && status.classList.contains("hidden")) check();
      }).observe(dialog, { attributes: true, attributeFilter: ["open"] });
      if (dialog.open) check();
    }
  }

  onPageReady(() => document.querySelectorAll(".git-chart-form").forEach(wireForm));

  return { inspect, showBusy, showResult };
})();
