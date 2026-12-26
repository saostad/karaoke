// Android Auto expands these slots against the phone's current library at browse time.
const labels = {
  "quick:": "Quick play", "picks:": "Pick of the day", "browse:": "Browse categories",
  "action:dj": "DJ Mix", "action:surprise": "Surprise me", "action:shuffle:all": "Shuffle all",
  "action:singers": "Pick a singer", pick1: "Pick 1", pick2: "Pick 2", pick3: "Pick 3", pick4: "Pick 4",
  again: "Sing again", new: "New songs", spotlight: "Spotlight", videos: "Music videos",
  audio: "Audio tracks", playlists: "Playlists", short: "Under 3 min", quick: "Quick sings",
  long: "Epic classics", mix: "Rediscover", languages: "Languages", library: "All songs",
};
const symbols = {
  "action:radio": "radio", "action:dj": "dj", "action:surprise": "sparkle",
  "action:shuffle:all": "shuffle", "action:singers": "mic", again: "restart",
  new: "plus", spotlight: "star", videos: "video", audio: "note", playlists: "playlist",
  short: "ff", quick: "play", long: "headphones", mix: "shuffle", languages: "chat", library: "list",
};

function sections(order) {
  const groups = [];
  for (const key of order.split(" ")) {
    if (key.endsWith(":")) groups.push([key]);
    else groups.at(-1).push(key);
  }
  return groups;
}

// Move a heading with its entire section. Dropping a tile on a heading appends it.
export function moveCarItem(order, from, to) {
  const groups = sections(order);
  const src = groups.find(g => g.includes(from)), dest = groups.find(g => g.includes(to));
  if (!src || !dest || from === to) return order;
  if (from === src[0]) {
    const index = groups.indexOf(dest);
    groups.splice(groups.indexOf(src), 1);
    groups.splice(index, 0, src);
  } else {
    const index = to === dest[0] ? dest.length : dest.indexOf(to);
    src.splice(src.indexOf(from), 1);
    dest.splice(index, 0, from);
  }
  return groups.flat().join(" ");
}

// Serialize writes so a slow response can't undo a later drop.
export function layoutWriter(save, status, failed) {
  let busy = false, pending;
  return async function write(order) {
    pending = order;
    if (busy) return;
    busy = true;
    status("Saving…");
    try {
      while (pending !== undefined) {
        const next = pending;
        pending = undefined;
        await save(next);
      }
      status("Saved");
    } catch (e) {
      failed(e);
    } finally {
      busy = false;
    }
  };
}

