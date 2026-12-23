// The steps of one workflow as cards on a wire (workflows/view.html). The
// server sends the whole canvas as JSON (blueprints/workflows/canvas.py) and
// gets it back in one save. Every edit is a draft until then.
//
// draft.next is the wiring: {step key: next step key}, starting at "start".
// The line is what you reach by following it. Cards not on it are kept, but
// runs skip them. draft.manual = cards sit where they were dragged; otherwise
// layout() places them.
onPageReady(() => {
  const root = document.querySelector("[data-workflow-canvas]");
  if (!root) return;

  const signal = pageSignal();
  const canManage = root.dataset.canManage === "true";
  const canvas = root.querySelector(".wfc-canvas");
  const board = root.querySelector(".wfc-board");
  const noteBox = root.querySelector(".wfc-note");
  const runButton = document.querySelector("[data-run-workflow]");
  const control = (name) => root.querySelector(`[data-do="${name}"]`);

  const CARD_W = 268; // --card-w
  const LINE_Y = 56; // --line-y
  const GAP = 118;
  const FIRST_X = 108;
  const TOP = 34;
  const MIN_X = 60; // room for a wire to come round into the card's left side

  const icon = (paths) =>
    `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
  const ICONS = {
    build: icon('<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>'),
    deploy: icon('<path d="M12 15V4m-5 5 5-5 5 5"/><path d="M4 15v5h16v-5"/>'),
    check: icon('<path d="M3 12h4l3-7 4 14 3-7h4"/>'),
    more: icon('<path d="M5 12h.01M12 12h.01M19 12h.01"/>'),
    remove: icon('<path d="m7 7 10 10M17 7 7 17"/>').replace("<svg", '<svg width="12" height="12"'),
    plus: icon('<path d="M12 5v14M5 12h14"/>'),
    cut: icon('<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.1 15.9M14.5 14.5 20 20M8.1 8.1 12 12"/>'),
  };
  const TYPES = {
    build: { name: "Build", about: "Builds images and pushes them", pick: "What to build", one: "builder" },
    deploy: { name: "Deploy", about: "Puts apps on their servers", pick: "What to deploy", one: "manifest" },
    check: { name: "Check pods", about: "Makes sure the apps are running", pick: "Which apps to check", one: "manifest" },
  };

  const esc = (text) =>
    String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

  // --- The draft -----------------------------------------------------------

  let data; // the server's last answer
  let draft;
  let saved; // the draft as JSON when last loaded/saved
  let undoStack = [];
  let openCard = null;
  let problem = null; // {step, message} from a refused save
  let newCount = 0;
  let positions = {}; // where layout() put each card: {x, y, h}

  function load(payload) {
    data = payload;
    const { steps, line, wires, positions: placed } = payload.state;
    const next = { ...wires };
    ["start", ...line].forEach((key, i) => {
      if (line[i]) next[key] = line[i];
    });
    const manual = Object.keys(placed).length > 0;
    draft = { manual, next, steps: {} };
    // The line's order first, then the rest, so numbering and tab order match.
    [...line, ...Object.keys(steps).filter((key) => !line.includes(key))].forEach((key) => {
      const [x, y] = placed[key] || [0, 0];
      draft.steps[key] = { ...steps[key], x, y };
    });
    saved = JSON.stringify(draft);
    undoStack = [];
    openCard = null;
    problem = null;
  }

  const chain = (from = "start") => {
    const keys = [];
    for (let at = draft.next[from]; at && !keys.includes(at); at = draft.next[at]) keys.push(at);
    return keys;
  };
  const previous = (key) => Object.keys(draft.next).find((other) => draft.next[other] === key);
  const source = (step) => (step.type === "build" ? data.builders : data.manifests);
  const picks = (step) => [...step.groups, ...step.items.map((id) => source(step).names[id] || "(deleted)")];
  const title = (key) => `${TYPES[draft.steps[key].type].name} ${picks(draft.steps[key]).join(", ") || "(nothing picked)"}`;
  const isDirty = () => JSON.stringify(draft) !== saved;
  const isTall = () => canvas.clientWidth < 660;

  function change(fn, message) {
    const before = JSON.stringify(draft);
    const wasOn = chain();
    fn();
    if (JSON.stringify(draft) === before) return;
    undoStack.push(before);
    problem = null;
    const lost = wasOn.filter((key) => draft.steps[key] && !chain().includes(key));
    render();
    if (message) note(message, true);
    else if (lost.length === 1) note(`${title(lost[0])} is off the line, so it won't run.${stopsRun(lost)}`, true);
    else if (lost.length) note(`${lost.length} steps are off the line, so they won't run.${stopsRun(lost)}`, true);
  }

  const stopsRun = (keys) =>
    keys.some((key) => data.running.includes(key)) ? " A run is on it now: saving stops that run." : "";

  function undo() {
    if (!undoStack.length) return;
    draft = JSON.parse(undoStack.pop());
    if (!draft.steps[openCard]) openCard = null;
    problem = null;
    noteBox.hidden = true;
    render();
  }

  // --- Wiring --------------------------------------------------------------

  // One line only: a new wire replaces whatever was plugged in at both ends.
  // A loose card (or loose run of cards) wired after a step is spliced in, so
  // the rest of the line stays connected.
  function connect(from, to) {
    if (from === to || draft.next[from] === to) return;
    if (chain(to).includes(from)) {
      note("That wire would make a loop. A run goes through each step once.");
      return;
    }
    change(() => {
      const was = draft.next[from];
      const before = previous(to);
      const tail = [to, ...chain(to)].pop();
      if (before) delete draft.next[before];
      draft.next[from] = to;
      if (was && !before && was !== tail) draft.next[tail] = was;
      freshWire = from;
    });
  }

  function lift(key) {
    const before = previous(key);
    const after = draft.next[key];
    delete draft.next[key];
    if (!before) return;
    if (after) draft.next[before] = after;
    else delete draft.next[before];
  }

  function putAfter(key, before) {
    const after = draft.next[before];
    draft.next[before] = key;
    if (after) draft.next[key] = after;
    freshWire = before;
  }

  // From automatic to hand-placed: keep every card where it is now.
  function freeze() {
    if (draft.manual) return;
    draft.manual = true;
    for (const key in draft.steps) Object.assign(draft.steps[key], { x: positions[key].x, y: positions[key].y });
  }

  function addStep(type, after, place) {
    const key = `new-${++newCount}`;
    change(() => {
      if (place) freeze();
      const near = draft.steps[after] || { x: FIRST_X - 60, y: TOP - 230 };
      const spot = place || (draft.manual ? { x: near.x + 60, y: Math.max(TOP, near.y + 230) } : { x: 0, y: 0 });
      draft.steps[key] = {
        type, groups: [], items: [], auto: true, review: true, bump: "", change: "", object: "", notes: "",
        wait: type === "check" ? 300 : 0, fail: "stop", x: Math.round(spot.x), y: Math.round(spot.y),
      };
      putAfter(key, after);
      openCard = key;
    });
    board.querySelector(`[data-key="${key}"] select`)?.focus();
  }

  // --- Drawing -------------------------------------------------------------

  // What the step reaches right now: a group's active members, active picks.
  function reaches(step) {
    const from = source(step);
    const names = [
      ...step.groups.flatMap((group) => from.groups[group] || []),
      ...step.items.filter((id) => !from.gone.includes(id) && from.names[id]).map((id) => from.names[id]),
    ];
    return [...new Set(names)];
  }

  function summary(step) {
    const parts = [];
    if (step.groups.length) parts.push(`${esc(reaches(step).join(", "))}.`);
    if (step.type === "build") {
      const changeName = data.changes.find(([id]) => id === step.change)?.[1];
      parts.push(
        step.auto
          ? `Version and notes come from the commits${step.review ? ", after someone reviews them" : ""}.`
          : `${step.bump ? step.bump[0].toUpperCase() + step.bump.slice(1) : "No"} version bump${changeName ? `, ${esc(changeName)}` : ""}${step.object ? `, ${esc(step.object)}` : ""}.`
      );
    } else if (step.type === "check") {
      const wait = data.waits.find(([seconds]) => seconds === step.wait)?.[1];
      parts.push(step.wait ? `Waits ${wait ? wait.toLowerCase() : `up to ${step.wait} seconds`} for pods to be ready.` : "Checks once, without waiting.");
    }
    return parts.join(" ");
  }

  function targetsHtml(step) {
    if (!picks(step).length) return '<span class="wfc-warn">Nothing picked yet</span>';
    if (!reaches(step).length)
      return `${esc(picks(step).join(", "))}<div class="wfc-warn">Nothing right now: all of it is empty or archived</div>`;
    return esc(picks(step).join(", "));
  }

  function formHtml(key, step) {
    const type = TYPES[step.type];
    const from = source(step);
    const field = (name) => `data-f="${name}" id="wfc-${key}-${name}"`;
    const option = (value, label, current) =>
      `<option value="${esc(value)}" ${String(current) === String(value) ? "selected" : ""}>${esc(label)}</option>`;
    const segments = (name, label, options, current) =>
      `<div class="wfc-f"><span class="wfc-lab">${label}</span><div class="wfc-seg" role="radiogroup" aria-label="${label}">${options
        .map(
          ([value, text]) =>
            `<label><input type="radio" name="wfc-${key}-${name}" data-f="${name}" value="${value}" ${String(current) === value ? "checked" : ""}>${text}</label>`
        )
        .join("")}</div></div>`;
    const chip = (list, value, label, count) =>
      `<span class="wfc-chip">${esc(label)}${count}<button type="button" data-drop="${list}" data-value="${esc(value)}" aria-label="Remove ${esc(label)}">${ICONS.remove}</button></span>`;
    const chips = [
      ...step.groups.map((group) => chip("groups", group, group, `<small>${(from.groups[group] || []).length} in group</small>`)),
      ...step.items.map((id) => chip("items", id, from.names[id] || "(deleted)", from.gone.includes(id) ? "<small>archived</small>" : "")),
    ];
    const groups = Object.keys(from.groups).filter((group) => !step.groups.includes(group)).sort();
    const items = from.items.filter((id) => !step.items.includes(id));

    let html = `<div class="wfc-f"><label for="wfc-${key}-pick">${type.pick}</label>
      ${chips.length ? `<div class="wfc-chips">${chips.join("")}</div>` : ""}
      <select class="select select-sm" ${field("pick")}>
        <option value="">${groups.length || items.length ? `Add a group or ${type.one}` : `No more ${type.one}s to add`}</option>
        ${groups.length ? `<optgroup label="Groups">${groups.map((group) => option(`groups|${group}`, group)).join("")}</optgroup>` : ""}
        ${items.length ? `<optgroup label="Single ${type.one}s">${items.map((id) => option(`items|${id}`, from.names[id])).join("")}</optgroup>` : ""}
      </select></div>`;

    if (step.type === "build") {
      html += segments("auto", "Version and notes", [["true", "From commits"], ["false", "Set by hand"]], step.auto);
      html += step.auto
        ? `<label class="wfc-tick"><input type="checkbox" class="checkbox checkbox-sm" ${field("review")} ${step.review ? "checked" : ""}><span>Someone reviews them before the build starts</span></label>`
        : `<div><button type="button" class="btn btn-sm btn-ghost -ml-2" data-act="preview">Fill in from commits</button><p class="wfc-say" data-preview-status></p></div>
          ${segments("bump", "Version bump", data.bumps.map((bump) => [bump, bump[0].toUpperCase() + bump.slice(1)]), step.bump)}
          <div class="wfc-f"><label for="wfc-${key}-change">Change type</label><select class="select select-sm" ${field("change")}>${option("", "Choose one", step.change)}${data.changes.map(([id, name]) => option(id, name, step.change)).join("")}</select></div>
          <div class="wfc-f"><label for="wfc-${key}-object">Object</label><input class="input input-sm" maxlength="255" ${field("object")} value="${esc(step.object)}" placeholder="What changed, e.g. Payments"></div>`;
      html += `<div class="wfc-f"><label for="wfc-${key}-notes">Notes (optional)</label><textarea class="textarea textarea-sm" rows="2" ${field("notes")}>${esc(step.notes)}</textarea></div>`;
    }
    if (step.type === "check") {
      const waits = data.waits.some(([seconds]) => seconds === step.wait) ? data.waits : [...data.waits, [step.wait, `Up to ${step.wait} seconds`]];
      html += `<div class="wfc-f"><label for="wfc-${key}-wait">Wait for pods to be ready</label><select class="select select-sm" ${field("wait")}>${waits.map(([seconds, label]) => option(seconds, label, step.wait)).join("")}</select></div>`;
    }
    html += segments("fail", "If this step fails", [["stop", "Stop the run"], ["continue", "Keep going"]], step.fail);
    return `<div class="wfc-edit">${html}<div><button type="button" class="btn btn-sm btn-neutral" data-act="edit">Done</button></div></div>`;
  }

  function cardHtml(key, number) {
    const step = draft.steps[key];
    const name = esc(title(key));
    const isOpen = canManage && openCard === key;
    return `<article class="wfc-step ${number ? "wfc-on" : "wfc-off"} ${isOpen ? "wfc-open" : ""}" data-key="${key}" aria-label="${number ? `Step ${number}` : "Not on the line"}: ${name}">
      <header>${ICONS[step.type]}<h2>${TYPES[step.type].name}</h2>${number ? `<span class="wfc-num" aria-hidden="true">${number}</span>` : ""}
        ${canManage ? `<button type="button" class="btn btn-ghost btn-sm btn-square" data-act="more" aria-label="More for ${name}">${ICONS.more}</button>` : '<span class="w-2"></span>'}</header>
      <div class="wfc-through"></div>
      ${port("in", "to", key, `Wire a step into ${name}`)}${port("out", "from", key, `Wire ${name} to the next step`)}
      <div class="wfc-body">
        ${problem?.step === key ? `<p class="wfc-problem" role="alert">${esc(problem.message)}</p>` : ""}
        ${isOpen ? formHtml(key, step) : `<div class="wfc-targets">${targetsHtml(step)}</div><div class="wfc-say">${summary(step)}</div>${canManage ? '<div class="wfc-foot"><button type="button" class="btn btn-ghost btn-sm" data-act="edit">Edit</button></div>' : ""}`}
      </div></article>`;
  }

  const port = (side, attribute, key, label) =>
    canManage
      ? `<button type="button" class="wfc-port wfc-${side}" data-${attribute}="${key}" aria-label="${label}"></button>`
      : `<span class="wfc-port wfc-${side}"></span>`;

  function render() {
    const focused = board.contains(document.activeElement) ? document.activeElement : null;
    const focusSelector = focused?.id
      ? `#${CSS.escape(focused.id)}`
      : focused?.type === "radio" && `[name="${focused.name}"]:checked`;
    const line = chain();
    const loose = looseKeys(line);
    board.innerHTML = `<svg class="wfc-wires" aria-hidden="true"></svg>
      <div class="wfc-start"><div class="wfc-disc"><svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4v16l13-8z"/></svg></div><span>Run</span>${canManage ? port("out", "from", "start", "Wire the start of the run to a step") : ""}</div>
      ${line.length ? '<div class="wfc-finish"><i></i><span>Finish</span></div>' : `<div class="wfc-empty"><h2>Nothing runs yet</h2><p>${canManage ? `Drag from the round start button to ${loose.length ? "a step below, or to empty space to add one" : "empty space, or press Add step"}.` : "This workflow has no steps on its line."}</p></div>`}
      ${loose.length ? `<div class="wfc-loose-title"><b>Not on the line.</b> These steps are kept, but a run skips them.${canManage ? " Wire one up, or drop it on the line." : ""}</div>` : ""}
      ${line.map((key, i) => cardHtml(key, i + 1)).join("")}${loose.map((key) => cardHtml(key, 0)).join("")}`;
    layout();
    if (focusSelector) board.querySelector(focusSelector)?.focus({ preventScroll: true });
    syncBar();
  }

  const looseKeys = (line) => Object.keys(draft.steps).filter((key) => !line.includes(key));

  function syncBar() {
    const line = chain();
    const loose = looseKeys(line).length;
    root.querySelector("[data-count]").textContent =
      `${line.length} ${line.length === 1 ? "step runs" : "steps run"}, one at a time${loose ? `. ${loose} not on the line` : ""}`;
    if (!canManage) return;
    const dirty = isDirty();
    root.querySelector("[data-unsaved]").classList.toggle("hidden", !dirty);
    root.querySelector("[data-unsaved]").classList.toggle("flex", dirty);
    control("undo").disabled = !undoStack.length;
    control("tidy").disabled = !draft.manual;
    if (runButton) {
      runButton.disabled = dirty || !line.length || root.dataset.active !== "true";
      runButton.title = dirty ? "Save your changes first" : "";
    }
  }

  function layout() {
    const tall = isTall();
    const width = canvas.clientWidth;
    const line = chain();
    const loose = looseKeys(line);
    const card = (key) => board.querySelector(`[data-key="${key}"]`);
    const start = board.querySelector(".wfc-start");
    const finish = board.querySelector(".wfc-finish");
    const looseTitle = board.querySelector(".wfc-loose-title");
    canvas.classList.toggle("wfc-tall", tall);
    root.classList.toggle("wfc-readonly", !canManage);

    const height = {};
    for (const key in draft.steps) height[key] = card(key).offsetHeight;
    const tallest = (keys) => Math.max(...keys.map((key) => height[key]));
    positions = {};
    let bottom;
    let looseY = null;

    if (tall) {
      let y = 84;
      const stack = (key, gap) => {
        y += gap;
        positions[key] = { x: 16, y, h: height[key] };
        y += height[key];
      };
      start.style.cssText = "left:20px;top:16px";
      line.forEach((key) => stack(key, 64));
      if (finish) finish.style.cssText = `left:31px;top:${y + 34}px`;
      y = line.length ? y + 70 : 190;
      if (loose.length) {
        looseY = y + 20;
        y += 100;
        loose.forEach((key) => stack(key, 26));
      }
      bottom = y + 30;
    } else {
      start.style.cssText = `left:24px;top:${TOP + LINE_Y - 22}px`;
      if (draft.manual) {
        // An opened card pushes down what sits below it, without changing
        // where those cards were put.
        const done = [];
        Object.keys(draft.steps)
          .sort((a, b) => draft.steps[a].y - draft.steps[b].y)
          .forEach((key) => {
            const { x } = draft.steps[key];
            let { y } = draft.steps[key];
            done.forEach((other) => {
              const besides = Math.abs(other.x - x) >= CARD_W + 20;
              if (key === draggedKey || other.key === draggedKey || besides) return;
              if (y < other.y + other.h + 26 && y + height[key] > other.y) y = other.y + other.h + 26;
            });
            positions[key] = { x, y, h: height[key] };
            done.push({ key, ...positions[key] });
          });
        bottom = Math.max(180, ...done.map((spot) => spot.y + spot.h)) + 60;
      } else {
        let y = TOP;
        const rows = (keys, x0, step, gap) => {
          const columns = Math.max(1, Math.floor((width - x0 - 86 + step - CARD_W) / step));
          for (let i = 0; i < keys.length; i += columns) {
            const row = keys.slice(i, i + columns);
            row.forEach((key, column) => (positions[key] = { x: x0 + column * step, y, h: height[key] }));
            y += tallest(row) + gap;
          }
        };
        rows(line, FIRST_X, CARD_W + GAP, 66);
        if (!line.length) y = 170;
        if (loose.length) {
          looseY = y - 10;
          y += 66;
          rows(loose, MIN_X, CARD_W + 48, 40);
        }
        bottom = y;
      }
      if (finish) {
        const last = positions[line.at(-1)];
        finish.style.cssText = `left:${last.x + CARD_W + 32}px;top:${last.y + LINE_Y - 11}px`;
      }
    }

    for (const key in positions) {
      const { x, y } = positions[key];
      card(key).style.cssText = tall ? `top:${y}px` : `left:${x}px;top:${y}px`;
    }
    if (looseTitle) looseTitle.style.cssText = looseY === null ? "display:none" : `top:${looseY}px`;
    board.style.height = `${bottom}px`;
    board.style.width = tall ? "100%" : `${Math.max(width, ...Object.values(positions).map(({ x }) => x + CARD_W + 90))}px`;
    drawWires();
  }

  const outPoint = (key) => {
    if (isTall()) return { x: 42, y: key === "start" ? 60 : positions[key].y + positions[key].h };
    if (key === "start") return { x: 68, y: TOP + LINE_Y };
    return { x: positions[key].x + CARD_W, y: positions[key].y + LINE_Y };
  };
  const inPoint = (key) =>
    isTall() ? { x: 42, y: positions[key].y } : { x: positions[key].x, y: positions[key].y + LINE_Y };

  function roundedPath(points, radius = 20) {
    let d = `M${points[0].x} ${points[0].y}`;
    for (let i = 1; i < points.length - 1; i++) {
      const [a, b, c] = [points[i - 1], points[i], points[i + 1]];
      const before = Math.hypot(b.x - a.x, b.y - a.y);
      const after = Math.hypot(c.x - b.x, c.y - b.y);
      const r = Math.min(radius, before / 2, after / 2);
      if (r < 0.5) continue;
      d += ` L${b.x + ((a.x - b.x) / before) * r} ${b.y + ((a.y - b.y) / before) * r}`;
      d += ` Q${b.x} ${b.y} ${b.x + ((c.x - b.x) / after) * r} ${b.y + ((c.y - b.y) / after) * r}`;
    }
    const end = points.at(-1);
    return `${d} L${end.x} ${end.y}`;
  }

  // The wire's corners, and where its label sits.
  function route(from, to) {
    const a = outPoint(from);
    const b = inPoint(to);
    if (isTall()) return { points: [a, b], label: { x: 62, y: (a.y + b.y) / 2 } };
    if (b.x - a.x >= 30) {
      const x = (a.x + b.x) / 2;
      const points = Math.abs(a.y - b.y) < 2 ? [a, b] : [a, { x, y: a.y }, { x, y: b.y }, b];
      return { points, label: { x, y: (a.y + b.y) / 2 } };
    }
    // Back to the left: along the gap above the next card's row, or under both cards.
    const fromBottom = from === "start" ? a.y + 30 : positions[from].y + positions[from].h;
    const target = positions[to];
    const y = target.y - 30 >= fromBottom ? target.y - 33 : Math.max(fromBottom, target.y + target.h) + 30;
    return {
      points: [a, { x: a.x + 40, y: a.y }, { x: a.x + 40, y }, { x: b.x - 40, y }, { x: b.x - 40, y: b.y }, b],
      label: { x: (a.x + b.x) / 2, y },
    };
  }

  let freshWire = null; // the wire just connected draws itself once

  function drawWires() {
    const svg = board.querySelector(".wfc-wires");
    const line = ["start", ...chain()];
    svg.innerHTML = "";
    board.querySelectorAll(".wfc-rule").forEach((rule) => rule.remove());
    const path = (classes, d, attributes = "") =>
      svg.insertAdjacentHTML("beforeend", `<path class="wfc-wire ${classes}" d="${d}" ${attributes}/>`);

    for (const from in draft.next) {
      const onLine = line.includes(from);
      const { points, label } = route(from, draft.next[from]);
      const fresh = freshWire === from;
      path(`${onLine ? "" : "wfc-loose"} ${fresh ? "wfc-fresh" : ""}`, roundedPath(points), `data-wire="${from}" ${fresh ? 'pathLength="1"' : ""}`);

      const step = draft.steps[from];
      const either = step?.fail === "continue";
      const words = either ? "either way" : "if it works";
      const rule = document.createElement("div");
      rule.className = `wfc-rule ${either ? "wfc-either" : ""} ${onLine ? "" : "wfc-loose"}`;
      rule.style.cssText = `left:${label.x}px;top:${label.y}px${step ? "" : ";min-width:20px;min-height:20px"}`;
      rule.innerHTML = canManage
        ? `${step ? `<button type="button" class="wfc-cond" data-rule="${from}" title="Click to change" aria-label="Goes on ${words}. Change">${words}</button>` : ""}
           <button type="button" class="wfc-tool wfc-add" data-insert="${from}" aria-label="Add a step here" title="Add a step here">${ICONS.plus}</button>
           <button type="button" class="wfc-tool wfc-cut" data-cut="${from}" aria-label="Cut this wire" title="Cut this wire">${ICONS.cut}</button>`
        : step ? `<span class="wfc-cond">${words}</span>` : "";
      board.append(rule);
    }
    if (line.length > 1) {
      const { x, y } = outPoint(line.at(-1));
      path("", `M${x} ${y} ${isTall() ? `V${y + 34}` : `H${x + 44}`}`);
    }
    freshWire = null;
  }

  // --- Notes and menus -----------------------------------------------------

  let noteTimer;
  function note(text, canUndo = false, stay = false) {
    noteBox.replaceChildren(Object.assign(document.createElement("span"), { textContent: text }));
    if (canUndo) {
      const button = Object.assign(document.createElement("button"), { type: "button", textContent: "Undo" });
      button.addEventListener("click", undo);
      noteBox.append(button);
    }
    noteBox.hidden = false;
    clearTimeout(noteTimer);
    if (!stay) noteTimer = setTimeout(() => (noteBox.hidden = true), 7000);
  }

  // x, y are viewport coordinates; the menu stays on screen.
  function showMenu(x, y, items) {
    root.querySelector(".wfc-pop")?.remove();
    const opener = document.activeElement;
    const menu = document.createElement("div");
    menu.className = "wfc-pop";
    items.forEach((item) => {
      const button = document.createElement("button");
      button.type = "button";
      button.disabled = !!item.off;
      button.className = item.bad ? "wfc-bad" : "";
      button.innerHTML = `${item.icon || ""}<span>${item.label}${item.about ? `<small>${item.about}</small>` : ""}</span>`;
      button.addEventListener("click", () => {
        close();
        item.run();
      });
      menu.append(button);
    });
    root.append(menu);
    const box = root.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 12)) - box.left}px`;
    menu.style.top = `${Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 12)) - box.top}px`;
    menu.querySelector("button:not(:disabled)")?.focus({ preventScroll: true });

    const closing = new AbortController();
    const close = () => {
      menu.remove();
      closing.abort();
    };
    const listen = { signal: AbortSignal.any([closing.signal, signal]), capture: true };
    addEventListener("pointerdown", (event) => !menu.contains(event.target) && close(), listen);
    addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      close();
      opener?.focus?.();
    }, listen);
  }

  const addMenu = (run) =>
    Object.entries(TYPES).map(([type, { name, about }]) => ({ label: name, about, icon: ICONS[type], run: () => run(type) }));

  function cardMenu(key) {
    const line = chain();
    const at = line.indexOf(key);
    const move = (after) => change(() => {
      const before = after();
      lift(key);
      putAfter(key, before);
    });
    return [
      { label: "Move earlier", off: at < 1, run: () => move(() => previous(previous(key))) },
      { label: "Move later", off: at < 0 || at === line.length - 1, run: () => move(() => draft.next[key]) },
      at < 0
        ? { label: "Add to the end of the line", off: !!previous(key), run: () => connect(line.at(-1) || "start", key) }
        : { label: "Take off the line", run: () => change(() => lift(key)) },
      {
        label: "Delete step",
        bad: true,
        run: () => {
          const message = `${title(key)} deleted. Past runs of it stay in run history.${stopsRun([key])}`;
          change(() => {
            lift(key);
            delete draft.steps[key];
            if (openCard === key) openCard = null;
          }, message);
        },
      },
    ];
  }

  // --- Pointer and keyboard ------------------------------------------------

  // Wiring: drag from one port to a card, or press a port and then pick a
  // card (which is also how the keyboard does it).
  let wiring = null; // {from} or {to}, waiting for the other end
  let ignoreClick = false; // the click that follows a press which armed a port
  let draggedKey = null;

  const boardPoint = (event) => {
    const box = board.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };

  function arm(end) {
    wiring = end;
    const own = end.from || end.to;
    board.querySelectorAll(".wfc-step").forEach((card) => {
      const key = card.dataset.key;
      const loops = end.from ? chain(key).includes(end.from) : chain(end.to).includes(key);
      card.classList.add(key === own || loops ? "wfc-no" : "wfc-can");
    });
    board.querySelector(end.from ? `[data-from="${end.from}"]` : `[data-to="${end.to}"]`)?.classList.add("wfc-armed");
  }

  function armAndAsk(end) {
    arm(end);
    note(`Now pick the step that runs ${end.from ? "next" : "before it"}. Esc cancels.`, false, true);
  }

  function disarm() {
    wiring = null;
    board.querySelector(".wfc-temp")?.remove();
    board.querySelectorAll(".wfc-no, .wfc-can, .wfc-armed").forEach((el) => el.classList.remove("wfc-no", "wfc-can", "wfc-armed"));
    noteBox.hidden = true;
  }

  function finishWire(key) {
    const end = wiring;
    disarm();
    if (end.from) connect(end.from, key);
    else connect(key, end.to);
  }

  // Follows one pointer from press to release.
  function track(move, up) {
    const tracking = new AbortController();
    const listen = { signal: AbortSignal.any([tracking.signal, signal]) };
    const end = (event) => {
      tracking.abort();
      up(event);
    };
    addEventListener("pointermove", move, listen);
    addEventListener("pointerup", end, listen);
    addEventListener("pointercancel", end, listen);
  }

  function dragWire(event, portButton) {
    event.preventDefault();
    portButton.focus({ preventScroll: true });
    let end = portButton.dataset.from ? { from: portButton.dataset.from } : { to: portButton.dataset.to };
    let pulledOff = null; // the card whose incoming wire is being pulled off
    let moved = false;
    const pressed = boardPoint(event);
    track(
      (e) => {
        const point = boardPoint(e);
        if (!moved) {
          if (Math.hypot(point.x - pressed.x, point.y - pressed.y) < 6) return;
          moved = true;
          if (end.to && previous(end.to)) {
            pulledOff = end.to;
            end = { from: previous(end.to) };
          }
          arm(end);
        }
        const a = end.from ? outPoint(end.from) : point;
        const b = end.from ? point : inPoint(end.to);
        const [bendX, bendY] = isTall() ? [0, 40] : [60, 0];
        board.querySelector(".wfc-temp")?.remove();
        board.querySelector(".wfc-wires").insertAdjacentHTML(
          "beforeend",
          `<path class="wfc-wire wfc-temp" d="M${a.x} ${a.y} C${a.x + bendX} ${a.y + bendY} ${b.x - bendX} ${b.y - bendY} ${b.x} ${b.y}"/>`
        );
      },
      (e) => {
        if (!moved) {
          if (e.type === "pointercancel") return;
          armAndAsk(end);
          ignoreClick = true;
          setTimeout(() => (ignoreClick = false), 0);
          return;
        }
        if (e.type === "pointercancel") return disarm();
        const under = document.elementFromPoint(e.clientX, e.clientY);
        const key = under?.closest(".wfc-step")?.dataset.key;
        if (key && key !== pulledOff) return finishWire(key);
        disarm();
        if (key) return;
        if (pulledOff) return change(() => delete draft.next[end.from]);
        if (!end.from || !canvas.contains(under)) return;
        const point = boardPoint(e);
        const place = isTall() ? null : { x: Math.max(MIN_X, point.x), y: Math.max(10, point.y - LINE_Y) };
        showMenu(e.clientX, e.clientY, addMenu((type) => addStep(type, end.from, place)));
      }
    );
  }

  function dragCard(event, card) {
    const key = card.dataset.key;
    const pressed = boardPoint(event);
    const from = { ...positions[key] };
    const before = JSON.stringify(draft);
    const wasManual = draft.manual;
    let moved = false;
    let over = null; // the wire a loose card would be dropped on
    track(
      (e) => {
        const point = boardPoint(e);
        if (!moved) {
          if (Math.hypot(point.x - pressed.x, point.y - pressed.y) < 5) return;
          moved = true;
          freeze();
          draggedKey = key;
          card.classList.add("wfc-dragging");
        }
        draft.steps[key].x = Math.round(Math.max(MIN_X, from.x + point.x - pressed.x));
        draft.steps[key].y = Math.round(Math.max(10, from.y + point.y - pressed.y));
        layout();
        over = previous(key) || draft.next[key] ? null : wireUnder({ x: positions[key].x + CARD_W / 2, y: positions[key].y + LINE_Y });
        if (over) board.querySelector(`[data-wire="${over}"]`).classList.add("wfc-hot");
      },
      () => {
        draggedKey = null;
        if (!moved) return;
        undoStack.push(before);
        if (over) {
          putAfter(key, over);
          draft.manual = wasManual;
        }
        render();
      }
    );
  }

  function wireUnder(point) {
    for (const wire of board.querySelectorAll("[data-wire]")) {
      const length = wire.getTotalLength();
      for (let at = 0; at <= length; at += 14) {
        const spot = wire.getPointAtLength(at);
        if (Math.abs(spot.x - point.x) < 120 && Math.abs(spot.y - point.y) < 46) return wire.dataset.wire;
      }
    }
    return null;
  }

  function onBoardClick(event) {
    const button = event.target.closest("button");
    const card = event.target.closest(".wfc-step");
    const key = card?.dataset.key;
    const isPort = button?.classList.contains("wfc-port");
    if (ignoreClick && isPort) return;
    if (wiring) {
      event.preventDefault();
      if (key && key !== (wiring.from || wiring.to)) finishWire(key);
      else if (button?.dataset.from === "start" && wiring.to) finishWire("start");
      else disarm();
      return;
    }
    if (!button) return;
    const box = button.getBoundingClientRect();
    if (isPort) armAndAsk(button.dataset.from ? { from: button.dataset.from } : { to: button.dataset.to });
    else if (button.dataset.act === "edit") {
      openCard = openCard === key ? null : key;
      render();
      board.querySelector(`[data-key="${key}"] ${openCard ? "select" : '[data-act="edit"]'}`)?.focus({ preventScroll: true });
    } else if (button.dataset.act === "more") showMenu(box.right - 225, box.bottom + 4, cardMenu(key));
    else if (button.dataset.act === "preview") fillFromCommits(key, button);
    else if (button.dataset.drop) {
      const { drop, value } = button.dataset;
      change(() => (draft.steps[key][drop] = draft.steps[key][drop].filter((other) => other !== value)));
    } else if (button.dataset.rule) {
      const step = draft.steps[button.dataset.rule];
      change(() => (step.fail = step.fail === "stop" ? "continue" : "stop"));
      board.querySelector(`[data-rule="${button.dataset.rule}"]`)?.focus({ preventScroll: true });
    } else if (button.dataset.cut) change(() => delete draft.next[button.dataset.cut]);
    else if (button.dataset.insert) showMenu(box.left, box.bottom + 4, addMenu((type) => addStep(type, button.dataset.insert)));
  }

  function onField(event) {
    const { f: field } = event.target.dataset;
    if (!field || field === "object" || field === "notes") return; // typed text: onTyping
    const { value, checked } = event.target;
    const step = draft.steps[event.target.closest(".wfc-step").dataset.key];
    change(() => {
      if (field === "pick") {
        const split = value.indexOf("|");
        if (split > 0) step[value.slice(0, split)].push(value.slice(split + 1));
      } else if (field === "review") step.review = checked;
      else if (field === "auto") step.auto = value === "true";
      else if (field === "wait") step.wait = Number(value);
      else step[field] = value;
    });
  }

  // Typed text changes the draft without redrawing the card: a redraw on
  // blur would swallow the click (on Done, on a port) that caused the blur.
  function onTyping(event) {
    const { f: field } = event.target.dataset;
    if (field !== "object" && field !== "notes") return;
    if (!event.target.dataset.typing) {
      event.target.dataset.typing = "1"; // one Undo step per visit to the field
      undoStack.push(JSON.stringify(draft));
    }
    draft.steps[event.target.closest(".wfc-step").dataset.key][field] = event.target.value;
    syncBar();
  }

  // --- Server --------------------------------------------------------------

  async function fillFromCommits(key, button) {
    const step = draft.steps[key];
    const status = button.parentElement.querySelector("[data-preview-status]");
    const body = new FormData();
    body.append("csrf_token", root.dataset.csrf);
    step.groups.forEach((group) => body.append("group_names", group));
    step.items.forEach((id) => body.append("builder_ids", id));
    if (step.notes.trim()) body.append("additional_description", step.notes.trim());
    setBusy(button, true);
    showLoading(status, "Reading commits since the last build...");
    try {
      const response = await fetch(root.dataset.previewUrl, { method: "POST", body, signal });
      const answer = await response.json();
      if (!response.ok) throw new Error(answer.error);
      if (!draft.steps[key]) return;
      change(() => {
        const target = draft.steps[key];
        if (answer.bump_type) target.bump = answer.bump_type;
        if (answer.change_type_id && data.changes.some(([id]) => id === answer.change_type_id)) target.change = answer.change_type_id;
        if (answer.object) target.object = answer.object.slice(0, 255);
        if (answer.description) target.notes = answer.description;
      });
      note(
        answer.commit_count > 0
          ? `Filled in from ${answer.commit_count} commit(s) since the last build. Check it before you save.`
          : "No new commits since the last build."
      );
    } catch (error) {
      if (signal.aborted) return;
      status.textContent = error.message || "Couldn't read the commits. Try again.";
    } finally {
      setBusy(button, false);
    }
  }

  async function save() {
    const line = chain();
    const steps = {};
    const placed = {};
    for (const [key, { x, y, ...step }] of Object.entries(draft.steps)) {
      steps[key] = step;
      placed[key] = [x, y];
    }
    const wires = Object.fromEntries(Object.entries(draft.next).filter(([from]) => from !== "start" && !line.includes(from)));
    setBusy(control("save"), true);
    root.querySelector(".wfc-canvas").inert = true; // an edit made now would be lost when the answer loads
    try {
      const response = await fetch(root.dataset.saveUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf },
        body: JSON.stringify({ revision: data.revision, steps, line, wires, positions: draft.manual ? placed : {} }),
        signal,
      });
      const answer = await response.json().catch(() => ({}));
      if (!response.ok) {
        const message = answer.error || "Couldn't save the steps. Your changes are still here, so try again.";
        if (draft.steps[answer.step]) {
          openCard = answer.step;
          problem = { step: answer.step, message };
          render();
          board.querySelector(".wfc-problem").scrollIntoView({ block: "center" });
        } else note(message, false, true);
        return;
      }
      load(answer);
      render();
      note("Changes saved.");
    } catch {
      if (!signal.aborted) note("Couldn't reach the server. Your changes are still here, so try again.", false, true);
    } finally {
      setBusy(control("save"), false);
      root.querySelector(".wfc-canvas").inert = false;
    }
  }

  // --- Start ---------------------------------------------------------------

  load(JSON.parse(root.querySelector("[data-canvas-data]").textContent));
  // "Edit this step" on a failed run links here with ?step=.
  const wanted = new URLSearchParams(location.search).get("step");
  if (canManage && draft.steps[wanted]) openCard = wanted;
  render();

  let lastWidth = canvas.clientWidth;
  const resize = new ResizeObserver(() => {
    if (canvas.clientWidth === lastWidth) return;
    lastWidth = canvas.clientWidth;
    layout();
  });
  resize.observe(canvas);
  onPageLeave(() => resize.disconnect());
  // Text heights change once the heading font is in.
  document.fonts.ready.then(() => !signal.aborted && layout());

  if (!canManage) return;

  board.addEventListener("pointerdown", (event) => {
    if (event.button || wiring) return;
    const portButton = event.target.closest(".wfc-port");
    if (portButton) dragWire(event, portButton);
    else if (event.target.closest(".wfc-step header") && !event.target.closest("button") && !isTall())
      dragCard(event, event.target.closest(".wfc-step"));
  });
  board.addEventListener("click", onBoardClick);
  board.addEventListener("change", onField);
  board.addEventListener("input", onTyping);

  control("add").addEventListener("click", (event) => {
    const box = event.currentTarget.getBoundingClientRect();
    showMenu(box.left, box.bottom + 6, addMenu((type) => addStep(type, chain().at(-1) || "start")));
  });
  control("undo").addEventListener("click", undo);
  control("tidy").addEventListener("click", () =>
    change(() => {
      draft.manual = false;
      Object.values(draft.steps).forEach((step) => Object.assign(step, { x: 0, y: 0 }));
    })
  );
  control("save").addEventListener("click", save);
  control("discard").addEventListener("click", () => {
    load(data);
    noteBox.hidden = true;
    render();
  });

  addEventListener("keydown", (event) => {
    if (event.key === "Escape" && wiring) disarm();
    const typing = event.target.closest?.("input, textarea, select, dialog");
    if ((event.ctrlKey || event.metaKey) && !event.shiftKey && event.key.toLowerCase() === "z" && !typing) {
      event.preventDefault();
      undo();
    }
  }, { signal });

  // Leaving with a draft: a real page load, and htmx's page swap.
  addEventListener("beforeunload", (event) => isDirty() && event.preventDefault(), { signal });
  document.addEventListener("htmx:confirm", (event) => {
    if (event.detail.target !== document.body) return; // the Recent runs list refreshing itself
    if (isDirty() && !confirm("Leave without saving your changes to the steps?")) event.preventDefault();
  }, { signal });
});
