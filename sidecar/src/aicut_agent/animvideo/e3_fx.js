
  // ---------------------------------------------------------------- text
  // Every character is its own span so it can move; spaces stay; the highlight range gets class hl.
  function splitText(el, text, highlight, mask) {
    text = String(text || "");
    const a = highlight ? text.indexOf(highlight) : -1;
    const b = a >= 0 ? a + highlight.length : -1;
    const out = [];
    let html = "", i = 0;
    for (const ch of text) {
      const hl = i >= a && i < b && a >= 0 ? " hl" : "";
      const c = ch === " " ? "&nbsp;" : esc(ch);
      html += mask ? '<span class="mk' + hl + '"><span class="ch">' + c + "</span></span>" : '<span class="ch' + hl + '">' + c + "</span>";
      i += ch.length;
    }
    el.innerHTML = html;
    el.querySelectorAll(".ch").forEach((c) => out.push(c));
    return out;
  }
  AE.splitText = splitText;

  // text entrance in the style's manner; returns when the text has landed
  function enterText(stl, el, text, t, opts) {
    opts = opts || {};
    const kind = opts.kind || ST.text;
    const cs = splitText(el, text, opts.highlight, kind === "mask");
    const n = Math.max(1, cs.length);
    const st = (opts.stagger != null ? opts.stagger : Math.min(0.06, 0.95 / n)) / Math.sqrt(E);
    const d = (opts.duration || 0.75) / Math.sqrt(E);
    if (kind === "rise") {
      el.style.perspective = px(900 * u);
      stl.fromTo(cs, { opacity: 0, yPercent: 70, rotationX: -80, filter: "blur(" + px(8 * u) + ")" },
        { opacity: 1, yPercent: 0, rotationX: 0, filter: "blur(0px)", duration: d, ease: "back.out(" + (1.2 + 0.5 * E) + ")", stagger: st }, t);
      return t + d + st * (n - 1);
    }
    if (kind === "flicker") {
      stl.set(cs, { opacity: 0 }, 0);
      cs.forEach((c, i) => {
        const s = t + i * st * 0.8;
        [[0, 1], [0.05, 0.15], [0.1, 1], [0.16, 0.45], [0.22, 1]].forEach(([dt, o]) => stl.set(c, { opacity: o }, s + dt));
      });
      return t + st * 0.8 * (n - 1) + 0.25;
    }
    if (kind === "type") {
      const step = Math.min(0.055, 1.3 / n) / Math.sqrt(E);
      stl.set(cs, { opacity: 0 }, 0);
      cs.forEach((c, i) => stl.set(c, { opacity: 1 }, t + i * step));
      if (opts.cursor !== false) {
        const cur = mk("span", "cursor", "display:inline-block;width:0.5em;height:0.95em;margin-left:0.08em;vertical-align:-0.1em;background:" + P.a + (FL.has("glow") ? ";box-shadow:0 0 " + px(12 * u) + " " + P.a : ""), "", el);
        const end = Math.min((opts.T || t + 4) - 0.1, t + n * step + 2.2);
        for (let k = 0; t + n * step + k * 0.5 < end; k++) stl.set(cur, { opacity: k % 2 ? 1 : 0 }, t + n * step + k * 0.5);
      }
      return t + n * step;
    }
    if (kind === "mask") {
      stl.fromTo(cs, { yPercent: 115 }, { yPercent: 0, duration: d * 0.95, ease: "power4.out", stagger: st * 0.7 }, t);
      return t + d * 0.95 + st * 0.7 * (n - 1);
    }
    if (kind === "pop") {
      const R = rng(n * 31 + 3);
      stl.fromTo(cs, { opacity: 0, scale: 0, rotation: () => (R() - 0.5) * 50 },
        { opacity: 1, scale: 1, rotation: 0, duration: d * 0.8, ease: "back.out(" + (1.8 + E) + ")", stagger: st }, t);
      return t + d * 0.8 + st * (n - 1);
    }
    if (kind === "write") {
      stl.set(cs, { opacity: 1 }, 0);
      const dd = Math.min(1.8, 0.11 * n + 0.2) / Math.sqrt(E);
      stl.fromTo(el, { clipPath: "inset(-20% 100% -20% 0%)" }, { clipPath: "inset(-20% 0% -20% 0%)", duration: dd, ease: "none" }, t);
      return t + dd;
    }
    if (kind === "ink") {
      stl.fromTo(cs, { opacity: 0, scale: 1.35, filter: "blur(" + px(16 * u) + ")" },
        { opacity: 1, scale: 1, filter: "blur(0px)", duration: d * 1.4, ease: "power2.out", stagger: st * 1.3 }, t);
      return t + d * 1.4 + st * 1.3 * (n - 1);
    }
    // blur
    stl.fromTo(cs, { opacity: 0, scale: 1.4, filter: "blur(" + px(14 * u) + ")" },
      { opacity: 1, scale: 1, filter: "blur(0px)", duration: d * 1.1, ease: "power3.out", stagger: st }, t);
    return t + d * 1.1 + st * (n - 1);
  }
  AE.enterText = enterText;

  // block (card, panel, badge) entrance in the style's manner
  function enterBlock(stl, el, t, opts) {
    opts = opts || {};
    const kind = opts.kind || { rise: "lift", flicker: "flick", type: "lift", mask: "wipe", pop: "pop", blur: "lift", write: "wipe", ink: "ink" }[ST.text] || "lift";
    const d = (opts.duration || 0.7) / Math.sqrt(E);
    const from = opts.from || "bottom";
    if (kind === "pop") {
      stl.fromTo(el, { opacity: 0, scale: 0.3, rotation: opts.rot != null ? opts.rot : -8 }, { opacity: 1, scale: 1, rotation: 0, duration: d, ease: "back.out(" + (1.6 + E) + ")" }, t);
    } else if (kind === "wipe") {
      const clip = from === "left" ? "inset(0% 100% 0% 0%)" : from === "right" ? "inset(0% 0% 0% 100%)" : "inset(100% 0% 0% 0%)";
      stl.fromTo(el, { opacity: 1, clipPath: clip }, { clipPath: "inset(0% 0% 0% 0%)", duration: d, ease: "power4.inOut" }, t);
    } else if (kind === "flick") {
      stl.set(el, { opacity: 0 }, 0);
      [[0, 1], [0.06, 0.2], [0.12, 1], [0.2, 0.5], [0.27, 1]].forEach(([dt, o]) => stl.set(el, { opacity: o }, t + dt));
    } else if (kind === "ink") {
      stl.fromTo(el, { opacity: 0, scale: 1.12, filter: "blur(" + px(14 * u) + ")" }, { opacity: 1, scale: 1, filter: "blur(0px)", duration: d * 1.4, ease: "power2.out" }, t);
    } else {
      const dx = from === "left" ? -90 : from === "right" ? 90 : 0, dy = from === "top" ? -80 : from === "bottom" ? 80 : 0;
      stl.fromTo(el, { opacity: 0, x: dx * u * E, y: dy * u * E, scale: 0.92, filter: "blur(" + px(6 * u) + ")" },
        { opacity: 1, x: 0, y: 0, scale: 1, filter: "blur(0px)", duration: d, ease: "back.out(" + (1 + 0.4 * E) + ")" }, t);
    }
    return t + d;
  }
  AE.enterBlock = enterBlock;

  // ---------------------------------------------------------------- accents
  function fmtNum(v, dec) {
    const s = Math.abs(v).toFixed(dec || 0);
    const [i, f] = s.split(".");
    const g = i.length > 4 ? i.replace(/\B(?=(\d{3})+(?!\d))/g, ",") : i;
    return (v < 0 ? "-" : "") + g + (f ? "." + f : "");
  }
  AE.fmtNum = fmtNum;
  function countUp(stl, el, to, t, dur, dec) {
    const o = { v: 0 };
    const scramble = FL.has("glitch") || ST.bg === "circuit";
    el.textContent = fmtNum(0, dec);
    stl.to(o, { v: 1, duration: dur || 1.4, ease: "power2.out", onUpdate: () => {
      const v = to * o.v;
      if (scramble && o.v < 0.7) {
        const s = fmtNum(to, dec), k = Math.floor(o.v * 97);
        el.textContent = s.replace(/\d/g, (d, i) => String((Number(d) + k + i * 3) % 10));
      } else el.textContent = fmtNum(v, dec);
    } }, t);
    return t + (dur || 1.4);
  }
  AE.countUp = countUp;

  function burst(stl, parent, x, y, t, color, n, radius) {
    if (FX.particles === false) return;
    const R = rng(Math.round(x * 7 + y * 13 + t * 100));
    n = n || Math.round(14 * Math.min(1.3, E));
    for (let i = 0; i < n; i++) {
      const s = (5 + R() * 8) * u, a = (i / n) * Math.PI * 2 + R() * 0.4, r = (radius || 180 * u) * (0.6 + R() * 0.6);
      const d = mk("div", "", "position:absolute;left:" + px(x - s / 2) + ";top:" + px(y - s / 2) + ";width:" + px(s) + ";height:" + px(s) + ";border-radius:" + (i % 3 ? "50%" : "2px") + ";background:" + (color || P.a) + ";opacity:0" + (FL.has("glow") ? ";box-shadow:0 0 " + px(10 * u) + " " + (color || P.a) : ""), "", parent);
      stl.fromTo(d, { x: 0, y: 0, opacity: 1, scale: 1 }, { x: Math.cos(a) * r, y: Math.sin(a) * r, opacity: 0, scale: 0.2, rotation: R() * 180, duration: 0.7 + R() * 0.5, ease: "power3.out", immediateRender: false }, t);
    }
  }
  function ring(stl, parent, x, y, t, color, size) {
    const s = size || 200 * u;
    const d = mk("div", "", "position:absolute;left:" + px(x - s / 2) + ";top:" + px(y - s / 2) + ";width:" + px(s) + ";height:" + px(s) + ";border-radius:50%;border:" + px(4 * u) + " solid " + (color || P.a) + ";opacity:0", "", parent);
    stl.fromTo(d, { scale: 0.2, opacity: 0.95 }, { scale: 2.2, opacity: 0, duration: 0.9, ease: "power2.out", immediateRender: false }, t);
  }
  function sheen(stl, parent, box, t) {
    if (FX.light === false) return;
    const w = mk("div", "", "position:absolute;left:" + px(box.x) + ";top:" + px(box.y) + ";width:" + px(box.w) + ";height:" + px(box.h) + ";overflow:hidden;mix-blend-mode:" + (ST.dark ? "screen" : "soft-light"), "", parent);
    w.setAttribute("data-layout-ignore", "");
    const band = mk("div", "", "position:absolute;top:-20%;height:140%;width:" + px(Math.max(80 * u, box.w * 0.18)) + ";background:linear-gradient(90deg, transparent, " + rgba("#ffffff", ST.dark ? 0.55 : 0.8) + ", transparent);transform:skewX(-20deg)", "", w);
    stl.fromTo(band, { x: -box.w * 0.3 }, { x: box.w * 1.3, duration: 0.9, ease: "power2.inOut", immediateRender: true }, t);
  }
  AE.burst = burst; AE.ring = ring; AE.sheen = sheen;

  // ---------------------------------------------------------------- transitions
  // Through-colour transitions are split at the cut: the out half ends the outgoing shot, the in half starts the
  // incoming one, so shots rendered one by one join exactly like the whole film. Overlap kinds need both shots.
  const OVERLAP = { whip: 1, dissolve: 1, wipe: 1 };
  const ov = () => document.getElementById("ov");
  function panelColors() { return ST.dark ? [P.a, P.b, P.c, P.bg2, P.a] : [P.a, P.ink, P.c, P.b, P.a]; }
  function cutFx(kind, d, t, outSc, inSc) {
    const h = d / 2, o = ov();
    if (kind === "bars") {
      const n = tall ? 4 : 5, cols = panelColors(), vertical = !tall;
      const ps = [];
      for (let i = 0; i < n; i++) {
        const css = vertical ? "left:" + px((W * i) / n - 1) + ";top:0;width:" + px(W / n + 2) + ";height:" + px(H) : "top:" + px((H * i) / n - 1) + ";left:0;height:" + px(H / n + 2) + ";width:" + px(W);
        ps.push(mk("div", "", "position:absolute;" + css + ";background:" + cols[i % cols.length], "", o));
      }
      const st = h * 0.14, each = h - st * (n - 1);
      const ax = vertical ? "scaleY" : "scaleX";
      tl.set(ps, { [ax]: 0 }, 0);
      if (outSc) tl.fromTo(ps, { [ax]: 0, transformOrigin: vertical ? "50% 0%" : "0% 50%" }, { [ax]: 1, duration: each, stagger: st, ease: "power3.in", immediateRender: false }, t - h);
      if (inSc) {
        tl.fromTo(ps, { [ax]: 1, transformOrigin: vertical ? "50% 100%" : "100% 50%" }, { [ax]: 0, duration: each, stagger: st, ease: "power3.out", immediateRender: false }, t);
        tl.fromTo(inSc, { scale: 1.08 }, { scale: 1, duration: h * 1.6, ease: "power3.out", immediateRender: false }, t);
      }
    } else if (kind === "iris") {
      const D = Math.hypot(W, H) * 1.08;
      const c = mk("div", "", "position:absolute;left:" + px(W / 2 - D / 2) + ";top:" + px(H / 2 - D / 2) + ";width:" + px(D) + ";height:" + px(D) + ";border-radius:50%;background:" + P.a, "", o);
      tl.set(c, { scale: 0 }, 0);
      if (outSc) tl.fromTo(c, { scale: 0 }, { scale: 1, duration: h, ease: "power3.in", immediateRender: false }, t - h);
      if (inSc) {
        tl.fromTo(c, { scale: 1 }, { scale: 0, duration: h, ease: "power3.out", immediateRender: false }, t);
        tl.fromTo(inSc, { scale: 1.12 }, { scale: 1, duration: h * 1.6, ease: "power3.out", immediateRender: false }, t);
      }
    } else if (kind === "flash") {
      const f = mk("div", "", "position:absolute;inset:0;background:" + (ST.dark ? "#ffffff" : P.a), "", o);
      tl.set(f, { opacity: 0 }, 0);
      if (outSc) tl.fromTo(f, { opacity: 0 }, { opacity: 1, duration: h, ease: "expo.in", immediateRender: false }, t - h);
      if (inSc) {
        tl.fromTo(f, { opacity: 1 }, { opacity: 0, duration: h * 1.5, ease: "power2.out", immediateRender: false }, t);
        tl.fromTo(inSc, { scale: 1.1 }, { scale: 1, duration: h * 2, ease: "expo.out", immediateRender: false }, t);
      }
    } else if (kind === "zoom") {
      if (outSc) tl.fromTo(outSc, { scale: 1, opacity: 1, filter: "blur(0px)" }, { scale: 1.45, opacity: 0, filter: "blur(" + px(16 * u) + ")", duration: h, ease: "power2.in", immediateRender: false }, t - h);
      if (inSc) tl.fromTo(inSc, { scale: 0.72, opacity: 0, filter: "blur(" + px(16 * u) + ")" }, { scale: 1, opacity: 1, filter: "blur(0px)", duration: h * 1.5, ease: "expo.out", immediateRender: true }, t);
    } else if (kind === "slide") {
      if (outSc) tl.fromTo(outSc, { x: 0, opacity: 1, filter: "blur(0px)" }, { x: -W * 0.55, opacity: 0, filter: "blur(" + px(18 * u) + ")", duration: h, ease: "power3.in", immediateRender: false }, t - h);
      if (inSc) tl.fromTo(inSc, { x: W * 0.55, opacity: 0, filter: "blur(" + px(18 * u) + ")" }, { x: 0, opacity: 1, filter: "blur(0px)", duration: h * 1.4, ease: "power3.out", immediateRender: true }, t);
    } else if (kind === "glitch") {
      const R = rng(Math.round(t * 1000) + 5);
      const bars = [];
      for (let i = 0; i < 4; i++) bars.push(mk("div", "", "position:absolute;left:0;width:100%;top:" + px(R() * H) + ";height:" + px((8 + R() * 40) * u) + ";background:" + [P.a, P.b, "#ffffff", P.c][i] + ";mix-blend-mode:screen", "", o));
      tl.set(bars, { opacity: 0 }, 0);
      const jitter = (sc, t0, t1, settle) => {
        const steps = 7;
        for (let k = 0; k < steps; k++) {
          const tk = t0 + ((t1 - t0) * k) / steps;
          tl.set(sc, { x: (R() - 0.5) * 90 * u, skewX: (R() - 0.5) * 14, filter: "hue-rotate(" + Math.round((R() - 0.5) * 160) + "deg) contrast(1.5)" }, tk);
          tl.set(bars, { opacity: () => (R() < 0.55 ? 0.8 : 0), y: () => (R() - 0.5) * 60 * u }, tk);
        }
        tl.set(bars, { opacity: 0 }, t1);
        if (settle) tl.set(sc, { x: 0, skewX: 0, filter: "none" }, t1);
      };
      if (outSc) jitter(outSc, t - h, t, false);
      if (inSc) jitter(inSc, t, t + h, true);
    } else if (kind === "cut") {
      if (inSc) tl.fromTo(inSc, { scale: 1.07 }, { scale: 1, duration: 0.45, ease: "power3.out", immediateRender: false }, t);
    } else if (kind === "open") {
      if (inSc) tl.fromTo(inSc, { opacity: 0, scale: 1.05 }, { opacity: 1, scale: 1, duration: 0.7, ease: "power2.out", immediateRender: true }, t);
    } else if (kind === "whip") {
      if (outSc) tl.fromTo(outSc, { x: 0, filter: "blur(0px)" }, { x: -W, filter: "blur(" + px(24 * u) + ")", duration: d, ease: "power3.inOut", immediateRender: false }, t - h);
      if (inSc) tl.fromTo(inSc, { x: W, filter: "blur(" + px(24 * u) + ")" }, { x: 0, filter: "blur(0px)", duration: d, ease: "power3.inOut", immediateRender: true }, t - h);
    } else if (kind === "dissolve") {
      if (outSc) tl.fromTo(outSc, { opacity: 1, scale: 1 }, { opacity: 0, scale: 1.06, duration: d, ease: "sine.inOut", immediateRender: false }, t - h);
      if (inSc) tl.fromTo(inSc, { opacity: 0, scale: 0.96 }, { opacity: 1, scale: 1, duration: d, ease: "sine.inOut", immediateRender: true }, t - h);
    } else if (kind === "wipe") {
      if (inSc) {
        tl.fromTo(inSc, { clipPath: "inset(0% 0% 0% 100%)" }, { clipPath: "inset(0% 0% 0% 0%)", duration: d, ease: "power3.inOut", immediateRender: true }, t - h);
        const edge = mk("div", "", "position:absolute;top:0;height:100%;width:" + px(10 * u) + ";left:0;background:" + P.a + (FL.has("glow") ? ";box-shadow:0 0 " + px(30 * u) + " " + P.a : ""), "", o);
        tl.set(edge, { opacity: 0 }, 0);
        tl.fromTo(edge, { x: W, opacity: 1 }, { x: -10 * u, duration: d, ease: "power3.inOut", immediateRender: false }, t - h);
        tl.set(edge, { opacity: 0 }, t + h);
      }
    }
  }
  AE.cutFx = cutFx; AE.OVERLAP = OVERLAP;
