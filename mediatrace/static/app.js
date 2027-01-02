const $ = (selector) => document.querySelector(selector);

const theme = $("#theme");
theme.value = document.documentElement.dataset.theme ?? "";
theme.addEventListener("change", () => {
  if (theme.value) document.documentElement.dataset.theme = theme.value; else delete document.documentElement.dataset.theme;
  try { localStorage.setItem("theme", theme.value); } catch { /* storage is off: applies to this page only */ }
});

// After a submit, take keyboard and screen reader users to the outcome.
($("#problem") ?? $("#answer"))?.focus();

const file = $("#file");
if (file) {
  const zone = file.closest(".drop"), preview = $("#preview"), picked = $("#picked"), empty = picked.textContent;
  const show = () => {
    const chosen = file.files[0];
    URL.revokeObjectURL(preview.src);
    preview.hidden = !chosen?.type.startsWith("image/");
    if (!preview.hidden) preview.src = URL.createObjectURL(chosen);
    picked.textContent = chosen ? `${chosen.name} (${(chosen.size / 1048576).toFixed(1)} MB)` : empty;
  };
  file.addEventListener("change", show);
  preview.addEventListener("error", () => { preview.hidden = true; });
  for (const type of ["dragenter", "dragover"]) zone.addEventListener(type, (e) => { e.preventDefault(); zone.classList.add("over"); });
  for (const type of ["dragleave", "drop"]) zone.addEventListener(type, (e) => { e.preventDefault(); zone.classList.remove("over"); });
  zone.addEventListener("drop", (e) => { if (e.dataTransfer.files.length) { file.files = e.dataTransfer.files; show(); } });
}

for (const form of document.querySelectorAll("form[data-busy]")) {
  const button = form.querySelector("button"), label = button.textContent, status = form.querySelector(".busy");
  form.addEventListener("submit", () => {
    button.disabled = true;
    button.textContent = form.dataset.busy;
    status.textContent = form.dataset.wait ?? "This takes a few seconds. Videos take longer. Keep this page open.";
  });
  addEventListener("pageshow", () => { button.disabled = false; button.textContent = label; status.textContent = ""; });
}

const filter = $("#filter");
if (filter) {
  const rows = [...document.querySelectorAll(".history li")];
  filter.closest(".filter").hidden = false;
  filter.addEventListener("input", () => {
    const wanted = filter.value.trim().toLowerCase();
    for (const row of rows) row.hidden = !row.textContent.toLowerCase().includes(wanted);
    $("#filter-count").textContent = wanted ? `${rows.filter((row) => !row.hidden).length} of ${rows.length} shown` : "";
  });
}
