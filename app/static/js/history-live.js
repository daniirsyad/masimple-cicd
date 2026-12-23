// Releases and Deployment Runs: keeps the "what's happening now" line current
// and refreshes the page when something it shows has changed.
onPageReady(() => {
  const live = document.querySelector("[data-live]");
  if (!live) return;
  const signal = pageSignal();
  const main = document.querySelector("main");

  // A refresh swaps the whole page: put back what was open, and slide each
  // server's flag from the version it was on to the one it is on now.
  const place = location.pathname + (new URLSearchParams(location.search).get("app") || "");
  const kept = window.historyPageKept;
  window.historyPageKept = null;
  if (kept?.place === place) {
    kept.open.forEach((name) => main.querySelector(`[data-keep-open="${name}"]`)?.setAttribute("open", ""));
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
      main.querySelectorAll("[data-flag]").forEach((flag) => {
        const from = kept.flags[flag.dataset.flag];
        const moved = from === undefined ? 0 : from - (flag.getBoundingClientRect().top + scrollY);
        if (Math.abs(moved) > 40) {
          flag.animate([{ transform: `translateY(${moved}px)` }, { transform: "none" }], {
            duration: 750,
            easing: "cubic-bezier(.3,.8,.3,1)",
          });
        }
      });
    }
  }
  onPageLeave(() => {
    window.historyPageKept = {
      place,
      open: [...main.querySelectorAll("[data-keep-open][open]")].map((el) => el.dataset.keepOpen),
      flags: Object.fromEntries(
        [...main.querySelectorAll("[data-flag]")].map((el) => [el.dataset.flag, el.getBoundingClientRect().top + scrollY]),
      ),
    };
  });

  const text = live.querySelector("[data-live-text]");
  const log = live.querySelector("[data-live-log]");
  const toEnd = () => log && (log.scrollTop = log.scrollHeight);
  live.querySelector("details")?.addEventListener("toggle", toEnd);
  toEnd();

  // Not while someone is typing or reading a dialog: the next poll tries again.
  const inUse = () => document.querySelector("dialog[open]") || document.activeElement?.matches("main input, main select");
  let refreshing = false;
  pageInterval(() => {
    if (refreshing) return;
    fetch(live.dataset.liveUrl, { signal })
      .then((response) => response.json())
      .then((data) => {
        if (data.snapshot !== live.dataset.liveSnapshot) {
          if (inUse() || refreshing) return;
          refreshing = true;
          refreshPage();
          // A failed refresh leaves this page showing: try again later.
          setTimeout(() => (refreshing = false), 10000);
          return;
        }
        text.textContent = data.text;
        if (log && log.textContent !== data.log) {
          log.textContent = data.log;
          toEnd();
        }
      })
      .catch(() => {});
  }, 3000);

  // Filters apply as soon as one is chosen; the search on Enter.
  const filters = main.querySelector("[data-filters]");
  filters?.addEventListener("change", (event) => {
    if (event.target.name === "when") {
      const dates = event.target.value === "dates";
      filters.querySelector("[data-dates]").hidden = !dates;
      if (dates) return;
      filters.querySelectorAll("[type=date]").forEach((input) => (input.value = ""));
    }
    if (event.target.type !== "search") filters.requestSubmit();
  });

  // Releases: the confirm dialog opens at once, and htmx fills it.
  const dialog = document.getElementById("move-dialog");
  main.querySelectorAll("[data-move]").forEach((button) =>
    button.addEventListener("click", () => {
      showLoading(dialog.querySelector("[data-move-body]"), "Checking what would change...");
      dialog.showModal();
    }),
  );
  main.querySelectorAll("[data-copy]").forEach((button) =>
    button.addEventListener("click", async () => {
      await copyText(button.dataset.copy); // js/copy-to-clipboard.js
      button.textContent = "Copied";
    }),
  );
});
