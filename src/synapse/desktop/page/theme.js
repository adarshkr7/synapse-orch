// Runs before anything is drawn, so that the window never flashes in the wrong colours.
(() => {
  const root = document.documentElement, dark = matchMedia("(prefers-color-scheme: dark)");
  const paint = () => {
    const choice = root.dataset.choice;
    root.dataset.theme = choice === "light" || choice === "dark" ? choice : dark.matches ? "dark" : "light";
    dispatchEvent(new Event("themed"));
  };
  dark.addEventListener("change", paint);
  addEventListener("choose-theme", (event) => { root.dataset.choice = event.detail; paint(); });
  paint();
})();
