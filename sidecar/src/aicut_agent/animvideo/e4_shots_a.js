
  // ---------------------------------------------------------------- shot helpers
  const DISP = "var(--disp)", BODY = "var(--body)", NUMF = "var(--num)";
  const glow = (c, k) => (FL.has("glow") ? "text-shadow:0 0 " + px(14 * u * (k || 1)) + " " + rgba(c, 0.75) + ",0 0 " + px(38 * u * (k || 1)) + " " + rgba(c, 0.45) + ";" : "");
  const BAD = ST.dark ? "#ff5a6a" : "#d6333f";
  function cardCss(radius) {
    const k = ST.card, r = radius != null ? radius : 22 * u;
    if (k === "glass") return "background:" + P.card + ";border:" + px(1.5 * u) + " solid " + P.line + ";border-radius:" + px(r) + ";box-shadow:0 " + px(24 * u) + " " + px(60 * u) + " " + rgba("#000000", 0.35) + ", inset 0 " + px(1.5 * u) + " 0 " + rgba("#ffffff", 0.12) + ";";
    if (k === "outline") return "background:" + P.card + ";border:" + px(2.5 * u) + " solid " + P.a + ";border-radius:" + px(r * 0.6) + ";" + (FL.has("glow") ? "box-shadow:0 0 " + px(18 * u) + " " + rgba(P.a, 0.55) + ", inset 0 0 " + px(18 * u) + " " + rgba(P.a, 0.25) + ";" : "");
    if (k === "chip") return "background:" + P.card + ";border:" + px(2 * u) + " solid " + P.line + ";border-radius:" + px(6 * u) + ";box-shadow:0 0 0 " + px(4 * u) + " " + rgba(P.a, 0.06) + ";";
    if (k === "flat") return "background:" + P.card + ";border:" + px(Math.max(1, 1.5 * u)) + " solid " + P.line + ";border-radius:" + (FL.has("hard") ? "0" : px(6 * u)) + ";";
    if (k === "solid") return "background:" + P.card + ";border-radius:" + px(r * 1.3) + ";box-shadow:0 " + px(20 * u) + " " + px(50 * u) + " " + rgba("#000000", 0.3) + ";";
    if (k === "sketch") return "background:" + P.card + ";border:" + px(3 * u) + " solid " + P.line + ";border-radius:" + px(14 * u) + " " + px(34 * u) + " " + px(16 * u) + " " + px(30 * u) + ";";
    if (k === "sticker") return "background:" + P.card + ";border:" + px(4 * u) + " solid #151515;border-radius:" + px(18 * u) + ";box-shadow:" + px(10 * u) + " " + px(10 * u) + " 0 #151515;";
    if (k === "paper") return "background:" + P.card + ";border:" + px(1.5 * u) + " solid " + P.line + ";border-radius:" + px(4 * u) + ";box-shadow:0 " + px(8 * u) + " " + px(26 * u) + " " + rgba("#3a2a10", 0.12) + ";";
    return "background:" + P.card + ";border-radius:" + px(r) + ";";
  }
  AE.cardCss = cardCss;

  function ctx(S) {
    const c = S.cues || [];
    S.at = (i) => (c.length ? c[Math.min(i, c.length - 1)] + (i >= c.length ? 0.6 * (i - c.length + 1) : 0) : 0.3 + 0.7 * i);
    S.box = (css, html, parent) => mk("div", "", "position:absolute;" + css, html, parent || S.cam);
    S.text = (x, y, w, size, text, css, parent) => {
      const e = mk("div", "", "position:absolute;left:" + px(x) + ";top:" + px(y) + ";width:" + px(w) + ";font-size:" + px(size) + ";line-height:1.18;" + (css || ""), "", parent || S.cam);
      if (text) e.textContent = text;
      return e;
    };
    return S;
  }
  // a section title at the top of the frame -> y below it
  function heading(S, text, t) {
    if (!text) return B.y;
    const size = fit(text, B.w, (tall ? 66 : 62) * u, 34 * u, 1);
    const e = S.text(B.x, B.y, B.w, size, "", "font-family:" + DISP + ";font-weight:800;white-space:nowrap;text-align:" + (LEFT ? "left" : "center") + ";color:" + P.ink + ";" + glow(P.a, 0.6));
    enterText(S.tl, e, text, t, { T: S.T });
    const bw = 90 * u;
    const bar = S.box("left:" + px(LEFT ? B.x : W / 2 - bw / 2) + ";top:" + px(B.y + size * 1.3 + 8 * u) + ";width:" + px(bw) + ";height:" + px(6 * u) + ";background:" + P.a + ";transform-origin:" + (LEFT ? "0" : "50%") + " 50%");
    S.tl.fromTo(bar, { scaleX: 0 }, { scaleX: 1, duration: 0.6, ease: "power3.out" }, t + 0.25);
    return B.y + size * 1.3 + 40 * u;
  }
  function slam(S, t) {
    S.tl.fromTo(S.shake, { scale: 1 + 0.12 * E }, { scale: 1, duration: 0.55, ease: "expo.out", immediateRender: false }, t);
    const R = rng(Math.round(t * 977));
    for (let k = 0; k < 6; k++) S.tl.set(S.shake, { x: (R() - 0.5) * 26 * u * E, y: (R() - 0.5) * 20 * u * E }, t + k * 0.035);
    S.tl.set(S.shake, { x: 0, y: 0 }, t + 0.21);
    const f = mk("div", "", "position:absolute;inset:0;background:" + (ST.dark ? "#ffffff" : P.a), "", S.scene);
    S.tl.fromTo(f, { opacity: 0.45 }, { opacity: 0, duration: 0.35, ease: "power2.out" }, t);
    S.tl.set(f, { opacity: 0 }, 0);
  }
  function ambient(S) {
    if (FX.camera === false) return;
    const R = rng((S.idx + 1) * 53);
    S.tl.fromTo(S.cam, { scale: 1, x: 0, y: 0 }, { scale: 1 + 0.05 * E, x: (R() - 0.5) * 24 * u, y: (R() - 0.5) * 14 * u, duration: Math.max(1, S.T), ease: "sine.inOut" }, 0);
  }
  AE.heading = heading; AE.slam = slam;
  const BLD = AE.builders;

  // ---------------------------------------------------------------- hook: the big title
  BLD.hook = function (S) {
    const c = S.c, t0 = S.at(0), t1 = S.at(1);
    const maxW = B.w * (wide ? 0.88 : 0.96);
    const lines = units(c.title) > (tall ? 7 : 11) ? 2 : 1;
    const size = fit(c.title, maxW, (tall ? 150 : 168) * u, 60 * u, lines);
    const sub = c.subtitle ? fit(c.subtitle, maxW, Math.max(30 * u, size * 0.3), 26 * u, 2) : 0;
    const kick = c.kicker ? 30 * u : 0;
    const hBlock = kick * 1.9 + size * 1.18 * lines + (sub ? sub * 1.5 + 40 * u : 0);
    let y = B.cy - hBlock / 2;
    const x = LEFT ? B.x : (W - maxW) / 2, align = LEFT ? "left" : "center";
    // decor behind
    if (["grid", "neon", "aurora", "shapes", "circuit"].includes(ST.bg)) {
      for (let k = 0; k < 6; k++) {
        const r = S.box("left:" + px(-W * 0.1) + ";width:" + px(W * 1.2) + ";top:" + px(B.cy - H * 0.32 + k * H * 0.13) + ";height:" + px(2.5 * u) + ";opacity:0;background:linear-gradient(90deg, transparent, " + rgba([P.a, P.b, P.c][k % 3], 0.7) + ", transparent)");
        S.tl.fromTo(r, { x: (k % 2 ? 1 : -1) * W * 0.6, opacity: 0 }, { x: 0, opacity: 0.8, duration: 1.1, ease: "power3.out" }, t0 + 0.06 * k);
        S.tl.to(r, { x: (k % 2 ? -1 : 1) * W * 0.12, opacity: 0.25, duration: Math.max(0.5, S.T - t0 - 1.3), ease: "sine.inOut" }, t0 + 1.15);
      }
    }
    if (["swiss", "minimal", "blueprint"].includes(ST.bg)) {
      const g = S.box("right:" + px(B.x) + ";top:" + px(B.y - 20 * u) + ";font:900 " + px(Math.min(W, H) * 0.42) + "/1 " + NUMF + ";color:transparent;-webkit-text-stroke:" + px(2 * u) + " " + rgba(P.ink, 0.12) + ";white-space:nowrap", String(S.idx + 1).padStart(2, "0"));
      S.tl.fromTo(g, { opacity: 0, x: 60 * u }, { opacity: 1, x: 0, duration: 1.2, ease: "power3.out" }, 0.1);
    }
    if (ST.bg === "ink") {
      const s = Math.min(W, H) * 0.7;
      const blot = S.box("left:" + px(B.cx - s / 2) + ";top:" + px(B.cy - s / 2) + ";width:" + px(s) + ";height:" + px(s) + ";border-radius:50%;filter:blur(" + px(40 * u) + ");background:radial-gradient(circle, " + rgba(P.ink, 0.22) + ", transparent 68%)");
      S.tl.fromTo(blot, { scale: 0.2, opacity: 0 }, { scale: 1, opacity: 1, duration: 2.4, ease: "power2.out" }, t0 - 0.2);
    }
    if (c.kicker) {
      const k = S.text(x, y, maxW, kick, "", "font-family:" + NUMF + ";font-weight:700;letter-spacing:0.28em;white-space:nowrap;text-align:" + align + ";color:" + P.a + ";" + glow(P.a, 0.5));
      enterText(S.tl, k, (ST.bg === "crt" ? "> " : "") + c.kicker, t0 - 0.25, { kind: ST.text === "write" || ST.text === "ink" ? "blur" : "type", cursor: false });
      y += kick * 1.9;
    }
    const ti = S.text(x, y, maxW, size, "", "font-family:" + DISP + ";font-weight:900;letter-spacing:-0.01em;text-align:" + align + ";color:" + P.ink + ";" + (lines === 1 ? "white-space:nowrap;" : "") + glow(P.a));
    const landed = enterText(S.tl, ti, c.title, t0, { highlight: c.highlight, T: S.T, duration: 0.85 });
    const tBox = { x: x, y: y, w: maxW, h: size * 1.18 * lines };
    y += size * 1.18 * lines + 22 * u;
    const bw = Math.min(maxW * 0.4, 260 * u);
    if (ST.bg === "chalk") {
      const R = rng(11);
      let d = "M0 " + 8 * u;
      for (let k = 1; k <= 8; k++) d += " L" + (bw * 1.6 * k) / 8 + " " + (8 * u + (R() - 0.5) * 7 * u);
      const sv = S.box("left:" + px(LEFT ? x : W / 2 - bw * 0.8) + ";top:" + px(y - 8 * u) + ";width:" + px(bw * 1.6) + ";height:" + px(18 * u),
        '<svg width="' + bw * 1.6 + '" height="' + 18 * u + '"><path pathLength="1" d="' + d + '" fill="none" stroke="' + P.a + '" stroke-width="' + 5 * u + '" stroke-linecap="round"/></svg>');
      drawSvg(S.tl, sv, landed, 0.6);
    } else {
      const bar = S.box("left:" + px(LEFT ? x : W / 2 - bw / 2) + ";top:" + px(y) + ";width:" + px(bw) + ";height:" + px(7 * u) + ";border-radius:" + px(4 * u) + ";background:linear-gradient(90deg," + P.a + "," + P.b + ");transform-origin:" + (LEFT ? "0" : "50%") + " 50%" + (FL.has("glow") ? ";box-shadow:0 0 " + px(20 * u) + " " + P.a : ""));
      S.tl.fromTo(bar, { scaleX: 0 }, { scaleX: 1, duration: 0.8, ease: "expo.out" }, landed - 0.2);
    }
    y += 40 * u;
    if (c.subtitle) {
      const st = S.text(x, y, maxW, sub, "", "font-family:" + BODY + ";font-weight:500;text-align:" + align + ";color:" + P.muted);
      enterText(S.tl, st, c.subtitle, Math.max(t1, landed + 0.15), { kind: ST.text === "flicker" ? "blur" : ST.text, stagger: 0.025 });
    }
    if (ST.bg === "ink") {
      const s = 96 * u;
      const seal = S.box("left:" + px(LEFT ? x + maxW - s : W / 2 + Math.min(maxW, units(c.title) * size / lines) / 2 + 20 * u) + ";top:" + px(tBox.y + tBox.h - s * 1.1) + ";width:" + px(s) + ";height:" + px(s) + ";background:" + P.a + ";color:#f7efe2;font:700 " + px(s * 0.42) + "/1 " + DISP + ";display:flex;align-items:center;justify-content:center;border-radius:" + px(6 * u) + ";writing-mode:vertical-rl", esc((c.highlight || c.title).slice(0, 2)));
      S.tl.fromTo(seal, { scale: 2.4, opacity: 0, rotation: -12 }, { scale: 1, opacity: 0.92, rotation: -4, duration: 0.45, ease: "power4.in" }, landed + 0.2);
    }
    if (ST.bg === "shapes" || ST.bg === "memphis") {
      [[-0.42, -0.3, P.b], [0.44, -0.22, P.c], [0.36, 0.34, P.a]].forEach(([dx, dy, col], k) => {
        const s = 70 * u;
        const e = S.box("left:" + px(B.cx + dx * maxW - s / 2) + ";top:" + px(B.cy + dy * hBlock * 1.4 - s / 2) + ";width:" + px(s) + ";height:" + px(s) + ";border-radius:" + (k === 1 ? "0" : "50%") + ";background:" + col + (ST.bg === "memphis" ? ";border:" + px(4 * u) + " solid #151515" : ""));
        S.tl.fromTo(e, { scale: 0, rotation: -90 }, { scale: 1, rotation: 0, duration: 0.6, ease: "back.out(2.5)" }, landed - 0.2 + k * 0.1);
      });
    }
    if (S.slam) slam(S, landed - 0.1);
    else if (E >= 1) { AE.ring(S.tl, S.cam, B.cx, tBox.y + tBox.h / 2, landed - 0.1, P.a, tBox.h * 1.4); }
    if (E >= 1) burst(S.tl, S.cam, B.cx, tBox.y + tBox.h / 2, landed - 0.05, P.b, 18, Math.min(W, H) * 0.35);
    sheen(S.tl, S.cam, tBox, landed + 0.35);
    ambient(S);
  };

  // ---------------------------------------------------------------- kinetic: phrases on the beat
  BLD.kinetic = function (S) {
    const lines = S.c.lines, n = lines.length, hi = S.c.highlight;
    const replace = n >= 4 && !tall;
    const R = rng(S.idx * 7 + 1);
    if (replace) {
      lines.forEach((ln, i) => {
        const big = i === hi;
        const size = fit(ln, B.w * 0.9, (big ? 190 : 150) * u, 60 * u, 1);
        const e = S.text(B.x, B.cy - size * 0.6, B.w, size, "", "font-family:" + DISP + ";font-weight:900;white-space:nowrap;text-align:center;color:" + (big ? P.a : P.ink) + ";" + glow(big ? P.a : P.b, big ? 1.2 : 0.6));
        const t = S.at(i);
        if (i % 2 && ST.text !== "type" && ST.text !== "write") {
          e.textContent = ln;
          S.tl.fromTo(e, { opacity: 0, scale: 2.2, filter: "blur(" + px(12 * u) + ")" }, { opacity: 1, scale: 1, filter: "blur(0px)", duration: 0.42 / Math.sqrt(E), ease: "expo.out" }, t);
        } else enterText(S.tl, e, ln, t, { duration: 0.5, T: S.T, cursor: false });
        if (i < n - 1) S.tl.to(e, { opacity: 0, y: -60 * u, scale: 0.9, filter: "blur(" + px(8 * u) + ")", duration: 0.25, ease: "power2.in" }, S.at(i + 1) - 0.12);
        if (big) {
          if (S.slam) slam(S, t + 0.05);
          burst(S.tl, S.cam, B.cx, B.cy, t + 0.1, P.a, 20, Math.min(W, H) * 0.4);
        }
      });
    } else {
      let sizes = lines.map((ln, i) => fit(ln, B.w * (wide ? 0.78 : 0.95), (i === hi ? 150 : 118) * u, 50 * u, 1));
      const total = sizes.reduce((a, s) => a + s * 1.22, 0) + (n - 1) * 14 * u;
      const k = Math.min(1, B.h / total);
      sizes = sizes.map((s) => s * k);
      let y = B.cy - (total * k) / 2;
      lines.forEach((ln, i) => {
        const big = i === hi, size = sizes[i];
        const off = wide ? (i % 3 === 0 ? -1 : i % 3 === 1 ? 1 : 0) * B.w * 0.07 * (LEFT ? -0.5 : 1) + (LEFT ? B.w * 0.035 : 0) : 0;
        const e = S.text(B.x + off, y, B.w, size, "", "font-family:" + DISP + ";font-weight:900;white-space:nowrap;text-align:" + (LEFT ? "left" : "center") + ";color:" + (big ? P.a : P.ink) + ";" + glow(big ? P.a : P.b, big ? 1.1 : 0.5));
        const t = S.at(i);
        let landed;
        if (i % 2 && !["type", "write", "flicker"].includes(ST.text)) {
          e.textContent = ln;
          const from = R() < 0.5 ? -1 : 1;
          S.tl.fromTo(e, { opacity: 0, x: from * 160 * u * E, skewX: -from * 12, filter: "blur(" + px(10 * u) + ")" }, { opacity: 1, x: 0, skewX: 0, filter: "blur(0px)", duration: 0.5 / Math.sqrt(E), ease: "expo.out" }, t);
          landed = t + 0.5;
        } else landed = enterText(S.tl, e, ln, t, { duration: 0.55, T: S.T, cursor: false });
        if (i < n - 1) S.tl.to(e, { opacity: big ? 1 : 0.42, duration: 0.4 }, S.at(i + 1));
        if (big) {
          const bw = Math.min(B.w * 0.5, units(ln) * size * 0.9);
          const bar = S.box("left:" + px(LEFT ? B.x + off : W / 2 + off - bw / 2) + ";top:" + px(y + size * 1.12) + ";width:" + px(bw) + ";height:" + px(8 * u) + ";background:" + P.a + ";transform-origin:0 50%" + (FL.has("glow") ? ";box-shadow:0 0 " + px(18 * u) + " " + P.a : ""));
          S.tl.fromTo(bar, { scaleX: 0 }, { scaleX: 1, duration: 0.5, ease: "expo.out" }, landed - 0.1);
          if (S.slam) slam(S, t + 0.05);
          else ring(S.tl, S.cam, W / 2 + off, y + size * 0.6, t + 0.1, P.a, size * 2);
          burst(S.tl, S.cam, W / 2 + off, y + size * 0.6, t + 0.12, P.b, 16, size * 2.2);
        }
        y += size * 1.22 + 14 * u;
      });
    }
    ambient(S);
  };

  // ---------------------------------------------------------------- question: suspense
  BLD.question = function (S) {
    const c = S.c, t0 = S.at(0), t1 = S.at(1);
    const qs = Math.min(B.h * 0.95, W * 0.6);
    const q = S.box("left:" + px(wide ? W * 0.62 : W / 2 - qs * 0.32) + ";top:" + px(B.cy - qs * 0.55) + ";font:900 " + px(qs) + "/1 " + NUMF + ";color:" + rgba(P.a, ST.dark ? 0.16 : 0.14) + ";" + (FL.has("glow") ? "text-shadow:0 0 " + px(60 * u) + " " + rgba(P.a, 0.4) : ""), "?");
    S.tl.fromTo(q, { opacity: 0, scale: 0.4, rotation: -40 }, { opacity: 1, scale: 1, rotation: 8, duration: 1.1, ease: "back.out(1.8)" }, t0 - 0.2);
    S.tl.to(q, { rotation: -4, scale: 1.04, duration: Math.max(0.6, S.T - t0 - 1.2), ease: "sine.inOut" }, t0 + 0.9);
    const w = wide ? B.w * 0.72 : B.w;
    const lines = units(c.question) > (tall ? 8 : 12) ? 2 : 1;
    const size = fit(c.question, w, (tall ? 112 : 104) * u, 50 * u, lines);
    const hq = size * 1.2 * lines;
    const ans = c.answer ? fit(c.answer, w * 0.92, 64 * u, 34 * u, 1) : 0;
    let y = B.cy - (hq + (ans ? ans * 2.4 + 40 * u : 0)) / 2;
    const e = S.text(B.x, y, w, size, "", "font-family:" + DISP + ";font-weight:900;text-align:" + (wide || LEFT ? "left" : "center") + ";color:" + P.ink + ";" + (lines === 1 ? "white-space:nowrap;" : "") + glow(P.a, 0.7));
    const landed = enterText(S.tl, e, c.question, t0, { kind: ["rise", "blur", "ink"].includes(ST.text) ? "type" : ST.text, T: c.answer ? t1 : S.T, highlight: "" });
    if (FL.has("glitch") || FX.glitch) {
      const R = rng(5);
      for (let k = 0; k < 5; k++) S.tl.set(e, { x: (R() - 0.5) * 30 * u, skewX: (R() - 0.5) * 10 }, landed + 0.1 + k * 0.04);
      S.tl.set(e, { x: 0, skewX: 0 }, landed + 0.32);
    }
    if (c.answer) {
      y += hq + 40 * u;
      S.tl.to(e, { opacity: 0.55, duration: 0.4 }, t1);
      const box = S.box("left:" + px(B.x) + ";top:" + px(y) + ";padding:" + px(ans * 0.45) + " " + px(ans * 0.7) + ";max-width:" + px(w) + ";white-space:nowrap;font:800 " + px(ans) + "/1.2 " + DISP + ";color:" + (ST.dark ? P.bg : "#ffffff") + ";background:" + P.a + ";border-radius:" + (FL.has("hard") ? "0" : px(12 * u)) + (FL.has("glow") ? ";box-shadow:0 0 " + px(30 * u) + " " + rgba(P.a, 0.6) : ""), esc(c.answer));
      if (!(wide || LEFT)) { box.style.left = "50%"; box.style.marginLeft = px(-Math.min(w, units(c.answer) * ans + ans * 1.4) / 2); }
      enterBlock(S.tl, box, Math.max(t1, landed + 0.2), { kind: "pop", rot: -3 });
      if (S.slam) slam(S, Math.max(t1, landed + 0.2) + 0.1);
      burst(S.tl, S.cam, wide ? B.x + 200 * u : B.cx, y + ans, Math.max(t1, landed + 0.2) + 0.15, P.b);
    }
    ambient(S);
  };

  // ---------------------------------------------------------------- stat: one big number
  BLD.stat = function (S) {
    const c = S.c, t0 = S.at(0), t1 = S.at(1);
    const dec = c.decimals != null ? c.decimals : Number.isInteger(Number(c.value)) ? 0 : 1;
    const txt = (c.prefix || "") + AE.fmtNum(c.value, dec) + (c.suffix || "");
    const size = fit(txt, B.w * (wide ? 0.62 : 0.92), (tall ? 250 : 280) * u, 110 * u, 1);
    const lab = c.label ? fit(c.label, B.w * 0.9, 56 * u, 30 * u, 1) : 0;
    const note = c.note ? fit(c.note, B.w * 0.86, 36 * u, 24 * u, 2) : 0;
    const hBlock = lab * 1.6 + size * 1.05 + (note ? note * 2.8 + 30 * u : 0);
    let y = B.cy - hBlock / 2;
    const ringD = Math.min(B.h * 0.92, (wide ? B.w * 0.5 : B.w * 0.95));
    if (c.ratio != null) {
      const r = ringD / 2 - 14 * u, C = 2 * Math.PI * r;
      const sv = S.box("left:" + px(B.cx - ringD / 2) + ";top:" + px(B.cy - ringD / 2) + ";width:" + px(ringD) + ";height:" + px(ringD),
        '<svg width="' + ringD + '" height="' + ringD + '"><circle cx="' + ringD / 2 + '" cy="' + ringD / 2 + '" r="' + r + '" fill="none" stroke="' + rgba(P.ink, 0.08) + '" stroke-width="' + 18 * u + '"/><circle class="arc" cx="' + ringD / 2 + '" cy="' + ringD / 2 + '" r="' + r +
        '" fill="none" stroke="' + P.a + '" stroke-width="' + 18 * u + '" stroke-linecap="round" transform="rotate(-90 ' + ringD / 2 + " " + ringD / 2 + ')" stroke-dasharray="' + C + '" stroke-dashoffset="' + C + '" style="' + (FL.has("glow") ? "filter:drop-shadow(0 0 " + 10 * u + "px " + P.a + ")" : "") + '"/></svg>');
      S.tl.fromTo(sv, { opacity: 0, scale: 0.85, rotation: -30 }, { opacity: 1, scale: 1, rotation: 0, duration: 0.9, ease: "expo.out" }, t0 - 0.2);
      S.tl.to(sv.querySelector(".arc"), { attr: { "stroke-dashoffset": C * (1 - c.ratio) }, duration: 1.5, ease: "power2.out" }, t0 + 0.1);
    }
    if (c.label) {
      const l = S.text(B.x, y, B.w, lab, "", "font-family:" + BODY + ";font-weight:700;white-space:nowrap;text-align:center;color:" + P.muted + ";letter-spacing:0.06em");
      enterText(S.tl, l, c.label, t0 - 0.1, { kind: ST.text === "flicker" ? "blur" : ST.text, cursor: false, T: S.T });
      y += lab * 1.6;
    }
    const num = S.text(B.x, y, B.w, size, "", "font-family:" + NUMF + ";font-weight:800;white-space:nowrap;text-align:center;line-height:1.05;color:" + P.a + ";font-variant-numeric:tabular-nums;" + glow(P.a, 1.2));
    num.innerHTML = '<span class="pre"></span><span class="v"></span><span class="suf" style="font-size:0.42em;margin-left:0.08em;color:' + P.ink + '"></span>';
    num.querySelector(".pre").textContent = c.prefix || "";
    num.querySelector(".suf").textContent = c.suffix || "";
    S.tl.fromTo(num, { opacity: 0, scale: 0.6, filter: "blur(" + px(12 * u) + ")" }, { opacity: 1, scale: 1, filter: "blur(0px)", duration: 0.6, ease: "expo.out" }, t0);
    const done = countUp(S.tl, num.querySelector(".v"), c.value, t0 + 0.05, 1.4 / Math.sqrt(E), dec);
    y += size * 1.05;
    if (c.ratio == null) {
      const bw = Math.min(B.w * 0.5, 560 * u);
      const tr = S.box("left:" + px(B.cx - bw / 2) + ";top:" + px(y + 6 * u) + ";width:" + px(bw) + ";height:" + px(10 * u) + ";border-radius:" + px(5 * u) + ";background:" + rgba(P.ink, 0.1) + ";overflow:hidden",
        '<div style="width:100%;height:100%;background:linear-gradient(90deg,' + P.a + "," + P.b + ');transform-origin:0 50%"></div>');
      S.tl.fromTo(tr.firstChild, { scaleX: 0 }, { scaleX: 1, duration: 1.4 / Math.sqrt(E), ease: "power2.out" }, t0 + 0.05);
    }
    if (S.slam) slam(S, done - 0.05);
    else ring(S.tl, S.cam, B.cx, y - size * 0.5, done - 0.1, P.a, size * 1.6);
    burst(S.tl, S.cam, B.cx, y - size * 0.5, done - 0.05, P.b, 20, size * 1.8);
    sheen(S.tl, S.cam, { x: B.x, y: y - size * 1.05, w: B.w, h: size * 1.05 }, done + 0.1);
    if (c.note) {
      const nt = S.text(B.x + B.w * 0.07, y + 34 * u, B.w * 0.86, note, "", "font-family:" + BODY + ";text-align:center;line-height:1.4;color:" + P.muted);
      enterText(S.tl, nt, c.note, Math.max(t1, t0 + 0.6), { kind: ST.text === "flicker" ? "blur" : ST.text, stagger: 0.02, cursor: false, T: S.T });
    }
    ambient(S);
  };

  // ---------------------------------------------------------------- metrics: 2-4 number cards
  BLD.metrics = function (S) {
    const c = S.c, items = c.items, n = items.length;
    const top = heading(S, c.title, Math.max(0.1, S.at(0) - 0.45));
    const cols = tall ? (n === 4 ? 2 : 1) : n, rows = Math.ceil(n / cols);
    const gap = 30 * u, cw = (B.w - gap * (cols - 1)) / cols, ch = Math.min((B.bottom - top - gap * (rows - 1)) / rows, tall ? 360 * u : 420 * u);
    const y0 = top + (B.bottom - top - (ch * rows + gap * (rows - 1))) / 2;
    items.forEach((m, i) => {
      const x = B.x + (i % cols) * (cw + gap), y = y0 + Math.floor(i / cols) * (ch + gap);
      const col = [P.a, P.b, P.c, P.a][i];
      const card = S.box("left:" + px(x) + ";top:" + px(y) + ";width:" + px(cw) + ";height:" + px(ch) + ";" + cardCss());
      const txt = (m.prefix || "") + AE.fmtNum(m.value, m.decimals) + (m.suffix || "");
      const ns = fit(txt, cw * 0.84, Math.min(ch * 0.42, 150 * u), 50 * u, 1);
      const v = S.text(cw * 0.08, ch * 0.16, cw * 0.84, ns, "", "font-family:" + NUMF + ";font-weight:800;white-space:nowrap;color:" + col + ";line-height:1;" + glow(col, 0.8), card);
      v.innerHTML = esc(m.prefix || "") + '<span class="v"></span><span style="font-size:0.45em;margin-left:0.06em">' + esc(m.suffix || "") + "</span>";
      const ls = fit(m.label, cw * 0.84, 38 * u, 24 * u, 2);
      S.text(cw * 0.08, ch * 0.16 + ns * 1.2, cw * 0.84, ls, m.label, "font-family:" + BODY + ";font-weight:600;color:" + P.ink + ";line-height:1.3", card);
      const bar = S.box("left:" + px(cw * 0.08) + ";bottom:" + px(ch * 0.12) + ";width:" + px(cw * 0.84) + ";height:" + px(8 * u) + ";border-radius:" + px(4 * u) + ";background:" + rgba(P.ink, 0.1) + ";overflow:hidden",
        '<div style="width:100%;height:100%;background:' + col + ';transform-origin:0 50%"></div>', card);
      const t = S.at(i);
      enterBlock(S.tl, card, t, { from: tall ? "right" : "bottom" });
      countUp(S.tl, v.querySelector(".v"), m.value, t + 0.15, 1.2, m.decimals != null ? m.decimals : Number.isInteger(Number(m.value)) ? 0 : 1);
      S.tl.fromTo(bar.firstChild, { scaleX: 0 }, { scaleX: 0.35 + 0.65 * ((i * 37) % 100) / 100, duration: 1.2, ease: "power3.out" }, t + 0.2);
      if (FL.has("glow")) S.tl.fromTo(card, { boxShadow: "0 0 0 " + rgba(col, 0) }, { boxShadow: "0 0 " + px(40 * u) + " " + rgba(col, 0.45), duration: 0.3, yoyo: true, repeat: 1, immediateRender: false }, t + 1.2);
    });
    if (S.slam) slam(S, S.at(n - 1) + 0.1);
    ambient(S);
  };

  // ---------------------------------------------------------------- bars: a growing bar chart
  BLD.bars = function (S) {
    const c = S.c, items = c.items, n = items.length;
    const top = heading(S, c.title, S.at(0));
    const max = Math.max.apply(null, items.map((x) => x.value).concat([1e-9]));
    const rh = Math.min((tall ? 190 : 120) * u, (B.bottom - top) / n);
    const y0 = top + (B.bottom - top - rh * n) / 2;
    const lw = Math.min(B.w * 0.26, 300 * u), vw = Math.min(B.w * 0.2, 230 * u);
    const tw = B.w - lw - vw - 30 * u;
    items.forEach((it, i) => {
      const y = y0 + i * rh, hi = i === c.highlight, col = hi ? P.a : rgba(P.ink, ST.dark ? 0.32 : 0.28);
      const ls = fit(it.label, lw - 16 * u, rh * 0.36, 22 * u, 1);
      const l = S.text(B.x, y + rh * 0.5 - ls * 0.6, lw - 16 * u, ls, "", "font-family:" + BODY + ";font-weight:" + (hi ? 800 : 600) + ";white-space:nowrap;text-align:right;color:" + (hi ? P.ink : P.muted));
      l.textContent = it.label;
      const bh = rh * 0.5, frac = Math.max(0.02, it.value / max);
      const tr = S.box("left:" + px(B.x + lw) + ";top:" + px(y + rh * 0.5 - bh / 2) + ";width:" + px(tw) + ";height:" + px(bh));
      const bar = S.box("left:0;top:0;height:100%;width:" + px(tw * frac) + ";border-radius:" + (FL.has("hard") ? "0" : px(bh / 2.4)) + ";transform-origin:0 50%;background:" + (hi ? "linear-gradient(90deg," + P.a + "," + P.b + ")" : col) + (hi && FL.has("glow") ? ";box-shadow:0 0 " + px(26 * u) + " " + rgba(P.a, 0.6) : "") + (FL.has("hard") && ST.bg === "memphis" ? ";border:" + px(3 * u) + " solid #151515" : ""), "", tr);
      const vs = fit("0000" + (c.unit || ""), vw, rh * 0.42, 22 * u, 1);
      const v = S.text(B.x + lw + tw * frac + 14 * u, y + rh * 0.5 - vs * 0.62, vw, vs, "", "font-family:" + NUMF + ";font-weight:800;white-space:nowrap;color:" + (hi ? P.a : P.ink) + ";" + (hi ? glow(P.a, 0.8) : ""));
      v.innerHTML = '<span class="v"></span><span style="font-size:0.6em;margin-left:0.1em;color:' + P.muted + '">' + esc(c.unit || "") + "</span>";
      const t = S.at(i + 1);
      S.tl.fromTo(l, { opacity: 0, x: -30 * u }, { opacity: 1, x: 0, duration: 0.45, ease: "power3.out" }, t - 0.1);
      S.tl.fromTo(bar, { scaleX: 0 }, { scaleX: 1, duration: 1.0 / Math.sqrt(E), ease: "power3.out" }, t);
      S.tl.fromTo(v, { opacity: 0, x: -tw * frac }, { opacity: 1, x: 0, duration: 1.0 / Math.sqrt(E), ease: "power3.out" }, t);
      countUp(S.tl, v.querySelector(".v"), it.value, t, 1.0 / Math.sqrt(E), Number.isInteger(it.value) ? 0 : 1);
      if (hi) {
        burst(S.tl, S.cam, B.x + lw + tw * frac, y + rh * 0.5, t + 0.9, P.b, 12, 120 * u);
        if (S.slam) slam(S, t + 0.9);
      }
    });
    ambient(S);
  };

  // ---------------------------------------------------------------- quote: a sentence that matters
  BLD.quote = function (S) {
    const c = S.c, t0 = S.at(0), t1 = S.at(1);
    const w = B.w * (wide ? 0.82 : 0.94);
    const per = Math.max(6, Math.ceil(units(c.text) / (tall ? 4 : 3)));
    const size = Math.max(42 * u, Math.min((tall ? 92 : 96) * u, (w * 0.94) / per));
    const lines = Math.ceil(units(c.text) / ((w * 0.94) / size));
    const hText = size * 1.35 * lines;
    const src = c.source ? 34 * u : 0;
    let y = B.cy - (hText + (src ? src * 2.4 : 0)) / 2;
    const qs = size * 3.2;
    const qm = S.box("left:" + px((W - w) / 2 - qs * 0.15) + ";top:" + px(y - qs * 0.55) + ";font:900 " + px(qs) + "/1 \"AE Quote\", serif" + ";color:" + P.a + ";opacity:0.3", "\u201c");
    S.tl.fromTo(qm, { opacity: 0, y: -80 * u, rotation: -15 }, { opacity: 0.32, y: 0, rotation: 0, duration: 0.8, ease: "back.out(2)" }, t0 - 0.3);
    const e = S.text((W - w) / 2, y, w, size, "", "font-family:" + DISP + ";font-weight:800;line-height:1.35;text-align:" + (LEFT ? "left" : "center") + ";color:" + P.ink + ";" + glow(P.a, 0.5));
    const landed = enterText(S.tl, e, c.text, t0, { highlight: c.highlight, stagger: Math.min(0.05, 1.6 / Math.max(1, c.text.length)), T: S.T, cursor: false });
    sheen(S.tl, S.cam, { x: (W - w) / 2, y: y, w: w, h: hText }, landed + 0.3);
    if (c.source) {
      const s = S.text((W - w) / 2, y + hText + src * 0.8, w, src, "", "font-family:" + BODY + ";white-space:nowrap;text-align:" + (LEFT ? "left" : "right") + ";color:" + P.muted);
      s.textContent = "\u2014\u2014 " + c.source;
      S.tl.fromTo(s, { opacity: 0, x: 60 * u }, { opacity: 1, x: 0, duration: 0.7, ease: "power3.out" }, Math.max(t1, landed + 0.1));
    }
    ambient(S);
  };
