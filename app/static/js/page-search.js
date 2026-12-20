// Page search: the sidebar's "Search pages" box, Ctrl/⌘ K, or / (when not
// typing) opens the dialog in base.html, which filters the sidebar's own
// links, so it only ever offers pages this user can open. Loaded once in
// <head>: its document listeners last the whole visit, while the dialog
// itself comes with each page's <body>.
(function () {
  let results = []; // the pages listed right now, in sidebar order
  let selected = 0;

  const dialog = () => document.getElementById("page-search");
  const input = () => document.getElementById("page-search-input");
  const list = () => document.getElementById("page-search-results");

  // Labels sit in .sidebar-label spans (partials/sidebar.html), apart from
  // the icons, whose SVGs carry a <title>.
  const labelOf = (node) => node?.querySelector(".sidebar-label")?.textContent.trim() || "";

  function pages() {
    return [...document.querySelectorAll('nav[aria-label="Main menu"] a[href]')].map((link) => ({
      link,
      label: labelOf(link),
      group: labelOf(link.closest("details")?.querySelector("summary")) || "Pages",
      url: link.getAttribute("href"),
    }));
  }

  // Every typed word must appear in the page's name ("dep run" finds
  // Deployment Runs). Only when no name matches do group and URL count, so
  // "build" finds Builders, not every page under Image Builder.
  function matching(query) {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const has = (text) => words.every((word) => text.toLowerCase().includes(word));
    const all = pages();
    const byName = all.filter((page) => has(page.label));
    return byName.length ? byName : all.filter((page) => has(`${page.label} ${page.group} ${page.url}`));
  }

  // Close before a result loads: the dialog hands focus back to where it
  // was, instead of htmx putting it in the next page's hidden search field.
  const closeDialog = () => dialog()?.close();

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function highlight() {
    list()
      .querySelectorAll("[role=option]")
      .forEach((option, i) => {
        const on = i === selected;
        option.setAttribute("aria-selected", String(on));
        option.firstChild.classList.toggle("bg-base-200", on);
        if (on) {
          input().setAttribute("aria-activedescendant", option.id);
          option.scrollIntoView({ block: "nearest" });
        }
      });
  }

  function render() {
    const query = input().value;
    results = matching(query);
    selected = Math.min(selected, Math.max(results.length - 1, 0));
    const ul = list();
    ul.replaceChildren();
    input().removeAttribute("aria-activedescendant");
    if (!results.length) {
      ul.append(
        el("li", "px-4 py-8 text-center text-sm text-base-content/70",
          `No page matches “${query.trim()}”. Try a page name, like Builders or Helm Charts.`),
      );
      return;
    }
    let group = null;
    results.forEach((page, i) => {
      if (page.group !== group) {
        group = page.group;
        const title = el("li", "px-3 pb-1 pt-3 text-xs font-semibold text-base-content/60", group);
        title.setAttribute("role", "presentation");
        ul.append(title);
      }
      const option = el("li");
      option.id = `page-search-option-${i}`;
      option.setAttribute("role", "option");
      const link = el("a", "flex items-center gap-3 rounded-lg px-3 py-2");
      link.href = page.url;
      const icon = el("span", "sidebar-icon flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-base-300 bg-base-100 [&>svg]:h-4 [&>svg]:w-4");
      const svg = page.link.querySelector(".sidebar-icon svg");
      icon.setAttribute("aria-hidden", "true");
      if (svg) icon.append(svg.cloneNode(true));
      const text = el("span", "flex min-w-0 flex-col");
      text.append(el("span", "text-sm font-semibold", page.label), el("span", "truncate text-xs text-base-content/60", page.url));
      link.append(icon, text);
      link.addEventListener("click", closeDialog);
      link.addEventListener("mousemove", () => {
        if (selected !== i) {
          selected = i;
          highlight();
        }
      });
      option.append(link);
      ul.append(option);
    });
    // The links are new: let hx-boost load them like any other link.
    if (window.htmx) window.htmx.process(ul);
    highlight();
  }

  function open() {
    const box = dialog();
    if (!box || box.open) return;
    input().value = "";
    selected = 0;
    render();
    box.showModal();
    input().focus();
  }

  document.addEventListener("click", (event) => {
    if (event.target.closest?.("[data-page-search]")) open();
  });

  document.addEventListener("input", (event) => {
    if (event.target === input()) {
      selected = 0;
      render();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (dialog()?.open && event.target === input()) {
      if ((event.key === "ArrowDown" || event.key === "ArrowUp") && results.length) {
        event.preventDefault();
        selected = (selected + (event.key === "ArrowDown" ? 1 : -1) + results.length) % results.length;
        highlight();
      } else if (event.key === "Enter" && results.length) {
        event.preventDefault();
        list().querySelectorAll("[role=option] a")[selected]?.click();
      }
      return; // Esc closes the <dialog> by itself
    }
    const target = event.target;
    const typing = target.isContentEditable || target.closest?.("input, textarea, select");
    if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      open();
    } else if (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey && !event.altKey) {
      event.preventDefault();
      open();
    }
  });

  onEveryPage(() => {
    if (/Mac|iPhone|iPad/.test(navigator.userAgent)) {
      document.querySelectorAll(".page-search-key").forEach((key) => (key.textContent = "⌘ K"));
    }
  });
})();
