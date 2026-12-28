// One workflow run (workflows/run.html): places the server's step cards along
// a wire, coloured by how far the run got, and polls while it is going.
onPageReady(() => {
  const root = document.querySelector("[data-workflow-run]");
  if (!root) return;

  const signal = pageSignal();
  const { pollUrl, snapshot } = root.dataset;
  if (pollUrl) {
    let refreshing = false;
    pageInterval(() => {
      if (refreshing) return;
      fetch(pollUrl, { signal })
        .then((response) => response.json())
        .then((data) => {
          // Not under the open Stop run dialog: the next poll tries again.
          if (data.snapshot === snapshot || refreshing || document.querySelector("dialog[open]")) return;
          refreshing = true;
          refreshPage();
          // A failed refresh leaves this page showing: try again later.
          setTimeout(() => (refreshing = false), 10000);
        })
        .catch(() => {});
    }, 2000);
  }

  const canvas = root.querySelector(".wfc-canvas");
  if (!canvas) return;
  const board = canvas.querySelector(".wfc-board");
  const wires = board.querySelector(".wfc-wires");
  const start = board.querySelector(".wfc-start");
  const finish = board.querySelector(".wfc-finish");
  const cards = [...board.querySelectorAll(".wfc-step")];

  // Same measures as js/workflow-canvas.js.
  const CARD_W = 268;
  const LINE_Y = 56;
  const GAP = 118;
  const FIRST_X = 108;
  const TOP = 34;

  // A line through points, with rounded corners.
  function path(points) {
    let d = `M${points[0].x} ${points[0].y}`;
    for (let i = 1; i < points.length - 1; i++) {
      const [a, b, c] = [points[i - 1], points[i], points[i + 1]];
      const before = Math.hypot(b.x - a.x, b.y - a.y);
      const after = Math.hypot(c.x - b.x, c.y - b.y);
      const r = Math.min(20, before / 2, after / 2);
      d += ` L${b.x + ((a.x - b.x) / before) * r} ${b.y + ((a.y - b.y) / before) * r}`;
      d += ` Q${b.x} ${b.y} ${b.x + ((c.x - b.x) / after) * r} ${b.y + ((c.y - b.y) / after) * r}`;
    }
    const end = points.at(-1);
    return `${d} L${end.x} ${end.y}`;
  }

  function wire(className, d) {
    const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
    line.setAttribute("class", `wfc-wire ${className}`);
    line.setAttribute("d", d);
    wires.append(line);
  }

  function layout() {
    const tall = canvas.clientWidth < 660;
    canvas.classList.toggle("wfc-tall", tall);
    const heights = cards.map((card) => card.offsetHeight);
    const at = [];
    let y = tall ? 84 : TOP;
    if (tall) {
      heights.forEach((h, i) => {
        y += 64;
        at[i] = { x: 16, y, h };
        y += h;
      });
      start.style.cssText = "left:20px;top:16px";
      finish.style.cssText = `left:31px;top:${y + 34}px`;
      y += 95;
    } else {
      const perRow = Math.max(1, Math.floor((canvas.clientWidth - FIRST_X - 86 + GAP) / (CARD_W + GAP)));
      for (let i = 0; i < cards.length; i += perRow) {
        const row = heights.slice(i, i + perRow);
        row.forEach((h, k) => (at[i + k] = { x: FIRST_X + k * (CARD_W + GAP), y, h }));
        y += Math.max(...row) + 66;
      }
      start.style.cssText = `left:24px;top:${TOP + LINE_Y - 22}px`;
      finish.style.cssText = `left:${at.at(-1).x + CARD_W + 32}px;top:${at.at(-1).y + LINE_Y - 11}px`;
      y -= 32;
    }
    cards.forEach((card, i) => (card.style.cssText = tall ? `top:${at[i].y}px` : `left:${at[i].x}px;top:${at[i].y}px`));
    board.style.height = `${y}px`;

    const out = (i) => {
      if (i < 0) return tall ? { x: 42, y: 60 } : { x: 68, y: TOP + LINE_Y };
      return tall ? { x: 42, y: at[i].y + at[i].h } : { x: at[i].x + CARD_W, y: at[i].y + LINE_Y };
    };
    const into = (i) => (tall ? { x: 42, y: at[i].y } : { x: at[i].x, y: at[i].y + LINE_Y });

    wires.replaceChildren();
    board.querySelectorAll(".wfr-label").forEach((label) => label.remove());
    cards.forEach((card, i) => {
      const a = out(i - 1);
      const b = into(i);
      const from = i ? cards[i - 1].dataset.status : card.dataset.status;
      const reached = card.dataset.status !== "todo";
      let points = [a, b];
      let middle = { x: tall ? 62 : (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      if (!tall && b.x < a.x) {
        const between = b.y - LINE_Y - 33;
        points = [a, { x: a.x + 40, y: a.y }, { x: a.x + 40, y: between }, { x: b.x - 40, y: between }, { x: b.x - 40, y: b.y }, b];
        middle = { x: a.x - 60, y: between };
      }
      wire(!reached ? "wfc-loose" : from === "kept" ? "wfr-kept" : "", path(points));
      const stopped = !reached && root.dataset.runStatus === "failed";
      if (!i || from !== "failed" || !(reached || stopped)) return;
      if (stopped) wire("wfr-broke", tall ? `M${a.x} ${a.y}V${a.y + 16}` : `M${a.x} ${a.y}H${a.x + 18}`);
      const label = document.createElement("span");
      label.className = "wfr-label";
      label.textContent = stopped ? "stopped here" : "went on anyway";
      label.style.cssText = `left:${middle.x}px;top:${middle.y}px`;
      board.append(label);
    });
    const end = out(cards.length - 1);
    wire(finish.classList.contains("wfr-off") ? "wfc-loose" : "", tall ? `M${end.x} ${end.y}V${end.y + 34}` : `M${end.x} ${end.y}H${end.x + 32}`);
  }

  layout();
  // Also when a card grows: a resized notes field, the heading font arriving.
  const resize = new ResizeObserver(layout);
  [canvas, ...cards].forEach((el) => resize.observe(el));
  onPageLeave(() => resize.disconnect());
});
