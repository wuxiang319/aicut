
  // ---------------------------------------------------------------- flow: steps light up along a chain
  BLD.flow = function (S) {
    const c = S.c, steps = c.steps, n = steps.length;
    const top = heading(S, c.title, S.at(0));
    const square = ST.card === "chip" || FL.has("hard");
    const pts = [];
    let D;
    if (!tall) {
      const cell = B.w / n;
      D = Math.min(170 * u, cell * 0.5, (B.bottom - top) * 0.36);
      const cy = top + (B.bottom - top) * 0.36;
      for (let i = 0; i < n; i++) pts.push([B.x + cell * (i + 0.5), cy]);
    } else {
      const cell = (B.bottom - top) / n;
      D = Math.min(150 * u, cell * 0.62);
      for (let i = 0; i < n; i++) pts.push([B.x + D * 0.7, top + cell * (i + 0.5)]);
    }
    // connectors under the nodes
    const lines = [];
    for (let i = 0; i < n - 1; i++) {
      const [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
      const len = Math.hypot(x2 - x1, y2 - y1) - D - 16 * u, ang = Math.atan2(y2 - y1, x2 - x1);
      const l = S.box("left:" + px(x1 + Math.cos(ang) * (D / 2 + 8 * u)) + ";top:" + px(y1 + Math.sin(ang) * (D / 2 + 8 * u) - 3 * u) + ";width:" + px(len) + ";height:" + px(6 * u) + ";transform-origin:0 50%;rotate:" + ang + "rad",
        '<div style="width:100%;height:100%;border-radius:' + px(3 * u) + ";background:linear-gradient(90deg," + P.a + "," + P.b + ');transform-origin:0 50%"></div>' +
        '<svg style="position:absolute;right:' + px(-10 * u) + ";top:" + px(-9 * u) + '" width="' + 24 * u + '" height="' + 24 * u + '" viewBox="0 0 24 24"><path d="M6 3l12 9-12 9" fill="none" stroke="' + P.b + '" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/></svg>');
      l.style.opacity = "0";
      lines.push(l);
    }
    const nodes = [];
    steps.forEach((s, i) => {
      const [x, y] = pts[i];
      const nd = S.box("left:" + px(x - D / 2) + ";top:" + px(y - D / 2) + ";width:" + px(D) + ";height:" + px(D) + ";border-radius:" + (square ? px(10 * u) : "50%") + ";display:flex;align-items:center;justify-content:center;" +
        "background:" + (ST.dark ? P.bg2 : P.card) + ";border:" + px(5 * u) + " solid " + P.a + ";font:800 " + px(D * 0.36) + "/1 " + NUMF + ";color:" + P.ink + ";" +
        (FL.has("glow") ? "box-shadow:0 0 " + px(30 * u) + " " + rgba(P.a, 0.5) + ";" : "") + (ST.bg === "memphis" ? "box-shadow:" + px(6 * u) + " " + px(6 * u) + " 0 #151515;" : ""), String(i + 1).padStart(2, "0"));
      nodes.push(nd);
      const lw = tall ? B.w - D * 1.6 : B.w / n - 12 * u;
      const ls = fit(s.label, lw, (tall ? 50 : 44) * u, 24 * u, 1);
      const lx = tall ? x + D * 0.8 : x - lw / 2, ly = tall ? y - (s.desc ? ls * 1.05 : ls * 0.6) : y + D / 2 + 26 * u;
      const lab = S.text(lx, ly, lw, ls, "", "font-family:" + DISP + ";font-weight:800;white-space:nowrap;text-align:" + (tall ? "left" : "center") + ";color:" + P.ink);
      let desc = null;
      if (s.desc) {
        const dsz = fit(s.desc, lw, 28 * u, 18 * u, tall ? 1 : 2);
        desc = S.text(lx, ly + ls * 1.3, lw, dsz, "", "font-family:" + BODY + ";line-height:1.35;text-align:" + (tall ? "left" : "center") + ";color:" + P.muted);
        desc.textContent = s.desc;
      }
      const t = S.at(i + 1);
      if (i > 0) {
        S.tl.set(lines[i - 1], { opacity: 1 }, t - 0.35);
        S.tl.fromTo(lines[i - 1].firstChild, { scaleX: 0 }, { scaleX: 1, duration: 0.4, ease: "power2.inOut" }, t - 0.35);
      }
      S.tl.fromTo(nd, { opacity: 0, scale: 0.2, rotation: square ? 45 : 0 }, { opacity: 1, scale: 1, rotation: 0, duration: 0.6, ease: "back.out(" + (1.8 + E) + ")" }, t);
      ring(S.tl, S.cam, x, y, t + 0.05, P.a, D * 1.1);
      S.tl.fromTo(nd, { backgroundColor: P.a, color: ST.dark ? P.bg : "#ffffff" }, { backgroundColor: ST.dark ? P.bg2 : P.card, color: P.ink, duration: 0.5, immediateRender: false }, t + 0.35);
      enterText(S.tl, lab, s.label, t + 0.12, { duration: 0.5, cursor: false, T: S.T });
      if (desc) S.tl.fromTo(desc, { opacity: 0, y: 14 * u }, { opacity: 1, y: 0, duration: 0.5, ease: "power2.out" }, t + 0.3);
    });
    // a light runs along the finished chain, every node pulses as it passes
    const ts = S.at(n + 1);
    if (ts < S.T - 0.6) {
      const dot = S.box("left:" + px(-12 * u) + ";top:" + px(-12 * u) + ";width:" + px(24 * u) + ";height:" + px(24 * u) + ";border-radius:50%;background:#fff;box-shadow:0 0 " + px(30 * u) + " " + px(12 * u) + " " + P.b + ";opacity:0");
      const dur = Math.min(1.8, 0.28 * n + 0.4);
      S.tl.set(dot, { opacity: 1, x: pts[0][0], y: pts[0][1] }, ts);
      for (let i = 1; i < n; i++) S.tl.to(dot, { x: pts[i][0], y: pts[i][1], duration: dur / (n - 1), ease: "none" }, ts + (dur * (i - 1)) / (n - 1));
      S.tl.to(dot, { opacity: 0, duration: 0.2 }, ts + dur);
      nodes.forEach((nd, i) => {
        const tk = ts + (dur * i) / Math.max(1, n - 1);
        S.tl.to(nd, { scale: 1.14, duration: 0.14, ease: "power2.out" }, tk);
        S.tl.to(nd, { scale: 1, duration: 0.3, ease: "power2.inOut" }, tk + 0.14);
      });
      if (S.slam) slam(S, ts + dur);
    }
    ambient(S);
  };

  // ---------------------------------------------------------------- hub: a concept and its parts
  BLD.hub = function (S) {
    const c = S.c, items = c.items, n = items.length;
    const cx = B.cx, cy = B.cy;
    const Dc = Math.min(B.w, B.h) * (tall ? 0.34 : 0.3);
    const rx = Math.min(B.w * 0.4, (tall ? B.w * 0.36 : B.h * 0.75)), ry = Math.min(B.h * 0.4, B.h / 2 - 40 * u);
    const grp = S.box("left:0;top:0;width:" + px(W) + ";height:" + px(H));
    let svg = '<svg width="' + W + '" height="' + H + '" style="position:absolute;left:0;top:0;overflow:visible">';
    const pos = items.map((_, i) => {
      const a = -Math.PI / 2 + (i * 2 * Math.PI) / n + (n % 2 ? 0 : Math.PI / n);
      return [cx + Math.cos(a) * rx, cy + Math.sin(a) * ry];
    });
    pos.forEach(([x, y]) => { svg += '<path pathLength="1" d="M' + cx + " " + cy + " L" + x + " " + y + '" stroke="' + P.a + '" stroke-width="' + 3 * u + '" stroke-dasharray="1" stroke-dashoffset="1" fill="none" opacity="0.7"/>'; });
    svg += "</svg>";
    const lines = mk("div", "", "position:absolute;left:0;top:0", svg, grp).querySelectorAll("path");
    const ctr = S.box("left:" + px(cx - Dc / 2) + ";top:" + px(cy - Dc / 2) + ";width:" + px(Dc) + ";height:" + px(Dc) + ";border-radius:50%;display:flex;align-items:center;justify-content:center;text-align:center;" +
      "background:radial-gradient(circle at 35% 30%, " + P.b + ", " + P.a + ");color:" + (ST.dark || ST.id === "memphis" ? "#ffffff" : "#ffffff") + ";font:900 " + px(fit(c.center, Dc * 0.8, Dc * 0.26, 24 * u, units(c.center) > 4 ? 2 : 1)) + "/1.15 " + DISP + ";" +
      (FL.has("glow") ? "box-shadow:0 0 " + px(60 * u) + " " + rgba(P.a, 0.6) + ";" : "") + (ST.bg === "memphis" ? "border:" + px(5 * u) + " solid #151515;" : ""), esc(c.center));
    const t0 = S.at(0);
    S.tl.fromTo(ctr, { scale: 0, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.7, ease: "back.out(2.2)" }, t0);
    ring(S.tl, S.cam, cx, cy, t0 + 0.1, P.a, Dc * 1.3);
    if (S.slam) slam(S, t0 + 0.1);
    S.tl.to(ctr, { scale: 1.05, duration: 0.9, ease: "sine.inOut", yoyo: true, repeat: Math.max(0, Math.floor((S.T - t0 - 1) / 0.9) - 1) }, t0 + 0.8);
    items.forEach((it, i) => {
      const [x, y] = pos[i];
      const fs = fit(it, (tall ? B.w * 0.42 : 300 * u), 40 * u, 22 * u, 1);
      const w = units(it) * fs + fs * 1.6;
      const pill = S.box("left:" + px(x - w / 2) + ";top:" + px(y - fs * 0.95) + ";width:" + px(w) + ";height:" + px(fs * 1.9) + ";display:flex;align-items:center;justify-content:center;white-space:nowrap;" + cardCss(fs) + "font:800 " + px(fs) + "/1 " + DISP + ";color:" + P.ink, esc(it), grp);
      const t = S.at(i + 1);
      S.tl.to(lines[i], { strokeDashoffset: 0, duration: 0.45, ease: "power2.out" }, t - 0.2);
      enterBlock(S.tl, pill, t, { kind: "pop", rot: (i % 2 ? 6 : -6) });
      burst(S.tl, grp, x, y, t + 0.1, [P.a, P.b, P.c][i % 3], 8, 90 * u);
    });
    S.tl.fromTo(grp, { rotation: 0 }, { rotation: tall ? 2 : 3, duration: Math.max(1, S.T), ease: "sine.inOut", transformOrigin: px(cx) + " " + px(cy) }, 0);
    ambient(S);
  };

  // ---------------------------------------------------------------- compare: the old way vs the new way
  BLD.compare = function (S) {
    const c = S.c, t0 = S.at(0), t1 = S.at(1), t2 = S.at(2);
    const top = heading(S, c.title, Math.max(0.1, t0 - 0.4));
    const vh = c.verdict ? 110 * u : 0;
    const area = { x: B.x, y: top, w: B.w, h: B.bottom - top - vh };
    const gap = 70 * u;
    const pw = tall ? area.w : (area.w - gap) / 2, ph = tall ? (area.h - gap) / 2 : Math.min(area.h, 620 * u);
    const py = tall ? area.y : area.y + (area.h - ph) / 2;
    const panel = (side, k) => {
      const x = tall ? area.x : area.x + k * (pw + gap), y = tall ? area.y + k * (ph + gap) : py;
      const good = k === 1, col = good ? P.a : BAD;
      const p = S.box("left:" + px(x) + ";top:" + px(y) + ";width:" + px(pw) + ";height:" + px(ph) + ";" + cardCss() + (good ? "border-color:" + P.a + ";" : ""));
      const ts = fit(side.tag, pw * 0.6, 40 * u, 24 * u, 1);
      const tag = S.box("left:" + px(30 * u) + ";top:" + px(26 * u) + ";padding:" + px(ts * 0.3) + " " + px(ts * 0.7) + ";font:800 " + px(ts) + "/1.1 " + DISP + ";white-space:nowrap;letter-spacing:0.08em;border-radius:" + (FL.has("hard") ? "0" : px(10 * u)) + ";" +
        (good ? "background:" + P.a + ";color:" + (ST.dark ? P.bg : "#fff") : "background:" + rgba(P.ink, 0.1) + ";color:" + P.muted), esc(side.tag), p);
      const pts = side.points, rowH = Math.min(100 * u, (ph - ts * 2.4 - 40 * u) / pts.length);
      const rows = pts.map((txt, j) => {
        const fs = fit(txt, pw - 130 * u, Math.min(42 * u, rowH * 0.5), 22 * u, 1);
        return S.box("left:" + px(30 * u) + ";right:" + px(24 * u) + ";top:" + px(ts * 2.4 + 34 * u + j * rowH) + ";height:" + px(rowH) + ";display:flex;align-items:center;gap:" + px(18 * u) + ";white-space:nowrap;font:700 " + px(fs) + "/1.2 " + BODY + ";color:" + (good ? P.ink : P.muted),
          '<span style="flex:0 0 ' + px(fs * 1.25) + ";height:" + px(fs * 1.25) + ";border-radius:50%;display:flex;align-items:center;justify-content:center;background:" + col + '">' + icon(good ? "check" : "spark", fs * 0.8, "#ffffff", 3) + "</span><span>" + esc(txt) + "</span>", p);
      });
      return { p, rows, x, y };
    };
    const L = panel(c.left, 0), Rr = panel(c.right, 1);
    enterBlock(S.tl, L.p, t0, { from: tall ? "top" : "left" });
    L.rows.forEach((r, j) => S.tl.fromTo(r, { opacity: 0, x: -24 * u }, { opacity: 1, x: 0, duration: 0.45, ease: "power2.out" }, t0 + 0.35 + j * 0.22));
    const vs = S.box("left:" + px(tall ? W / 2 - 55 * u : area.x + pw + gap / 2 - 55 * u) + ";top:" + px(tall ? area.y + ph + gap / 2 - 55 * u : py + ph / 2 - 55 * u) + ";width:" + px(110 * u) + ";height:" + px(110 * u) + ";border-radius:50%;display:flex;align-items:center;justify-content:center;z-index:5;" +
      "background:" + P.a + ";color:" + (ST.dark ? P.bg : "#fff") + ";font:900 " + px(42 * u) + "/1 " + NUMF + ";" + (FL.has("glow") ? "box-shadow:0 0 " + px(40 * u) + " " + P.a : "") + (ST.bg === "memphis" ? "border:" + px(4 * u) + " solid #151515" : ""), "VS");
    S.tl.fromTo(vs, { opacity: 0, scale: 0.2, rotation: -180 }, { opacity: 1, scale: 1, rotation: 0, duration: 0.6, ease: "back.out(2.4)" }, t1 - 0.35);
    S.tl.to(L.p, { opacity: 0.45, scale: 0.97, filter: "saturate(0.3)", duration: 0.5 }, t1);
    enterBlock(S.tl, Rr.p, t1, { from: tall ? "bottom" : "right" });
    if (FL.has("glow")) S.tl.fromTo(Rr.p, { boxShadow: "0 0 0 " + rgba(P.a, 0) }, { boxShadow: "0 0 " + px(50 * u) + " " + rgba(P.a, 0.45), duration: 0.6, immediateRender: false }, t1 + 0.3);
    Rr.rows.forEach((r, j) => {
      S.tl.fromTo(r, { opacity: 0, x: 30 * u }, { opacity: 1, x: 0, duration: 0.45, ease: "back.out(1.8)" }, t1 + 0.35 + j * 0.22);
      S.tl.fromTo(r.firstChild, { scale: 0 }, { scale: 1, duration: 0.4, ease: "back.out(3)" }, t1 + 0.45 + j * 0.22);
    });
    if (c.verdict) {
      const fs = fit(c.verdict, B.w * 0.8, 52 * u, 26 * u, 1);
      const v = S.text(B.x, B.bottom - vh + (vh - fs * 1.2) / 2, B.w, fs, "", "font-family:" + DISP + ";font-weight:900;white-space:nowrap;text-align:center;color:" + P.a + ";" + glow(P.a));
      const tv = Math.max(t2, t1 + 0.9);
      enterText(S.tl, v, c.verdict, tv, { cursor: false, T: S.T });
      burst(S.tl, S.cam, B.cx, B.bottom - vh / 2, tv + 0.3, P.b, 14, 200 * u);
      if (S.slam) slam(S, tv + 0.25);
    }
    ambient(S);
  };
