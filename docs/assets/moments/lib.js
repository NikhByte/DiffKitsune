const rq = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
export const reduced = () => !!(rq && rq.matches);
const pq = typeof matchMedia === "function" ? [matchMedia("(max-width: 639px)"), matchMedia("(pointer: coarse) and (max-height: 499px) and (max-width: 959px)")] : [];
export const phone = () => pq.some((q) => q.matches);
export const still = () => reduced() || phone();
export const stillWhy = () => reduced() ? "reduced" : phone() ? "phone" : "";
export const inCard = (el) => !!(el && el.closest && el.closest(".card, .plan, .result, .knock, [data-card], .bento > *"));
export const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
export function scrub(el, fn, { mode = "hold", margin = "25% 0px" } = {}) {
  let on = true, raf = 0, last = -1;
  const tick = () => {
    raf = 0;
    if (!on) return;
    const r = el.getBoundingClientRect(), vh = innerHeight;
    let p = mode === "view" ? (vh - r.top) / (vh + r.height) : -r.top / Math.max(1, r.height - vh);
    p = clamp(p);
    if (p !== last) {
      last = p;
      fn(p, r);
    }
  };
  const req = () => {
    if (!raf) raf = requestAnimationFrame(tick);
  };
  const io = new IntersectionObserver((es) => {
    on = es[es.length - 1].isIntersecting;
    removeEventListener("scroll", req);
    removeEventListener("resize", req);
    if (on) {
      addEventListener("scroll", req, { passive: true });
      addEventListener("resize", req);
      req();
    }
  }, { rootMargin: margin });
  io.observe(el);
  addEventListener("scroll", req, { passive: true });
  addEventListener("resize", req);
  req();
  return {
    update: () => {
      last = -1;
      req();
    },
    destroy() {
      io.disconnect();
      removeEventListener("scroll", req);
      removeEventListener("resize", req);
      if (raf) cancelAnimationFrame(raf);
    }
  };
}
