
  // ---------------------------------------------------------------- animated backgrounds
  // render(t) is a pure function of the film's absolute time, so separately rendered shots join seamlessly.
  function noiseURL(freq, opacity, tint) {
    const svg = "<svg xmlns='http://www.w3.org/2000/svg' width='400' height='400'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='" + freq +
      "' numOctaves='3' stitchTiles='stitch'/><feColorMatrix values='0 0 0 0 " + tint[0] + " 0 0 0 0 " + tint[1] + " 0 0 0 0 " + tint[2] + " 0 0 0 " + opacity +
      " 0'/></filter><rect width='400' height='400' filter='url(%23n)'/></svg>";
    return 'url("data:image/svg+xml;utf8,' + svg.replace(/"/g, "'") + '")';
  }
  AE.noiseURL = noiseURL;

  function buildBackground() {
    const bg = document.getElementById("bg");
    bg.style.cssText = "position:absolute;left:0;top:0;width:" + W + "px;height:" + H + "px;overflow:hidden;background:" + P.bg;
    const kind = ST.bg;
    const R = rng(97);
    const parts = [];
    const add = (css, html) => mk("div", "", "position:absolute;" + css, html, bg);
    const loop = (v, m) => ((v % m) + m) % m;
    const D = Math.hypot(W, H);
    let render = () => {};

    if (kind === "grid") {
      add("inset:0;background:radial-gradient(ellipse at 50% 38%, " + P.bg2 + " 0%, " + P.bg + " 70%)");
      const b1 = add("width:" + px(D * 0.7) + ";height:" + px(D * 0.7) + ";border-radius:50%;background:radial-gradient(circle, " + rgba(P.a, 0.32) + " 0%, " + rgba(P.a, 0) + " 65%)");
      const b2 = add("width:" + px(D * 0.55) + ";height:" + px(D * 0.55) + ";border-radius:50%;background:radial-gradient(circle, " + rgba(P.b, 0.22) + " 0%, " + rgba(P.b, 0) + " 65%)");
      const cell = 90 * u;
      const floor = add("left:" + px(-W) + ";top:" + px(H * 0.52) + ";width:" + px(W * 3) + ";height:" + px(H * 1.1) +
        ";transform-origin:50% 0;transform:perspective(" + px(H * 0.7) + ") rotateX(74deg);background-image:linear-gradient(" + rgba(P.b, 0.55) + " 1.5px, transparent 1.5px),linear-gradient(90deg," + rgba(P.b, 0.4) +
        " 1.5px, transparent 1.5px);background-size:" + px(cell) + " " + px(cell) + ";-webkit-mask-image:linear-gradient(to bottom, transparent 0%, #000 35%, #000 100%)");
      add("left:0;width:100%;top:" + px(H * 0.5) + ";height:" + px(H * 0.06) + ";background:radial-gradient(ellipse at 50% 50%, " + rgba(P.b, 0.45) + ", transparent 70%)");
      const dots = [];
      for (let i = 0; i < 34; i++) dots.push({ e: add("width:" + px((2 + R() * 3) * u) + ";height:" + px((2 + R() * 3) * u) + ";border-radius:50%;background:" + (i % 3 ? P.b : P.a) + ";opacity:" + (0.25 + R() * 0.5)), x: R() * W, y: R() * H, v: (8 + R() * 22) * u, p: R() * 6 });
      render = (t) => {
        b1.style.transform = "translate(" + px(W * 0.05 + Math.sin(t * 0.11) * W * 0.18 - D * 0.35) + "," + px(H * 0.2 + Math.cos(t * 0.09) * H * 0.15 - D * 0.35) + ")";
        b2.style.transform = "translate(" + px(W * 0.85 + Math.cos(t * 0.13 + 1) * W * 0.12 - D * 0.27) + "," + px(H * 0.75 + Math.sin(t * 0.1) * H * 0.12 - D * 0.27) + ")";
        floor.style.backgroundPosition = "0 " + px(loop(t * 46 * u, cell));
        for (const d of dots) d.e.style.transform = "translate(" + px(d.x + Math.sin(t * 0.5 + d.p) * 14 * u) + "," + px(loop(d.y - t * d.v, H)) + ")";
      };
    } else if (kind === "neon") {
      add("inset:0;background:radial-gradient(ellipse at 50% 45%, " + P.bg2 + " 0%, " + P.bg + " 75%)");
      add("inset:0;opacity:0.18;background-image:linear-gradient(" + rgba("#ffffff", 0.06) + " 2px, transparent 2px),linear-gradient(90deg," + rgba("#ffffff", 0.05) + " 2px, transparent 2px);background-size:" + px(120 * u) + " " + px(60 * u));
      const bok = [];
      for (let i = 0; i < 14; i++) {
        const s = (60 + R() * 180) * u;
        bok.push({ e: add("width:" + px(s) + ";height:" + px(s) + ";border-radius:50%;filter:blur(" + px(18 * u) + ");background:" + rgba([P.a, P.b, P.c][i % 3], 0.22)), x: R() * W, y: R() * H, p: R() * 6, s: s });
      }
      const streaks = [];
      for (let i = 0; i < 3; i++) streaks.push(add("left:0;width:" + px(W * 0.6) + ";height:" + px(3 * u) + ";top:" + px(H * (0.2 + i * 0.3)) + ";background:linear-gradient(90deg, transparent, " + rgba([P.a, P.b, P.a][i], 0.6) + ", transparent);filter:blur(" + px(1.5 * u) + ")"));
      render = (t) => {
        for (const b of bok) b.e.style.transform = "translate(" + px(b.x + Math.sin(t * 0.17 + b.p) * 60 * u - b.s / 2) + "," + px(b.y + Math.cos(t * 0.13 + b.p) * 40 * u - b.s / 2) + ")";
        streaks.forEach((s, i) => { s.style.transform = "translateX(" + px(loop(t * (90 + i * 40) * u + i * W * 0.4, W * 1.6) - W * 0.6) + ")"; });
        bg.style.opacity = String(0.92 + 0.08 * Math.sin(t * 9.1) * Math.sin(t * 3.7));
      };
    } else if (kind === "circuit") {
      add("inset:0;background:radial-gradient(ellipse at 40% 40%, " + P.bg2 + " 0%, " + P.bg + " 80%)");
      const g = 60 * u;
      let svg = '<svg width="' + W + '" height="' + H + '" style="position:absolute;left:0;top:0">';
      const traces = [];
      for (let i = 0; i < 18; i++) {
        let x = Math.round((R() * W) / g) * g, y = Math.round((R() * H) / g) * g;
        const pts = [[x, y]];
        let len = 0;
        for (let k = 0; k < 4; k++) {
          const horiz = k % 2 === (i % 2);
          const step = (2 + Math.floor(R() * 5)) * g * (R() < 0.5 ? -1 : 1);
          if (horiz) x += step; else y += step;
          len += Math.abs(step);
          pts.push([x, y]);
        }
        const d = pts.map((p, j) => (j ? "L" : "M") + p[0] + " " + p[1]).join(" ");
        svg += '<path d="' + d + '" fill="none" stroke="' + P.line + '" stroke-width="' + 2 * u + '"/>';
        svg += '<rect x="' + (pts[0][0] - 6 * u) + '" y="' + (pts[0][1] - 6 * u) + '" width="' + 12 * u + '" height="' + 12 * u + '" fill="none" stroke="' + P.line + '" stroke-width="' + 2 * u + '"/>';
        svg += '<circle cx="' + pts[4][0] + '" cy="' + pts[4][1] + '" r="' + 5 * u + '" fill="' + P.line + '"/>';
        svg += '<path class="pulse" d="' + d + '" fill="none" stroke="' + (i % 4 ? P.a : P.b) + '" stroke-width="' + 3.5 * u + '" stroke-linecap="round" style="filter:drop-shadow(0 0 ' + 6 * u + 'px ' + P.a + ')" stroke-dasharray="' + 60 * u + " " + (len + 400) + '"/>';
        traces.push({ len: len + 60 * u, v: (120 + R() * 220) * u, p: R() * 10 });
      }
      svg += "</svg>";
      const wrap = add("inset:0", svg);
      const pulses = wrap.querySelectorAll(".pulse");
      render = (t) => { pulses.forEach((p, i) => { const tr = traces[i]; p.setAttribute("stroke-dashoffset", String(-loop(t * tr.v + tr.p * 100, tr.len + 400) + 60 * u)); }); };
    } else if (kind === "blueprint") {
      add("inset:0;background:radial-gradient(ellipse at 50% 40%, " + P.bg2 + " 0%, " + P.bg + " 85%)");
      const minor = 36 * u, major = minor * 5;
      const grid = add("left:" + px(-major) + ";top:" + px(-major) + ";width:" + px(W + 2 * major) + ";height:" + px(H + 2 * major) + ";background-image:linear-gradient(" + rgba("#ffffff", 0.2) + " 1.5px, transparent 1.5px),linear-gradient(90deg," + rgba("#ffffff", 0.2) +
        " 1.5px, transparent 1.5px),linear-gradient(" + rgba("#ffffff", 0.07) + " 1px, transparent 1px),linear-gradient(90deg," + rgba("#ffffff", 0.07) + " 1px, transparent 1px);background-size:" + px(major) + " " + px(major) + "," + px(major) + " " + px(major) + "," + px(minor) + " " + px(minor) + "," + px(minor) + " " + px(minor));
      const r = Math.min(W, H) * 0.42;
      const comp = add("left:" + px(W * 0.72 - r) + ";top:" + px(H * 0.3 - r) + ";width:" + px(2 * r) + ";height:" + px(2 * r),
        '<svg width="' + 2 * r + '" height="' + 2 * r + '"><circle cx="' + r + '" cy="' + r + '" r="' + (r - 4) + '" fill="none" stroke="' + rgba("#ffffff", 0.16) + '" stroke-width="' + 2 * u + '" stroke-dasharray="' + 10 * u + " " + 8 * u + '"/><circle cx="' + r + '" cy="' + r + '" r="' + r * 0.6 + '" fill="none" stroke="' + rgba("#ffffff", 0.1) + '" stroke-width="' + 1.5 * u + '"/><path d="M' + r + " 0V" + 2 * r + "M0 " + r + "H" + 2 * r + '" stroke="' + rgba("#ffffff", 0.1) + '" stroke-width="' + u + '"/></svg>');
      for (const [x, y] of [[0.04, 0.05], [0.96, 0.05], [0.04, 0.95], [0.96, 0.95]]) add("left:" + px(W * x - 18 * u) + ";top:" + px(H * y - 18 * u) + ";width:" + px(36 * u) + ";height:" + px(36 * u) + ";border:" + px(2 * u) + " solid " + rgba("#ffffff", 0.45) + ";border-radius:50%");
      render = (t) => {
        grid.style.transform = "translate(" + px(loop(t * 14 * u, major)) + "," + px(loop(t * 8 * u, major)) + ")";
        comp.style.transform = "rotate(" + (t * 4) + "deg)";
      };
    } else if (kind === "swiss") {
      add("inset:0;background:" + P.bg);
      add("inset:0;opacity:0.5;background-image:" + noiseURL(0.9, 0.08, [0, 0, 0]));
      const lines = [];
      for (let i = 1; i < 6; i++) lines.push(add("top:0;bottom:0;left:" + px((W * i) / 6) + ";width:" + px(Math.max(1, u)) + ";background:" + rgba(P.ink, 0.08)));
      const blk = add("width:" + px(W * 0.16) + ";height:" + px(W * 0.16) + ";background:" + P.a + ";opacity:0.9");
      const ring = add("width:" + px(Math.min(W, H) * 0.5) + ";height:" + px(Math.min(W, H) * 0.5) + ";border-radius:50%;border:" + px(3 * u) + " solid " + rgba(P.ink, 0.1));
      render = (t) => {
        blk.style.transform = "translate(" + px(W * 0.92 - W * 0.08 + Math.sin(t * 0.21) * W * 0.03) + "," + px(-W * 0.09 + Math.cos(t * 0.17) * H * 0.02) + ") rotate(" + (8 + Math.sin(t * 0.1) * 4) + "deg)";
        ring.style.transform = "translate(" + px(-Math.min(W, H) * 0.18 + Math.sin(t * 0.08) * 30 * u) + "," + px(H * 0.62 + Math.cos(t * 0.1) * 30 * u) + ")";
      };
    } else if (kind === "shapes") {
      add("inset:0;background:linear-gradient(160deg, " + P.bg2 + " 0%, " + P.bg + " 60%)");
      const sh = [];
      const kinds = ["circle", "ring", "tri", "plus", "squig", "square"];
      for (let i = 0; i < 12; i++) {
        const s = (50 + R() * 110) * u, c = [P.a, P.b, P.c][i % 3], k = kinds[i % kinds.length];
        let html = "";
        if (k === "circle") html = '<div style="width:100%;height:100%;border-radius:50%;background:' + c + '"></div>';
        else if (k === "ring") html = '<div style="width:100%;height:100%;border-radius:50%;border:' + px(s * 0.14) + " solid " + c + ';box-sizing:border-box"></div>';
        else if (k === "square") html = '<div style="width:70%;height:70%;margin:15%;border-radius:' + px(s * 0.12) + ";background:" + c + '"></div>';
        else if (k === "tri") html = '<svg width="' + s + '" height="' + s + '" viewBox="0 0 10 10"><path d="M5 1L9.5 9H.5z" fill="' + c + '"/></svg>';
        else if (k === "plus") html = '<svg width="' + s + '" height="' + s + '" viewBox="0 0 10 10"><path d="M5 1v8M1 5h8" stroke="' + c + '" stroke-width="2.2" stroke-linecap="round"/></svg>';
        else html = '<svg width="' + s + '" height="' + s * 0.5 + '" viewBox="0 0 20 10"><path d="M1 5q2.25-4 4.5 0t4.5 0 4.5 0 4.5 0" fill="none" stroke="' + c + '" stroke-width="2" stroke-linecap="round"/></svg>';
        sh.push({ e: add("width:" + px(s) + ";height:" + px(s) + ";opacity:" + (0.18 + R() * 0.2), html), x: R() * W, y: R() * H, p: R() * 6, r: (R() - 0.5) * 40 });
      }
      render = (t) => { for (const s of sh) s.e.style.transform = "translate(" + px(s.x + Math.sin(t * 0.23 + s.p) * 50 * u) + "," + px(s.y + Math.cos(t * 0.19 + s.p) * 40 * u) + ") rotate(" + (s.r * t * 0.6 + s.p * 40) + "deg)"; };
    } else if (kind === "aurora") {
      add("inset:0;background:" + P.bg);
      const blobs = [];
      [P.a, P.b, P.c, P.a].forEach((c, i) => {
        const s = D * (0.45 + i * 0.07);
        blobs.push({ e: add("width:" + px(s) + ";height:" + px(s * 0.7) + ";border-radius:50%;filter:blur(" + px(110 * u) + ");opacity:0.34;background:" + c), s: s, p: i * 1.7 });
      });
      add("inset:0;background:radial-gradient(ellipse at 50% 50%, " + rgba(P.bg, 0.55) + " 0%, " + rgba(P.bg, 0.15) + " 70%)");
      add("inset:0;opacity:0.6;background-image:" + noiseURL(0.8, 0.07, [1, 1, 1]));
      render = (t) => {
        blobs.forEach((b, i) => { b.e.style.transform = "translate(" + px(W * (0.15 + 0.25 * i) + Math.sin(t * 0.12 + b.p) * W * 0.2 - b.s / 2) + "," + px(H * (i % 2 ? 0.8 : 0.15) + Math.cos(t * 0.1 + b.p) * H * 0.18 - b.s * 0.35) + ") rotate(" + (t * 6 + i * 40) + "deg)"; });
      };
    } else if (kind === "minimal") {
      add("inset:0;background:radial-gradient(ellipse at 30% 20%, #ffffff 0%, " + P.bg + " 55%, " + P.bg2 + " 100%)");
      add("inset:0;background-image:radial-gradient(circle, " + rgba(P.ink, 0.1) + " 1.2px, transparent 1.6px);background-size:" + px(44 * u) + " " + px(44 * u));
      const ln = add("left:0;height:" + px(Math.max(1, 1.5 * u)) + ";width:" + px(W * 0.35) + ";top:" + px(H * 0.94) + ";background:linear-gradient(90deg, transparent, " + P.a + ", transparent)");
      render = (t) => { ln.style.transform = "translateX(" + px(loop(t * 60 * u, W * 1.35) - W * 0.35) + ")"; };
    } else if (kind === "chalk") {
      add("inset:0;background:radial-gradient(ellipse at 50% 45%, " + P.bg2 + " 0%, " + P.bg + " 90%)");
      add("inset:0;background-image:" + noiseURL(0.65, 0.16, [1, 1, 1]));
      for (let i = 0; i < 5; i++) add("left:" + px(R() * W * 0.8) + ";top:" + px(R() * H * 0.8) + ";width:" + px(W * 0.35) + ";height:" + px(H * 0.18) + ";border-radius:50%;filter:blur(" + px(40 * u) + ");background:" + rgba("#ffffff", 0.05) + ";transform:rotate(" + (R() * 40 - 20) + "deg)");
      add("inset:0;box-shadow:inset 0 0 " + px(160 * u) + " " + rgba("#000000", 0.6));
      const dust = [];
      for (let i = 0; i < 26; i++) dust.push({ e: add("width:" + px(2.5 * u) + ";height:" + px(2.5 * u) + ";border-radius:50%;background:" + rgba("#ffffff", 0.35)), x: R() * W, y: R() * H, v: (4 + R() * 10) * u });
      render = (t) => { for (const d of dust) d.e.style.transform = "translate(" + px(d.x + Math.sin(t * 0.3 + d.x) * 10 * u) + "," + px(loop(d.y + t * d.v, H)) + ")"; };
    } else if (kind === "crt") {
      add("inset:0;background:radial-gradient(ellipse at 50% 50%, " + P.bg2 + " 0%, " + P.bg + " 80%)");
      const band = add("left:0;width:100%;height:" + px(H * 0.12) + ";background:linear-gradient(transparent, " + rgba(P.a, 0.06) + ", transparent)");
      const code = [];
      for (let i = 0; i < 9; i++) {
        let s = "";
        for (let k = 0; k < 60; k++) s += "01$#{}<>/=+*ABCDEF"[Math.floor(R() * 18)];
        code.push({ e: add("left:" + px(R() * W * 0.9) + ";font:" + px(16 * u) + " " + ST.fonts.num + ";color:" + rgba(P.a, 0.13) + ";white-space:nowrap", esc(s)), y: R() * H, v: (10 + R() * 30) * u });
      }
      render = (t) => {
        band.style.transform = "translateY(" + px(loop(t * 160 * u, H * 1.3) - H * 0.15) + ")";
        for (const c of code) c.e.style.transform = "translateY(" + px(loop(c.y + t * c.v, H)) + ")";
      };
    } else if (kind === "memphis") {
      add("inset:0;background:" + P.bg);
      add("left:" + px(-W * 0.05) + ";top:" + px(-H * 0.05) + ";width:" + px(W * 0.3) + ";height:" + px(W * 0.3) + ";background-image:radial-gradient(circle, " + P.ink + " " + px(3 * u) + ", transparent " + px(3.5 * u) + ");background-size:" + px(26 * u) + " " + px(26 * u) + ";opacity:0.25");
      const sh = [];
      const draw = [
        (c) => '<svg viewBox="0 0 40 12" width="100%"><path d="M2 10L8 2l6 8 6-8 6 8 6-8 6 8" fill="none" stroke="' + c + '" stroke-width="3" stroke-linejoin="round"/></svg>',
        (c) => '<svg viewBox="0 0 20 20" width="100%"><circle cx="10" cy="10" r="7" fill="' + c + '" stroke="#151515" stroke-width="2"/></svg>',
        (c) => '<svg viewBox="0 0 20 20" width="100%"><path d="M10 2l8 15H2z" fill="' + c + '" stroke="#151515" stroke-width="2" stroke-linejoin="round"/></svg>',
        (c) => '<svg viewBox="0 0 40 14" width="100%"><path d="M2 7q4.5-7 9 0t9 0 9 0 9 0" fill="none" stroke="' + c + '" stroke-width="3" stroke-linecap="round"/></svg>',
        (c) => '<svg viewBox="0 0 20 20" width="100%"><rect x="3" y="3" width="14" height="14" fill="' + c + '" stroke="#151515" stroke-width="2"/></svg>',
      ];
      for (let i = 0; i < 12; i++) {
        const s = (60 + R() * 90) * u;
        const edge = i % 2 ? R() * 0.18 : 0.82 + R() * 0.18;
        sh.push({ e: add("width:" + px(s) + ";height:" + px(s), draw[i % draw.length]([P.a, P.b, P.c][i % 3])), x: (i % 4 < 2 ? edge : R()) * W, y: (i % 4 < 2 ? R() : edge) * H, p: R() * 6, r: R() * 360 });
      }
      render = (t) => { for (const s of sh) s.e.style.transform = "translate(" + px(s.x - 40 * u) + "," + px(s.y + Math.sin(t * 1.4 + s.p) * 14 * u - 40 * u) + ") rotate(" + (s.r + Math.sin(t * 0.9 + s.p) * 12) + "deg)"; };
    } else if (kind === "ink") {
      add("inset:0;background:radial-gradient(ellipse at 50% 40%, " + P.bg + " 0%, " + P.bg2 + " 100%)");
      add("inset:0;background-image:" + noiseURL(0.55, 0.12, [0.35, 0.28, 0.2]));
      const hills = add("left:0;width:100%;bottom:0;height:" + px(H * 0.42) + ";opacity:0.16;filter:blur(" + px(3 * u) + ")",
        '<svg width="' + W + '" height="' + H * 0.42 + '" viewBox="0 0 100 40" preserveAspectRatio="none"><path d="M0 40V26Q10 14 18 22T36 18 52 24 66 12 82 20 100 16V40z" fill="' + P.ink + '"/><path d="M0 40V32Q14 24 26 30T50 28 74 33 100 27V40z" fill="' + P.ink + '" opacity="0.6"/></svg>');
      const blots = [];
      for (let i = 0; i < 3; i++) {
        const s = Math.min(W, H) * (0.5 + R() * 0.3);
        blots.push({ e: add("width:" + px(s) + ";height:" + px(s) + ";border-radius:50%;filter:blur(" + px(50 * u) + ");background:radial-gradient(circle, " + rgba(P.ink, 0.18) + ", transparent 70%)"), x: R() * W, y: R() * H * 0.6, s: s, p: R() * 6 });
      }
      render = (t) => {
        hills.style.transform = "translateX(" + px(Math.sin(t * 0.05) * 30 * u) + ")";
        for (const b of blots) b.e.style.transform = "translate(" + px(b.x - b.s / 2 + Math.sin(t * 0.07 + b.p) * 40 * u) + "," + px(b.y - b.s / 2) + ") scale(" + (1 + 0.08 * Math.sin(t * 0.2 + b.p)) + ")";
      };
    }

    // overlays above the shots: vignette, scanlines, grain, HUD
    const ov = document.getElementById("ov");
    ov.style.cssText = "position:absolute;left:0;top:0;width:" + W + "px;height:" + H + "px;pointer-events:none;z-index:900";
    const ovAdd = (css, html) => mk("div", "", "position:absolute;" + css, html, ov);
    if (ST.dark) ovAdd("inset:0;box-shadow:inset 0 0 " + px(220 * u) + " " + rgba("#000000", 0.55));
    let scan = null;
    if (kind === "crt") {
      ovAdd("inset:0;background-image:repeating-linear-gradient(0deg, " + rgba("#000000", 0.28) + " 0px, " + rgba("#000000", 0.28) + " " + px(2 * u) + ", transparent " + px(2 * u) + ", transparent " + px(4 * u) + ")");
      scan = ovAdd("inset:0;background:" + rgba(P.a, 0.03));
    }
    let hud = null;
    if (FL.has("hud") && F.hud !== false) {
      hud = ovAdd("left:" + px(MX * 0.5) + ";right:" + px(MX * 0.5) + ";top:" + px(H * 0.03) + ";height:" + px(30 * u) + ";display:flex;justify-content:space-between;align-items:center;font:600 " + px(17 * u) + " " + ST.fonts.num + ";letter-spacing:0.16em;color:" + rgba(P.ink, 0.7),
        '<span class="hl">' + esc(F.hudLeft || "") + '</span><span class="hr"></span>');
      ovAdd("left:0;top:" + px(H * 0.03 + 34 * u) + ";height:" + px(2 * u) + ";width:100%;background:" + rgba(P.ink, 0.06));
      hud.bar = ovAdd("left:0;top:" + px(H * 0.03 + 34 * u) + ";height:" + px(2 * u) + ";width:100%;transform-origin:0 50%;background:" + P.a);
    }
    const total = F.filmTotal || F.total;
    return function (t) {
      render(t);
      if (scan) scan.style.opacity = String(0.4 + 0.6 * Math.abs(Math.sin(t * 37.0) * Math.sin(t * 11.3)));
      if (hud) {
        let k = 0;
        for (let i = 0; i < (F.cuts || []).length; i++) if (t >= F.cuts[i] - 1e-6) k = i;
        hud.querySelector(".hr").textContent = String(k + 1).padStart(2, "0") + " / " + String((F.cuts || [0]).length).padStart(2, "0");
        hud.bar.style.transform = "scaleX(" + Math.max(0, Math.min(1, t / total)).toFixed(4) + ")";
      }
    };
  }
