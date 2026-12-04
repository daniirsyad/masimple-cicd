// Drop areas for file fields (file_drop macro in partials/_macros.html).
// Loaded once in <head>; every listener is on document, so it covers every
// page htmx swaps in. The real <input type="file"> sits inside the <label>,
// so clicking and the keyboard open the file browser without any JS; this
// adds drag and drop, the chosen-file card, and a type/size check before
// anything is uploaded.
(function () {
  const formatSize = (bytes) =>
    bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

  function problemWith(drop, file) {
    const extensions = drop.dataset.accept.split(",").filter((a) => a.startsWith("."));
    const name = file.name.toLowerCase();
    if (extensions.length && !extensions.some((ext) => name.endsWith(ext))) {
      return `${file.name} can't be used here. Choose a ${drop.dataset.kinds} file.`;
    }
    if (file.size > Number(drop.dataset.maxBytes)) {
      return `${file.name} is ${formatSize(file.size)}; the limit is ${formatSize(Number(drop.dataset.maxBytes))}.`;
    }
    return null;
  }

  // Shows the drop area or the chosen file, from the input's current value.
  function render(drop, error = "") {
    const file = drop.querySelector("input[type=file]").files[0];
    drop.querySelector(".file-drop-zone").classList.toggle("hidden", !!file);
    drop.querySelector(".file-drop-zone").classList.toggle("is-invalid", !!error);
    drop.querySelector(".file-drop-chosen").classList.toggle("hidden", !file);
    drop.querySelector(".file-drop-name").textContent = file ? file.name : "";
    drop.querySelector(".file-drop-size").textContent = file ? formatSize(file.size) : "";
    const errorEl = drop.querySelector(".file-drop-error");
    errorEl.textContent = error;
    errorEl.classList.toggle("hidden", !error);
  }

  function take(drop, files) {
    const input = drop.querySelector("input[type=file]");
    const file = files[0];
    const problem = file && problemWith(drop, file);
    if (problem) {
      input.value = "";
    } else if (file && files !== input.files) {
      const transfer = new DataTransfer();
      transfer.items.add(file);
      input.files = transfer.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      return; // the change listener renders it
    }
    render(drop, problem || "");
  }

  const dropFor = (event) => (event.target instanceof Element ? event.target.closest(".file-drop") : null);
  const hasFiles = (event) => event.dataTransfer && [...event.dataTransfer.types].includes("Files");

  document.addEventListener("dragover", (event) => {
    if (!hasFiles(event)) return;
    // Anywhere else, a dropped file would open in the tab and lose the form.
    event.preventDefault();
    const drop = dropFor(event);
    event.dataTransfer.dropEffect = drop ? "copy" : "none";
    document.querySelectorAll(".file-drop-zone.is-dragging").forEach((zone) => {
      if (!drop || !drop.contains(zone)) zone.classList.remove("is-dragging");
    });
    drop?.querySelector(".file-drop-zone").classList.add("is-dragging");
  });

  document.addEventListener("dragleave", (event) => {
    if (!event.relatedTarget) {
      document.querySelectorAll(".file-drop-zone.is-dragging").forEach((zone) => zone.classList.remove("is-dragging"));
    }
  });

  document.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    document.querySelectorAll(".file-drop-zone.is-dragging").forEach((zone) => zone.classList.remove("is-dragging"));
    const drop = dropFor(event);
    if (drop) take(drop, event.dataTransfer.files);
  });

  document.addEventListener("change", (event) => {
    const drop = dropFor(event);
    if (drop && event.target.matches("input[type=file]")) take(drop, event.target.files);
  });

  document.addEventListener("click", (event) => {
    const drop = dropFor(event);
    if (!drop) return;
    const input = drop.querySelector("input[type=file]");
    if (event.target.closest(".file-drop-replace")) input.click();
    if (event.target.closest(".file-drop-clear")) {
      input.value = "";
      input.dispatchEvent(new Event("change", { bubbles: true }));
      input.focus();
    }
  });

  // form.reset() (closing a modal form) empties the input without a change event.
  document.addEventListener("reset", (event) => {
    setTimeout(() => event.target.querySelectorAll?.(".file-drop").forEach((drop) => render(drop)));
  });
})();
