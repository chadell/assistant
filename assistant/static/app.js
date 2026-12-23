document.addEventListener("change", (e) => {
  if (e.target.matches("[data-autosubmit]")) e.target.form.submit();
});
document.addEventListener("submit", (e) => {
  const question = e.submitter?.dataset.confirm;
  if (question && !confirm(question)) return e.preventDefault();
  const busy = e.target.dataset.busy;
  if (busy && e.submitter) {
    e.submitter.disabled = true;
    e.submitter.textContent = busy;
  }
});
// Restore buttons if the browser brings the page back from its cache.
window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });

// "+ TODO" and Cancel show or hide the form they point to.
document.addEventListener("click", (e) => {
  const id = e.target.closest("[data-toggle]")?.dataset.toggle;
  if (!id) return;
  const form = document.getElementById(id);
  form.hidden = !form.hidden;
  const opener = document.querySelector(`[data-toggle="${id}"][aria-expanded]`);
  opener.setAttribute("aria-expanded", String(!form.hidden));
  if (form.hidden) opener.focus();
  else form.querySelector("input:not([type=hidden])").focus();
});

// Offer the existing tags as buttons under a tags field.
const tagColors = JSON.parse(document.getElementById("tag-colors").textContent);
const splitTags = (value) => value.split(",").map((t) => t.trim()).filter(Boolean);
document.addEventListener("focusin", (e) => {
  const input = e.target;
  if (!input.matches("input[name=tags]") || input.dataset.ready || !Object.keys(tagColors).length) return;
  input.dataset.ready = "1";
  const box = document.createElement("div");
  box.className = "tags pick";
  const has = (name) => splitTags(input.value).some((t) => t.toLowerCase() === name.toLowerCase());
  const refresh = () => {
    for (const b of box.children) {
      b.setAttribute("aria-pressed", String(has(b.value)));
      b.textContent = (has(b.value) ? "✓ " : "") + b.value;
    }
  };
  for (const [name, color] of Object.entries(tagColors)) {
    const b = document.createElement("button");
    b.type = "button";
    b.value = name;
    b.className = `tag c-${color}`;
    b.addEventListener("click", () => {
      const tags = splitTags(input.value);
      input.value = (has(name) ? tags.filter((t) => t.toLowerCase() !== name.toLowerCase()) : [...tags, name]).join(", ");
      refresh();
    });
    box.append(b);
  }
  input.addEventListener("input", refresh);
  refresh();
  input.closest("label").after(box);
});

// After changing a TODO's notes, show that TODO open again.
const changed = /^#todo-\d+$/.test(location.hash) && document.querySelector(location.hash);
if (changed) {
  changed.open = true;
  changed.scrollIntoView({ block: "nearest" });
  // Browsers keep the #part across redirects, which would reopen it after unrelated actions.
  history.replaceState(null, "", location.pathname + location.search);
}

// Drag a TODO by its text onto another to merge it into that one. Only the summary can be dragged, so the tick box,
// buttons and fields keep working as usual; the whole row takes the drop.
let dragged = null;
let dropOn = null;
const rowAt = (node) => (node instanceof Element ? node : node?.parentElement)?.closest(".todos > li[data-todo]");
const markDrop = (row) => {
  if (dropOn && dropOn !== row) dropOn.classList.remove("drop");
  dropOn = row;
  row?.classList.add("drop");
};
document.addEventListener("dragstart", (e) => {
  // A drag that starts on a link inside the summary has the link as target, and stays a link drag.
  if (!e.target.matches?.("summary[draggable]")) return;
  dragged = rowAt(e.target);
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", e.target.querySelector(".text")?.textContent || "");  // Firefox needs data
  dragged.classList.add("dragging");
});
document.addEventListener("dragover", (e) => {
  const row = rowAt(e.target);
  if (!dragged || !row || row === dragged) return markDrop(null);
  e.preventDefault();  // allows the drop
  e.dataTransfer.dropEffect = "move";
  markDrop(row);
});
document.addEventListener("drop", (e) => {
  if (!dragged || !dropOn || document.querySelector(".todos > li.merging")) return;
  e.preventDefault();
  dragged.classList.add("merging");
  dropOn.classList.add("merging");
  const form = document.createElement("form");
  form.method = "post";
  form.action = `/todos/${dragged.dataset.todo}/merge`;
  for (const [name, value] of [["into", dropOn.dataset.todo], ["next", location.pathname + location.search]]) {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    form.append(input);
  }
  document.body.append(form);
  form.submit();
});
// Also runs after Escape, and after a drop outside a row.
document.addEventListener("dragend", () => {
  dragged?.classList.remove("dragging");
  markDrop(null);
  dragged = null;
});

// Close an open priority menu with Escape or by clicking elsewhere.
const closeMenus = (except) => {
  for (const menu of document.querySelectorAll(".prio[open]")) if (menu !== except) menu.open = false;
};
document.addEventListener("click", (e) => closeMenus(e.target.closest(".prio")));
document.addEventListener("keydown", (e) => {
  const menu = e.key === "Escape" && document.querySelector(".prio[open]");
  if (menu) { menu.open = false; menu.querySelector("summary").focus(); }
});

// Demo mode blurs private text (see .demo in the CSS). Tooltips and the tab title would still show it, so they are
// put aside while it is on.
const setDemo = (on) => {
  const root = document.documentElement;
  root.classList.toggle("demo", on);
  document.getElementById("demo").setAttribute("aria-pressed", on);
  for (const el of document.querySelectorAll(on ? "main [title], .toast [title]" : "[data-demo-title]")) {
    if (on) { el.dataset.demoTitle = el.title; el.removeAttribute("title"); }
    else { el.title = el.dataset.demoTitle; delete el.dataset.demoTitle; }
  }
  if (on) { root.dataset.title ??= document.title; document.title = "Assistant"; }
  else if (root.dataset.title) document.title = root.dataset.title;
};
const toggleDemo = () => {
  const on = !document.documentElement.classList.contains("demo");
  if (on) localStorage.setItem("demo", "on"); else localStorage.removeItem("demo");
  setDemo(on);
};
setDemo(localStorage.getItem("demo") === "on");
document.getElementById("demo").addEventListener("click", toggleDemo);
document.addEventListener("keydown", (e) => {
  if (e.key === "D" && e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey && !e.target.closest("input, textarea, select, [contenteditable]")) toggleDemo();
});

// Swap light and dark. Choosing what the computer already uses goes back to following it.
document.getElementById("theme").addEventListener("click", () => {
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  const next = (root.style.colorScheme || system) === "dark" ? "light" : "dark";
  if (next === system) localStorage.removeItem("theme");
  else localStorage.setItem("theme", next);
  root.style.colorScheme = next === system ? "" : next;
});
