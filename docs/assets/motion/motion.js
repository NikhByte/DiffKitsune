const html = document.documentElement;
const reducedQ = matchMedia("(prefers-reduced-motion: reduce)");
const reduced = () => reducedQ.matches;
const shot = () => /HeadlessChrome/.test(navigator.userAgent) && html.dataset.motion !== "live";
const ENTER_MEDIA = "[data-enter-media], .hero__bg, .hero__media, .hero__stage, .hero__art, .hero__window, .hero-visual, .ly-collage";
const ENTER_TEXT = "h1 ~ *, :has(> h1) ~ *, :has(~ h1)";
const ENTER_LEAF = "p, dl, ul, ol, a, button, img, picture, video, figure, blockquote, h2, h3, .pill, .btn";
function maskWords(h1) {
  if (h1.matches("[data-ly-letters], [data-enter-whole]") || h1.querySelector(".ly-word, .ly-pic, .ly-mark, svg, img")) return null;
  const own = document.createDocumentFragment();
  own.append(...h1.childNodes);
  const copy = own.cloneNode(true);
  const words = [];
  const walk = (node) => [...node.childNodes].forEach((n) => {
    if (n.nodeType === 1) return walk(n);
    if (n.nodeType !== 3) return;
    const frag = document.createDocumentFragment();
    n.textContent.split(/(\s+)/).forEach((part) => {
      if (!part) return;
      if (/^\s+$/.test(part)) {
        frag.append(part);
        return;
      }
      const w = document.createElement("span"), i = document.createElement("span");
      w.className = "m-w";
      i.className = "m-w__in";
      i.textContent = part;
      w.append(i);
      frag.append(w);
      words.push(w);
    });
    n.replaceWith(frag);
  });
  walk(copy);
  const label = h1.hasAttribute("aria-label");
  if (!label) h1.setAttribute("aria-label", own.textContent.replace(/\s+/g, " ").trim());
  h1.append(copy);
  h1.querySelectorAll(".m-w").forEach((w) => w.setAttribute("aria-hidden", "true"));
  const lines = [];
  let top = null;
  words.forEach((w) => {
    const t = w.getBoundingClientRect().top;
    if (top === null || Math.abs(t - top) > 3) {
      lines.push([]);
      top = t;
    }
    lines[lines.length - 1].push(w.firstChild);
  });
  return { lines, restore() {
    h1.replaceChildren(own);
    if (!label) h1.removeAttribute("aria-label");
  } };
}
function enterSteps(hero, h1, media) {
  const out = [];
  const take = (el) => {
    if (el === h1 || el.contains(h1) || out.includes(el) || el.matches("img, picture, video, canvas, .frame__img")) return;
    if (media.includes(el) || media.some((m) => el.contains(m))) return;
    if (el.matches(".btn-row")) {
      [...el.children].forEach(take);
      return;
    }
    const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (own || !el.children.length || el.matches(ENTER_LEAF)) out.push(el);
    else [...el.children].forEach(take);
  };
  hero.querySelectorAll(ENTER_TEXT).forEach(take);
  return out.filter((el) => !el.closest('[aria-hidden="true"]') && !out.some((o) => o !== el && o.contains(el))).sort((a, b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
}
function enter() {
  const hero = document.querySelector('.hero[data-enter]:not([data-enter="off"])');
  if (!hero || hero.classList.contains("is-entered") || hero.classList.contains("is-entering")) return;
  const done = (still = false) => {
    if (still) hero.classList.add("is-still");
    hero.classList.add("is-entered");
  };
  const late = () => setTimeout(done, 1150);
  if (!html.classList.contains("m-enter") || reduced() || shot() || hero.getBoundingClientRect().bottom < 0) return done(true);
  if (html.classList.contains("m-enter-done")) return late();
  const h1 = hero.querySelector("h1");
  if (!h1) return done(true);
  const media = [...hero.querySelectorAll(ENTER_MEDIA)].filter((m, i, all) => !all.some((o) => o !== m && o.contains(m)));
  const steps = enterSteps(hero, h1, media);
  const EASE = "cubic-bezier(.22, 1, .36, 1)";
  const anims = [];
  let masks = null, over = false;
  const finish = () => {
    if (over) return;
    over = true;
    anims.forEach((a) => {
      try {
        a.cancel();
      } catch {
      }
    });
    masks?.restore();
    hero.classList.remove("is-entering");
    done();
  };
  Promise.race([document.fonts?.ready ?? Promise.resolve(), new Promise((r) => setTimeout(r, 250))]).then(() => {
    if (html.classList.contains("m-enter-done") && !hero.classList.contains("is-entering")) {
      over = true;
      return late();
    }
    masks = maskWords(h1);
    hero.classList.add("is-entering");
    const lines = masks ? masks.lines : [[h1]];
    const lineStep = Math.min(80, 240 / Math.max(1, lines.length - 1));
    lines.forEach((ws, k2) => ws.forEach((w) => anims.push(w.animate(
      masks ? [{ transform: "translateY(calc(100% + .2em))" }, { transform: "none" }] : [{ transform: "translateY(.35em)", opacity: 0 }, { transform: "none", opacity: 1 }],
      { duration: 700, delay: 80 + k2 * lineStep, easing: EASE, fill: "both" }
    ))));
    const after = 80 + (lines.length - 1) * lineStep + 220;
    let k = 0;
    steps.forEach((el) => {
      const above = !!(el.compareDocumentPosition(h1) & Node.DOCUMENT_POSITION_FOLLOWING);
      const t = { duration: 520, delay: above ? 40 : after + Math.min(k++, 6) * 60, easing: EASE, fill: "both" };
      anims.push(el.animate([{ opacity: 0 }, { opacity: 1 }], t), el.animate([{ transform: "translateY(12px)" }, { transform: "none" }], { ...t, composite: "add" }));
    });
    anims.push({ finished: new Promise((r) => setTimeout(r, 1150)), cancel() {
    } });
    Promise.all(anims.map((a) => a.finished)).then(finish, finish);
  }).catch(finish);
  setTimeout(finish, 2400);
}
export function init() {
  if (html.dataset.motion === "off") {
    html.classList.add("m-enter-done");
    return;
  }
  if (!html.hasAttribute("data-motion")) html.setAttribute("data-motion", "");
  try {
    enter();
  } catch (e) {
    console.warn("motion.js: enter", e);
    document.querySelector(".hero[data-enter]")?.classList.add("is-entered");
  }
}
export const refresh = init;
export default { init, refresh };
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
else init();
