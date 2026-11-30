/* AICut animation engine (HyperFrames: one paused GSAP timeline, seeked frame by frame).
 * window.FILM describes the film (or one shot of it); AE.run() builds the background, every shot and the
 * transitions, then registers the timeline. Shots the language model designs register with AE.custom().
 * Rules kept here: no timers, no Date, no unseeded random, no CSS animation; everything is a function of time. */
  const F = window.FILM;
  const W = F.W, H = F.H, u = Math.min(W, H) / 1080;
  const ST = F.style, P = ST.palette, FL = new Set(ST.flags || []), FX = F.fx || {};
  const E = F.energy === "calm" ? 0.75 : F.energy === "intense" ? 1.3 : 1;
  const tall = H / W > 1.2, wide = W / H > 1.2;
  const root = document.getElementById("root");
  const tl = gsap.timeline({ paused: true });
  const AE = (window.AE = { W, H, u, P, ST, FL, FX, E, tall, wide, tl, customs: {}, builders: {} });

  // ---------------------------------------------------------------- basics
  function rng(seed) {
    let s = (seed >>> 0) || 1;
    return function () { s ^= s << 13; s >>>= 0; s ^= s >>> 17; s ^= s << 5; s >>>= 0; return (s % 1000000) / 1000000; };
  }
  const R0 = rng(F.seed || 7);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  function rgba(c, a) {
    if (!c || c[0] !== "#") return c;
    let h = c.slice(1);
    if (h.length === 3) h = h.split("").map((x) => x + x).join("");
    const n = parseInt(h, 16);
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
  }
  function mk(tag, cls, css, html, parent) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (css) e.style.cssText = css;
    if (html != null) e.innerHTML = html;
    if (parent) parent.appendChild(e);
    return e;
  }
  const px = (v) => Math.round(v * 10) / 10 + "px";
  function units(text) {
    let n = 0;
    for (const ch of String(text || "")) n += /[\u2e80-\uffff]/.test(ch) ? 1 : ch === " " ? 0.32 : /[A-Z0-9%]/.test(ch) ? 0.66 : 0.56;
    return Math.max(1, n);
  }
  // font size so that text fits maxW in at most `lines` lines (CJK wraps anywhere)
  function fit(text, maxW, maxSize, minSize, lines) {
    const n = units(text), L = lines || 1;
    const per = Math.ceil(n / L);
    return Math.max(minSize || 20 * u, Math.min(maxSize, (maxW * 0.94) / per));
  }
  AE.rng = rng; AE.esc = esc; AE.rgba = rgba; AE.mk = mk; AE.fit = fit; AE.px = px;

  const SUB = F.subs ? F.subTop * H - 0.03 * H : H - 0.08 * H;
  const MX = W * (tall ? 0.08 : 0.07), MT = H * (tall ? 0.1 : 0.09);
  const B = { x: MX, y: MT, w: W - 2 * MX, h: SUB - MT, cx: W / 2, cy: (MT + SUB) / 2, bottom: SUB };
  AE.B = B;
  const LEFT = ["swiss", "minimal", "terminal", "blueprint"].includes(ST.id);

  // ---------------------------------------------------------------- icons (24x24, stroked)
  const ICON = {
    bolt: '<path d="M13 2L4 14h7l-1 8 9-12h-7l1-8z"/>',
    shield: '<path d="M12 2l8 3v6c0 5-3.5 9-8 11-4.5-2-8-6-8-11V5l8-3z"/><path d="M8.5 12l2.5 2.5 4.5-5"/>',
    chart: '<path d="M3 21h18"/><path d="M6 17v-5"/><path d="M11 17V7"/><path d="M16 17v-8"/><path d="M21 17V4"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2.5"/>',
    cloud: '<path d="M7 18h10a4 4 0 0 0 .5-8A6 6 0 0 0 6 11.5 3.5 3.5 0 0 0 7 18z"/>',
    chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7"/>',
    users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c0-3.8 3-6 6.5-6s6.5 2.2 6.5 6"/><circle cx="17" cy="9" r="2.8"/><path d="M16 14c3 0 5.5 1.8 5.5 5"/>',
    globe: '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/><path d="M12 14.5v3"/>',
    rocket: '<path d="M12 2c4 3 6 7 6 11l-3 3H9l-3-3c0-4 2-8 6-11z"/><circle cx="12" cy="10" r="2"/><path d="M9 19l-1 3M15 19l1 3M12 19v3"/>',
    check: '<path d="M4 12.5l5 5L20 6.5"/>',
    star: '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9L12 3z"/>',
    gear: '<circle cx="12" cy="12" r="3.2"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M19.1 4.9L17 7M7 17l-2.1 2.1"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/>',
    heart: '<path d="M12 20.5s-8-5-8-11a4.5 4.5 0 0 1 8-2.8 4.5 4.5 0 0 1 8 2.8c0 6-8 11-8 11z"/>',
    leaf: '<path d="M5 19C5 9.5 11 4 20 4c0 9.5-5.5 15-15 15z"/><path d="M5 19l8.5-8.5"/>',
    book: '<path d="M4 4.5A1.5 1.5 0 0 1 5.5 3H20v15H5.5A1.5 1.5 0 0 0 4 19.5v-15z"/><path d="M4 19.5A1.5 1.5 0 0 0 5.5 21H20v-3"/>',
    money: '<rect x="2" y="6" width="20" height="12" rx="2"/><circle cx="12" cy="12" r="3"/><path d="M6 9v.01M18 15v.01"/>',
    phone: '<rect x="7" y="2" width="10" height="20" rx="2.5"/><path d="M11 18.5h2"/>',
    chat: '<path d="M4 5h16v11H10l-5 4v-4H4V5z"/><path d="M8 9.5h8M8 12.5h5"/>',
    spark: '<path d="M12 2v6M12 16v6M2 12h6M16 12h6M5 5l3.5 3.5M15.5 15.5L19 19M19 5l-3.5 3.5M8.5 15.5L5 19"/>',
    target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/>',
    link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  };
  function icon(name, size, color, sw) {
    const body = (ICON[name] || ICON.spark).replace(/<(path|circle|rect|ellipse)/g, '<$1 pathLength="1"');
    return '<svg class="ico" width="' + size + '" height="' + size + '" viewBox="0 0 24 24" fill="none" stroke="' + color +
      '" stroke-width="' + (sw || 2) + '" stroke-linecap="round" stroke-linejoin="round">' + body + "</svg>";
  }
  AE.icon = icon;
  // stroke draw-in of every path of an svg (pathLength=1)
  function drawSvg(stl, svg, t, dur, stagger) {
    const parts = svg.querySelectorAll("path,circle,rect,ellipse,polyline,line");
    stl.fromTo(parts, { strokeDasharray: 1, strokeDashoffset: 1 }, { strokeDashoffset: 0, duration: dur || 0.7, stagger: stagger || 0.08, ease: "power2.inOut", immediateRender: true }, t);
  }
  AE.drawSvg = drawSvg;

