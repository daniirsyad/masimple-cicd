// The Deployment Map (deployment_map/index.html): clusters as land on a
// canvas, namespaces inside them, apps as cards, one layer per pod.
//
// The page arrives with what the database knows (cards, versions). Each
// cluster's pods are then read on their own (cluster.liveUrl), so a slow one
// holds up nobody else. A deploy that starts or ends refreshes the page.
onPageReady(() => {
  const root = document.querySelector("[data-map]");
  if (!root) return;
  const clusters = JSON.parse(document.getElementById("deployment-map-data").textContent);
  const summary = root.querySelector("[data-map-summary]");
  if (!clusters.length) return;

  const signal = pageSignal();
  const sea = root.querySelector(".map-sea");
  const board = root.querySelector(".map-board");
  const lands = root.querySelector("[data-map-lands]");
  const wires = root.querySelector(".map-wires");
  const tags = root.querySelector("[data-map-tags]");
  const panel = root.querySelector("[data-map-panel]");
  const key = root.querySelector("[data-map-key]");
  const find = root.querySelector("[data-map-find]");
  const kinds = root.querySelector("[data-map-kind]");
  const others = root.querySelector("[data-map-others]");
  const showOthers = others.querySelector("input");
  const tidy = root.querySelector("[data-zoom=tidy]");

  const CARD = 226;
  const GAP = 72; // between clusters
  const FAR = 0.62; // zoomed out further than this, cards show only big names
  const LAYERS = 5;
  const phone = matchMedia("(max-width: 760px)");

  // Kept while this tab is open, so a refresh changes nothing you were looking at.
  const kept = window.deploymentMapKept || {};
  let { selected = null, zoom = 1, x = 0, y = 0, moved = false } = kept;
  const live = kept.live || {}; // cluster id -> its last answer
  // cluster id -> where this person dragged it to, kept in their browser.
  const SPOTS = "deploymentMapSpots";
  const HIDE_OTHERS = "deploymentMapHideOthers";
  let spots = JSON.parse(localStorage.getItem(SPOTS) || "{}");

  const esc = (text) =>
    String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const list = (names) => (names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
  // Replaces the contents only when they changed, keeping the keyboard focus.
  function fill(el, html) {
    if (el.filledWith === html) return false;
    const focus = el.contains(document.activeElement) && document.activeElement.dataset.key;
    el.innerHTML = el.filledWith = html;
    if (focus) el.querySelector(`[data-key="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true });
    return true;
  }

  const cards = clusters.flatMap((cluster) => cluster.cards.map((card) => Object.assign(card, { cluster })));

  // Apps on a cluster that weren't deployed from here (`free`): known once it
  // has been read, and only to look at.
  const free = (cluster) =>
    (live[cluster.id]?.others || []).map((app) => ({
      id: `${cluster.id}/~${app.namespace}/${app.name}`,
      free: true,
      cluster,
      name: app.name,
      version: app.version,
      namespace: app.namespace,
      workloads: app.workloads.map((w) => w.name),
      now: app,
      same: [],
    }));
  const shown = (cluster) => (showOthers.checked ? [...cluster.cards, ...free(cluster)] : cluster.cards);
  const everything = () => clusters.flatMap(shown);
  const byId = (id) => everything().find((card) => card.id === id);

  // --- What a card says ------------------------------------------------------

  const answer = (card) => card.now || live[card.cluster.id]?.apps?.[card.manifest];
  const unread = (cluster) => live[cluster.id]?.error;
  // Someone may have scaled an app that isn't ours to 0 on purpose.
  const trouble = (card, w) => (card.free && !w.desired ? "" : w.trouble);
  function troubles(card) {
    if (unread(card.cluster)) return [];
    const now = answer(card);
    if (now) return now.workloads.map((w) => trouble(card, w)).filter(Boolean);
    return card.missing ? ["it wasn't found on the cluster"] : [];
  }
  const isBad = (card) => !card.free && !card.busy && troubles(card).length > 0;
  const isStarting = (card) => answer(card)?.workloads.some((w) => !w.ok && !w.trouble);

  function state(card) {
    if (unread(card.cluster)) return "Last known";
    if (card.free) return "Not managed here";
    if (card.busy) return "Deploying...";
    if (isBad(card)) return "Needs a look";
    if (isStarting(card)) return "Pods are starting";
    if (card.kept) return "Kept on this version";
    return card.behind ? `${count(card.behind, "version")} behind` : "";
  }

  // One layer per pod, the ones not ready on top.
  const ORDER = { ready: 0, starting: 1, failing: 2 };
  function stack(states) {
    const shown = [...states].sort((a, b) => ORDER[b] - ORDER[a]).slice(0, LAYERS).reverse();
    const height = 8 * (shown.length - 1) + 25;
    const layer = (pod, i) =>
      `<g class="map-${pod}" transform="translate(0 ${height - 24 - 8 * i})"><path class="l" d="M1 9.5 18 18v5L1 14.5z"/><path class="r" d="M35 9.5 18 18v5l17-8.5z"/><path class="t" d="M18 1 35 9.5 18 18 1 9.5z"/></g>`;
    return `<svg class="map-stack" viewBox="0 0 36 ${height}" height="${height}" aria-hidden="true">${shown.map(layer).join("")}</svg>`;
  }

  function podStates(workload) {
    const states = workload.pods.map((pod) => pod.state);
    while (states.length < workload.desired) states.push("starting"); // wanted, not there yet
    return states;
  }

  function rows(card) {
    const now = !unread(card.cluster) && answer(card);
    if (!now) {
      const say = unread(card.cluster) ? "not known now" : "reading pods...";
      return card.workloads.map((name) => row(name, ["starting"], say, false)).join("");
    }
    if (!now.workloads.length) return `<span class="map-state">Settings only, no pods</span>`;
    return now.workloads
      .map((w) => {
        const say = w.ok ? (w.desired === 1 ? "1 pod, ready" : `${w.desired} pods, all ready`) : w.desired ? `${w.ready} of ${w.desired} pods ready` : "nothing running";
        return row(w.name, podStates(w), say, trouble(card, w));
      })
      .join("");
  }
  const row = (name, states, say, bad) =>
    `<span class="map-row">${states.length ? stack(states) : ""}<span class="min-w-0"><b>${esc(name)}</b><span class="${bad ? "map-bad" : "map-quiet"}">${say}</span></span></span>`;

  function cardHtml(card) {
    const bad = isBad(card);
    const says = state(card);
    return `<button type="button" class="map-card ${bad ? "map-card-bad" : ""} ${card.free ? "map-free" : ""}" data-card="${esc(card.id)}" data-key="${esc(card.id)}">
      <span class="map-top"><span class="map-name">${esc(card.name)}</span><span class="map-version">${esc(card.version)}</span></span>
      ${says ? `<span class="map-state ${bad ? "map-bad" : ""}">${says}</span>` : ""}${rows(card)}
      <span class="map-big" aria-hidden="true"><span>${esc(card.name)}<small>${bad ? "Needs a look" : card.free ? "" : esc(card.version)}${!bad && card.behind ? `, ${card.behind} behind` : ""}</small></span></span>
    </button>`;
  }

  function clusterSays(cluster) {
    const error = unread(cluster);
    if (error) return `<span class="map-bad">Can't read it right now</span><span class="map-reason">${esc(error)}</span>`;
    const total = cluster.cards.length;
    if (!total) return "Nothing deployed from here";
    const bad = cluster.cards.filter(isBad).length;
    if (bad === total) return `<span class="map-bad">${total === 1 ? "1 app, it needs" : `${total} apps, all need`} a look</span>`;
    if (bad) return `<span class="map-bad">${bad} of ${count(total, "app")} need${bad === 1 ? "s" : ""} a look</span>`;
    if (!live[cluster.id]) return `${count(total, "app")}, reading pods...`;
    const starting = cluster.cards.filter((card) => card.busy || isStarting(card)).length;
    return `${count(total, "app")}, ${starting ? `${starting} starting` : "all running"}`;
  }

  // --- Drawing ---------------------------------------------------------------

  const land = (cluster) => lands.querySelector(`[data-cluster="${cluster.id}"]`);
  const cardEl = (id) => lands.querySelector(`[data-card="${CSS.escape(id)}"]`);

  lands.innerHTML = clusters.map((c) => `<section class="map-land" data-cluster="${c.id}"></section>`).join("");

  function drawCluster(cluster) {
    const spaces = new Map();
    const inCluster = shown(cluster);
    inCluster.forEach((card) => {
      const name = answer(card)?.namespace || card.namespace;
      if (!spaces.has(name)) spaces.set(name, []);
      spaces.get(name).push(card);
    });
    // Namespaces with the most of our own apps first; up to six cards side by side.
    const own = (inside) => inside.filter((card) => !card.free).length;
    const sorted = [...spaces].sort((a, b) => own(b[1]) - own(a[1]) || b[1].length - a[1].length || a[0].localeCompare(b[0]));
    const columns = Math.min(6, Math.max(1, Math.ceil(Math.sqrt(inCluster.length))));
    const extra = inCluster.length - cluster.cards.length;
    const el = land(cluster);
    el.style.setProperty("--inner", `${columns * 261 - 12}px`);
    el.classList.toggle("map-lost", !!unread(cluster));
    return fill(
      el,
      `<header><h2>${esc(cluster.name)}</h2><p>${clusterSays(cluster)}${extra && !unread(cluster) ? `, ${extra} not managed here` : ""}</p></header><div class="map-plots">${sorted
        .map(
          ([name, inside]) =>
            `<div class="map-plot"><h3>${esc(name)}</h3><div class="map-cards" style="--cols:${Math.min(columns, inside.length)}">${inside.map(cardHtml).join("")}</div></div>`,
        )
        .join("")}</div>`,
    );
  }

  function draw() {
    others.hidden = !clusters.some((c) => live[c.id]?.others?.length);
    if (clusters.map(drawCluster).some(Boolean)) place();
    const bad = cards.filter(isBad).length;
    const behind = cards.filter((card) => card.behind).length;
    const lost = clusters.filter(unread).map((c) => c.name);
    const reading = clusters.some((c) => !live[c.id]);
    const mood = bad ? `<span class="map-bad">${bad} need${bad === 1 ? "s" : ""} a look</span>` : reading ? "Reading their pods" : lost.length ? "" : "Everything is running";
    fill(
      summary,
      `${count(new Set(cards.map((c) => c.manifest)).size, "app")} on ${count(clusters.length, "cluster")}. ${[mood, behind && `${behind} behind`].filter(Boolean).join(", ")}${mood || behind ? "." : ""}${lost.length ? ` <span class="map-bad">Can't read ${esc(list(lost))}.</span>` : ""}`,
    );
    mark();
    drawPanel();
    drawWires();
  }

  const related = (card) => cards.filter((other) => other.cluster !== card.cluster && other.same.some((k) => card.same.includes(k)));

  function mark() {
    const now = byId(selected);
    const linked = now && !now.free && [now, ...related(now)];
    const wanted = find.value.trim().toLowerCase();
    const kind = kinds.querySelector(":checked").value;
    everything().forEach((card) => {
      const hit =
        (!wanted || `${card.name} ${card.workloads.join(" ")} ${card.namespace}`.toLowerCase().includes(wanted)) &&
        (kind === "all" || (kind === "bad" ? isBad(card) || (card.free && troubles(card).length) || unread(card.cluster) : card.behind)) &&
        (!linked || linked.includes(card));
      const el = cardEl(card.id);
      el.classList.toggle("map-dim", !hit);
      el.classList.toggle("map-selected", card.id === selected);
      el.setAttribute("aria-expanded", card.id === selected);
    });
  }

  function box(el) {
    const a = el.getBoundingClientRect();
    const b = board.getBoundingClientRect();
    return { x: (a.left - b.left) / zoom, y: (a.top - b.top) / zoom, w: a.width / zoom, h: a.height / zoom };
  }

  // The wires from the selected card to the same app on other clusters.
  function drawWires() {
    const card = byId(selected);
    let paths = "";
    let labels = "";
    if (card && !phone.matches) {
      const from = box(cardEl(card.id));
      const all = clusters.map((c) => box(land(c)));
      related(card).forEach((other) => {
        const to = box(cardEl(other.id));
        const [left, right] = from.x <= to.x ? [from, to] : [to, from];
        const [x1, y1, x2, y2] = [left.x + left.w, left.y + 26, right.x, right.y + 26];
        let d;
        let at = [(x1 + x2) / 2, (y1 + y2) / 2];
        const between = all.filter((l) => l.x > x1 && l.x + l.w < x2 && l.y < Math.max(y1, y2) && l.y + l.h > Math.min(y1, y2));
        if (x2 < x1 + 30) {
          // One above the other: round the left side.
          const out = Math.min(left.x, right.x) - 70;
          d = `M${left.x} ${y1}C${out} ${y1} ${out} ${y2} ${right.x} ${y2}`;
          at = [out + 18, (y1 + y2) / 2];
        } else if (between.length) {
          const top = Math.min(...between.map((l) => l.y)) - 40;
          const bend = Math.min(190, (x2 - x1) / 2.2);
          d = `M${x1} ${y1}C${x1 + 90} ${y1} ${x1 + 40} ${top} ${x1 + bend} ${top}H${x2 - bend}C${x2 - 40} ${top} ${x2 - 90} ${y2} ${x2} ${y2}`;
          at = [(x1 + x2) / 2, top];
        } else {
          const bend = Math.max(60, (x2 - x1) / 2.4);
          d = `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
        }
        paths += `<path class="map-halo" d="${d}"/><path d="${d}"/>`;
        const [a, b] = left === from ? [card, other] : [other, card];
        if (a.version && b.version)
          labels += `<span class="map-tag" style="left:${at[0]}px;top:${at[1]}px">${a.version === b.version ? "same version" : `${esc(a.version)} and ${esc(b.version)}`}</span>`;
      });
    }
    wires.innerHTML = paths;
    tags.innerHTML = labels;
  }

  function drawPanel() {
    const card = byId(selected);
    panel.hidden = !card;
    key.hidden = !!card;
    if (!card) return;
    const now = !unread(card.cluster) && answer(card);
    const wrong = troubles(card);
    const elsewhere = related(card);
    const namespace = now?.namespace || card.namespace;
    const link = (url, text) => `<a class="link link-primary" href="${esc(url)}" target="_blank" rel="noopener" hx-boost="false">${esc(text)}</a>`;
    const pods = (now?.workloads || []).flatMap((w) => w.pods);
    const POD = { ready: "ready", starting: "starting", failing: "failing" };
    const changed = fill(
      panel,
      `<button type="button" class="btn btn-sm map-close" data-close data-key="close">Close</button>
      <h2>${esc(card.name)}</h2>
      <p>${card.version ? `${esc(card.version)} on ${esc(card.cluster.name)}` : `On ${esc(card.cluster.name)}`}${state(card) && (card.free || !wrong.length) ? `. ${state(card)}` : ""}</p>
      <p class="map-quiet text-sm">Namespace ${esc(namespace)}${card.free ? "" : `, deployed ${esc(card.deployed)}`}</p>
      ${card.free ? `<p class="mt-2 text-sm">No manifest here has it deployed, so you can only look at it. To manage it here, add a manifest for it and use Detect.</p>` : ""}
      ${(now?.urls || []).map((url) => `<p class="text-sm">${link(url, url.replace(/^https?:\/\//, ""))}</p>`).join("")}
      ${wrong.length && !card.busy ? `<div class="map-why">${wrong.map((text) => `<p>${esc(text[0].toUpperCase() + text.slice(1))}.</p>`).join("")}</div>` : ""}
      ${unread(card.cluster) ? `<div class="map-why"><p>${esc(card.cluster.name)} can't be read right now, so this is what ${card.free ? "ran" : "was deployed"} there last.</p></div>` : ""}
      <div class="mt-3.5 flex flex-wrap gap-2">
        ${card.update && !card.busy ? `<button type="button" class="btn btn-primary btn-sm" data-update data-key="update">Update to ${esc(card.update.to)}</button>` : ""}
        ${card.cluster.podsUrl ? `<a class="btn btn-outline btn-sm" data-key="pods" href="${esc(card.cluster.podsUrl)}?namespace=${encodeURIComponent(namespace)}">Open pods and logs</a>` : ""}
        ${card.canCheck ? `<button type="button" class="btn btn-sm" data-check data-key="check">Check pods</button>` : ""}
        ${card.restart && !card.busy ? `<button type="button" class="btn btn-sm" data-restart data-key="restart">Restart</button>` : ""}
      </div>
      ${now ? `<h3>Pods</h3><ul>${pods.map((pod) => `<li><span>${esc(pod.name)}</span><span class="${pod.state === "failing" ? "map-bad" : "map-quiet"}">${POD[pod.state]}${pod.restarts ? `, restarted ${count(pod.restarts, "time")}` : ""}</span></li>`).join("") || `<li class="map-quiet">None</li>`}</ul>` : ""}
      ${elsewhere.length ? `<h3>Where else</h3><ul>${elsewhere.map((other) => `<li><button type="button" class="link link-primary" data-go="${other.id}" data-key="go-${other.id}">${esc(other.cluster.name)}</button><span>${esc(other.version)}${other.behind ? `, ${other.behind} behind` : ""}</span></li>`).join("")}</ul>` : ""}`,
    );
    if (changed && window.htmx) htmx.process(panel); // the links load like the rest of the app's
  }

  // --- The view --------------------------------------------------------------

  function view(glide) {
    board.classList.toggle("map-glide", !!glide);
    board.classList.toggle("map-far", zoom < FAR && !phone.matches);
    board.style.transform = `translate(${x}px, ${y}px) scale(${zoom})`;
  }

  // Clusters in rows, broken where they come out largest on screen.
  function place() {
    if (phone.matches) return;
    const sizes = clusters.map((c) => ({ id: c.id, el: land(c), w: land(c).offsetWidth, h: land(c).offsetHeight }));
    let best = { scale: 0 };
    let limit = -GAP;
    sizes.forEach((size) => {
      limit += size.w + GAP; // as wide as the clusters up to this one, side by side
      let [left, top, tall, wide] = [0, 0, 0, 0];
      const at = sizes.map((s) => {
        if (left && left + s.w > limit) [left, top, tall] = [0, top + tall + GAP, 0];
        const spot = [left, top];
        left += s.w + GAP;
        tall = Math.max(tall, s.h);
        wide = Math.max(wide, left - GAP);
        return spot;
      });
      const scale = Math.min(sea.clientWidth / wide, sea.clientHeight / (top + tall));
      if (scale > best.scale) best = { scale, at };
    });
    // Dragged clusters stay where they were put; any new one goes below them.
    const put = sizes.filter((s) => spots[s.id]);
    const below = Math.max(...put.map((s) => spots[s.id][1] + s.h)) + GAP;
    let next = Math.min(...put.map((s) => spots[s.id][0]));
    sizes.forEach((s, i) => {
      let spot = spots[s.id] || best.at[i];
      if (put.length && !spots[s.id]) {
        spot = [next, below];
        next += s.w + GAP;
      }
      s.el.style.left = `${spot[0]}px`;
      s.el.style.top = `${spot[1]}px`;
    });
    tidy.hidden = !put.length;
    if (!moved) showAll();
  }

  function showAll(glide) {
    const all = clusters.map(land);
    const left = Math.min(...all.map((el) => el.offsetLeft));
    const top = Math.min(...all.map((el) => el.offsetTop));
    const w = Math.max(...all.map((el) => el.offsetLeft + el.offsetWidth)) - left;
    const h = Math.max(...all.map((el) => el.offsetTop + el.offsetHeight)) - top;
    zoom = Math.max(0.2, Math.min(1.1, (sea.clientWidth - 44) / w, (sea.clientHeight - 44) / h));
    x = (sea.clientWidth - w * zoom) / 2 - left * zoom;
    y = Math.max(22, (sea.clientHeight - h * zoom) / 2) - top * zoom;
    view(glide);
  }

  function zoomBy(factor, cx = sea.clientWidth / 2, cy = sea.clientHeight / 2, glide = false) {
    const next = Math.max(0.2, Math.min(1.8, zoom * factor));
    x = cx - ((cx - x) * next) / zoom;
    y = cy - ((cy - y) * next) / zoom;
    zoom = next;
    moved = true;
    view(glide);
  }

  // Moves the map just enough that a card isn't outside it or under the panel.
  function reveal(id, room) {
    if (phone.matches) return;
    const r = box(cardEl(id));
    const [left, top] = [x + r.x * zoom, y + r.y * zoom];
    const [right, bottom] = [left + r.w * zoom, top + r.h * zoom];
    let [dx, dy] = [Math.min(0, sea.clientWidth - room - right), Math.min(0, sea.clientHeight - 20 - bottom)];
    if (left + dx < 20) dx = 20 - left;
    if (top + dy < 20) dy = 20 - top;
    if (!dx && !dy) return;
    [x, y, moved] = [x + dx, y + dy, true];
    view(true);
  }

  function select(id) {
    selected = id;
    mark();
    drawPanel();
    drawWires();
    if (id) reveal(id, panel.offsetWidth + 34);
  }

  let drag = null;
  sea.addEventListener("pointerdown", (event) => {
    if (phone.matches || event.button || event.target.closest(".map-panel, .map-zoom, .map-key")) return;
    // By its name, a cluster is moved; anywhere else, the whole map.
    const held = event.target.closest(".map-land > header")?.parentNode;
    drag = { x: event.clientX - x, y: event.clientY - y, sx: event.clientX, sy: event.clientY, far: false, held };
    if (held) drag.from = [held.offsetLeft, held.offsetTop];
  });
  document.addEventListener("pointermove", (event) => {
    if (!drag || (!drag.far && Math.hypot(event.clientX - drag.sx, event.clientY - drag.sy) < 5)) return;
    // The first move pins every cluster where it is, so the others don't shift.
    if (drag.held && !drag.far) clusters.forEach((c) => (spots[c.id] = [land(c).offsetLeft, land(c).offsetTop]));
    drag.far = moved = true;
    sea.classList.add("map-panning");
    if (drag.held) {
      spots[drag.held.dataset.cluster] = [
        Math.round(drag.from[0] + (event.clientX - drag.sx) / zoom),
        Math.round(drag.from[1] + (event.clientY - drag.sy) / zoom),
      ];
      place();
      return drawWires();
    }
    [x, y] = [event.clientX - drag.x, event.clientY - drag.y];
    view();
  }, { signal });
  function drop() {
    if (drag?.held && drag.far) localStorage.setItem(SPOTS, JSON.stringify(spots));
    sea.classList.remove("map-panning");
  }
  document.addEventListener("pointerup", () => {
    const done = drag;
    drop();
    setTimeout(() => drag === done && (drag = null)); // after the click it causes
  }, { signal });
  document.addEventListener("pointercancel", () => (drop(), (drag = null)), { signal });
  sea.addEventListener("wheel", (event) => {
    if (phone.matches || event.target.closest(".map-panel")) return;
    event.preventDefault();
    const r = sea.getBoundingClientRect();
    if (event.ctrlKey || event.metaKey) return zoomBy(Math.exp(-event.deltaY * 0.0022), event.clientX - r.left, event.clientY - r.top);
    [x, y, moved] = [x - event.deltaX, y - event.deltaY, true];
    view();
  }, { passive: false });
  sea.addEventListener("click", (event) => {
    if (drag?.far || event.target.closest(".map-panel, .map-key")) return;
    const zooming = event.target.closest("[data-zoom]")?.dataset.zoom;
    if (zooming === "all") {
      moved = false;
      return showAll(true);
    }
    if (zooming === "tidy") {
      [spots, moved] = [{}, false];
      localStorage.removeItem(SPOTS);
      place();
      return drawWires();
    }
    if (zooming) return zoomBy(zooming === "in" ? 1.25 : 0.8, undefined, undefined, true);
    const id = event.target.closest(".map-card")?.dataset.card;
    select(id && id !== selected ? id : null);
  });
  // Tabbing to a card brings it into view (the browser would scroll the canvas instead).
  sea.addEventListener("scroll", () => sea.scrollTo(0, 0));
  sea.addEventListener("focusin", (event) => {
    if (event.target.matches(".map-card:focus-visible")) reveal(event.target.dataset.card, panel.hidden ? 20 : panel.offsetWidth + 34);
  });
  document.addEventListener("keydown", (event) => {
    if (document.querySelector("dialog[open]") || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target.matches("input, textarea, select")) return;
    if (event.key === "Escape" && selected) {
      const was = selected;
      select(null);
      cardEl(was)?.focus({ preventScroll: true });
    } else if (event.key === "+" || event.key === "=") zoomBy(1.25, undefined, undefined, true);
    else if (event.key === "-") zoomBy(0.8, undefined, undefined, true);
  }, { signal });
  find.addEventListener("input", mark);
  kinds.addEventListener("change", mark);
  showOthers.addEventListener("change", () => {
    localStorage.setItem(HIDE_OTHERS, String(!showOthers.checked));
    draw();
  });

  // --- Actions: the same dialogs and routes as Releases and Manifests ---------

  let openCheck;
  panel.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    const card = byId(selected);
    if (!button || !card) return;
    // Redrawing the panel detaches the button, and the canvas would then take
    // this for a click outside the panel and close it.
    event.stopPropagation();
    if ("close" in button.dataset) {
      select(null);
      cardEl(card.id)?.focus({ preventScroll: true });
    } else if (button.dataset.go) select(button.dataset.go);
    else if ("update" in button.dataset) {
      const dialog = document.getElementById("map-update-dialog");
      const body = dialog.querySelector("[data-move-body]");
      showLoading(body, "Checking what would change...");
      dialog.showModal();
      htmx.ajax("GET", card.update.url, { target: body, swap: "innerHTML" });
    } else if ("restart" in button.dataset) {
      const dialog = document.getElementById("map-restart-dialog");
      dialog.querySelector("h2").textContent = `Restart ${card.name} on ${list(card.restart.servers)}?`;
      dialog.querySelector("[data-restart-say]").textContent = card.restart.rolling
        ? "Its pods are replaced a few at a time, on the same version."
        : `It is removed, then deployed again as its manifest is now, so it's down for a moment.${card.restart.to ? ` That also moves it to ${card.restart.to}.` : ""}`;
      dialog.querySelector("[name=manifest_ids]").value = card.manifest;
      dialog.showModal();
    } else if ("check" in button.dataset) {
      openCheck ??= window.PodCheck?.opener();
      openCheck?.([card.manifest]);
    }
  });

  // --- Reading the clusters ---------------------------------------------------

  const timers = new Set();
  function later(fn, ms) {
    const id = setTimeout(() => (timers.delete(id), fn()), ms);
    timers.add(id);
  }
  onPageLeave(() => timers.forEach(clearTimeout));

  function read(cluster) {
    if (document.hidden) return later(() => read(cluster), 2000);
    fetch(cluster.liveUrl, { signal })
      .then((response) => {
        if (!response.ok) throw new Error();
        return response.json();
      })
      .catch((error) => {
        if (signal.aborted) throw error;
        return { apps: {}, error: "This app didn't answer. Trying again." };
      })
      .then((data) => {
        if (data.waiting) return later(() => read(cluster), 1500);
        // A cluster that can't be read keeps its other apps, as last known.
        if (data.error) data.others = live[cluster.id]?.others;
        live[cluster.id] = data;
        draw();
        const changing = cluster.cards.some((card) => card.busy || isStarting(card));
        later(() => read(cluster), changing ? 3500 : 10000);
      })
      .catch(() => {});
  }

  let snapshot = root.dataset.snapshot;
  pageInterval(() => {
    fetch(root.dataset.statusUrl, { signal })
      .then((response) => response.json())
      .then((data) => {
        // Not under an open dialog or while typing: the next poll tries again.
        if (data.snapshot === snapshot || document.querySelector("dialog[open]") || document.activeElement === find) return;
        snapshot = data.snapshot;
        refreshPage();
      })
      .catch(() => {});
  }, 3000);

  onPageLeave(() => {
    window.deploymentMapKept = { selected, zoom, x, y, moved, live, find: find.value, kind: kinds.querySelector(":checked").value };
  });

  const KEY = [["ready", "Pod ready"], ["starting", "Not ready yet"], ["failing", "Failing"]];
  key.innerHTML = KEY.map(([pod, text]) => `<span>${stack([pod])}${text}</span>`).join("") + `<span class="map-free">${stack(["ready"])}Not managed here</span>`;
  showOthers.checked = localStorage.getItem(HIDE_OTHERS) !== "true";
  find.value = kept.find || "";
  if (kept.kind) kinds.querySelector(`[value="${kept.kind}"]`).checked = true;
  if (!byId(selected)) selected = null;
  draw();
  view();
  // Gabarito changes the cards' size once it has loaded.
  document.fonts.ready.then(() => !signal.aborted && (place(), view(), drawWires()));
  window.addEventListener("resize", () => (place(), view(), drawWires()), { signal });
  clusters.forEach(read);
});
