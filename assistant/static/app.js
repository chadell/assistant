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

// Close an open priority menu with Escape or by clicking elsewhere.
const closeMenus = (except) => {
  for (const menu of document.querySelectorAll(".prio[open]")) if (menu !== except) menu.open = false;
};
document.addEventListener("click", (e) => closeMenus(e.target.closest(".prio")));
document.addEventListener("keydown", (e) => {
  const menu = e.key === "Escape" && document.querySelector(".prio[open]");
  if (menu) { menu.open = false; menu.querySelector("summary").focus(); }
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
