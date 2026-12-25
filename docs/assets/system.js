const HERE = new URL("./", import.meta.url);
function nav() {
  const nav2 = document.querySelector(".nav");
  if (!nav2) return;
  const toggle = nav2.querySelector(".nav__toggle");
  const bars = '<svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M2 5h14M2 13h14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';
  const cross = '<svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M4 4l10 10M14 4L4 14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';
  const setOpen = (open) => {
    nav2.classList.toggle("is-open", open);
    document.body.classList.toggle("nav-locked", open);
    if (toggle) {
      toggle.setAttribute("aria-expanded", String(open));
      toggle.innerHTML = open ? cross : bars;
    }
  };
  toggle?.addEventListener("click", () => setOpen(!nav2.classList.contains("is-open")));
  nav2.querySelectorAll(".nav__item").forEach((item) => {
    if (!item.querySelector(".nav__menu")) return;
    let btn = item.querySelector(".nav__expand");
    if (!btn) {
      btn = document.createElement("button");
      btn.className = "nav__expand";
      btn.type = "button";
      btn.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
      item.querySelector(".nav__link").after(btn);
    }
    const label = item.querySelector(".nav__link")?.textContent.trim() || "section";
    btn.setAttribute("aria-label", `Show ${label} links`);
    btn.setAttribute("aria-expanded", "false");
    btn.addEventListener("click", () => {
      const open = !item.classList.contains("is-expanded");
      item.classList.toggle("is-expanded", open);
      btn.setAttribute("aria-expanded", String(open));
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (nav2.classList.contains("is-open")) {
      setOpen(false);
      toggle?.focus();
      return;
    }
    if (nav2.contains(document.activeElement)) document.activeElement.blur();
  });
  nav2.addEventListener("click", (e) => {
    if (nav2.classList.contains("is-open") && e.target.closest?.("a[href]")) setOpen(false);
  });
  window.matchMedia("(min-width: 1024px)").addEventListener("change", (e) => {
    if (e.matches) setOpen(false);
  });
}
let probe;
function rgb(value) {
  value = (value || "").trim();
  if (!value) return null;
  probe = probe || document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  probe.canvas.width = probe.canvas.height = 1;
  probe.clearRect(0, 0, 1, 1);
  probe.fillStyle = "#000";
  probe.fillStyle = value;
  probe.fillRect(0, 0, 1, 1);
  const d = probe.getImageData(0, 0, 1, 1).data;
  return d[3] ? [d[0], d[1], d[2]] : null;
}
function tone() {
  const c = rgb(getComputedStyle(document.documentElement).getPropertyValue("--p-bg"));
  if (!c) return;
  const lin = (v) => {
    v /= 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  };
  const L = 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
  document.documentElement.dataset.tone = L < 0.18 ? "dark" : "light";
}
function pictures() {
  const html = document.documentElement;
  let broken = 0;
  const fail = (img) => {
    if (img.dataset.broken != null) return;
    img.dataset.broken = "";
    img.setAttribute("data-placeholder", "");
    html.dataset.broken = String(++broken);
    console.warn(`system.js: a picture did not load: ${img.currentSrc || img.src}`);
  };
  document.querySelectorAll("img").forEach((img) => {
    if (img.complete && img.getAttribute("src") && !img.naturalWidth) img.decode().catch(() => fail(img));
    else img.addEventListener("error", () => fail(img), { once: true });
  });
  const eager = () => document.querySelectorAll('img[loading="lazy"]').forEach((img) => {
    img.loading = "eager";
  });
  const idle = window.requestIdleCallback || ((f) => setTimeout(f, 200));
  if (document.readyState === "complete") idle(eager);
  else window.addEventListener("load", () => idle(eager), { once: true });
}
async function moments() {
  if (!document.querySelector("[data-moment]")) return;
  const m = await import(new URL("moments/moments.js", HERE).href);
  await m.ready;
}
function init() {
  try {
    tone();
  } catch (e) {
    console.warn("system.js: tone", e);
  }
  nav();
  try {
    pictures();
  } catch (e) {
    console.warn("system.js: pictures", e);
  }
  moments().catch((e) => console.warn("system.js: moments", e)).finally(() => {
    document.documentElement.dataset.ready = "1";
  });
}
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
else init();
export default { init };
