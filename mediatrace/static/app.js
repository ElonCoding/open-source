const input = document.querySelector("#file");
if (input) {
  const zone = input.closest(".drop");
  const show = () => { document.querySelector("#picked").textContent = input.files[0]?.name ?? "Drop a picture or video here, or choose one"; };
  input.addEventListener("change", show);
  for (const type of ["dragenter", "dragover"]) zone.addEventListener(type, (e) => { e.preventDefault(); zone.classList.add("over"); });
  for (const type of ["dragleave", "drop"]) zone.addEventListener(type, (e) => { e.preventDefault(); zone.classList.remove("over"); });
  zone.addEventListener("drop", (e) => { if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; show(); } });
}
for (const form of document.querySelectorAll("form[data-busy]")) {
  const button = form.querySelector("button");
  const label = button.textContent;
  form.addEventListener("submit", () => { button.disabled = true; button.textContent = form.dataset.busy; });
  addEventListener("pageshow", () => { button.disabled = false; button.textContent = label; });
}