export function mountCarLayout(box, field, values, { icon, esc, save, report }) {
  let order = values[field.key], selected = null, drag = null;
  const names = { ...labels, "action:radio": values.radio_name };
  box.innerHTML = `<div class="car-tools"><strong>${esc(field.label)}</strong>
    <span role="status"></span><button type="button" data-retry hidden>Retry</button>
    <button type="button" data-reset>${icon("restart")} Reset</button></div>
    <div class="car-guide">${esc(field.help)}</div><div class="car-board"></div>`;
  const board = box.querySelector(".car-board"), state = box.querySelector("[role=status]");
  const reset = box.querySelector("[data-reset]"), retry = box.querySelector("[data-retry]");
  const write = layoutWriter(save, text => {
    state.textContent = text;
    retry.hidden = true;
  }, e => {
    state.textContent = "Not saved";
    retry.hidden = false;
    report(e, "Car layout not saved. Check the connection and retry");
  });
  retry.onclick = () => write(order);
  reset.onclick = () => commit(field.default);

  function render() {
    reset.disabled = order === field.default;
    board.innerHTML = sections(order).map(([heading, ...keys]) => `
      <div class="car-band" data-band="${heading}">
        <button type="button" class="car-grip" data-key="${heading}" aria-pressed="false">
          <span aria-hidden="true">⠿</span>${esc(names[heading])}</button>
        <div class="car-tiles">${keys.map(key => `
          <button type="button" class="car-tile" data-key="${key}" aria-pressed="false"
                  title="${esc(names[key])}">
            ${icon(symbols[key] || "note")}<span>${esc(names[key])}</span>
          </button>`).join("")}</div>
      </div>`).join("");
  }
  function select(key) {
    selected = key;
    for (const el of board.querySelectorAll("[data-key]")) {
      el.setAttribute("aria-pressed", String(el.dataset.key === selected));
    }
  }
  function commit(next, focus) {
    select(null);
    if (next === order) return;
    order = next;
    render();
    if (focus) board.querySelector(`[data-key="${focus}"]`).focus({ preventScroll: true });
    write(order);
  }
  function activate(key) {
    if (!selected || selected === key) select(selected ? null : key);
    else commit(moveCarItem(order, selected, key), selected);
  }
  // Tap twice or use Tab and Enter as an alternative to dragging.
  board.onclick = e => {
    const el = e.target.closest("[data-key]");
    if (el && e.detail === 0) activate(el.dataset.key);
  };
  board.onkeydown = e => { if (e.key === "Escape") { cancel(); select(null); } };
  function target(x, y) {
    const hit = document.elementFromPoint(x, y);
    if (!hit || !board.contains(hit)) return null;
    const band = hit.closest("[data-band]");
    if (!band) return null;
    return drag.key.endsWith(":") ? band : hit.closest("[data-key]") || band.querySelector(".car-grip");
  }
  function mark() {
    const next = target(drag.x, drag.y);
    drag.hover?.classList.remove("car-target");
    drag.hover = next;
    next?.classList.add("car-target");
  }
  function scroll() {
    if (!drag || !board.isConnected) return;
    const edge = drag.source.offsetHeight;
    const top = document.querySelector(".finder").getBoundingClientRect().bottom + edge;
    const bottom = window.innerHeight - edge;
    const offset = Math.min(0, drag.y - top) + Math.max(0, drag.y - bottom);
    if (offset) {
      window.scrollBy(0, Math.sign(offset) * Math.sqrt(Math.abs(offset)));
      mark();
    }
    drag.frame = requestAnimationFrame(scroll);
  }
  function cancel() {
    if (!drag) return;
    cancelAnimationFrame(drag.frame);
    drag.ghost?.remove();
    drag.source.classList.remove("car-moving");
    drag.hover?.classList.remove("car-target");
    drag = null;
  }
  board.onpointerdown = e => {
    const source = e.target.closest("[data-key]");
    if (!source || e.button !== 0 || !e.isPrimary || drag) return;
    source.setPointerCapture(e.pointerId);
    drag = { source, key: source.dataset.key, id: e.pointerId };
  };
  board.onpointermove = e => {
    if (!drag || e.pointerId !== drag.id) return;
    drag.x = e.clientX;
    drag.y = e.clientY;
    if (!drag.ghost) {
      if (drag.source.contains(document.elementFromPoint(drag.x, drag.y))) return;
      const ghost = drag.ghost = drag.source.cloneNode(true);
      ghost.classList.add("car-ghost");
      ghost.setAttribute("inert", "");
      ghost.style.width = drag.source.offsetWidth + "px";
      drag.source.classList.add("car-moving");
      box.append(ghost);
      drag.frame = requestAnimationFrame(scroll);
    }
    drag.ghost.style.left = drag.x + "px";
    drag.ghost.style.top = drag.y + "px";
    mark();
  };
  board.onpointerup = e => {
    if (!drag || e.pointerId !== drag.id) return;
    const { key, ghost } = drag;
    const hit = target(e.clientX, e.clientY);
    const dest = hit?.dataset.key || hit?.dataset.band;
    cancel();
    if (!dest) return;
    if (!ghost && key === dest) activate(key);
    else commit(moveCarItem(order, key, dest));
  };
  board.onlostpointercapture = board.onpointercancel = cancel;
  render();
  return cancel;
}
