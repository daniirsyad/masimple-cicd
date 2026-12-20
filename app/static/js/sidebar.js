// A new page arrives with the drawer checkbox unchecked (icon-only) until
// restore() below runs, and the browser may already work out the sidebar's
// width in between, so the width animation would replay the opening on every
// page; the same goes for the open group's open animation. Switch it off across a page swap and back on once the new page has
// been drawn (two frames): it only runs when the button is pressed. The swap
// happens in the same task as htmx:beforeSwap, so the frames come after it.
document.addEventListener("htmx:beforeSwap", () => {
  const root = document.documentElement;
  root.classList.add("sidebar-no-anim");
  requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("sidebar-no-anim")));
});

onEveryPage(() => {
  const STORAGE_KEY = "sidebarCollapsed"; // desktop: "true" = icons only

  // The groups are an exclusive accordion (<details name>). htmx inserts the
  // new body before removing the old one, so the browser closes the incoming
  // open group because the old page's copy is still open. Reopen it.
  document.querySelectorAll("details[data-sidebar-current]").forEach((group) => (group.open = true));

  // One checkbox (#app-drawer) holds the state, as in daisyUI's icon-only
  // drawer: checked = the full sidebar on desktop, the drawer open on a
  // phone; unchecked = icons only on desktop, hidden on a phone.
  const checkbox = document.getElementById("app-drawer");
  const toggle = document.getElementById("sidebar-toggle");
  if (!checkbox || !toggle) return;

  const desktop = window.matchMedia("(min-width: 1024px)");
  const navbarTitle = document.getElementById("navbar-title");

  // Each page starts the way the person left the desktop sidebar; a phone's
  // drawer always starts closed.
  const restore = () => {
    checkbox.checked = desktop.matches && localStorage.getItem(STORAGE_KEY) !== "true";
  };

  function update() {
    const open = checkbox.checked;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute(
      "aria-label",
      desktop.matches ? (open ? "Show icons only" : "Show full sidebar") : open ? "Close sidebar" : "Open sidebar",
    );
    // The navbar and the full sidebar both show the app title. Hiding the
    // navbar's while the sidebar shows it is a setting on /config.
    if (navbarTitle && navbarTitle.dataset.hideWhenSidebarOpen === "true") {
      navbarTitle.classList.toggle("hidden", open);
    }
  }

  function setOpen(open) {
    checkbox.checked = open;
    if (desktop.matches) localStorage.setItem(STORAGE_KEY, String(!open));
    update();
  }

  toggle.addEventListener("click", () => setOpen(!checkbox.checked));

  // Tapping the dimmed page beside a phone's drawer unchecks the box itself.
  checkbox.addEventListener("change", update);

  // Icons only: a group's icon can't show its pages, so it opens the full
  // sidebar with that group open.
  document.querySelectorAll('nav[aria-label="Main menu"] details > summary').forEach((summary) => {
    summary.addEventListener("click", (event) => {
      if (checkbox.checked) return;
      event.preventDefault();
      summary.parentElement.open = true;
      setOpen(true);
    });
  });

  // Crossing the breakpoint changes what the checkbox means.
  desktop.addEventListener(
    "change",
    () => {
      restore();
      update();
    },
    { signal: pageSignal() },
  );

  restore();
  update();
});
