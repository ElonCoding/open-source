// Runs before the page paints, so a saved theme never flashes.
try { const saved = localStorage.getItem("theme"); if (saved) document.documentElement.dataset.theme = saved; } catch { /* storage is off: follow the system */ }
