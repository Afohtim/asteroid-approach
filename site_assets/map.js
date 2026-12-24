// Moves the objects and the Moon on the map to any moment in the next 60 days.
//
// build_site.py draws the first moment, which also works without scripts. From then
// on this draws the same things in the same way, and a test compares the two.
{
  // --- Values as text ---

  const escape = (text) =>
    text.replace(/[&<>"']/g, (c) => `&${{ "&": "amp", "<": "lt", ">": "gt", '"': "quot", "'": "#x27" }[c]};`);
  const distanceText = (value) => value.toFixed(Math.abs(value) < 10 ? 2 : 1);
  const heightText = (z) => `${distanceText(Math.abs(z))} ${z >= 0 ? "above" : "below"}`;
  const errorText = (degrees) => {
    if (degrees < 1) return `${(Math.max(Math.ceil(degrees * 100), 1) / 100).toFixed(2)}°`;
    if (degrees < 10) return `${(Math.ceil(degrees * 10) / 10).toFixed(1)}°`;
    return `${Math.ceil(degrees)}°`;
  };
  const dayText = (date) =>
    `${date.getUTCDate()} ${"Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ")[date.getUTCMonth()]} ${date.getUTCFullYear()}`;
  const minuteText = (ms) => {
    const date = new Date(ms + 30000);
    return `${dayText(date)}, ${date.toISOString().slice(11, 16)} UTC`;
  };

  // --- Positions. A moment is in days since the first saved midnight ---

  const between = (a, b, fraction) => [0, 1, 2].map((n) => a[n] + (b[n] - a[n]) * fraction);

  /** Where an object is: placed, or only its error if that is too uncertain, or null. */
  const locate = (object, moment, data) => {
    const { days } = object;
    const day = Math.floor(moment);
    if (!days[day] || !days[day + 1]) return null;
    const error = Math.max(days[day][3], days[day + 1][3]);
    if (error > data.maxError) return { object, error, placed: false };

    const last = days.findLastIndex(Boolean);
    const at = (t) => {
      const n = Math.min(Math.floor(t), last - 1);
      return between(days[n], days[n + 1], t - n);
    };
    const path = (end) => days.filter((place, n) => place && moment < n && n < end);
    const now = at(moment);
    const later = Math.min(moment + data.arrowDays, last);
    const passed = object.closestDay < moment;
    return {
      object, error, now, passed,
      placed: true,
      onMap: Math.hypot(now[0], now[1]) <= data.reach,
      away: Math.hypot(...now),
      ahead: [now, ...path(later), at(later)],
      track: object.closest && !passed ? [now, ...path(object.closestDay), object.closest] : [],
    };
  };

  // --- Drawing ---

  const tipText = (item) =>
    [
      `${distanceText(item.away)} Moon distances away`,
      item.object.name,
      `${heightText(item.now[2])} the plane`,
      `${item.passed ? "Was closest" : "Closest"} on ${item.object.when}, at ${item.object.at}`,
    ].join("\n");

  /** The first free box for a label, trying the one it had before first. */
  const freeSpot = (label, taken, width, corners, previous) => {
    const { x, y, radius, name } = label;
    const long = name.length * 7.6, high = 14, gap = radius + 4;
    const spots = [
      [x + gap, y - high / 2],
      [x - gap - long, y - high / 2],
      [x - long / 2, y - gap - high],
      [x - long / 2, y + gap],
    ];
    if (corners) {
      spots.push(
        [x + gap * 0.7, y - gap - high / 2],
        [x + gap * 0.7, y + gap - high / 2],
        [x - gap * 0.7 - long, y - gap - high / 2],
        [x - gap * 0.7 - long, y + gap - high / 2]
      );
    }
    const order = [...spots.keys()];
    if (previous !== undefined) order.unshift(previous);
    for (const n of order) {
      const [left, top] = spots[n];
      const right = left + long, bottom = top + high;
      const inside = left >= 0 && right <= width && top >= 0 && bottom <= width;
      if (inside && !taken.some(([x1, y1, x2, y2]) => left < x2 && right > x1 && top < y2 && bottom > y1)) {
        return { n, box: [left, top, right, bottom] };
      }
    }
    return null;
  };

  /** Everything on the map that moves. rings holds the spots of the ring numbers. */
  const draw = (items, moonAt, width, rings, data, spots = new Map()) => {
    const middle = width / 2, edge = middle - 4, small = width < 500;
    const f = (value) => value.toFixed(1);
    const spot = (p) => [middle + (p[0] * edge) / data.reach, middle - (p[1] * edge) / data.reach];
    const line = (places) => "M" + places.map((p) => spot(p).map(f).join(" ")).join("L");
    const around = (x, y, size) => [x - size, y - size, x + size, y + size];
    const degrees = (angle) => ((angle * 180) / Math.PI).toFixed(0);

    const taken = [];
    for (let n = 0; n < 377; n++) {
      taken.push(around(middle + edge * Math.cos(n / 60), middle + edge * Math.sin(n / 60), 1));
    }
    const flat = (item) => Math.hypot(item.now[0], item.now[1]);
    const ordered = items
      .filter((item) => item?.placed)
      .sort((a, b) => a.object.top - b.object.top || flat(b) - flat(a));

    let lines = "", marks = "", names = "";
    const labels = [];
    for (const item of ordered) {
      const { object, onMap, passed } = item;
      const css =
        (object.top ? " closest" : "") + (item.now[2] < 0 ? " below" : "") + (passed ? " passed" : "");
      const radius = object.top ? 7 : small ? 4.5 : 5.5;
      let [x, y] = spot(item.now);
      let own = "", mark;
      if (item.track.length) own += `<path class="map-track" d="${line(item.track)}"/>`;
      if (object.closest && (onMap || !passed)) {
        const [cx, cy] = spot(object.closest);
        own += `<path class="map-cross" d="M${f(cx - 4)} ${f(cy - 4)}l8 8m0 -8l-8 8"/>`;
        taken.push(around(cx, cy, 5));
      }
      if (onMap) {
        const [a, b] = item.ahead.slice(-2).map(spot);
        const turn = degrees(Math.atan2(b[1] - a[1], b[0] - a[0]));
        own +=
          `<path class="map-arrow" d="${line(item.ahead)}"/>` +
          '<path class="map-head" d="M2 0L-7 -4.5L-7 4.5Z"' +
          ` transform="translate(${f(b[0])} ${f(b[1])}) rotate(${turn})"/>`;
        mark = `<circle class="mark" cx="${f(x)}" cy="${f(y)}" r="${radius}"/>`;
      } else {
        const angle = Math.atan2(y - middle, x - middle);
        x = middle + (edge - 10) * Math.cos(angle);
        y = middle + (edge - 10) * Math.sin(angle);
        mark =
          '<path class="mark" d="M8 0L-5 -6.5L-5 6.5Z"' +
          ` transform="translate(${f(x)} ${f(y)}) rotate(${degrees(angle)})"/>`;
      }
      taken.push(around(x, y, radius + 2));
      if (onMap || !passed) labels.push({ x, y, radius, name: object.name, id: object.id, top: object.top });
      lines += `<g class="map-lines${css}" data-lines="${object.id}">${own}</g>`;
      const tip = tipText(item);
      marks +=
        `<a class="pt${css}" href="approach/${object.id}.html" data-id="${object.id}"` +
        ` data-tip="${escape(tip)}" aria-label="${escape(tip.replaceAll("\n", ", "))}">` +
        `<circle class="hit" cx="${f(x)}" cy="${f(y)}" r="12"/>${mark}</a>`;
    }

    const [moonX, moonY] = spot(moonAt);
    taken.push(around(middle, middle, 6), around(moonX, moonY, 5));
    for (const [x, y] of rings) taken.push(around(x, y, 9));
    for (const label of labels.reverse()) {
      const found = freeSpot(label, taken, width, !small, spots.get(label.id));
      if (!found) continue;
      spots.set(label.id, found.n);
      const [left, , right, bottom] = found.box;
      taken.push(found.box);
      names +=
        `<text class="map-name${label.top ? " closest" : ""}" x="${f((left + right) / 2)}"` +
        ` y="${f(bottom - 3)}" text-anchor="middle">${escape(label.name)}</text>`;
    }
    return (
      `<g clip-path="url(#map-${width})">${lines}</g>` +
      `<circle class="map-earth" cx="${f(middle)}" cy="${f(middle)}" r="${small ? 4 : 5}"/>` +
      `<circle class="map-moon" cx="${f(moonX)}" cy="${f(moonY)}" r="${small ? 2.5 : 3.5}"/>` +
      marks + names
    );
  };

  const moonPlace = (moment, data) => {
    const day = Math.floor(moment);
    return between(data.moon[day], data.moon[day + 1], moment - day);
  };

  /** The table's rows, nearest first. */
  const rows = (items, headings) =>
    items
      .filter((item) => item?.placed)
      .sort((a, b) => a.away - b.away)
      .map((item) => {
        const { link, cell } = item.object;
        const cells = [link, distanceText(item.away), heightText(item.now[2]), errorText(item.error), cell];
        const row = cells.map((c, n) => `<td data-l="${headings[n]}"><span>${c}</span></td>`).join("");
        return `<tr class="${item.passed ? "passed" : ""}">${row}</tr>`;
      })
      .join("");

  const uncertain = (items) =>
    items
      .filter((item) => item && !item.placed)
      .map((item) => `${item.object.link} (${item.error >= 180 ? "anywhere" : errorText(item.error)})`)
      .join(", ");

  // --- The page ---

  const start = () => {
    const get = (id) => document.getElementById(id);
    const data = JSON.parse(get("map-data").textContent);
    const slider = get("map-date"), reset = get("map-reset");
    const table = document.querySelector("#map-table table");
    const headings = [...table.querySelectorAll("th")].map((th) => th.textContent);
    const maps = [...document.querySelectorAll(".map svg")].map((svg) => ({
      width: svg.viewBox.baseVal.width,
      moving: svg.querySelector(".map-moving"),
      rings: [...svg.querySelectorAll("[data-ring]")].map((t) => [+t.getAttribute("x"), t.getAttribute("y") - 4.5]),
      spots: new Map(),
    }));

    const update = () => {
      const days = +slider.value;
      const moment = data.offset + days;
      const items = data.objects.map((object) => locate(object, moment, data));
      for (const map of maps) {
        if (days === 0) map.spots.clear();
        map.moving.innerHTML = draw(items, moonPlace(moment, data), map.width, map.rings, data, map.spots);
      }
      const when = minuteText(data.start + days * 86400000);
      get("map-title").textContent = days ? "Where they will be" : "Where they are now";
      get("map-when").textContent = when;
      get("map-shown").textContent = when;
      slider.setAttribute("aria-valuetext", when);
      reset.disabled = days === 0;
      get("map-count").textContent = items.filter((item) => item?.placed).length;
      table.tBodies[0].innerHTML = rows(items, headings);
      if (get("tip")) get("tip").hidden = true; // its point has just been replaced
      const list = uncertain(items);
      get("map-uncertain").hidden = !list;
      get("map-uncertain-list").innerHTML = list;
    };

    let waiting = false; // redraw at most once per frame
    slider.addEventListener("input", () => {
      if (waiting) return;
      waiting = true;
      requestAnimationFrame(() => { waiting = false; update(); });
    });
    reset.addEventListener("click", () => {
      slider.value = 0;
      update();
      slider.focus();
    });
    slider.value = 0; // some browsers restore the last value on reload
    get("map-shown").textContent = get("map-when").textContent;
    get("map-dates").hidden = false;
  };

  if (typeof document !== "undefined") start();
  else module.exports = { locate, draw, moonPlace, rows, uncertain, minuteText }; // for the test
}
