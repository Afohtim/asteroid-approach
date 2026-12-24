// Everything here also appears in the page's text and tables.
{
  // Chart tooltips, on hover and keyboard focus.
  const tip = document.createElement("div");
  tip.id = "tip";
  tip.hidden = true;
  tip.setAttribute("aria-hidden", "true"); // each point has its own label
  document.body.append(tip);

  // On the map, also pick out the point's arrow and path.
  const light = (point, on) => {
    if (!point.dataset.id) return;
    for (const lines of document.querySelectorAll(`[data-lines="${point.dataset.id}"]`)) {
      lines.classList.toggle("on", on);
    }
  };

  const show = (point) => {
    light(point, true);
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
  const leave = (point) => { hide(); light(point, false); };

  // Listen on the whole page, because the map replaces its points.
  const listen = (type, action) => {
    document.addEventListener(type, (event) => {
      const point = event.target.closest?.(".pt");
      // Moving within a point is not entering or leaving it.
      if (point && !point.contains(event.relatedTarget)) action(point);
    });
  };
  listen("pointerover", show);
  listen("pointerout", leave);
  listen("focusin", show);
  listen("focusout", leave);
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
