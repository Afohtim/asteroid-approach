// Everything here also appears in the page's text and tables.
{
  // Chart tooltips, on hover and keyboard focus.
  const tip = document.createElement("div");
  tip.id = "tip";
  tip.hidden = true;
  tip.setAttribute("aria-hidden", "true"); // each point has its own label
  document.body.append(tip);

  const show = (point) => {
    tip.replaceChildren(
      ...point.dataset.tip.split("\n").map((line) => {
        const row = document.createElement("div");
        row.textContent = line;
        return row;
      })
    );
    tip.hidden = false;
    const mark = point.querySelector(".mark").getBoundingClientRect();
    const left = mark.left + mark.width / 2 - tip.offsetWidth / 2;
    tip.style.left = `${Math.max(8, Math.min(left, innerWidth - tip.offsetWidth - 8))}px`;
    const above = mark.top - tip.offsetHeight - 10;
    tip.style.top = `${above < 8 ? mark.bottom + 10 : above}px`;
  };
  const hide = () => { tip.hidden = true; };

  for (const point of document.querySelectorAll(".pt")) {
    point.addEventListener("pointerenter", () => show(point));
    point.addEventListener("pointerleave", hide);
    point.addEventListener("focus", () => show(point));
    point.addEventListener("blur", hide);
  }
  addEventListener("scroll", hide, { passive: true });

  // The page is a file, so only the browser can tell when it has gone stale.
  const stale = document.querySelector(".stale");
  if (stale) {
    const hours = (Date.now() - Date.parse(stale.dataset.fetched)) / 3600000;
    if (hours > 36) {
      stale.textContent =
        `This data is ${Math.floor(hours / 24)} days old. The daily fetch may have stopped.`;
      stale.hidden = false;
    }
  }
}
