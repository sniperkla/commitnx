(() => {
  try {
    const saved = localStorage.getItem("nx_theme");
    if (saved === "dark" || saved === "light") {
      document.documentElement.dataset.theme = saved;
    }
  } catch (_) {}
})();
