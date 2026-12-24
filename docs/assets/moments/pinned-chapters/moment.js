export default function(root, opts, lib) {
  const steps = [...root.querySelectorAll(".mo-pc__step")];
  const frame = root.querySelector(".mo-pc__visuals");
  const figures = steps.map((s) => s.querySelector(".mo-pc__visual"));
  if (steps.length < 2 || !frame || figures.some((f) => !f)) return {};
  const homes = figures.map((f) => f.parentElement);
  const hold = 1;
  root.style.setProperty("--mo-hold", String(hold));
  steps.forEach((s) => {
    const p = s.querySelector("p");
    if (!p || p.querySelector(".mo-pc__p-in")) return;
    const w = document.createElement("span");
    w.className = "mo-pc__p-in";
    while (p.firstChild) w.append(p.firstChild);
    p.append(w);
  });
  const grid = root.querySelector(".mo-pc__grid");
  let live = false, scrubber = null, k = -1;
  const wide = () => matchMedia("(min-width: 1024px)").matches;
  const fits = () => !lib.reduced() && wide() && innerHeight >= 640;
  const show = (i) => {
    if (i === k) return;
    k = i;
    steps.forEach((s, n) => s.classList.toggle("is-on", n === i));
    figures.forEach((f, n) => {
      f.classList.toggle("is-on", n === i);
      f.classList.toggle("is-past", n < i);
    });
  };
  const go = () => {
    if (live) return;
    live = true;
    scrubber = lib.scrub(root, (p) => show(Math.min(steps.length - 1, Math.floor(p * steps.length))));
    root.classList.add("is-live");
    grid?.setAttribute("data-edge-free", "");
    figures.forEach((f) => frame.append(f));
    show(0);
  };
  const rest = () => {
    if (!live) return;
    live = false;
    root.classList.remove("is-live");
    grid?.removeAttribute("data-edge-free");
    scrubber?.destroy();
    scrubber = null;
    figures.forEach((f, n) => {
      homes[n].append(f);
      f.classList.remove("is-on", "is-past");
    });
    steps.forEach((s) => s.classList.remove("is-on"));
    k = -1;
  };
  const sync = () => {
    const f = fits();
    if (f) go();
    else rest();
    root.classList.toggle("is-static", !f && wide());
  };
  sync();
  let t = 0;
  const onResize = () => {
    clearTimeout(t);
    t = setTimeout(sync, 120);
  };
  addEventListener("resize", onResize);
  const rq = matchMedia("(prefers-reduced-motion: reduce)");
  rq.addEventListener("change", sync);
  return { destroy() {
    removeEventListener("resize", onResize);
    rq.removeEventListener("change", sync);
    rest();
    root.classList.remove("is-static");
  } };
}
